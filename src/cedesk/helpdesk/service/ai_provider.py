"""AI Triage with the business's own AI key (own-key plan).

Phase 1, keeping and testing the key:
- An Admin (Manage AI) chooses a provider (Amazon Bedrock, OpenAI, Google Gemini,
  Anthropic) and one of its models (no default), and enters the key. The key is sealed
  with the server's secret key and never shown again: only its last 4 characters.
- "Test connection" asks the provider whether the key can use the model; no ticket text
  is sent. The result is kept until the key, provider, model or region changes.

Phase 2, triage on the key:
- When Cevanos is connected, AI Triage uses Cevanos, whatever is saved here. Otherwise a
  saved, readable key with an offered model unlocks AI Triage only (every other AI
  feature stays "Available with Cevanos").
- `state` is the key's AI state for the gate: not set, unreadable, AI switched off (the
  workspace's emergency switch), today's limit reached (`daily_limit` calls a UTC day,
  failed ones included: they may cost money too), or ok.
- `OwnKeyApi.triage_ticket` makes the one call of a triage run with CeDesk's own prompt
  (`domain/ai_own_key_prompt.py`) and returns the answer in the shape the triage job
  reads from Cevanos, so the same checks, modes, thresholds and Undo apply. Each call is
  counted (calls, failures, tokens) in `hd_ai_provider_usage`; Cevanos's own usage,
  health and credits are never touched.

`OwnKeys` is what a server that offers own keys has (the sealer and the provider client):
None when `CEDESK_AI_OWN_KEY` is off, and then every route here answers 404 and the
gate never uses a saved key.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.ai_providers import ProviderClient, ProviderError, make_provider_client
from cedesk.crypto import CannotOpen, Sealer
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_own_key_prompt as prompt
from cedesk.helpdesk.domain import ai_provider as rules
from cedesk.helpdesk.domain import ai_runtime as runtime
from cedesk.helpdesk.domain import audit as audit_rules
from cedesk.helpdesk.domain.ai_features import AiState
from cedesk.helpdesk.domain.ai_provider import Provider
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_provider as repo
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound, Unavailable
from cedesk.helpdesk.service.members import require
from cedesk.settings import Settings

USAGE_DAYS = 30


@dataclass(frozen=True)
class OwnKeys:
    """A server that offers own AI keys: how saved keys are opened and providers called."""

    sealer: Sealer
    client: ProviderClient


def make_own_keys(settings: Settings, client: ProviderClient | None = None) -> OwnKeys | None:
    if not settings.ai_own_key:
        return None
    return OwnKeys(Sealer(settings.secret_key.get_secret_value()),
                   client or make_provider_client())  # fmt: skip


NOT_OFFERED = "Own AI keys aren't offered on this server."
NOT_SET = "No AI provider is set up. An Admin adds one in Settings > AI > Triage."
UNREADABLE = (
    "The saved AI key can't be read (the server's secret key changed since it was saved). "
    "Enter it again."
)


@dataclass(frozen=True)
class ProviderView:
    configured: bool
    readable: bool
    provider: str | None
    provider_name: str | None
    model: str | None
    model_name: str | None
    region: str | None
    key_hint: str | None
    daily_limit: int
    tested_at: datetime | None
    test_ok: bool | None
    test_message: str | None
    updated_by_name: str | None
    updated_at: datetime | None
    cevanos_connected: bool
    in_use: str  # "cevanos" | "own_key" | "none": what AI Triage uses
    usage_today: Mapping[str, int] | None = None  # calls, failed, input/output tokens
    usage_30_days: Mapping[str, int] | None = None


@dataclass(frozen=True)
class TestResult:
    ok: bool
    message: str
    tested_at: datetime | None


def _offered(own: OwnKeys | None) -> OwnKeys:
    if own is None:
        raise NotFound(NOT_OFFERED)
    return own


def models(caller: Caller, own: OwnKeys | None) -> Sequence[rules.Model]:
    require(caller, Action.manage_ai)
    _offered(own)
    return rules.MODELS


def _readable(sealer: Sealer, workspace_id: UUID, row: Any) -> bool:
    try:
        sealer.open(row["credentials_sealed"], bound_to=rules.bound_to(workspace_id))
    except CannotOpen:
        return False
    return True


def _view(sealer: Sealer, workspace_id: UUID, row: Any, cevanos: bool) -> ProviderView:
    if row is None:
        return ProviderView(
            configured=False, readable=True, provider=None, provider_name=None, model=None,
            model_name=None, region=None, key_hint=None,
            daily_limit=rules.DAILY_LIMIT_DEFAULT, tested_at=None, test_ok=None,
            test_message=None, updated_by_name=None, updated_at=None,
            cevanos_connected=cevanos, in_use="cevanos" if cevanos else "none",
        )  # fmt: skip
    provider = Provider(row["provider"])
    try:
        model_name: str | None = rules.model(provider, row["model"]).name
    except rules.BadSetting:  # a model taken off the list since it was saved
        model_name = None
    readable = _readable(sealer, workspace_id, row)
    usable = readable and model_name is not None
    return ProviderView(
        configured=True,
        readable=readable,
        provider=provider.value,
        provider_name=rules.PROVIDER_NAMES[provider],
        model=row["model"],
        model_name=model_name,
        region=row["region"],
        key_hint=row["key_hint"],
        daily_limit=int(row["daily_limit"]),
        tested_at=row["tested_at"],
        test_ok=row["test_ok"],
        test_message=row["test_message"],
        updated_by_name=row["updated_by_name"],
        updated_at=row["updated_at"],
        cevanos_connected=cevanos,
        in_use="cevanos" if cevanos else ("own_key" if usable else "none"),
    )


def _usage(row: Mapping[Any, Any]) -> dict[str, int]:
    return {k: int(row[k]) for k in ("calls", "failed", "input_tokens", "output_tokens")}


async def get(sm: Sessionmaker, own: OwnKeys | None, caller: Caller) -> ProviderView:
    require(caller, Action.manage_ai)
    sealer = _offered(own).sealer
    today = runtime.today(datetime.now(UTC))
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.provider(s)
        cevanos = await repo.cevanos_connected(s)
        day = _usage(await repo.usage_since(s, today))
        month = _usage(await repo.usage_since(s, today - timedelta(days=USAGE_DAYS - 1)))
    view = _view(sealer, caller.workspace_id, row, cevanos)
    return replace(view, usage_today=day, usage_30_days=month)


async def save(
    sm: Sessionmaker,
    own: OwnKeys | None,
    caller: Caller,
    *,
    provider: str,
    model: str,
    region: str | None,
    credentials: dict[str, str | None],
    daily_limit: int | None,
) -> ProviderView:
    """The first save, and any change of provider, needs the key; later a key left out
    keeps the saved one."""
    require(caller, Action.manage_ai)
    sealer = _offered(own).sealer
    ws = caller.workspace_id
    try:
        chosen = Provider(provider)
    except ValueError:
        raise Invalid("Provider: bedrock, openai, google or anthropic.") from None
    try:
        picked = rules.model(chosen, model.strip())
        where = rules.check_region(chosen, picked.id, region)
        limit = rules.check_daily_limit(daily_limit)
        given = rules.has_credentials(chosen, credentials)
        new = rules.check_credentials(chosen, credentials) if given else None
    except rules.BadSetting as exc:
        raise Invalid(str(exc)) from exc
    async with workspace_session(sm, ws) as s:
        current = await repo.provider(s)
        same_provider = current is not None and current["provider"] == chosen.value
        if new is None and not same_provider:
            raise Invalid(
                "Enter the AWS access key ID and secret." if chosen is Provider.bedrock
                else f"Enter the {rules.PROVIDER_NAMES[chosen]} API key."
            )  # fmt: skip
        if new is not None:
            sealed = sealer.seal(rules.to_sealable(new), bound_to=rules.bound_to(ws))
            key_hint = rules.hint(new)
        else:
            assert current is not None
            sealed, key_hint = current["credentials_sealed"], current["key_hint"]
        keep_test = (
            new is None and current is not None
            and (current["model"], current["region"]) == (picked.id, where)
        )  # fmt: skip
        await repo.save(
            s, ws, provider=chosen.value, model=picked.id, region=where,
            credentials_sealed=sealed, key_hint=key_hint, daily_limit=limit,
            keep_test=keep_test, updated_by=caller.member_id,
        )  # fmt: skip
        row = await repo.provider(s)
        changed = audit_rules.changes(
            current, row, fields=("provider", "model", "region", "key_hint", "daily_limit")
        )
        if current is not None and new is not None:
            changed["credentials"] = [audit_rules.HIDDEN, audit_rules.HIDDEN]
        if current is None or changed:
            await audit.record(
                s, caller, Area.ai,
                "ai_provider_added" if current is None else "ai_provider_changed",
                "AI Triage own key", detail={"changes": changed},
            )  # fmt: skip
    return await get(sm, own, caller)


async def remove(sm: Sessionmaker, own: OwnKeys | None, caller: Caller) -> None:
    """Forgets the key. AI Triage needs Cevanos again (or a new key); jobs already
    waiting are cancelled by the job runner on its next pass."""
    require(caller, Action.manage_ai)
    _offered(own)
    async with workspace_session(sm, caller.workspace_id) as s:
        if not await repo.delete(s):
            raise NotFound(NOT_SET)
        await audit.record(s, caller, Area.ai, "ai_provider_removed", "AI Triage own key")


async def test(sm: Sessionmaker, own: OwnKeys | None, caller: Caller) -> TestResult:
    """Asks the provider whether the saved key can use the saved model. No ticket text is
    sent. A provider that can't be reached is a 503 and the last result stays."""
    require(caller, Action.manage_ai)
    sealer, probe = _offered(own).sealer, _offered(own).client
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await repo.provider(s)
    if row is None:
        raise NotFound(NOT_SET)
    try:
        credentials = rules.from_sealed(
            sealer.open(row["credentials_sealed"], bound_to=rules.bound_to(ws))
        )
    except (CannotOpen, ValueError):
        raise Conflict(UNREADABLE) from None
    provider = Provider(row["provider"])
    try:
        rules.model(provider, row["model"])
    except rules.BadSetting as exc:
        raise Conflict(f"The saved model is no longer offered. {exc}") from None
    found = await probe.check(provider, row["model"], row["region"], credentials)
    if found.retry:
        raise Unavailable(found.message)
    async with workspace_session(sm, ws) as s:
        await repo.record_test(
            s, sealed=row["credentials_sealed"], model=row["model"], region=row["region"],
            ok=found.ok, message=found.message,
        )  # fmt: skip
        after = await repo.provider(s)
    return TestResult(ok=found.ok, message=found.message,
                      tested_at=after["tested_at"] if after else None)  # fmt: skip


# Phase 2: triage on the key


@dataclass(frozen=True)
class OwnKey:
    """A saved key that can be used: opened, with a model still offered."""

    provider: Provider
    model: str
    region: str | None
    credentials: dict[str, str]
    daily_limit: int


async def state(
    s: AsyncSession, own: OwnKeys | None, workspace_id: UUID, now: datetime | None = None
) -> tuple[AiState, OwnKey | None]:
    """The own key's AI state, first that applies: not set (or not offered here),
    unreadable (or its model is no longer offered), AI switched off, today's limit
    reached, else ok with the key."""
    if own is None:
        return AiState.not_connected, None
    row = await repo.provider(s)
    if row is None:
        return AiState.not_connected, None
    provider = Provider(row["provider"])
    try:
        rules.model(provider, row["model"])
        credentials = rules.from_sealed(
            own.sealer.open(row["credentials_sealed"], bound_to=rules.bound_to(workspace_id))
        )
    except (rules.BadSetting, CannotOpen, ValueError):
        return AiState.key_unreadable, None
    settings = await ai_repo.settings(s)
    if settings is not None and settings["off"]:
        return AiState.off, None
    limit = int(row["daily_limit"])
    if await repo.calls_on(s, runtime.today(now or datetime.now(UTC))) >= limit:
        return AiState.daily_cap, None
    return AiState.ok, OwnKey(provider, str(row["model"]), row["region"], credentials, limit)


class OwnKeyApi:
    """What a triage job calls instead of Cevanos (`triage_ticket` only)."""

    def __init__(self, sm: Sessionmaker, own: OwnKeys, workspace_id: UUID, key: OwnKey) -> None:
        self._sm = sm
        self._own = own
        self._ws = workspace_id
        self._key = key

    async def triage_ticket(self, body: Mapping[str, Any], *, key: str) -> Any:
        """One provider call -> `{data, meta}` like Cevanos's answer. `key` (the job's
        Idempotency-Key) has no use here: providers don't take one, so a retry after a
        timeout may be charged again; the daily limit counts every call."""
        wanted = [str(w) for w in body.get("want") or []]
        max_tags = int((body.get("options") or {}).get("max_tags") or 5)
        k = self._key
        try:
            done = await self._own.client.complete(
                k.provider, k.model, k.region, k.credentials,
                system=prompt.system_text(wanted, max_tags=max_tags),
                user=prompt.user_text(body),
            )  # fmt: skip
        except ProviderError:
            await self._count(failed=True, input_tokens=None, output_tokens=None)
            raise
        try:
            data = prompt.parse_answer(done.text)
        except prompt.BadAnswer as exc:
            await self._count(failed=True, input_tokens=done.input_tokens,
                              output_tokens=done.output_tokens)  # fmt: skip
            raise ProviderError(str(exc), permanent=False) from None
        await self._count(failed=False, input_tokens=done.input_tokens,
                          output_tokens=done.output_tokens)  # fmt: skip
        return {
            "data": data,
            "meta": {
                "engine": "own_key",
                "provider": k.provider.value,
                "model": k.model,
                "prompt_version": prompt.PROMPT_VERSION,
                "input_tokens": done.input_tokens,
                "output_tokens": done.output_tokens,
            },
        }

    async def _count(
        self, *, failed: bool, input_tokens: int | None, output_tokens: int | None
    ) -> None:
        async with workspace_session(self._sm, self._ws) as s:
            await repo.add_usage(
                s, self._ws, runtime.today(datetime.now(UTC)), failed=failed,
                input_tokens=input_tokens, output_tokens=output_tokens,
            )  # fmt: skip
