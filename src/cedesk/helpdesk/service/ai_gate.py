"""The one gate every AI feature passes (AI-native plan, section 1.3). Rules in
domain/ai_features.py and domain/ai_runtime.py.

An AI feature gets its Cevanos client **only** from `require` (a person or API key asking)
or, for server work that checked `state` itself (background jobs, health probes),
`link_for_work`. `require` refuses, first that applies:

- an API key asking for a feature that is for people: 403;
- no connection: 409 `cevanos_not_connected`; a saved key that can't be opened: 409
  `cevanos_refused`;
- AI switched off: 409 `ai_off`;
- Cevanos down (3 failures in 5 minutes): 503 `ai_unavailable` with Retry-After;
- Cevanos out of credits: 402 `ai_credits_exhausted` (not for reads of its stores);
- today's AI calls used up, for the workspace or for this feature (`feature_caps`): 429
  `ai_daily_cap` with Retry-After (not for reads).

The caller's role is checked by the service before this, as for any route.

`views` says the same thing for `GET /me`, per feature and per person, so the screens can
show each feature available, locked, paused, off, not for this role, or not built yet.

AI Triage alone may also run on the business's own AI key (own-key plan,
`service/ai_provider.py`) when Cevanos is not connected: `triage_route` says which,
`views` shows Triage by the key's state, and `require_triage` gates a person asking for a
run. Every other feature stays locked without Cevanos.

One exception, on purpose: AI6 (the real customer behind a Cevanos chat) runs inside the
Cevanos handover webhook, with the connection the handover itself opened. It only happens
when Cevanos is connected and calling us, so the lock holds there by construction; it has
no route of its own to gate. The test `tests/unit/test_ai_features.py` keeps every other
caller of `open_link` out.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.helpdesk.domain import ai_features as rules
from cedesk.helpdesk.domain import ai_runtime as runtime
from cedesk.helpdesk.domain.ai_features import AiState, Feature
from cedesk.helpdesk.domain.ai_runtime import Health
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.repo import cevanos as cevanos_repo
from cedesk.helpdesk.service import ai_provider
from cedesk.helpdesk.service.ai_provider import OwnKey, OwnKeys
from cedesk.helpdesk.service.cevanos import Link, key_readable, open_link
from cedesk.helpdesk.service.errors import (
    AiCreditsExhausted,
    AiDailyCap,
    AiOff,
    AiUnavailable,
    CevanosNotConnected,
    Forbidden,
    ServiceError,
)


async def state(
    s: AsyncSession, cevanos: Cevanos | None, workspace_id: UUID, now: datetime | None = None
) -> AiState:
    """The workspace's AI state, first that applies: no connection, unreadable key, off,
    out of credits, down, today's cap reached, else ok."""
    row = await cevanos_repo.connection(s)
    if row is None or cevanos is None:
        return AiState.not_connected
    if not key_readable(cevanos, row, workspace_id):
        return AiState.key_unreadable
    settings = await repo.settings(s)
    if settings is not None and settings["off"]:
        return AiState.off
    health = await repo.health(s)
    if health is not None and health.health is Health.credits_exhausted:
        return AiState.credits_exhausted
    if health is not None and health.health is Health.down:
        return AiState.down
    cap = int(settings["daily_cap"]) if settings is not None else runtime.DEFAULT_DAILY_CAP
    calls = await repo.calls_on(s, runtime.today(now or datetime.now(UTC)))
    if runtime.over_cap(calls, cap):
        return AiState.daily_cap
    return AiState.ok


async def _capped(s: AsyncSession, now: datetime) -> set[str]:
    """Features whose own daily cap is reached today."""
    settings = await repo.settings(s)
    caps = dict(settings["feature_caps"] or {}) if settings is not None else {}
    day = runtime.today(now)
    return {
        name
        for name in caps
        if runtime.feature_capped(await repo.feature_calls_on(s, day, name), name, caps)
    }


async def views(
    s: AsyncSession, cevanos: Cevanos | None, caller: Caller, own_keys: OwnKeys | None = None
) -> tuple[AiState, dict[Feature, rules.View]]:
    now = datetime.now(UTC)
    found = await state(s, cevanos, caller.workspace_id, now)
    shown = rules.views(found, caller)
    if found is AiState.ok:
        for name in await _capped(s, now):
            feature = Feature(name)
            if shown[feature].state is rules.FeatureState.available and feature not in rules.READS:
                shown[feature] = rules.View(rules.FeatureState.paused, rules.DAILY_CAP)
    elif found is AiState.not_connected and own_keys is not None:
        own, _ = await ai_provider.state(s, own_keys, caller.workspace_id, now)
        if own is not AiState.not_connected:
            shown[Feature.triage] = rules.own_key_view(own, caller)
    return found, shown


ROUTE_CEVANOS = "cevanos"
ROUTE_OWN_KEY = "own_key"


async def triage_route(
    s: AsyncSession, cevanos: Cevanos | None, own_keys: OwnKeys | None, workspace_id: UUID,
    now: datetime | None = None,
) -> tuple[str, AiState, OwnKey | None]:  # fmt: skip
    """Where AI Triage runs: Cevanos when connected (whatever its state), else the own key
    when one is saved, else Cevanos's "not connected". (route, state, the usable key)."""
    now = now or datetime.now(UTC)
    found = await state(s, cevanos, workspace_id, now)
    if found is not AiState.not_connected or own_keys is None:
        return ROUTE_CEVANOS, found, None
    own, key = await ai_provider.state(s, own_keys, workspace_id, now)
    if own is AiState.not_connected:
        return ROUTE_CEVANOS, found, None
    return ROUTE_OWN_KEY, own, key


async def require_triage(
    s: AsyncSession, cevanos: Cevanos | None, own_keys: OwnKeys | None, caller: Caller
) -> OwnKey | None:
    """A person asks for an AI Triage run (or turns it on): refused as `require` would,
    by Cevanos's state or, without Cevanos, by the own key's. The own key when it is
    what runs AI Triage; None for Cevanos."""
    route, found, key = await triage_route(s, cevanos, own_keys, caller.workspace_id)
    if route == ROUTE_CEVANOS:
        await require(s, cevanos, caller, Feature.triage)
        return None
    if caller.api_key_id is not None and Feature.triage not in rules.FOR_API_KEYS:
        raise Forbidden(rules.NOT_FOR_KEYS)
    if found is AiState.key_unreadable:
        raise CevanosNotConnected(rules.OWN_KEY_UNREADABLE)
    if found is AiState.off:
        raise AiOff(rules.OFF)
    if found is AiState.daily_cap:
        raise AiDailyCap(
            rules.OWN_KEY_DAILY_LIMIT, retry_after=runtime.resets_in(datetime.now(UTC))
        )
    if key is None:  # not reached: an own route always comes with its key
        raise CevanosNotConnected(rules.OWN_KEY_UNREADABLE)
    return key


async def refusal(
    s: AsyncSession, found: AiState, feature: Feature, now: datetime
) -> ServiceError | None:
    """Why this feature can't run now (None: it can). The two "no connection" states are
    left to `open_link`, which answers them as it always has."""
    if found is AiState.off:
        return AiOff(rules.OFF)
    if found is AiState.down:
        health = await repo.health(s)
        probe = health.next_probe_at if health is not None else None
        wait = int((probe - now).total_seconds()) if probe is not None else 60
        return AiUnavailable(rules.DOWN, retry_after=max(10, min(wait, 3600)))
    if feature in rules.READS:
        return None
    if found is AiState.credits_exhausted:
        return AiCreditsExhausted(rules.CREDITS)
    if found is AiState.daily_cap or feature.value in await _capped(s, now):
        return AiDailyCap(rules.DAILY_CAP, retry_after=runtime.resets_in(now))
    return None


async def require(
    s: AsyncSession, cevanos: Cevanos | None, caller: Caller, feature: Feature
) -> Link:
    """The workspace's Cevanos client for this feature, or the refusal (see module doc)."""
    if caller.api_key_id is not None and feature not in rules.FOR_API_KEYS:
        raise Forbidden(rules.NOT_FOR_KEYS)
    if cevanos is None:  # no Cevanos client on this server: nothing to unlock with
        raise CevanosNotConnected(rules.LOCKED)
    now = datetime.now(UTC)
    found = await state(s, cevanos, caller.workspace_id, now)
    refused = await refusal(s, found, feature, now)
    if refused is not None:
        raise refused
    return await open_link(s, cevanos, caller.workspace_id)


async def link_for_work(s: AsyncSession, cevanos: Cevanos, workspace_id: UUID) -> Link:
    """The client for server work (a background job, a health probe) that read `state`
    and decided itself; refuses only without a usable connection."""
    return await open_link(s, cevanos, workspace_id)
