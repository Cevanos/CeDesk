"""Bulk ticket changes (feature-gap plan 1.3); rules in domain/bulk.py.

Needs `bulk_edit`. Each ticket then goes through `tickets.change_ticket`, exactly as
`PATCH /tickets/{id}` (or the snooze routes) would: the same rights (`change_fields`,
`assign_*`), the role's team scope, rules, SLA, events and the ticket's own history
lines. Each ticket is its own transaction: one that fails (not found, another team's,
not allowed, a resolved ticket that can't be snoozed...) is reported with its error and
never undoes or stops the others. One audit entry (area `tickets`) records the request:
the action, its value, the tickets, and how many succeeded and failed.

Undo (whitespace task 4): each ticket the edit changed keeps the values it touched, before
and after (domain/bulk.py `snapshot`), captured inside that ticket's own edit. For
UNDO_HOURS the author, or anyone with the settings right, can undo it once (`undo`): each
ticket is put back through `change_ticket` with the undoer's own rights, unless someone
changed it since (then it is skipped). What already happened stays: emails, surveys,
notifications, webhooks and rules that ran. A crash part-way through a bulk edit leaves
the tickets after it without an undo record.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import bulk as rules
from cedesk.helpdesk.domain import snooze as snooze_rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import bulk as repo
from cedesk.helpdesk.service import audit, tickets
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound, ServiceError
from cedesk.helpdesk.service.members import require

logger = logging.getLogger("cedesk.bulk")


@dataclass(frozen=True)
class Outcome:
    ticket_id: UUID
    ok: bool
    code: str | None = None  # as the error envelope's `code`: NotFound, Forbidden, ...
    message: str | None = None


@dataclass(frozen=True)
class Changed:
    results: list[Outcome]
    batch_id: UUID | None  # None: no ticket changed, so there is nothing to undo
    undo_until: datetime | None


def _code(exc: ServiceError) -> str:
    return exc.code or type(exc).__name__


async def change_many(
    sm: Sessionmaker,
    caller: Caller,
    ticket_ids: Sequence[UUID],
    action: rules.BulkAction,
    given: dict[str, Any],
    *,
    spend: Callable[[], None] | None = None,
) -> Changed:
    """`given`: the body's value fields that were sent (see domain/bulk.py NEEDS).
    `spend` uses one request of the caller's budget (it raises when the budget is used
    up). It runs after the role and the body are checked, so a refused or malformed
    request costs nothing."""
    require(caller, Action.bulk_edit)
    try:
        ids = rules.unique_ids(ticket_ids)
        changes = rules.changes(action, given)
        if changes.get("snooze_until") is not None:  # checked once, not on every ticket
            snooze_rules.check_until(changes["snooze_until"], datetime.now(UTC))
    except (rules.BulkError, snooze_rules.SnoozeError) as exc:
        raise Invalid(str(exc)) from exc
    if spend is not None:
        spend()

    value = rules.audit_value(action, given)
    async with workspace_session(sm, caller.workspace_id) as s:
        batch_id = await repo.insert_batch(
            s, caller.workspace_id, action.value, value, caller.member_id
        )
    kept = 0
    results: list[Outcome] = []
    for ticket_id in ids:
        trace: dict[str, dict[str, Any]] = {}
        try:
            await tickets.change_ticket(sm, caller, ticket_id, changes, trace=trace)
        except ServiceError as exc:
            results.append(Outcome(ticket_id, False, _code(exc), exc.message))
        except Exception:  # never lose the others' results to one unexpected failure
            logger.exception("bulk change failed on one ticket", extra={"ticket_id": ticket_id})
            results.append(Outcome(ticket_id, False, "Internal", "Something went wrong."))
        else:
            results.append(Outcome(ticket_id, True))
            kept += await _keep(sm, caller, batch_id, ticket_id, action, trace)

    succeeded = sum(r.ok for r in results)
    undo_until = None
    async with workspace_session(sm, caller.workspace_id) as s:
        if kept:
            batch = await repo.get_batch(s, batch_id)
            undo_until = batch["undo_until"] if batch else None
        else:
            await repo.delete_batch(s, batch_id)
        await audit.record(
            s, caller, Area.tickets, "bulk_changed", f"{len(ids)} tickets: {action.value}",
            detail={
                "action": action.value,
                "value": value,
                "ticket_ids": [str(i) for i in ids],
                "succeeded": succeeded,
                "failed": len(results) - succeeded,
                "batch_id": str(batch_id) if kept else None,
            },
        )  # fmt: skip
    return Changed(results, batch_id if kept else None, undo_until)


async def _keep(
    sm: Sessionmaker,
    caller: Caller,
    batch_id: UUID,
    ticket_id: UUID,
    action: rules.BulkAction,
    trace: dict[str, dict[str, Any]],
) -> int:
    """Saves one changed ticket's undo record; 1 when saved. The ticket's change is done
    already: a failure here only means that ticket can't be undone, never that it failed."""
    item = rules.snapshot(action, trace["before"], trace["after"])
    if item is None:
        return 0
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.insert_item(
                s, caller.workspace_id, batch_id, ticket_id,
                item.before, item.after, item.changed_tags,
            )  # fmt: skip
    except Exception:
        logger.exception("bulk undo record not saved", extra={"ticket_id": ticket_id})
        return 0
    return 1


# Undo (whitespace task 4)


class UndoOutcome(StrEnum):
    restored = "restored"
    skipped = "skipped"  # changed since, or nothing left to put back
    failed = "failed"  # refused by a check (rights, team, a resolution receipt...)


@dataclass(frozen=True)
class Undone:
    ticket_id: UUID
    outcome: UndoOutcome
    reason: str | None = None


async def undo(
    sm: Sessionmaker,
    caller: Caller,
    batch_id: UUID,
    *,
    spend: Callable[[], None] | None = None,
) -> list[Undone]:
    """Puts back each ticket of one bulk edit. Needs `bulk_edit`, and being the edit's
    author or holding `settings`. Once per edit, within UNDO_HOURS (else Conflict)."""
    require(caller, Action.bulk_edit)
    async with workspace_session(sm, caller.workspace_id) as s:
        batch = await repo.get_batch(s, batch_id)
        if batch is None:
            raise NotFound("Bulk edit not found.")
        if batch["created_by"] != caller.member_id and not caller.can(Action.settings):
            raise Forbidden("Only the person who made this bulk edit, or an Admin, can undo it.")
        if batch["undone_at"] is not None:
            raise Conflict(rules.ALREADY_UNDONE)
        if batch["undo_running"]:
            raise Conflict(rules.UNDO_RUNNING)
        if not batch["undoable"]:
            raise Conflict(rules.TOO_OLD)
    if spend is not None:
        spend()
    async with workspace_session(sm, caller.workspace_id) as s:
        if not await repo.claim_undo(s, batch_id, caller.member_id):
            raise Conflict(rules.UNDO_RUNNING)  # someone else just started it
        rows = await repo.items(s, batch_id)

    action = rules.BulkAction(batch["action"])
    results: list[Undone] = []
    for row in rows:
        item = rules.Item(dict(row["before"]), dict(row["after"]), list(row["changed_tags"]))
        done = await _undo_one(sm, caller, row["ticket_id"], action, item)
        results.append(done)
        if done.outcome is UndoOutcome.restored:
            async with workspace_session(sm, caller.workspace_id) as s:
                await repo.item_undone(s, batch_id, row["ticket_id"])

    restored = sum(r.outcome is UndoOutcome.restored for r in results)
    skipped = sum(r.outcome is UndoOutcome.skipped for r in results)
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.finish_undo(s, batch_id)
        await audit.record(
            s, caller, Area.tickets, "bulk_undone",
            f"Undid a bulk edit ({action.value}) on {restored} tickets",
            detail={
                "batch_id": str(batch_id),
                "action": action.value,
                "restored": restored,
                "skipped": skipped,
                "failed": len(results) - restored - skipped,
            },
        )  # fmt: skip
    return results


async def _undo_one(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID, action: rules.BulkAction, item: rules.Item
) -> Undone:
    try:
        steps = rules.undo_steps(action, item, datetime.now(UTC))
    except rules.Skip as exc:
        return Undone(ticket_id, UndoOutcome.skipped, str(exc))
    changed = False
    for step in steps:
        trace: dict[str, dict[str, Any]] = {}
        try:
            await tickets.change_ticket(
                sm, caller, ticket_id, step.changes, expect=step.expect, trace=trace
            )
        except Conflict as exc:
            if exc.message == rules.CHANGED_SINCE and not changed:
                return Undone(ticket_id, UndoOutcome.skipped, rules.CHANGED_SINCE)
            return Undone(ticket_id, UndoOutcome.failed, exc.message)
        except ServiceError as exc:
            return Undone(ticket_id, UndoOutcome.failed, exc.message)
        except Exception:  # never lose the others' results to one unexpected failure
            logger.exception("bulk undo failed on one ticket", extra={"ticket_id": ticket_id})
            return Undone(ticket_id, UndoOutcome.failed, "Something went wrong.")
        changed = changed or trace["before"] != trace["after"]
    if not changed:  # tags: the ones it added or removed were changed back since
        return Undone(ticket_id, UndoOutcome.skipped, rules.NOTHING_LEFT)
    return Undone(ticket_id, UndoOutcome.restored)


async def prune_everywhere(sm: Sessionmaker) -> int:
    """The worker's sweep: bulk edits are kept `KEEP_DAYS` days."""
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for workspace_id in workspace_ids:
        async with workspace_session(sm, workspace_id) as s:
            gone += await repo.prune(s, rules.KEEP_DAYS)
    return gone
