"""One customer, one issue (differentiator plan #1): possible duplicates, "not a
duplicate", and the issue view over linked tickets. The rules are in
domain/duplicates.py; undoing a merge is in service/ticket_tools.py, next to the merge.

- Possible duplicates: the same customer's other open tickets from the last few days that
  score 3 or more, only the ones the caller may see. Never merged by itself: the agent
  links or merges, or says "not a duplicate" so the pair isn't suggested again.
- The issue: a ticket with the tickets linked to it, its children and the ones merged into
  it. One owner (the assignee of the oldest open ticket), one status (open while any is
  open), and one timeline of their messages. There is no issue table: the group comes
  from the links, so unlinking a ticket takes it out.
- Changing the issue's owner assigns every open ticket in it, through the normal
  assignment (its rights, team scope, notifications and events).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import duplicates as rules
from cedesk.helpdesk.domain import paging
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import Status
from cedesk.helpdesk.repo import issues as repo
from cedesk.helpdesk.repo.issues import Row
from cedesk.helpdesk.service import ai_duplicate_queue, ai_gate, scope, tickets
from cedesk.helpdesk.service.ai_duplicate_queue import facts
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Invalid, NotFound
from cedesk.helpdesk.service.members import require

NOT_FOUND = "Ticket not found."
GROUP_LIMIT = 100
CURSOR_KIND = "issue_message"


@dataclass(frozen=True)
class Suggestion:
    ticket: Row
    score: int
    reasons: tuple[str, ...]
    by_ai: bool = False
    confidence: float | None = None
    languages: tuple[str | None, str | None] | None = None


@dataclass(frozen=True)
class Duplicates:
    window_days: int
    suggestions: Sequence[Suggestion]
    ai_state: str = "locked"  # Feature 13 for this person: available, locked, off, ...
    ai_reason: str | None = None
    ai_pending: bool = False  # a cross-language check is queued or running


async def possible_duplicates(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    cevanos: Cevanos | None = None,
    again: bool = False,
) -> Duplicates:
    """Keyword suggestions as always; across languages (Feature 13) the stored AI answers
    count too, and pairs with none are queued (never a wait here). `again` (the ai-check
    route, which checked the gate) asks the stored ones again."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await repo.facts(s, ticket_id)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        days = await repo.window_days(s)
        found = await repo.candidates(
            s,
            ticket,
            days=days,
            limit=rules.CANDIDATES_MAX,
            visible_team=scope.visible_team(caller),
        )
        me = facts(ticket)
        others = [facts(row) for row in found]
        scored = [(other, rules.score(me, other)) for other in others]
        pairs = await ai_duplicate_queue.pairs(s, caller.workspace_id, me, scored, again=again)
        _, views = await ai_gate.views(s, cevanos, caller)
    by_pair = {p.other_id: p for p in pairs}
    matches = [rules.with_ai(m, by_pair[m.id].check if m.id in by_pair else None)
               for _, m in scored]  # fmt: skip
    by_id = {row["id"]: row for row in found}
    view = views[Feature.cross_language]
    return Duplicates(
        days,
        [Suggestion(by_id[m.id], m.score, m.reasons, m.by_ai, m.confidence, m.languages)
         for m in rules.pick(matches)],
        view.state.value, view.reason, any(p.pending for p in pairs),
    )  # fmt: skip


async def check_again(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID
) -> Duplicates:
    """ "Ask again now" (Feature 13): spends credits, so `reply` and the AI gate."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        if await repo.facts(s, ticket_id) is None:
            raise NotFound(NOT_FOUND)
        await ai_gate.require(s, cevanos, caller, Feature.cross_language)
    return await possible_duplicates(sm, caller, ticket_id, cevanos=cevanos, again=True)


async def dismiss(sm: Sessionmaker, caller: Caller, ticket_id: UUID, other_id: UUID) -> None:
    """ "Not a duplicate": the two are never suggested together again. Saying it twice
    changes nothing."""
    require(caller, Action.change_fields)
    try:
        a, b = rules.pair(ticket_id, other_id)
    except ValueError as exc:
        raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        await scope.check(s, caller, other_id, edit=False)
        if await repo.facts(s, ticket_id) is None:
            raise NotFound(NOT_FOUND)
        if await repo.facts(s, other_id) is None:
            raise Invalid("The other ticket doesn't exist.")
        await repo.dismiss(s, caller.workspace_id, a, b, caller.member_id)


# --- The issue view ---


@dataclass(frozen=True)
class Issue:
    ticket_id: UUID
    status: str
    owner_id: UUID | None
    owner_name: str | None
    tickets: Sequence[Row]
    messages: Sequence[Row]
    next_cursor: str | None


def _status(rows: Sequence[Row]) -> str:
    """open while any ticket is open; pending when the only unresolved ones wait on the
    customer; resolved when all are."""
    statuses = {str(r["status"]) for r in rows if r["merged_into_id"] is None}
    if Status.open.value in statuses:
        return Status.open.value
    if Status.pending.value in statuses:
        return Status.pending.value
    return Status.resolved.value


def _owner(rows: Sequence[Row]) -> Row | None:
    """The oldest open ticket (rows come oldest first); when all are resolved, the oldest."""
    live = [r for r in rows if r["merged_into_id"] is None]
    unresolved = [r for r in live if r["status"] != Status.resolved.value]
    pick = unresolved or live or list(rows)
    return pick[0] if pick else None


async def _group(s: AsyncSession, caller: Caller, ticket_id: UUID) -> Sequence[Row]:
    await scope.check(s, caller, ticket_id, edit=False)
    rows = await repo.group(s, ticket_id, GROUP_LIMIT, scope.visible_team(caller))
    if not any(r["id"] == ticket_id for r in rows):
        raise NotFound(NOT_FOUND)
    return rows


async def issue(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    limit: int = paging.DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Issue:
    require(caller, Action.read_ticket)
    before: tuple[datetime, UUID] | None = None
    if cursor is not None:
        try:
            before = paging.decode_time(cursor, CURSOR_KIND)
        except paging.CursorError as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await _group(s, caller, ticket_id)
        # A ticket merged into another has its messages copied there: read them once.
        ids = [r["id"] for r in rows if r["merged_into_id"] is None or r["id"] == ticket_id]
        found = list(await repo.timeline(s, ids, limit=limit, before=before))
    more = len(found) > limit
    page = found[:limit]
    next_cursor = (
        paging.encode_time(CURSOR_KIND, page[-1]["created_at"], page[-1]["id"]) if more else None
    )
    owner = _owner(rows)
    return Issue(
        ticket_id=ticket_id,
        status=_status(rows),
        owner_id=owner["assignee_id"] if owner else None,
        owner_name=owner["assignee_name"] if owner else None,
        tickets=rows,
        messages=page,
        next_cursor=next_cursor,
    )


async def set_owner(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID, assignee_id: UUID | None
) -> Issue:
    """Assigns every open ticket of the issue to `assignee_id` (None: unassigns them),
    each through the normal assignment. The rights and team scope of every ticket are
    checked first, so one the caller may not change stops the change before any moves."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await _group(s, caller, ticket_id)
        to_change = [
            r for r in rows if r["merged_into_id"] is None and r["status"] != Status.resolved.value
        ]
        if not to_change:
            raise Invalid("Every ticket of this issue is resolved. Reopen one to give it an owner.")
        to_change = [r for r in to_change if r["assignee_id"] != assignee_id]
        me = caller.member_id
        for row in to_change:
            # As tickets._check_assignee: taking someone else's ticket, or giving one to
            # someone else, needs `assign_others`.
            if row["assignee_id"] not in (None, me) or assignee_id not in (None, me):
                require(caller, Action.assign_others)
            else:
                require(caller, Action.assign_self)
            await scope.check(s, caller, row["id"], edit=True)
    for row in to_change:
        await tickets.change_ticket(sm, caller, row["id"], {"assignee_id": assignee_id})
    return await issue(sm, caller, ticket_id)
