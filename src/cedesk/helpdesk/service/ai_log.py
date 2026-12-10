"""The AI action log and Undo (AI-native plan Feature A). Rules in domain/ai_log.py.

Never locked: the log and Undo work with Cevanos disconnected, switched off or down (rule
R11). Undo never calls Cevanos and runs as the person who presses it, with their rights
(the ticket's own change rules check them).

- `page` / `entry`: the workspace's log (needs `reports` or `manage_ai`), or one ticket's
  (anyone who may see that ticket).
- `undo`: puts the values back (`changed_since` when a person changed them since,
  `not_reversible`, `window_passed`). An AI note is marked withdrawn instead (D9).
- `export_csv`: the log as a CSV file.
- `log_change`: for the AI's own actions (PR 6 on): the values before and after, and a
  check that the ticket now shows them (`verified_at`).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_log as rules
from cedesk.helpdesk.domain import report_csv
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai_admin, audit, scope, tickets
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Gone, Invalid, NotFound, ServiceError
from cedesk.helpdesk.service.members import require

NOT_FOUND = "AI action not found."
PAGE_MAX = 200
EXPORT_MAX = 10_000


class ChangedSince(Conflict):
    code = "changed_since"

    def __init__(self, message: str, key: str, now: Any) -> None:
        super().__init__(message)
        shown = "empty" if now is None else (", ".join(now) if isinstance(now, list) else str(now))
        self.details = [{"field": key, "location": "ticket", "message": f"Now: {shown}"}]


class NotReversible(Conflict):
    code = "not_reversible"


class WindowPassed(Gone):
    code = "window_passed"


@dataclass(frozen=True)
class Page:
    entries: Sequence[RowMapping]
    next_cursor: str | None


def _cursor(row: Mapping[Any, Any]) -> str:
    return f"{row['created_at'].isoformat()}|{row['id']}"


def _parse_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if not cursor:
        return None
    try:
        at, ident = cursor.split("|", 1)
        return datetime.fromisoformat(at), UUID(ident)
    except ValueError:
        raise Invalid("That cursor isn't one CeDesk gave.") from None


async def _may_read(s: AsyncSession, caller: Caller, ticket_id: UUID | None) -> None:
    if ticket_id is None:
        ai_admin.can_read(caller)
        return
    require(caller, Action.read_ticket)
    await scope.check(s, caller, ticket_id, edit=False)


async def page(
    sm: Sessionmaker,
    caller: Caller,
    *,
    ticket_id: UUID | None = None,
    feature: str | None = None,
    state: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> Page:
    limit = max(1, min(limit, PAGE_MAX))
    async with workspace_session(sm, caller.workspace_id) as s:
        await _may_read(s, caller, ticket_id)
        rows = await repo.log_page(
            s, ticket_id=ticket_id, feature=feature, state=state, start=start, end=end,
            before=_parse_cursor(cursor), limit=limit + 1,
        )  # fmt: skip
    more = len(rows) > limit
    rows = rows[:limit]
    return Page(rows, _cursor(rows[-1]) if more and rows else None)


async def entry(sm: Sessionmaker, caller: Caller, action_id: UUID) -> RowMapping:
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.log_entry(s, action_id)
        if row is None:
            raise NotFound(NOT_FOUND)
        try:
            await _may_read(s, caller, row["ticket_id"])
        except ServiceError:
            raise NotFound(NOT_FOUND) from None
        return row


async def undo(sm: Sessionmaker, caller: Caller, action_id: UUID) -> RowMapping:
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.log_entry(s, action_id, lock=True)
        if row is None or row["ticket_id"] is None:
            raise NotFound(NOT_FOUND)
        require(caller, Action.read_ticket)
        await scope.check(s, caller, row["ticket_id"], edit=True)
        days, _ = await repo.undo_settings(s)
        try:
            rules.check_undo(
                kind=row["kind"], state=row["state"], reversible_flag=row["reversible"],
                finished_at=row["finished_at"], undo_days=days, now=now,
            )  # fmt: skip
        except rules.WindowPassed as exc:
            raise WindowPassed(str(exc)) from None
        except rules.CantUndo as exc:
            raise NotReversible(str(exc)) from None
        ticket = await ticket_repo.lock_ticket(s, row["ticket_id"])
        if ticket is None:  # archived or deleted: nothing left to change
            raise NotReversible("The ticket is archived or gone: there is nothing to undo.")
        changes: dict[str, Any] = {}
        if row["kind"] in {k.value for k in rules.TICKET_KINDS}:
            try:
                changes = rules.undo_changes(
                    row["before"] or {}, row["after"] or {}, ticket
                ).changes
            except rules.ChangedSince as exc:
                raise ChangedSince(str(exc), exc.key, exc.now) from None
        await repo.set_undone(s, action_id, caller.member_id, now)
    try:
        if changes:
            await tickets.change_ticket(sm, caller, row["ticket_id"], _typed(changes))
    except Exception:
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.unset_undone(s, action_id)
        raise
    async with workspace_session(sm, caller.workspace_id) as s:
        who = await ticket_repo.member_brief(s, caller.member_id)
        name = caller.acting(str(who["name"]) if who else "someone")
        what = "AI note withdrawn" if row["kind"] == rules.Kind.note else "AI action undone"
        await ticket_repo.insert_message(
            s, workspace_id=caller.workspace_id, ticket_id=row["ticket_id"], kind="system",
            body=f"{what} by {name} ({row['kind']})", author_member_id=None, author_name=None,
        )  # fmt: skip
        await audit.record(
            s, caller, Area.ai, "undone", f"AI action {row['kind']}", target_id=action_id,
            detail={"ticket_id": str(row["ticket_id"]), "changes": _plain(changes)},
        )  # fmt: skip
        found = await repo.log_entry(s, action_id)
    assert found is not None
    return found


_IDS = ("type_id", "team_id", "assignee_id")


def _typed(changes: Mapping[str, Any]) -> dict[str, Any]:
    """The log's JSON back into what tickets.change_ticket takes (ids as UUIDs)."""
    out = dict(changes)
    for key in _IDS:
        if key in out and out[key] is not None:
            out[key] = UUID(str(out[key]))
    return out


def _plain(changes: Mapping[str, Any]) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, UUID) else v) for k, v in changes.items()}


async def export_csv(
    sm: Sessionmaker, caller: Caller, *, start: datetime | None, end: datetime | None
) -> str:
    async with workspace_session(sm, caller.workspace_id) as s:
        await _may_read(s, caller, None)
        rows = await repo.log_page(
            s, ticket_id=None, feature=None, state=None, start=start, end=end, before=None,
            limit=EXPORT_MAX,
        )  # fmt: skip
    header = ["created_at", "feature", "kind", "state", "ticket", "autonomy", "confidence",
              "reason", "asked_by", "decided_by", "undone_by", "credits", "error"]  # fmt: skip
    body = [
        [r["created_at"].isoformat(), r["feature"], r["kind"], r["state"], r["ticket_number"],
         r["autonomy"], r["confidence"], r["reason"], r["member_name"], r["decided_by_name"],
         r["undone_by_name"], r["credits"], r["error"]]
        for r in rows
    ]  # fmt: skip
    return report_csv.render(
        "CeDesk AI actions",
        [("From", start.isoformat() if start else None), ("To", end.isoformat() if end else None)],
        [report_csv.Table("Actions", tuple(header), body)],
    )


# The AI's own actions (used from PR 6 on)


async def log_change(
    s: AsyncSession,
    workspace_id: UUID,
    *,
    feature: str,
    kind: rules.Kind,
    ticket_id: UUID,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    now: datetime,
    autonomy: str | None = None,
    reason: str | None = None,
    confidence: float | None = None,
    sources: list[str] | None = None,
    member_id: UUID | None = None,
    decided_by: UUID | None = None,
) -> UUID:
    """A change the AI made: logged `done`, verified when the ticket now shows `after`."""
    ticket = await ticket_repo.ticket_detail(s, ticket_id)
    verified = False
    if ticket is not None:
        try:
            rules.undo_changes(before, after, ticket)
            verified = True
        except rules.ChangedSince:
            verified = False
    return await repo.log_action(
        s, workspace_id, feature=feature, kind=kind.value, state="done", now=now,
        ticket_id=ticket_id, member_id=member_id, autonomy=autonomy, reason=reason,
        confidence=confidence, sources=sources, before=before, after=after,
        reversible=rules.reversible(kind.value), decided_by=decided_by, verified=verified,
    )  # fmt: skip
