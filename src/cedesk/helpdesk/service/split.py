"""Splitting a ticket (whitespace item 18): chosen messages move to a new ticket.

The messages are moved, not copied, so they keep their ids and the Message-ID of any
email in them: a customer replying to a moved email lands on the new ticket. The new
ticket's SLA clock starts at the earliest moved message, so a customer who has waited
does not get a fresh clock. Everything happens in one transaction with the source ticket
locked first (an inbound reply locks it too).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import split as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.domain.seeds import DEMO_SOURCE
from cedesk.helpdesk.domain.tickets import Channel, Priority, label
from cedesk.helpdesk.repo import cevanos as cevanos_repo
from cedesk.helpdesk.repo import split as repo
from cedesk.helpdesk.repo import ticket_tools as tools_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import audit, idempotency, scope, sla, tickets, triage
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.tickets import NewTicket

NOT_FOUND = "Ticket not found."
MERGED = "This ticket was merged. Split the ticket it went into."
LIVE_CHAT = "A live chat can't be split: its lines are kept in step with the chat."
DEMO = "A demo ticket can't be split."
ERASED = "This customer was erased, so the ticket can't be split."


@dataclass(frozen=True)
class SplitResult:
    ticket_id: UUID
    number: int
    moved: int


def _refuse(brief: Mapping[Any, Any], chat: Mapping[Any, Any] | None) -> None:
    if brief["merged_into_id"] is not None:
        raise Conflict(MERGED)
    if brief["contact_erased_at"] is not None:
        raise Conflict(ERASED)
    if brief["source"] == DEMO_SOURCE:
        raise Conflict(DEMO)
    if brief["source"] == "cevanos" or brief["channel"] == "chat" or chat is not None:
        raise Conflict(LIVE_CHAT)


async def _line(s: AsyncSession, workspace_id: UUID, ticket_id: UUID, body: str) -> None:
    await ticket_repo.insert_message(
        s,
        workspace_id=workspace_id,
        ticket_id=ticket_id,
        kind="system",
        body=body,
        author_member_id=None,
        author_name=None,
    )


async def split(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    message_ids: Sequence[UUID],
    subject: str | None,
    assignee_id: UUID | None,
    keep_assignee: bool,
    idem: Idempotency | None = None,
) -> SplitResult:
    """`keep_assignee`: the new ticket goes to the source's assignee, when the caller may
    give it to them (themselves, or the right to assign others); else it is routed."""
    require(caller, Action.reply)
    require(caller, Action.change_fields)
    require(caller, Action.create_ticket)
    ids = list(dict.fromkeys(message_ids))
    if not 1 <= len(ids) <= rules.MAX_MESSAGES:
        raise Invalid(f"Pick between 1 and {rules.MAX_MESSAGES} messages.")
    async with workspace_session(sm, caller.workspace_id) as s:
        made = await idempotency.begin(s, caller, idem)
        if made is not None:  # a repeat: the first answer
            moved = await repo.moved_count(s, made)
            earlier = await ticket_repo.ticket_detail(s, made)
            if moved is None or earlier is None:
                raise NotFound(NOT_FOUND)
            return SplitResult(made, int(earlier["number"]), moved)
        await scope.check(s, caller, ticket_id, edit=True)
        if await ticket_repo.lock_ticket(s, ticket_id) is None:
            raise NotFound(NOT_FOUND)
        brief = await tools_repo.brief(s, ticket_id)
        if brief is None:
            raise NotFound(NOT_FOUND)
        _refuse(brief, await cevanos_repo.chat_by_ticket(s, ticket_id))
        found = await repo.lock_messages(s, ticket_id, ids)
        if len(found) != len(ids):
            raise Invalid("Some of those messages are not on this ticket.")
        picked = [rules.Picked(m["id"], str(m["kind"]), m["created_at"]) for m in found]
        try:
            rules.check_selection(
                picked,
                await repo.remaining_customer_messages(s, ticket_id, ids),
                await repo.merge_copies(s, ids),
            )
        except rules.SplitError as exc:
            raise Invalid(str(exc)) from exc
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        assert detail is not None
        me = await ticket_repo.member_brief(s, caller.member_id)
        who = caller.acting(str(me["name"]) if me else "someone")
        source_label = label(int(detail["number"]))
        new_subject = (subject or "").strip()[: rules.SUBJECT_MAX] or rules.default_subject(
            source_label, str(detail["subject"])
        )
        owner = detail["assignee_id"]
        if keep_assignee:
            can_give = owner == caller.member_id or caller.can(Action.assign_others)
            assignee_id = owner if can_give else None
        view = await tickets.create_ticket(
            sm,
            caller,
            NewTicket(
                subject=new_subject,
                contact_email=str(detail["contact_email"]),
                contact_name=str(detail["contact_name"]),
                priority=Priority(detail["priority"]),
                channel=Channel(detail["channel"]),
                type_id=detail["type_id"],
                team_id=detail["team_id"],
                assignee_id=assignee_id,
                fields=dict(detail["fields"]),
                tags=list(detail["tags"]),
                language=detail["language"],
                from_split=True,
            ),
            session=s,
        )
        new_id: UUID = view.ticket["id"]
        new_number = int(view.ticket["number"])
        new_label = label(new_number)
        await repo.move_messages(s, ticket_id, new_id, ids)
        # The new ticket's clock starts when the customer's first moved message was written.
        # Imported history gives no SLA: only what was written since the SLA started counts.
        times = [m.created_at for m in picked]
        if detail["source"] in IMPORT_SOURCES:
            started = detail["sla_started_at"]
            times = [at for at in times if started is not None and at >= started]
        if times:
            await repo.set_created_at(s, new_id, min(times))
        await repo.recompute(s, ticket_id, first_reply=any(m.kind == "agent" for m in picked))
        await repo.recompute(s, new_id, first_reply=True)
        first, second = sorted((ticket_id, new_id))
        await tools_repo.add_link(s, caller.workspace_id, first, second, caller.member_id)
        count = len(ids)
        word = "message" if count == 1 else "messages"
        await _line(
            s, caller.workspace_id, ticket_id, f"{count} {word} moved to {new_label} by {who}"
        )
        await _line(
            s, caller.workspace_id, new_id, f"Split from {source_label} by {who} ({count} {word})"
        )
        await sla.refresh(s, ticket_ids=[ticket_id, new_id])
        await triage.retriage(s, ticket_id)
        await triage.retriage(s, new_id)
        await repo.insert(
            s,
            caller.workspace_id,
            source_id=ticket_id,
            new_id=new_id,
            message_ids=ids,
            created_by=caller.member_id,
        )
        await audit.record(
            s,
            caller,
            Area.tickets,
            "split",
            source_label,
            target_id=ticket_id,
            detail={"to": new_label, "messages": count},
        )
        await idempotency.remember(s, caller, idem, new_id)
        return SplitResult(new_id, new_number, count)
