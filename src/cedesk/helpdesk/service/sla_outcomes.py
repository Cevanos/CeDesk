"""Recorded SLA outcomes and "Why this SLA?" (whitespace task 5).

A ticket's SLA is worked out on read from today's settings, so after an Admin edits a
policy, a target or the business hours, an old ticket could read differently. Outcomes are
therefore recorded when they happen, one row per ticket and clock, by two writers and no
hook in the many places a clock stops:

- `record_breach`: the breach-alert worker, for each newly breached ticket, records
  `breached` with the owner at the deadline, before the `sla_breached` rules run (so a rule
  that reassigns it doesn't change who owned it when it breached).
- `record_workspace`: a sweep each minute over tickets changed in the last SWEEP_HOURS that
  have a stopped clock without a record for that stop: `met`, `breached` or `no_reply`,
  with the qualifying reply and the owner at the sweep. A clock breached earlier keeps
  `breached` and its owner at the deadline; it gains the stop and the reply. That holds
  even when the deadline later moved (a lower priority) and the reply then came in time:
  the breach happened, and its alert went out, at the deadline as it was then. Only stops
  in the last SWEEP_HOURS are recorded: an older one, picked because the ticket was
  touched (a tag, a note), stays live rather than be judged by today's settings. A resolve
  clock that stops again after a reopen is replaced (only the latest is kept).

`explanation` reads both clocks for a ticket: the record when it matches the ticket, else
worked out live from today's settings (`source: live`). Managers only: the `reports`
right, and the same scope check as opening the ticket. Merged and imported tickets are
never recorded, as in the breach alerts and the team report. Only staff names are kept.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import leave as leave_rules
from cedesk.helpdesk.domain import sla as clocks
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import leave as leave_repo
from cedesk.helpdesk.repo import sla_outcomes as repo
from cedesk.helpdesk.service import scope as scope_rules
from cedesk.helpdesk.service import sla
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound
from cedesk.helpdesk.service.members import require

logger = logging.getLogger("cedesk.sla")

SWEEP_HOURS = 6  # every clock stop changes `updated_at`; the sweep runs each minute
SWEEP_BATCH = 500  # tickets per workspace per pass; the rest come next minute
STOPPED = frozenset({clocks.SlaState.met, clocks.SlaState.breached, clocks.SlaState.no_reply})


def _calendar(cfg: sla.Config, cal: clocks.Calendar, holidays: Sequence[date]) -> dict[str, Any]:
    """The calendar a clock ran on, as kept with its record. `name` is None for the
    default calendar (and absent from records made before item 22)."""
    names = cfg.holiday_names if cal.name is None else cfg.extra_holiday_names.get(cal.name, {})
    return {
        "name": cal.name,
        "timezone": cal.timezone,
        "days": sorted(cal.days),
        "opens": cal.start.strftime("%H:%M"),
        "closes": cal.end.strftime("%H:%M"),
        "always_open": cal.always_open,
        "holidays": [{"day": d.isoformat(), "name": names.get(d, "")} for d in holidays],
    }


def _values(
    clock: clocks.Explained,
    policy: str | None,
    cfg: sla.Config,
    owner: Mapping[Any, Any],
    *,
    outcome: str,
    source: str,
    reply: Mapping[Any, Any] | None = None,
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "source": source,
        "due_at": clock.due_at,
        "stopped_at": clock.stopped_at,
        "policy_name": policy,
        "target_minutes": clock.target_minutes,
        "used_minutes": round(clock.used_minutes, 2),
        "paused_minutes": round(clock.paused_minutes, 2),
        "calendar": _calendar(cfg, clock.calendar, clock.holidays),
        "assignee_id": owner["assignee_id"],
        "assignee_name": owner["assignee_name"],
        "team_id": owner["team_id"],
        "team_name": owner["team_name"],
        "reply_kind": reply["kind"] if reply else None,
        "reply_author": reply["author"] if reply else None,
        "reply_at": reply["created_at"] if reply else None,
    }


def _explain(row: Mapping[Any, Any], cfg: sla.Config, now: datetime) -> tuple[
    str | None, clocks.Explained, clocks.Explained
]:  # fmt: skip
    return clocks.explain(
        sla.facts(row), policies=cfg.policies, targets=cfg.targets, calendar=cfg.calendar,
        calendars=cfg.calendars, now=now,
    )  # fmt: skip


async def record_breach(
    s: AsyncSession, workspace_id: UUID, ticket_ids: Sequence[UUID], now: datetime
) -> int:
    """For the breach-alert worker, in its transaction, before the `sla_breached` rules
    run: `breached` with the owner at the deadline, for the clock that ran out."""
    if not ticket_ids:
        return 0
    cfg = await sla.config(s)
    count = 0
    for row in await repo.tickets(s, ticket_ids):
        if row["source"] in IMPORT_SOURCES:
            continue  # SLA records, and the reports over them, leave imported tickets out
        policy, first, resolve = _explain(row, cfg, now)
        clock = first if row["first_reply_at"] is None else resolve
        if clock.state is not clocks.SlaState.breached:
            continue  # a moved deadline: the worker alerts again when it passes
        await repo.upsert(
            s, workspace_id, row["id"], clock.kind.value,
            _values(clock, policy, cfg, row, outcome="breached", source="breach"),
        )  # fmt: skip
        count += 1
    return count


async def record_workspace(
    sm: Sessionmaker, workspace_id: UUID, now: datetime | None = None
) -> int:
    """One workspace's sweep, one transaction. Returns how many clocks were recorded."""
    now = now or datetime.now(UTC)
    since = now - timedelta(hours=SWEEP_HOURS)
    async with workspace_session(sm, workspace_id) as s:
        rows = await repo.stopped_without_record(s, since, SWEEP_BATCH, IMPORT_SOURCES)
        if not rows:
            return 0
        cfg = await sla.config(s)
        kept = {
            (r["ticket_id"], r["clock"]): r
            for r in await repo.for_tickets(s, [r["id"] for r in rows])
        }
        count = 0
        for row in rows:
            policy, first, resolve = _explain(row, cfg, now)
            for clock in (first, resolve):
                if clock.stopped_at is None or clock.state not in STOPPED:
                    continue
                if clock.stopped_at <= since:
                    # An old stop (the ticket was picked for its other clock): recording it
                    # now would use today's settings. It stays live.
                    continue
                old = kept.get((row["id"], clock.kind.value))
                if old is not None and old["stopped_at"] == clock.stopped_at:
                    continue
                reply = None
                if clock.kind is clocks.ClockKind.first_reply and row["first_reply_at"]:
                    reply = await repo.first_reply(s, row["id"])
                values = _values(
                    clock, policy, cfg, row, outcome=clock.state.value, source="stop",
                    reply=reply,
                )  # fmt: skip
                if old is not None and old["source"] == "breach" and old["stopped_at"] is None:
                    # Breached earlier: it stays breached, with its owner at the deadline.
                    keep = ("outcome", "source", "due_at", "policy_name", "target_minutes",
                            "assignee_id", "assignee_name", "team_id", "team_name")  # fmt: skip
                    values |= {k: old[k] for k in keep}
                await repo.upsert(s, workspace_id, row["id"], clock.kind.value, values)
                count += 1
        return count


async def record_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Every workspace (the worker, once a minute)."""
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    count = 0
    for ws in workspace_ids:
        try:  # one workspace's problem never stops the others'
            count += await record_workspace(sm, ws, now)
        except Exception:
            logger.exception("Recording SLA outcomes failed", extra={"workspace_id": str(ws)})
    return count


# Reading


@dataclass(frozen=True)
class ClockView:
    kind: str
    state: str
    source: str  # recorded | live
    policy: str | None
    target_minutes: int
    started_at: datetime
    due_at: datetime
    stopped_at: datetime | None
    used_minutes: float
    paused_minutes: float
    calendar: Mapping[Any, Any]
    owner: Mapping[Any, Any] | None
    reply: Mapping[Any, Any] | None
    recorded_at: datetime | None
    # A leave handed the ticket over while this clock ran (item 23): from, to, when, the
    # business minutes left to the deadline then, and whether that was too little.
    handover: Mapping[Any, Any] | None = None


def _with_handover(
    view: ClockView, move: Mapping[Any, Any] | None, calendar: clocks.Calendar
) -> ClockView:
    if move is None:
        return view
    left = (
        clocks.business_minutes_between(move["moved_at"], view.due_at, calendar)
        if move["moved_at"] < view.due_at
        else 0.0
    )
    return replace(
        view,
        handover={
            "reason": leave_rules.HANDOVER_NOTE,
            "from_name": move["from_name"],
            "to_name": move["to_name"],
            "at": move["moved_at"],
            "minutes_left": round(left, 1),
            "inherited_late": leave_rules.inherited_late(left, view.target_minutes),
        },
    )


def _owner(row: Mapping[Any, Any]) -> dict[str, Any] | None:
    if row["assignee_id"] is None and row["team_id"] is None:
        return None
    return {k: row[k] for k in ("assignee_id", "assignee_name", "team_id", "team_name")}


def _reply(row: Mapping[Any, Any]) -> dict[str, Any] | None:
    if row["reply_at"] is None:
        return None
    return {"kind": row["reply_kind"], "author": row["reply_author"], "at": row["reply_at"]}


async def explanation(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> list[ClockView]:
    """Both clocks of one ticket (first reply, then resolve)."""
    require(caller, Action.reports)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope_rules.check(s, caller, ticket_id, edit=False)
        row = await repo.ticket(s, ticket_id)
        if row is None:
            raise NotFound("Ticket not found.")
        if sla.not_started(row):
            raise NotFound("This ticket has no SLA yet.")
        cfg = await sla.config(s)
        kept = {r["clock"]: r for r in await repo.for_tickets(s, [ticket_id])}
        live_reply = None
        if row["first_reply_at"] is not None:
            live_reply = await repo.first_reply(s, ticket_id)
        policy, first, resolve = _explain(row, cfg, now)
        moves: dict[str, Mapping[Any, Any]] = {}
        for clock in (first, resolve):
            move = await leave_repo.handover_of(
                s, ticket_id, clock.started_at, clock.stopped_at or now
            )
            if move is not None:
                moves[clock.kind.value] = move
    out = []
    for clock in (first, resolve):
        old = kept.get(clock.kind.value)
        reply = None
        if clock.kind is clocks.ClockKind.first_reply and live_reply is not None:
            reply = {"kind": live_reply["kind"], "author": live_reply["author"],
                     "at": live_reply["created_at"]}  # fmt: skip
        # A record counts while its stop matches the ticket; a breach also before the sweep
        # sees it stop. After a reopen the clock runs again and is shown live.
        if old is not None and (
            old["stopped_at"] == clock.stopped_at
            or (old["outcome"] == "breached" and old["stopped_at"] is None)
        ):
            # Stopped since the breach was recorded, before the sweep saw it.
            pending = clock if old["stopped_at"] is None and clock.stopped_at else None
            out.append(
                ClockView(
                    kind=clock.kind.value,
                    state=str(old["outcome"]),
                    source="recorded",
                    policy=old["policy_name"],
                    target_minutes=int(old["target_minutes"]),
                    started_at=clock.started_at,
                    due_at=old["due_at"],
                    # A breach the sweep hasn't seen stop yet: the stop, the time counted
                    # and paused, and the reply as they are now.
                    stopped_at=old["stopped_at"] or clock.stopped_at,
                    used_minutes=float(
                        old["used_minutes"] if pending is None else round(pending.used_minutes, 2)
                    ),
                    paused_minutes=float(
                        old["paused_minutes"]
                        if pending is None
                        else round(pending.paused_minutes, 2)
                    ),
                    calendar=dict(old["calendar"]),
                    owner=_owner(old),
                    reply=_reply(old) or reply,
                    recorded_at=old["recorded_at"],
                )
            )
            continue
        out.append(
            ClockView(
                kind=clock.kind.value,
                state=clock.state.value,
                source="live",
                policy=policy,
                target_minutes=clock.target_minutes,
                started_at=clock.started_at,
                due_at=clock.due_at,
                stopped_at=clock.stopped_at,
                used_minutes=round(clock.used_minutes, 2),
                paused_minutes=round(clock.paused_minutes, 2),
                calendar=_calendar(cfg, clock.calendar, clock.holidays),
                owner=_owner(row),
                reply=reply,
                recorded_at=None,
            )
        )
    ran_on = {first.kind.value: first.calendar, resolve.kind.value: resolve.calendar}
    return [_with_handover(v, moves.get(v.kind), ran_on[v.kind]) for v in out]
