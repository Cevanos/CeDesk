"""AI usage and settings (AI-native plan G2, G3). Never locked: an Admin sees usage and
sets limits whether or not Cevanos is connected (rule R11).

- `usage`: AI calls per day and feature (`hd_ai_usage`), today's count against the caps,
  and the last credit balance Cevanos reported. Needs `reports` or `manage_ai`.
- `settings` / `save_caps`: the daily cap (default 200) and per-feature caps. Reading
  needs `reports` or `manage_ai`; changing needs `manage_ai` and is audited (`Area.ai`).
- `set_off`: the emergency switch (G4). Off: Supervisors too; on: `manage_ai` only.
  Switching off cancels the queued AI jobs. Audited.
- `guardrails` / `save_guardrails`: the safety settings (domain/guardrails.py). Audited.
- `health`: Cevanos as CeDesk sees it (G5), and when it is checked again.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_runtime as rules
from cedesk.helpdesk.domain import guardrails as rules_guardrails
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.service import ai_gate, audit
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Forbidden, Invalid

CANT_READ = "Your role can't see AI usage."
CANT_CHANGE = "Only an Admin (or a role with the AI right) can change AI settings."


def can_read(caller: Caller) -> None:
    if not (caller.can(Action.reports) or caller.can(Action.manage_ai)):
        raise Forbidden(CANT_READ)


def can_manage(caller: Caller) -> None:
    if caller.api_key_id is not None or not caller.can(Action.manage_ai):
        raise Forbidden(CANT_CHANGE)


@dataclass(frozen=True)
class Settings:
    off: bool
    off_reason: str | None
    off_at: datetime | None
    daily_cap: int
    feature_caps: dict[str, int]
    updated_at: datetime | None
    learning_enabled: bool = False  # Feature 12


@dataclass(frozen=True)
class UsageDay:
    day: date
    feature: str
    calls: int
    failed: int
    credits: Decimal


@dataclass(frozen=True)
class Usage:
    start: date
    end: date
    days: list[UsageDay]
    today_calls: int
    daily_cap: int
    feature_caps: dict[str, int]
    today_by_feature: dict[str, int]
    credits_remaining: Decimal | None
    credits_checked_at: datetime | None


def _settings(row: Mapping[Any, Any] | None) -> Settings:
    if row is None:
        return Settings(False, None, None, rules.DEFAULT_DAILY_CAP, {}, None)
    return Settings(
        bool(row["off"]),
        row["off_reason"],
        row["off_at"],
        int(row["daily_cap"]),
        {str(k): int(v) for k, v in dict(row["feature_caps"] or {}).items()},
        row["updated_at"],
        bool(row["learning_enabled"]),
    )


async def settings(sm: Sessionmaker, caller: Caller) -> Settings:
    can_read(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        return _settings(await repo.settings(s))


async def save_caps(
    sm: Sessionmaker, caller: Caller, *, daily_cap: int, feature_caps: Mapping[str, Any]
) -> Settings:
    can_manage(caller)
    try:
        caps = rules.check_caps(daily_cap, feature_caps, (f.value for f in Feature))
    except rules.BadCaps as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        before = _settings(await repo.settings(s))
        await repo.save_caps(
            s, caller.workspace_id, daily_cap=daily_cap, feature_caps=caps,
            member_id=caller.member_id,
        )  # fmt: skip
        changes: dict[str, Any] = {}
        if before.daily_cap != daily_cap:
            changes["daily_cap"] = {"from": before.daily_cap, "to": daily_cap}
        if before.feature_caps != caps:
            changes["feature_caps"] = {"from": before.feature_caps, "to": caps}
        if changes:
            await audit.record(s, caller, Area.ai, "caps_changed", "AI limits",
                               detail={"changes": changes})  # fmt: skip
        return _settings(await repo.settings(s))


async def usage(sm: Sessionmaker, caller: Caller, *, start: date | None, end: date | None) -> Usage:
    can_read(caller)
    today = rules.today(datetime.now(UTC))
    try:
        start, end = rules.usage_period(start, end, today)
    except rules.BadCaps as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.usage(s, start, end)
        todays = await repo.usage(s, today, today)
        found = _settings(await repo.settings(s))
        credit = await repo.credits(s)
    return Usage(
        start,
        end,
        [
            UsageDay(
                r["day"],
                str(r["feature"]),
                int(r["calls"]),
                int(r["failed"]),
                Decimal(r["credits"]),
            )
            for r in rows
        ],
        sum(int(r["calls"]) for r in todays),
        found.daily_cap,
        found.feature_caps,
        {str(r["feature"]): int(r["calls"]) for r in todays},
        credit["credits_remaining"] if credit is not None else None,
        credit["credits_checked_at"] if credit is not None else None,
    )


# The off switch (G4): stops every AI feature at once. Supervisors may switch AI off (an
# emergency can't wait for an Admin); only `manage_ai` switches it back on. Never locked.

OFF_TOO_LONG = "Keep the reason under 300 letters."
CANT_SWITCH_OFF = "Your role can't switch AI off."
CANT_SWITCH_ON = "Only an Admin (or a role with the AI right) can switch AI back on."
JOBS_CANCELLED = "AI was switched off."


async def set_off(sm: Sessionmaker, caller: Caller, *, off: bool, reason: str | None) -> Settings:
    if caller.api_key_id is not None:
        raise Forbidden(CANT_SWITCH_OFF if off else CANT_SWITCH_ON)
    if off and not (caller.can(Action.manage_ai) or caller.can(Action.approve)):
        raise Forbidden(CANT_SWITCH_OFF)
    if not off and not caller.can(Action.manage_ai):
        raise Forbidden(CANT_SWITCH_ON)
    reason = (reason or "").strip() or None
    if reason is not None and len(reason) > 300:
        raise Invalid(OFF_TOO_LONG)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        before = _settings(await repo.settings(s))
        if before.off == off:
            return before
        await repo.set_off(
            s, caller.workspace_id, off=off, reason=reason if off else None,
            member_id=caller.member_id,
        )  # fmt: skip
        cancelled = 0
        if off:  # queued AI work ends now (plan G5); running work stops at its next step
            cancelled = await repo.end_waiting(s, state="cancelled", error=JOBS_CANCELLED, now=now)
        await audit.record(
            s, caller, Area.ai, "switched_off" if off else "switched_on", "AI",
            detail={"reason": reason, "jobs_cancelled": cancelled} if off else {},
        )  # fmt: skip
        return _settings(await repo.settings(s))


# Guardrails (G4)


async def guardrails(sm: Sessionmaker, caller: Caller) -> rules_guardrails.Guardrails:
    can_read(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        return rules_guardrails.parse(await repo.guardrails(s))


async def save_guardrails(
    sm: Sessionmaker, caller: Caller, values: Mapping[str, Any]
) -> rules_guardrails.Guardrails:
    can_manage(caller)
    try:
        found = rules_guardrails.parse(values)
    except rules_guardrails.BadGuardrails as exc:
        raise Invalid(str(exc)) from None
    stored = rules_guardrails.dump(found)
    async with workspace_session(sm, caller.workspace_id) as s:
        before = rules_guardrails.dump(rules_guardrails.parse(await repo.guardrails(s)))
        await repo.save_guardrails(s, caller.workspace_id, stored, caller.member_id)
        changes = {k: {"from": before[k], "to": v} for k, v in stored.items() if before[k] != v}
        if changes:
            await audit.record(s, caller, Area.ai, "guardrails_changed", "AI guardrails",
                               detail={"changes": changes})  # fmt: skip
    return found


# Health (G5)


@dataclass(frozen=True)
class Health:
    state: str  # GET /me ai_state
    health: str  # ok | down | credits_exhausted
    since: datetime | None
    reason: str | None
    next_check_at: datetime | None
    credits_remaining: Decimal | None
    credits_checked_at: datetime | None


async def health(sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller) -> Health:
    can_read(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        state = await ai_gate.state(s, cevanos, caller.workspace_id)
        row = await repo.health_row(s)
    if row is None:
        return Health(state.value, "ok", None, None, None, None, None)
    return Health(
        state.value,
        str(row["health"]),
        row["since"],
        row["reason"],
        row["next_probe_at"] if row["health"] != "ok" else None,
        row["credits_remaining"],
        row["credits_checked_at"],
    )
