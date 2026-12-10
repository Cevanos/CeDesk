"""Bulk ticket changes (feature-gap plan 1.3), the rules that need no database.

One request carries up to MAX_TICKETS ticket ids and one action. Each ticket is changed
on its own, through the same path and checks as a single edit (`PATCH /tickets/{id}`),
so rules, SLA, events and the ticket's history behave the same; one ticket failing never
stops or undoes the others, and every ticket gets its own result.

Undo (whitespace task 4): each ticket a bulk edit changed keeps the values the action
touched, before and after (`snapshot`). Within UNDO_HOURS the author (or an Admin) can
undo it: `undo_steps` gives the edits that put each ticket back, each with the values the
ticket must still have (`expect`), checked under the ticket's lock, so a ticket someone
changed since is skipped, never overwritten.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain.snooze import MIN_AHEAD

MAX_TICKETS = 100
PER_MINUTE = 10  # bulk requests per member per minute (each can touch 100 tickets)
UNDO_HOURS = 24  # a bulk edit can be undone this long
KEEP_DAYS = 7  # then kept this long (the worker prunes it)

# The ticket values a bulk edit can change (`change_ticket` reports them before and after).
TRACED = ("status", "priority", "team_id", "assignee_id", "tags", "snoozed_until")
CHANGED_SINCE = "Changed since the bulk edit."
NOTHING_LEFT = "Nothing left to undo: the tags were changed since the bulk edit."
SNOOZE_PASSED = "The snooze time has passed."
TOO_OLD = f"Undo is available for {UNDO_HOURS} hours."
ALREADY_UNDONE = "This bulk edit was undone already."
UNDO_RUNNING = "This bulk edit is being undone. Try again in a few minutes if it stopped."
UNDO_STALE_MINUTES = 10  # an undo that started this long ago and never ended can run again


class BulkAction(StrEnum):
    assign = "assign"  # assignee_id (null: unassign)
    set_team = "set_team"  # team_id (null: no team)
    set_status = "set_status"  # status
    set_priority = "set_priority"  # priority
    add_tags = "add_tags"  # tags
    remove_tags = "remove_tags"  # tags
    snooze = "snooze"  # until
    unsnooze = "unsnooze"


# Which body field each action needs (None: none).
NEEDS: dict[BulkAction, str | None] = {
    BulkAction.assign: "assignee_id",
    BulkAction.set_team: "team_id",
    BulkAction.set_status: "status",
    BulkAction.set_priority: "priority",
    BulkAction.add_tags: "tags",
    BulkAction.remove_tags: "tags",
    BulkAction.snooze: "until",
    BulkAction.unsnooze: None,
}
VALUE_FIELDS = frozenset(f for f in NEEDS.values() if f is not None)


class BulkError(ValueError):
    """The message is shown to the member."""


def unique_ids(ids: Sequence[UUID]) -> list[UUID]:
    """In the order sent, each once."""
    out = list(dict.fromkeys(ids))
    if not out:
        raise BulkError("Pick at least one ticket.")
    if len(out) > MAX_TICKETS:
        raise BulkError(f"Change at most {MAX_TICKETS} tickets at once.")
    return out


def changes(action: BulkAction, given: dict[str, Any]) -> dict[str, Any]:
    """The `change_ticket` changes for one action. `given`: the body fields that were sent
    (only those), so null can mean "clear" for assignee and team."""
    needed = NEEDS[action]
    extra = sorted(set(given) - ({needed} if needed else set()))
    if extra:
        raise BulkError(f"{action.value} doesn't take {', '.join(extra)}.")
    if needed is not None and needed not in given:
        raise BulkError(f"{action.value} needs {needed}.")
    value = given.get(needed) if needed else None
    if action in (BulkAction.set_status, BulkAction.set_priority, BulkAction.snooze):
        if value is None:
            raise BulkError(f"{needed} can't be null.")
    if action in (BulkAction.add_tags, BulkAction.remove_tags) and not value:
        raise BulkError("Give at least one tag.")
    match action:
        case BulkAction.assign:
            return {"assignee_id": value}
        case BulkAction.set_team:
            return {"team_id": value}
        case BulkAction.set_status:
            return {"status": str(value)}
        case BulkAction.set_priority:
            return {"priority": str(value)}
        case BulkAction.add_tags:
            return {"add_tags": list(value or [])}
        case BulkAction.remove_tags:
            return {"remove_tags": list(value or [])}
        case BulkAction.snooze:
            assert isinstance(value, datetime)
            return {"snooze_until": value}
        case BulkAction.unsnooze:
            return {"snooze_until": None}


def audit_value(action: BulkAction, given: dict[str, Any]) -> Any:
    """What the audit entry records as the action's value (ids, enums, tags, a time)."""
    needed = NEEDS[action]
    if needed is None:
        return None
    value = given.get(needed)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [str(v) for v in value]
    return None if value is None else str(value)


# Undo (whitespace task 4)

# Which values each action's undo checks and puts back (tags are handled on their own). A
# team change also re-routes the assignee, and a status change ends a snooze.
FIELDS: dict[BulkAction, tuple[str, ...]] = {
    BulkAction.assign: ("assignee_id",),
    BulkAction.set_team: ("team_id", "assignee_id"),
    BulkAction.set_status: ("status", "snoozed_until"),
    BulkAction.set_priority: ("priority",),
    BulkAction.add_tags: (),
    BulkAction.remove_tags: (),
    BulkAction.snooze: ("status", "snoozed_until"),
    BulkAction.unsnooze: ("status", "snoozed_until"),
}
TAG_ACTIONS = frozenset({BulkAction.add_tags, BulkAction.remove_tags})


def norm(value: Any) -> Any:
    """A ticket value as stored in JSON and compared: ids as text, times as UTC text (a
    snooze time sent as +05:30 reads back from the database in UTC)."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, (list, tuple)):
        return [norm(v) for v in value]
    return value


@dataclass(frozen=True)
class Item:
    """What one ticket keeps for undo. Tag actions keep only `changed_tags`: the tags this
    ticket really gained (add) or lost (remove); a tag it already had is never touched."""

    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    changed_tags: list[str] = field(default_factory=list)


def snapshot(
    action: BulkAction, before: Mapping[str, Any], after: Mapping[str, Any]
) -> Item | None:
    """The undo record for one ticket the bulk edit changed; None when it changed nothing
    (there is nothing to undo)."""
    if action in TAG_ACTIONS:
        had, has = list(before["tags"]), list(after["tags"])
        if action is BulkAction.add_tags:
            changed = [t for t in has if t not in had]
        else:
            changed = [t for t in had if t not in has]
        return Item(changed_tags=changed) if changed else None
    keys = FIELDS[action]
    b = {k: norm(before[k]) for k in keys}
    a = {k: norm(after[k]) for k in keys}
    return None if a == b else Item(before=b, after=a)


@dataclass(frozen=True)
class Step:
    """One `change_ticket` edit; refused (skipped) unless the ticket still has `expect`."""

    changes: dict[str, Any]
    expect: dict[str, Any]


class Skip(Exception):
    """This ticket isn't undone; the message says why."""


def _id(value: Any) -> UUID | None:
    return None if value is None else UUID(str(value))


def _future(value: Any, now: datetime) -> datetime | None:
    """A stored snooze time, if it is still far enough ahead to snooze until again."""
    if value is None:
        return None
    until = datetime.fromisoformat(str(value))
    return until if until >= now + MIN_AHEAD + timedelta(seconds=5) else None


def undo_steps(action: BulkAction, item: Item, now: datetime) -> list[Step]:
    """The edits that put one ticket back. Raises Skip when it can't be."""
    b, a = item.before, item.after
    match action:
        case BulkAction.add_tags:
            return [Step({"remove_tags": list(item.changed_tags)}, {})]
        case BulkAction.remove_tags:
            return [Step({"add_tags": list(item.changed_tags)}, {})]
        case BulkAction.assign:
            return [Step({"assignee_id": _id(b["assignee_id"])}, dict(a))]
        case BulkAction.set_team:
            # Sending the assignee too means routing doesn't run again.
            changes = {"team_id": _id(b["team_id"]), "assignee_id": _id(b["assignee_id"])}
            return [Step(changes, dict(a))]
        case BulkAction.set_priority:
            return [Step({"priority": b["priority"]}, dict(a))]
        case BulkAction.set_status:
            if b["snoozed_until"] is not None:
                until = _future(b["snoozed_until"], now)
                if until is not None:
                    if a["status"] == "resolved":  # a resolved ticket can't be snoozed
                        return [
                            Step({"status": "open"}, dict(a)),
                            Step({"snooze_until": until}, {"status": "open"}),
                        ]
                    return [Step({"snooze_until": until}, dict(a))]
                if a["status"] == "open":  # it was snoozed; that time has passed
                    raise Skip(SNOOZE_PASSED)
                return [Step({"status": "open"}, dict(a))]
            return [Step({"status": b["status"]}, dict(a))]
        case BulkAction.snooze:
            until = _future(b["snoozed_until"], now)
            if until is not None:  # it was snoozed until another time
                return [Step({"snooze_until": until}, dict(a))]
            steps = [Step({"snooze_until": None}, dict(a))]  # ends the snooze: open
            if b["status"] == "pending":  # it was waiting, not open: put that back too
                steps.append(Step({"status": "pending"}, {"status": "open"}))
            return steps
        case BulkAction.unsnooze:
            until = _future(b["snoozed_until"], now)
            if until is None:
                raise Skip(SNOOZE_PASSED)
            return [Step({"snooze_until": until}, dict(a))]
