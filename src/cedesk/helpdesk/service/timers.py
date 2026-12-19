"""Time-passed rules: the worker's pass (rules in domain/rules.py, safeguards in
domain/automation.py).

Once a minute (`run_everywhere`), in each workspace with an enabled `time_passed` rule:

1. Candidates, per rule (`repo.timer_candidates`): open, unmerged, not imported tickets
   whose moment (`hd_ticket.awaiting_customer_since`, `unanswered_since` or `created_at`)
   is due and on or after the rule's `active_since`, and that the rule has not run (or
   given up) on for that moment. The simple conditions (status, channel, snoozed) are
   asked in SQL. Read in pages, oldest first, by keyset; where a pass stops (its time
   budget) the next one goes on, and the rule to start with turns round, so one large
   rule or workspace can't keep the others waiting.
2. Each candidate in its own transaction (`run_one`): the ticket is locked (skipped when
   someone else holds it: the customer's reply takes the same lock), then everything is
   read again under the lock: the ticket, its moment (moved: nothing; the next pass sees
   the new one), the latest saved rule (off, deleted, changed: as it is now) and its
   conditions. A candidate is never permission to run.
3. A match is claimed (`repo.claim_occurrence`: one run per rule, ticket and moment) in
   the same transaction as its actions, its line and its reply's email row, so it runs
   once, and if anything fails nothing is kept and a later pass tries again.
4. Safeguards: the per-ticket cap and the hourly and daily limits only hold it for now
   (logged once as `blocked`, tried again on later passes); loop protection gives the
   moment up (`cancelled`).

A moment that is due but doesn't match stays a candidate, checked on each pass until the
rule runs for it or the moment changes (`>=`, not "once at the deadline"). Nothing is
written for a ticket that doesn't match: "why didn't it run?" is worked out when asked
(`explain`).
"""

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import automation as guard
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.automation import RunState
from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.domain.tickets import Status
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import automation as repo
from cedesk.helpdesk.repo import rules as rule_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import automation
from cedesk.helpdesk.service.auth import Sessionmaker

logger = logging.getLogger("cedesk.timers")


class Outcome(StrEnum):
    ran = "ran"  # claimed and done (also when there was nothing to change)
    busy = "busy"  # someone else holds the ticket: next pass
    gone = "gone"  # the rule is off, deleted or changed; the ticket can't have it now
    moved = "moved"  # the moment changed (the customer or we wrote): next pass
    not_due = "not_due"
    no_match = "no_match"  # due, but its conditions don't match now: next pass
    held = "held"  # a limit holds it for now: next pass
    given_up = "given_up"  # loop protection: never for this moment
    duplicate = "duplicate"  # already ran for this moment


@dataclass(frozen=True)
class TimerRule:
    rule: engine.Rule
    timer: engine.Timer
    active_since: datetime
    per_hour: int
    per_day: int


@dataclass
class Progress:
    """Where each workspace's passes are: the next page per rule, and the rule to start
    with. Kept by the worker between passes; a restart starts over, which is safe."""

    after: dict[tuple[UUID, UUID], tuple[datetime, UUID]] = field(default_factory=dict)
    turn: dict[UUID, int] = field(default_factory=dict)


_PROGRESS = Progress()


def loaded(row: Mapping[Any, Any]) -> TimerRule | None:
    """An enabled time-passed rule as saved; None when it no longer reads."""
    try:
        rule = automation.rule_from_row(row)
    except engine.RuleError:
        return None
    if rule.timer is None or row["active_since"] is None:
        return None
    return TimerRule(
        rule, rule.timer, row["active_since"], row["max_runs_per_hour"], row["max_runs_per_day"]
    )


def _pushed(rule: engine.Rule) -> dict[str, Any]:
    """The rule's conditions SQL can ask (all of them must hold, so each narrows)."""
    statuses: set[str] | None = None
    channels: set[str] | None = None
    snoozed: bool | None = None
    for c in rule.conditions:
        if isinstance(c, engine.StatusIn):
            found = {x.value for x in c.statuses}
            statuses = found if statuses is None else statuses & found
        elif isinstance(c, engine.ChannelIn):
            found = {x.value for x in c.channels}
            channels = found if channels is None else channels & found
        elif isinstance(c, engine.Snoozed):
            snoozed = c.value
    return {
        "statuses": None if statuses is None else sorted(statuses),
        "channels": None if channels is None else sorted(channels),
        "snoozed": snoozed,
    }


def anchor_of(row: Mapping[Any, Any], since: engine.Anchor) -> datetime | None:
    value = row[repo.ANCHOR_COLUMNS[since.value]]
    return value if isinstance(value, datetime) else None


# The worker's pass


async def run_everywhere(
    sm: Sessionmaker, now: datetime | None = None, progress: Progress | None = None
) -> int:
    """Every workspace (the worker, once a minute). Returns how many rules ran."""
    progress = progress if progress is not None else _PROGRESS
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    ran = 0
    for workspace_id in workspace_ids:
        try:
            ran += await run_workspace(sm, workspace_id, now, progress)
        except Exception:  # one workspace's problem never stops the others
            logger.exception("timer rules failed", extra={"workspace_id": workspace_id})
    return ran


async def run_workspace(
    sm: Sessionmaker,
    workspace_id: UUID,
    now: datetime | None = None,
    progress: Progress | None = None,
    *,
    budget: float = guard.TIMER_BUDGET_SECONDS,
) -> int:
    progress = progress if progress is not None else _PROGRESS
    async with workspace_session(sm, workspace_id) as s:
        rows = await rule_repo.enabled_rules(s, engine.Event.time_passed.value)
    found = [x for x in (loaded(r) for r in rows) if x is not None]
    if not found:
        return 0
    turn = progress.turn.get(workspace_id, 0) % len(found)
    progress.turn[workspace_id] = turn + 1
    deadline = time.monotonic() + budget
    ran = 0
    for timer_rule in [*found[turn:], *found[:turn]]:
        done, finished = await _scan_rule(sm, workspace_id, timer_rule, now, progress, deadline)
        ran += done
        if not finished:
            break  # out of time: the next pass goes on from here
    return ran


async def _scan_rule(
    sm: Sessionmaker,
    workspace_id: UUID,
    timer_rule: TimerRule,
    now: datetime | None,
    progress: Progress,
    deadline: float,
) -> tuple[int, bool]:
    """(runs, whether every candidate was looked at)."""
    key = (workspace_id, timer_rule.rule.id)
    pushed = _pushed(timer_rule.rule)
    ran = 0
    while True:
        at = now or datetime.now(UTC)
        async with workspace_session(sm, workspace_id) as s:
            page = await repo.timer_candidates(
                s, rule_id=timer_rule.rule.id, anchor=timer_rule.timer.since.value,
                due_before=at - timedelta(minutes=timer_rule.timer.minutes),
                active_since=timer_rule.active_since, skip_sources=IMPORT_SOURCES,
                after=progress.after.get(key), limit=guard.TIMER_PAGE, **pushed,
            )  # fmt: skip
        for ticket_id, anchor_at in page:
            try:
                async with workspace_session(sm, workspace_id) as s:
                    outcome = await run_one(
                        s, workspace_id, timer_rule.rule.id, ticket_id, anchor_at,
                        now=now or datetime.now(UTC),
                    )  # fmt: skip
            except Exception:
                logger.exception(
                    "a timer rule failed on a ticket",
                    extra={"workspace_id": workspace_id, "ticket_id": ticket_id},
                )
                outcome = None  # nothing was kept; a later pass tries again
            ran += outcome is Outcome.ran
            progress.after[key] = (anchor_at, ticket_id)
            if time.monotonic() > deadline:
                return ran, False
        if len(page) < guard.TIMER_PAGE:
            progress.after.pop(key, None)  # the end: next pass starts at the oldest again
            return ran, True


# One ticket


async def run_one(
    s: AsyncSession,
    workspace_id: UUID,
    rule_id: UUID,
    ticket_id: UUID,
    seen_at: datetime,
    *,
    now: datetime,
) -> Outcome:
    """One candidate, in the caller's transaction, under the ticket's lock: everything is
    read again here, and the rule runs only if it still applies."""
    before = await ticket_repo.try_lock_ticket(s, ticket_id)
    if before is None:
        return Outcome.busy
    row = await rule_repo.get_rule(s, rule_id)
    timer_rule = loaded(row) if row is not None and row["enabled"] else None
    if timer_rule is None:
        return Outcome.gone
    rule, timer = timer_rule.rule, timer_rule.timer
    anchor_at = anchor_of(before, timer.since)
    if anchor_at is None or anchor_at != seen_at:
        return Outcome.moved
    if (
        before["status"] == Status.resolved.value
        or before["merged_into_id"] is not None
        or before["source"] in IMPORT_SOURCES
        or anchor_at < timer_rule.active_since
    ):
        return Outcome.gone
    if now < engine.due_at(anchor_at, timer):
        return Outcome.not_due
    detail = await ticket_repo.ticket_detail(s, ticket_id)
    assert detail is not None
    facts = await automation.build_facts(
        s, detail, rule.event, rule.conditions, now=now, anchor_at=anchor_at
    )
    state = await automation.start_state(s, before, rule.actions, rule.conditions)
    if not engine.matched(rule, facts, state):
        return Outcome.no_match
    stop = await automation.verdict(
        s, ticket_id, rule_id=rule.id, per_hour=timer_rule.per_hour,
        per_day=timer_rule.per_day, depth=1, now=now,
    )  # fmt: skip
    if stop is not None:
        return await _stopped(s, workspace_id, rule, ticket_id, anchor_at, stop)
    targets = await automation.build_targets(s, rule.actions)
    first = len(state.effects)
    final, done = engine.apply_actions(rule.actions, state, targets)
    new_effects = final.effects[first:]
    run_id = await repo.claim_occurrence(
        s, workspace_id, rule_id=rule.id, name=rule.name, ticket_id=ticket_id,
        anchor_at=anchor_at, state=RunState.done.value, result=guard.summary(done),
        steps=[{"type": "action", "outcome": "done", "said": d} for d in done],
        outward=any(isinstance(e, engine.OUTWARD) for e in new_effects),
    )  # fmt: skip
    if run_id is None:
        return Outcome.duplicate
    if not done:  # it matched and had nothing to change: done for this moment, no line
        return Outcome.ran
    pending = automation.Pending(
        lines=[engine.timer_line(rule, done)],
        effects=[
            (e, automation.Who(run_id, "rule", rule.id, rule.name, i))
            for i, e in enumerate(new_effects)
        ],
    )
    saved = await automation.save(s, workspace_id, before, detail, final, pending, now)
    await automation.settle(s, workspace_id, ticket_id, saved)
    return Outcome.ran


async def _stopped(
    s: AsyncSession,
    workspace_id: UUID,
    rule: engine.Rule,
    ticket_id: UUID,
    anchor_at: datetime,
    stop: guard.Verdict,
) -> Outcome:
    if not stop.retry:  # given up for this moment: claimed, so it is never tried again
        claimed = await repo.claim_occurrence(
            s, workspace_id, rule_id=rule.id, name=rule.name, ticket_id=ticket_id,
            anchor_at=anchor_at, state=RunState.cancelled.value, result=stop.reason,
            steps=[], outward=False,
        )  # fmt: skip
        return Outcome.given_up if claimed else Outcome.duplicate
    earlier = await repo.occurrence(s, rule.id, ticket_id, anchor_at)
    if not any(r["state"] == RunState.blocked.value for r in earlier):  # logged once
        await repo.insert_run(
            s, workspace_id, rule_id=rule.id, flow_id=None, flow_version=None, name=rule.name,
            ticket_id=ticket_id, trigger=engine.Event.time_passed.value,
            state=RunState.blocked.value, result=f"Blocked: {stop.reason} Tried again later.",
            steps=[], depth=1, outward=False, anchor_at=anchor_at,
        )  # fmt: skip
    return Outcome.held


# Why didn't it run? (test mode)


async def explain(
    s: AsyncSession,
    rule: engine.Rule,
    ticket_id: UUID,
    *,
    rule_id: UUID | None,
    active_since: datetime | None,
    now: datetime,
) -> engine.TimerCheck:
    """Where a time-passed rule stands on one ticket now, read only. An unsaved rule
    (`rule_id` None) is checked as if switched on before the moment."""
    assert rule.timer is not None
    row = await repo.timer_anchors(s, ticket_id)
    assert row is not None
    anchor_at = anchor_of(row, rule.timer.since)
    ran = None
    if rule_id is not None and anchor_at is not None:
        ran = next(
            (
                str(r["state"])
                for r in await repo.occurrence(s, rule_id, ticket_id, anchor_at)
                if r["state"] != RunState.blocked.value
            ),
            None,
        )
    return engine.check_timer(
        rule.timer,
        anchor_at=anchor_at,
        customer_waiting=row["unanswered_since"] is not None,
        active_since=active_since if rule_id is not None else anchor_at,
        now=now,
        resolved=row["status"] == Status.resolved.value,
        merged=row["merged_into_id"] is not None,
        imported=row["source"] in IMPORT_SOURCES,
        ran=ran,
    )
