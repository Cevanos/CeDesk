"""The AI action log and Undo (AI-native plan Feature A). Pure.

Every AI action keeps the values it changed (`before`, `after`: only the keys it touched).
Undo puts `before` back, as the person who presses it, through the ticket's own change
rules; it never calls Cevanos (rule A4). It refuses when:

- the action can't be undone: a reply or email that was sent, a merge, a refund
  (`not_reversible`; such actions say so before anyone approves them, rule A5);
- it is older than the workspace's undo window (default 7 days, D8: `window_passed`);
- someone changed the same thing since (`changed_since`, with the value now: Undo never
  overwrites a person's change, rule A3).

Values are stored as JSON: ids as text, tags as a list, fields as `{key: value}` (only the
keys the AI set; a missing key in `before` means the field was empty).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

DEFAULT_UNDO_DAYS = 7
LABEL = "Sent by AI"
LABEL_MAX = 60


SIMILAR_LOOKUP = "similar"
"""The row of a similar-ticket search, made each time a ticket is opened: kept as a record
of the call, but not an action to list, undo or count."""


class Kind(StrEnum):
    """What the AI may do (autonomy kinds, plan 4.2)."""

    reply = "reply"
    note = "note"
    tag = "tag"
    priority = "priority"
    type = "type"
    fields = "fields"
    route = "route"
    assign = "assign"
    pending = "pending"
    close = "close"
    merge = "merge"
    refund = "refund"


# Undone by putting the ticket's values back.
TICKET_KINDS = frozenset(
    {Kind.tag, Kind.priority, Kind.type, Kind.fields, Kind.route, Kind.assign, Kind.pending,
     Kind.close}
)  # fmt: skip
# Undone with a "withdrawn" line (D9): the note stays in the thread, marked.
WITHDRAWN_KINDS = frozenset({Kind.note})
REVERSIBLE = TICKET_KINDS | WITHDRAWN_KINDS
# The keys each ticket kind may change.
KEYS: dict[Kind, frozenset[str]] = {
    Kind.tag: frozenset({"tags"}),
    Kind.priority: frozenset({"priority"}),
    Kind.type: frozenset({"type_id", "fields"}),
    Kind.fields: frozenset({"fields"}),
    Kind.route: frozenset({"team_id", "assignee_id"}),
    Kind.assign: frozenset({"assignee_id"}),
    Kind.pending: frozenset({"status"}),
    Kind.close: frozenset({"status"}),
}
SIMPLE = ("status", "priority", "type_id", "team_id", "assignee_id")


def reversible(kind: str) -> bool:
    return kind in {k.value for k in REVERSIBLE}


class CantUndo(ValueError):
    code = "not_reversible"


class WindowPassed(CantUndo):
    code = "window_passed"


class ChangedSince(CantUndo):
    code = "changed_since"

    def __init__(self, key: str, now: Any) -> None:
        super().__init__(f"{key} was changed since: it is now {now!r}.")
        self.key = key
        self.now = now


NOT_DONE = "Only a finished AI action can be undone."
NOT_REVERSIBLE = "This AI action can't be undone (a sent reply, a merge or a refund)."
UNDONE_ALREADY = "This AI action was undone already."


def window_ends(finished_at: datetime, days: int) -> datetime:
    return finished_at + timedelta(days=days)


def check_undo(
    *, kind: str, state: str, reversible_flag: bool, finished_at: datetime | None,
    undo_days: int, now: datetime,
) -> None:  # fmt: skip
    if state == "undone":
        raise CantUndo(UNDONE_ALREADY)
    if state != "done" or finished_at is None:
        raise CantUndo(NOT_DONE)
    if not reversible_flag or not reversible(kind):
        raise CantUndo(NOT_REVERSIBLE)
    if now > window_ends(finished_at, undo_days):
        raise WindowPassed(f"Undo is possible for {undo_days} days after the AI acted.")


def current_values(ticket: Mapping[Any, Any]) -> dict[str, Any]:
    """The ticket's values in the log's JSON form."""
    found: dict[str, Any] = {k: _text(ticket.get(k)) for k in SIMPLE}
    found["tags"] = list(ticket.get("tags") or [])
    found["fields"] = dict(ticket.get("fields") or {})
    return found


def _text(value: Any) -> Any:
    return None if value is None else str(value)


def snapshot(
    ticket: Mapping[Any, Any], keys: frozenset[str], field_keys: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """The values of `keys` now (fields: only `field_keys`)."""
    values = current_values(ticket)
    found = {k: values[k] for k in keys if k != "fields"}
    if "fields" in keys:
        found["fields"] = {k: values["fields"][k] for k in field_keys if k in values["fields"]}
    return found


@dataclass(frozen=True)
class Undo:
    changes: dict[str, Any]  # for the ticket's change (tickets.change_ticket)


def undo_changes(
    before: Mapping[str, Any], after: Mapping[str, Any], ticket: Mapping[Any, Any]
) -> Undo:
    """What puts `before` back, or ChangedSince when the ticket no longer shows `after`."""
    now = current_values(ticket)
    changes: dict[str, Any] = {}
    for key in SIMPLE:
        if key in after:
            if now[key] != after[key]:
                raise ChangedSince(key, now[key])
            if before.get(key) != after[key]:
                changes[key] = before.get(key)
    if "tags" in after:
        was, became = set(before.get("tags") or []), set(after["tags"])
        added, removed = became - was, was - became
        if any(t not in now["tags"] for t in added) or any(t in now["tags"] for t in removed):
            raise ChangedSince("tags", now["tags"])
        if added:
            changes["remove_tags"] = sorted(added)
        if removed:
            changes["add_tags"] = sorted(removed)
    if "fields" in after:
        old = dict(before.get("fields") or {})
        put: dict[str, Any] = {}
        for key, value in dict(after["fields"]).items():
            if now["fields"].get(key) != value:
                raise ChangedSince(f"fields.{key}", now["fields"].get(key))
            if old.get(key) != value:
                put[key] = old.get(key)
        for key in set(old) - set(after["fields"]):  # the AI cleared it
            if key in now["fields"]:
                raise ChangedSince(f"fields.{key}", now["fields"][key])
            put[key] = old[key]
        if put and "type_id" not in changes:
            changes["fields"] = put
        elif put:
            changes["fields"] = {k: v for k, v in put.items() if v is not None}
    return Undo(changes)


def label(text: str | None) -> str:
    return text or LABEL
