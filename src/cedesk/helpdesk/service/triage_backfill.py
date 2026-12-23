"""Triage old tickets (AI Triage C33; `domain/triage_backfill.py`). The AI right only.

`estimate` changes nothing. `start` needs `confirm: true` and the estimate is computed
again and stored with the backfill; both are audited. Without Cevanos, a workspace
with its own AI key runs the backfill on that key: the estimate is in calls and tokens,
and a backfill uses at most part of the key's daily limit (`rules.OWN_KEY_SHARE`).
The worker queues the tickets; `stop` cancels what is still queued; `resume` carries on
from the same place.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_triage as triage_rules
from cedesk.helpdesk.domain import triage_backfill as rules
from cedesk.helpdesk.domain.ai_features import AiState
from cedesk.helpdesk.domain.ai_triage import Mode
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai_provider as own_key_repo
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import triage_backfill as repo
from cedesk.helpdesk.service import ai_gate, ai_provider, audit
from cedesk.helpdesk.service.ai_provider import OwnKey, OwnKeys
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.members import require

logger = logging.getLogger(__name__)

BUSY = "A backfill is already running. Stop it first."
NOT_FOUND = "Backfill not found."


def view(row: RowMapping) -> dict[str, Any]:
    return {
        "id": str(row["id"]), "state": row["state"],
        "start": row["range_start"].isoformat(), "end": row["range_end"].isoformat(),
        "include_imported": bool(row["include_imported"]), "total": int(row["total"]),
        "queued": int(row["queued"]), "runs": int(row["runs"]), "stored": int(row["stored"]),
        "estimate_credits": (float(row["estimate_credits"])
                             if row["estimate_credits"] is not None else None),
        "estimate_basis": int(row["estimate_basis"]),
        "engine": row["engine"],
        "estimate_tokens": (int(row["estimate_tokens"])
                            if row["estimate_tokens"] is not None else None),
        "created_at": row["created_at"].isoformat(),
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
    }  # fmt: skip


def _range(body: Any) -> rules.Range:
    try:
        return rules.check(body, datetime.now(UTC))
    except rules.BackfillError as exc:
        raise Invalid(str(exc)) from None


async def _estimate(
    s: AsyncSession, found: rules.Range, own: OwnKey | None, now: datetime
) -> tuple[int, rules.Estimate]:
    tickets = await repo.count_eligible(s, found)
    if own is None:
        average, basis = await repo.average_credits(s, rules.ESTIMATE_BASIS)
        return tickets, rules.estimate(tickets, average, basis)
    since = now.date() - timedelta(days=ai_provider.USAGE_DAYS - 1)
    used = await own_key_repo.usage_since(s, since)
    done = int(used["calls"]) - int(used["failed"])
    tokens = int(used["input_tokens"]) + int(used["output_tokens"])
    return tickets, rules.own_key_estimate(tickets, tokens, done, own.daily_limit)


async def _gate(
    s: AsyncSession, cevanos: Cevanos | None, own_keys: OwnKeys | None, caller: Caller
) -> OwnKey | None:
    """Refuses as the ticket's "Run triage again" does. The own key when it runs it."""
    return await ai_gate.require_triage(s, cevanos, own_keys, caller)


async def estimate(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, body: Any,
    own_keys: OwnKeys | None = None,
) -> dict[str, Any]:  # fmt: skip
    """POST /ai/triage/backfill/estimate: nothing is queued or charged."""
    require(caller, Action.manage_ai)
    found = _range(body)
    async with workspace_session(sm, caller.workspace_id) as s:
        own = await _gate(s, cevanos, own_keys, caller)
        _, est = await _estimate(s, found, own, datetime.now(UTC))
    return est.view()


async def start(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, body: Any,
    own_keys: OwnKeys | None = None,
) -> dict[str, Any]:  # fmt: skip
    """POST /ai/triage/backfill with `confirm: true` after the estimate."""
    require(caller, Action.manage_ai)
    if not isinstance(body, dict) or body.get("confirm") is not True:
        raise Invalid("Look at the estimate first, then send `confirm: true`.")
    found = _range(body)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            own = await _gate(s, cevanos, own_keys, caller)
            cfg = triage_rules.parse_settings(await triage_repo.settings(s))
            if cfg.mode is Mode.off:
                raise Conflict("Turn AI Triage on first (Observe is enough).")
            if await repo.running(s) is not None:
                raise Conflict(BUSY)
            tickets, est = await _estimate(s, found, own, datetime.now(UTC))
            if tickets == 0:
                raise Invalid("No tickets in that range need triage.")
            if tickets > rules.TICKETS_MAX:
                raise Invalid(f"At most {rules.TICKETS_MAX} tickets at a time: pick a "
                              "shorter range.")  # fmt: skip
            backfill_id = await repo.insert(
                s, caller.workspace_id, found, total=tickets, credits=est.credits,
                basis=est.basis, member_id=caller.member_id, engine=est.engine,
                tokens=est.tokens,
            )  # fmt: skip
            await audit.record(s, caller, Area.ai, "triage_backfill_started", "AI Triage",
                               target_id=backfill_id,
                               detail={"start": found.start.isoformat(),
                                       "end": found.end.isoformat(),
                                       "include_imported": found.include_imported,
                                       **est.view()})  # fmt: skip
            row = await repo.get(s, backfill_id)
    except IntegrityError as exc:  # two Admins at the same moment: the unique index
        raise Conflict(BUSY) from exc
    assert row is not None
    return view(row)


async def backfills(sm: Sessionmaker, caller: Caller) -> list[dict[str, Any]]:
    require(caller, Action.manage_ai)
    async with workspace_session(sm, caller.workspace_id) as s:
        return [view(r) for r in await repo.recent(s, 20)]


async def stop(sm: Sessionmaker, caller: Caller, backfill_id: UUID) -> dict[str, Any]:
    """DELETE /ai/triage/backfill/{id}: what is queued is cancelled; runs already stored stay."""
    require(caller, Action.manage_ai)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get(s, backfill_id, lock=True)
        if row is None:
            raise NotFound(NOT_FOUND)
        if row["state"] != "running":
            raise Conflict(f"This backfill is already {row['state']}.")
        await repo.end(s, backfill_id, state="stopped", member_id=caller.member_id, now=now)
        cancelled = await repo.cancel_queued(s, backfill_id, now)
        await audit.record(s, caller, Area.ai, "triage_backfill_stopped", "AI Triage",
                           target_id=backfill_id, detail={"cancelled_jobs": cancelled})  # fmt: skip
        found = await repo.get(s, backfill_id)
    assert found is not None
    return view(found)


async def resume(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, backfill_id: UUID,
    own_keys: OwnKeys | None = None,
) -> dict[str, Any]:  # fmt: skip
    require(caller, Action.manage_ai)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            await _gate(s, cevanos, own_keys, caller)
            row = await repo.get(s, backfill_id, lock=True)
            if row is None:
                raise NotFound(NOT_FOUND)
            if row["state"] != "stopped":
                raise Conflict(f"Only a stopped backfill can go on; this one is {row['state']}.")
            if await repo.running(s) is not None:
                raise Conflict(BUSY)
            await repo.resume(s, backfill_id)
            await audit.record(s, caller, Area.ai, "triage_backfill_resumed", "AI Triage",
                               target_id=backfill_id)  # fmt: skip
            found = await repo.get(s, backfill_id)
    except IntegrityError as exc:
        raise Conflict(BUSY) from exc
    assert found is not None
    return view(found)


async def run_everywhere(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    now: datetime | None = None,
    own_keys: OwnKeys | None = None,
) -> int:
    """The worker: for each running backfill, the next tickets within the hourly cap,
    only when no live triage work waits (and, on an own key, while today's calls leave
    room for new tickets). How many jobs were queued."""
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    queued = 0
    for ws in ids:
        try:
            async with workspace_session(sm, ws) as s:
                b = await repo.running(s)
                if b is None:
                    continue
                cfg = triage_rules.parse_settings(await triage_repo.settings(s))
                if cfg.mode is Mode.off:
                    continue  # paused while AI Triage is off
                route, state, own = await ai_gate.triage_route(s, cevanos, own_keys, ws, now)
                if state is not AiState.ok:
                    continue  # not connected, out of credits, today's cap: wait
                if await repo.live_waiting(s):
                    continue
                n = rules.room(await repo.queued_since(s, repo.hour_ago(now)))
                if route == ai_gate.ROUTE_OWN_KEY:  # the rest of today's limit: new tickets
                    assert own is not None
                    calls = await own_key_repo.calls_on(s, now.date())
                    waiting = await repo.backfill_waiting(s)
                    n = min(n, rules.own_key_room(calls, waiting, own.daily_limit))
                if n == 0:
                    continue
                rows = await repo.next_tickets(s, b, n)
                if not rows:
                    await repo.end(s, b["id"], state="done", member_id=None, now=now)
                    continue
                for r in rows:
                    queued += 1 if await repo.enqueue(s, ws, r["id"], b["id"], now) else 0
                last = rows[-1]
                await repo.advance(s, b["id"], after_created=last["created_at"],
                                   after_id=last["id"], n=len(rows))  # fmt: skip
        except Exception:
            logger.exception("A triage backfill pass failed", extra={"event": "ai_triage"})
    return queued
