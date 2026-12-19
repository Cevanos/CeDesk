"""Ticket tools (md X1-X4, X6, X8, X9): merge, links, child tickets, approvals, tasks
and the time log.

Every change writes a grey line on the ticket, so the history says who did what.
Light agents can read all of it but change none of it (md 6.6): merging, linking and
child tickets need `change_fields`; approval requests, tasks and time need `reply`;
deciding an approval needs `approve`.

A Cevanos Governance hold (X7: an action Cevanos's AI may only take once approved, such
as a refund) comes with the chat's handover as an approval request nobody here asked
for. Anyone with `approve` who sees the ticket decides it, and the decision goes to
Cevanos by the outbox (`approval.decided`, service/cevanos.py), which then acts or not.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import duplicates as duplicate_rules
from cedesk.helpdesk.domain import events
from cedesk.helpdesk.domain import ticket_tools as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.domain.ticket_tools import Decision, DueIn, ToolError
from cedesk.helpdesk.domain.tickets import Channel, Status, label
from cedesk.helpdesk.repo import ai_cross_language as cross_repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import outbox
from cedesk.helpdesk.repo import sla as sla_repo
from cedesk.helpdesk.repo import ticket_share as share_repo
from cedesk.helpdesk.repo import ticket_tools as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.repo.ticket_tools import Row
from cedesk.helpdesk.service import ai_duplicate_queue as ai_cross_language_queue
from cedesk.helpdesk.service import audit, children, scheduled_replies, scope, sla, tickets
from cedesk.helpdesk.service.auth import Sessionmaker, member_access
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.tickets import NewTicket, TicketView

RELATED_LIMIT = 50
WAITING_LIMIT = 100
NOT_FOUND = "Ticket not found."


def _invalid(exc: ToolError) -> Invalid:
    return Invalid(str(exc))


async def _who(s: AsyncSession, caller: Caller) -> str:
    me = await ticket_repo.member_brief(s, caller.member_id)
    return caller.acting(str(me["name"]) if me else "someone")


async def _ticket(s: AsyncSession, ticket_id: UUID) -> Row:
    row = await repo.brief(s, ticket_id)
    if row is None:
        raise NotFound(NOT_FOUND)
    return row


async def _line(s: AsyncSession, workspace_id: UUID, ticket_id: UUID, body: str) -> None:
    await ticket_repo.insert_message(
        s,
        workspace_id=workspace_id,
        ticket_id=ticket_id,
        kind="system",
        body=body[:50_000],
        author_member_id=None,
        author_name=None,
    )
    await repo.touch(s, ticket_id)


async def _notify(
    s: AsyncSession, caller: Caller, member_id: UUID, ticket: Row, kind: str, body: str
) -> None:
    if member_id == caller.member_id:
        return
    await message_repo.notify(
        s,
        workspace_id=caller.workspace_id,
        member_ids=[member_id],
        ticket_id=ticket["id"],
        kind=kind,
        body=body[:500],
    )


async def _member_who_can(s: AsyncSession, member_id: UUID, action: Action, problem: str) -> str:
    """The member's name, when they are active and their role may do `action`."""
    member = await ticket_repo.member_brief(s, member_id)
    if member is None or not member["is_active"] or not member_access(member).can(action):
        raise Invalid(problem)
    return str(member["name"])


# --- Merge (X1) ---


async def merge(sm: Sessionmaker, caller: Caller, ticket_id: UUID, into_id: UUID) -> TicketView:
    """Merges the ticket into another open one (md 6.7): its customer, agent, AI and note
    messages are copied into the target in time order (their files move with them), its
    open tasks and waiting approvals move there, and it is resolved with `merged_into_id`
    set. No CSAT and no events come from it."""
    require(caller, Action.reply)
    require(caller, Action.change_fields)
    if ticket_id == into_id:
        raise Invalid("A ticket can't be merged into itself.")
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        await scope.check(s, caller, into_id, edit=True)
        found = await repo.lock(s, [ticket_id, into_id])
        source, target = found.get(ticket_id), found.get(into_id)
        if source is None:
            raise NotFound(NOT_FOUND)
        if target is None:
            raise Invalid("The ticket to merge into doesn't exist.")
        if source["merged_into_id"] is not None:
            raise Conflict("This ticket was already merged into another one.")
        if target["merged_into_id"] is not None or target["status"] == Status.resolved.value:
            raise Conflict("Merge into an open ticket. That one is resolved.")
        if source["source"] == "cevanos" and source["status"] != Status.resolved.value:
            raise Conflict("Resolve the live chat first, then merge it.")
        await children.refuse_open_children(s, ticket_id)
        if await share_repo.active_count(s, ticket_id):
            raise Conflict("This ticket is shared with other people. Remove their access first.")
        who = await _who(s, caller)
        languages = await cross_repo.ticket_languages(s, ticket_id, into_id)
        found_copies = await repo.copy_messages(s, ticket_id, into_id)
        copied = len(found_copies.copies)
        task_ids, approval_ids = await repo.move_open_work(s, ticket_id, into_id)
        tasks_moved, approvals_moved = len(task_ids), len(approval_ids)
        merge_id = await repo.record_merge(
            s,
            caller.workspace_id,
            source=source,
            target_id=into_id,
            copied=found_copies,
            task_ids=task_ids,
            approval_ids=approval_ids,
            by=caller.member_id,
        )
        await repo.mark_merged(s, ticket_id, into_id)
        await scheduled_replies.cancel_for_merge(s, ticket_id)
        await children.child_resolved(s, caller.workspace_id, source, who, caller.member_id)
        await _line(
            s, caller.workspace_id, ticket_id, f"Merged into {label(target['number'])} by {who}"
        )
        word = "message" if copied == 1 else "messages"
        await _line(
            s,
            caller.workspace_id,
            into_id,
            f"{label(source['number'])} merged into this ticket by {who} · {copied} {word} copied",
        )
        moved = rules.moved_work(tasks_moved, approvals_moved)
        if moved:
            await _line(
                s, caller.workspace_id, into_id, f"Moved from {label(source['number'])}: {moved}"
            )
        # Feature 13: the reply language and the translation job; no AI call here.
        said = await ai_cross_language_queue.after_merge(
            s, caller.workspace_id, merge_id=merge_id, target_id=into_id, languages=languages
        )
        if said:
            await _line(s, caller.workspace_id, into_id, said)
        # A customer still waiting keeps their SLA on an imported ticket that had none.
        if (
            source["status"] != Status.resolved.value
            and not sla.not_started(source)
            and sla.not_started(target)
        ):
            await sla_repo.start_clock(
                s, into_id, _clock_start(source), replied_at=source["first_reply_at"]
            )
        await sla.refresh(s, ticket_ids=[ticket_id, into_id])
    return await tickets.get_ticket(sm, caller, into_id)


def _clock_start(row: Row) -> datetime:
    """When a ticket's SLA clocks count from."""
    at: datetime = row["sla_started_at"] or row["created_at"]
    return at


async def unmerge(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> TicketView:
    """Undoes the merge of this ticket (differentiator plan #1), within 30 days: the
    copies of its messages leave the ticket it went into (their files come back with
    them), the open tasks and waiting approvals that moved come back, and it gets its
    status back. The same rights as merging. Returns the ticket, separate again."""
    require(caller, Action.reply)
    require(caller, Action.change_fields)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        source = await _ticket(s, ticket_id)
        into_id = source["merged_into_id"]
        if into_id is None:
            raise Conflict("This ticket isn't merged into another one.")
        await scope.check(s, caller, into_id, edit=True)
        found = await repo.lock(s, [ticket_id, into_id])
        locked, target = found.get(ticket_id), found.get(into_id)
        if locked is None or target is None or locked["merged_into_id"] != into_id:
            raise Conflict("This ticket changed. Open it again and retry.")
        source = locked
        record = await repo.active_merge(s, ticket_id)
        try:
            duplicate_rules.check_unmerge(
                merged_at=record["merged_at"] if record else None,
                now=datetime.now(UTC),
                erased=source["contact_erased_at"] is not None
                or target["contact_erased_at"] is not None,
                target_merged=target["merged_into_id"] is not None,
            )
        except duplicate_rules.CannotUnmerge as exc:
            raise Conflict(str(exc)) from exc
        assert record is not None
        removed = await repo.undo_merge(s, record, ticket_id, caller.member_id)
        if target["source"] in IMPORT_SOURCES:
            await sla_repo.undo_start(s, into_id, _clock_start(source))
        who = await _who(s, caller)
        await _line(
            s,
            caller.workspace_id,
            ticket_id,
            f"Merge into {label(target['number'])} undone by {who}",
        )
        word = "message" if removed == 1 else "messages"
        await _line(
            s,
            caller.workspace_id,
            into_id,
            f"{label(source['number'])} taken out of this ticket by {who} · "
            f"{removed} copied {word} removed",
        )
        await audit.record(
            s,
            caller,
            Area.tickets,
            "unmerged",
            label(source["number"]),
            target_id=ticket_id,
            detail={"from": str(into_id), "messages_removed": removed},
        )
        await sla.refresh(s, ticket_ids=[ticket_id, into_id])
    return await tickets.get_ticket(sm, caller, ticket_id)


# --- Links (X2) and the Related card ---


@dataclass(frozen=True)
class Related:
    parent: Row | None
    merged_into: Row | None
    children: Sequence[Row]
    links: Sequence[Row]
    merged_from: Sequence[Row]


async def related(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Related:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await _ticket(s, ticket_id)
        vt = scope.visible_team(caller)
        lists = await repo.related(s, ticket_id, RELATED_LIMIT, vt)
        return Related(
            parent=await repo.related_one(s, ticket["parent_id"], vt),
            merged_into=await repo.related_one(s, ticket["merged_into_id"], vt),
            children=lists["children"],
            links=lists["links"],
            merged_from=lists["merged_from"],
        )


async def link(sm: Sessionmaker, caller: Caller, ticket_id: UUID, other_id: UUID) -> Related:
    """Links two tickets both ways (X2). Linking them again changes nothing."""
    require(caller, Action.change_fields)
    try:
        a, b = rules.link_pair(ticket_id, other_id)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        await scope.check(s, caller, other_id, edit=False)
        ticket = await _ticket(s, ticket_id)
        other = await repo.brief(s, other_id)
        if other is None:
            raise Invalid("The ticket to link doesn't exist.")
        if await repo.add_link(s, caller.workspace_id, a, b, caller.member_id):
            who = await _who(s, caller)
            await _line(
                s, caller.workspace_id, ticket_id, f"Linked to {label(other['number'])} by {who}"
            )
            await _line(
                s, caller.workspace_id, other_id, f"Linked to {label(ticket['number'])} by {who}"
            )
    return await related(sm, caller, ticket_id)


async def unlink(sm: Sessionmaker, caller: Caller, ticket_id: UUID, other_id: UUID) -> None:
    require(caller, Action.change_fields)
    try:
        a, b = rules.link_pair(ticket_id, other_id)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await _ticket(s, ticket_id)
        other = await repo.brief(s, other_id)
        if other is None or not await repo.remove_link(s, a, b):
            raise NotFound("These tickets aren't linked.")
        who = await _who(s, caller)
        await _line(
            s, caller.workspace_id, ticket_id, f"Unlinked from {label(other['number'])} by {who}"
        )
        await _line(
            s, caller.workspace_id, other_id, f"Unlinked from {label(ticket['number'])} by {who}"
        )


# --- Child tickets (X3) ---


async def create_child(
    sm: Sessionmaker,
    caller: Caller,
    parent_id: UUID,
    *,
    team_id: UUID,
    subject: str | None,
    note: str | None,
    assignee_id: UUID | None,
    idem: Idempotency | None = None,
) -> TicketView:
    """A ticket for another team, made from this one (md 6.7): it copies the customer,
    the type and the fields; its channel is email if the parent's is, otherwise portal.
    Rules and routing run as on any new ticket, and the parent gets a line."""
    require(caller, Action.create_ticket)
    require(caller, Action.change_fields)
    try:
        text_note = rules.clean_text(note, "note", required=False)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, parent_id, edit=True)
        parent = await _ticket(s, parent_id)
    if parent["merged_into_id"] is not None:
        raise Conflict("This ticket was merged. Make the child ticket from the one it went into.")
    title = (subject or "").strip() or str(parent["subject"])
    default_note = f"Opened from {label(parent['number'])}: {parent['subject']}"
    channel = Channel.email if parent["channel"] == Channel.email.value else Channel.portal
    new = NewTicket(
        subject=title,
        contact_email=str(parent["contact_email"]),
        contact_name=str(parent["contact_name"]),
        channel=channel,
        type_id=parent["type_id"],
        team_id=team_id,
        assignee_id=assignee_id,
        fields=dict(parent["fields"]),
        parent_id=parent_id,
        note=text_note or default_note[: rules.TEXT_MAX],
    )
    return await tickets.create_ticket(sm, caller, new, idem=idem, handoff=True)


# --- Approvals (X6) ---


async def request_approval(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    approver_id: UUID,
    what: str | None,
    amount: Decimal | None,
    currency: str | None,
) -> Row:
    """Asks a Supervisor, an Admin (or later a custom role with `approve`) to approve
    something on the ticket. Never yourself, never a light agent."""
    require(caller, Action.reply)
    try:
        value, code = rules.check_amount(amount, currency)
        text_what = rules.clean_text(what, "request", required=False)
    except ToolError as exc:
        raise _invalid(exc) from exc
    if approver_id == caller.member_id:
        raise Invalid("Ask someone else to approve it.")
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await _ticket(s, ticket_id)
        text_what = text_what or rules.default_what(value, code, ticket["fields"].get("order_id"))
        if text_what is None:
            raise Invalid("Write what needs approving.")
        approver = await _member_who_can(
            s, approver_id, Action.approve, "That person can't approve requests."
        )
        approval_id = await repo.insert_approval(
            s,
            caller.workspace_id,
            ticket_id=ticket_id,
            requester_id=caller.member_id,
            approver_id=approver_id,
            what=text_what,
            amount=value,
            currency=code,
        )
        who = await _who(s, caller)
        await _line(
            s,
            caller.workspace_id,
            ticket_id,
            f"Approval asked from {approver} by {who}: {text_what}",
        )
        await _notify(
            s,
            caller,
            approver_id,
            ticket,
            "approval",
            f"{who} asks you to approve on {label(ticket['number'])}: {text_what}",
        )
        row = await repo.get_approval(s, approval_id)
        assert row is not None
        return row


async def decide_approval(
    sm: Sessionmaker, caller: Caller, approval_id: UUID, *, decision: Decision, note: str | None
) -> Row:
    """Approve or reject (from the bell or the ticket). The named approver decides, or an
    Admin; never the person who asked. A Cevanos Governance hold (X7) is decided by anyone
    who can approve and sees its ticket, and the decision goes to Cevanos. Final."""
    require(caller, Action.approve)
    try:
        text_note = rules.clean_text(note, "note", required=False)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        approval = await repo.get_approval(s, approval_id, lock=True)
        if approval is None:
            raise NotFound("Approval request not found.")
        hold = approval["cevanos_hold_id"]
        # An AI agent's request (differentiator plan #8) is decided as a hold is: by anyone
        # who may approve and sees the ticket; the decision goes out as approval.decided.
        from_agent = approval["ai_key_id"] is not None
        if hold is not None or from_agent:
            await scope.check(s, caller, approval["ticket_id"], edit=False)
        elif approval["requester_id"] == caller.member_id:
            raise Forbidden("You can't decide your own request.")
        elif approval["approver_id"] != caller.member_id and not caller.can(Action.settings):
            raise Forbidden(f"Only {approval['approver_name']} or an Admin can decide this.")
        if approval["state"] != "pending":
            raise Conflict(
                f"This request was already {approval['state']} "
                f"by {approval['decided_by_name'] or 'someone'}."
            )
        state = "approved" if decision is Decision.approve else "rejected"
        await repo.decide(s, approval_id, state=state, note=text_note, by=caller.member_id)
        who = await _who(s, caller)
        ticket = await _ticket(s, approval["ticket_id"])
        said = f"{state.capitalize()} by {who}: {approval['what']}"
        line = said + (f" · {text_note}" if text_note else "")
        if hold is not None or from_agent:
            sent_to = " · sending it to Cevanos" if hold is not None else ""
            await _line(s, caller.workspace_id, ticket["id"], line + sent_to)
            detail = await ticket_repo.ticket_detail(s, ticket["id"])
            assert detail is not None
            extra = {"approval_id": str(approval_id), "decision": state}
            await outbox.add(s, caller.workspace_id, events.Event.approval_decided.value,
                             ticket["id"], events.payload(events.Event.approval_decided,
                                                          detail, extra))  # fmt: skip
        else:
            await _line(s, caller.workspace_id, ticket["id"], line)
            await _notify(
                s,
                caller,
                approval["requester_id"],
                ticket,
                "approval",
                f"{said} (on {label(ticket['number'])})",
            )
        row = await repo.get_approval(s, approval_id)
        assert row is not None
        return row


async def ticket_approvals(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Sequence[Row]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        await _ticket(s, ticket_id)
        return await repo.ticket_approvals(s, ticket_id)


async def waiting_approvals(sm: Sessionmaker, caller: Caller) -> Sequence[Row]:
    """The requests waiting for the caller's decision, oldest first: asked of them, and
    (with `approve`) the Cevanos Governance holds on tickets they see."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.waiting_for(
            s, caller.member_id, WAITING_LIMIT, holds=caller.can(Action.approve),
            team=scope.visible_team(caller),
        )  # fmt: skip


# --- Tasks (X8) ---


def _due(due_in: DueIn | None, due_at: datetime | None, timezone: str) -> datetime | None:
    if due_in is not None and due_at is not None:
        raise Invalid("Send due_in or due_at, not both.")
    if due_at is not None:
        if due_at.tzinfo is None:
            raise Invalid("due_at needs a time zone, e.g. 2026-11-13T09:00:00+05:30.")
        return due_at
    if due_in is not None:
        return rules.due_at(due_in, datetime.now(UTC), timezone)
    return None


async def add_task(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    text: str,
    owner_id: UUID | None,
    due_in: DueIn | None,
    due_at: datetime | None,
) -> Row:
    """A to-do on the ticket. The owner (the caller unless given) is told."""
    require(caller, Action.reply)
    try:
        body = rules.clean_text(text, "task", required=True)
    except ToolError as exc:
        raise _invalid(exc) from exc
    assert body is not None
    owner = owner_id or caller.member_id
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await _ticket(s, ticket_id)
        owner_name = await _member_who_can(s, owner, Action.reply, "That person can't own tasks.")
        when = _due(due_in, due_at, (await sla.config(s)).calendar.timezone)
        task_id = await repo.insert_task(
            s,
            caller.workspace_id,
            ticket_id=ticket_id,
            owner_id=owner,
            text_=body,
            due_at=when,
            by=caller.member_id,
        )
        who = await _who(s, caller)
        await _line(
            s, caller.workspace_id, ticket_id, f"Task for {owner_name} added by {who}: {body}"
        )
        await _notify(
            s,
            caller,
            owner,
            ticket,
            "task",
            f"{who} gave you a task on {label(ticket['number'])}: {body}",
        )
        row = await repo.get_task(s, task_id)
        assert row is not None
        return row


async def change_task(
    sm: Sessionmaker, caller: Caller, task_id: UUID, changes: Mapping[str, Any]
) -> Row:
    """Applies the keys present in `changes`: text, owner_id, due_in or due_at (None
    clears it), done. The owner, the person who added it, or someone who may assign
    others' tickets can change a task."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        task = await repo.get_task(s, task_id, lock=True)
        if task is None:
            raise NotFound("Task not found.")
        # The same team scope as every other change on the ticket (md A3).
        await scope.check(s, caller, task["ticket_id"], edit=True)
        mine = caller.member_id in (task["owner_id"], task["created_by"])
        if not mine and not caller.can(Action.assign_others):
            raise Forbidden("Only the task's owner or the person who added it can change it.")
        ticket = await _ticket(s, task["ticket_id"])
        who = await _who(s, caller)
        lines: list[str] = []
        body = str(task["text"])
        if "text" in changes:
            try:
                cleaned = rules.clean_text(changes["text"], "task", required=True)
            except ToolError as exc:
                raise _invalid(exc) from exc
            assert cleaned is not None
            body = cleaned
        owner = task["owner_id"]
        if changes.get("owner_id") not in (None, owner):
            owner = changes["owner_id"]
            name = await _member_who_can(s, owner, Action.reply, "That person can't own tasks.")
            lines.append(f"Task given to {name} by {who}: {body}")
            await _notify(
                s,
                caller,
                owner,
                ticket,
                "task",
                f"{who} gave you a task on {label(ticket['number'])}: {body}",
            )
        due = task["due_at"]
        if "due_in" in changes or "due_at" in changes:
            due_in = changes.get("due_in")
            due_at = changes.get("due_at")
            due = _due(due_in, due_at, (await sla.config(s)).calendar.timezone)
        done_at, done_by = task["done_at"], task["done_by"]
        if "done" in changes and bool(changes["done"]) != (done_at is not None):
            if changes["done"]:
                done_at, done_by = datetime.now(UTC), caller.member_id
                lines.append(f"Task done by {who}: {body}")
            else:
                done_at, done_by = None, None
                lines.append(f"Task reopened by {who}: {body}")
        await repo.update_task(
            s, task_id, text_=body, owner_id=owner, due_at=due, done_at=done_at, done_by=done_by
        )
        for line in lines:
            await _line(s, caller.workspace_id, ticket["id"], line)
        row = await repo.get_task(s, task_id)
        assert row is not None
        return row


async def ticket_tasks(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Sequence[Row]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        await _ticket(s, ticket_id)
        return await repo.ticket_tasks(s, ticket_id)


async def my_tasks(sm: Sessionmaker, caller: Caller, limit: int) -> Sequence[Row]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.open_tasks_of(s, caller.member_id, limit)


# --- Time log (X9) ---


@dataclass(frozen=True)
class TimeLog:
    entries: Sequence[Row]
    total_minutes: int
    billable_minutes: int
    running: Row | None = None  # the caller's own timer, when it runs on this ticket


TIMER_MISSING = "No timer is running on this ticket."
TIMER_ONLY_PEOPLE = "A timer belongs to a person, so an API key can't use it."


class TimerStale(Conflict):
    """409 `TimerStale`: a timer ran for more than 12 hours; send how many minutes it was."""


def _stale(timer: Row) -> TimerStale:
    minutes = rules.timer_minutes(timer["elapsed_seconds"])
    return TimerStale(
        f"Your timer on {label(timer['ticket_number'])} has been running for "
        f"{minutes // 60} hours. Say how many minutes to log.",
        details=[
            {
                "ticket_id": str(timer["ticket_id"]),
                "elapsed_minutes": str(min(minutes, rules.MINUTES_MAX)),
            },
        ],
    )


def _people_only(caller: Caller) -> None:
    if caller.api_key_id is not None:
        raise Forbidden(TIMER_ONLY_PEOPLE)


async def log_time(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    minutes: int,
    note: str | None,
    billable: bool,
) -> Row:
    require(caller, Action.reply)
    try:
        rules.check_minutes(minutes)
        text_note = rules.clean_text(note, "note", required=False)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        await _ticket(s, ticket_id)
        entry_id = await repo.insert_time(
            s,
            caller.workspace_id,
            ticket_id=ticket_id,
            member_id=caller.member_id,
            minutes=minutes,
            note=text_note,
            billable=billable,
        )
        row = await repo.get_time(s, entry_id)
        assert row is not None
        return row


async def time_log(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> TimeLog:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        await _ticket(s, ticket_id)
        total, billable = await repo.time_totals(s, ticket_id)
        # A timer belongs to a person: a key acting as its owner sees none.
        running = (
            None if caller.api_key_id is not None else await repo.get_timer(s, caller.member_id)
        )
        if running is not None and running["ticket_id"] != ticket_id:
            running = None
        return TimeLog(await repo.ticket_time(s, ticket_id), total, billable, running)


async def delete_time(sm: Sessionmaker, caller: Caller, entry_id: UUID) -> None:
    """Your own entry; an Admin can remove anyone's."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        entry = await repo.get_time(s, entry_id)
        if entry is None:
            raise NotFound("Time entry not found.")
        await scope.check(s, caller, entry["ticket_id"], edit=True)  # as logging it (md A3)
        if entry["member_id"] != caller.member_id and not caller.can(Action.settings):
            raise Forbidden("You can remove only your own time entries.")
        await repo.delete_time(s, entry_id)


async def change_time(
    sm: Sessionmaker, caller: Caller, entry_id: UUID, changes: Mapping[str, Any]
) -> Row:
    """Minutes, note or billable of your own entry; an Admin can change anyone's."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        entry = await repo.get_time(s, entry_id)
        if entry is None:
            raise NotFound("Time entry not found.")
        await scope.check(s, caller, entry["ticket_id"], edit=True)
        if entry["member_id"] != caller.member_id and not caller.can(Action.settings):
            raise Forbidden("You can change only your own time entries.")
        try:
            minutes = (
                rules.check_minutes(changes["minutes"])
                if "minutes" in changes
                else entry["minutes"]
            )
            note = (
                rules.clean_text(changes["note"], "note", required=False)
                if "note" in changes
                else entry["note"]
            )
        except ToolError as exc:
            raise _invalid(exc) from exc
        billable = bool(changes["billable"]) if "billable" in changes else entry["billable"]
        await repo.update_time(s, entry_id, minutes=minutes, note=note, billable=billable)
        row = await repo.get_time(s, entry_id)
        assert row is not None
        return row


# --- The running timer (item 24) ---


async def _stop(
    s: AsyncSession, caller: Caller, timer: Row, *, minutes: int, note: str | None, billable: bool
) -> Row:
    """Logs the timer's time as an ordinary entry and removes the timer."""
    entry_id = await repo.insert_time(
        s,
        caller.workspace_id,
        ticket_id=timer["ticket_id"],
        member_id=caller.member_id,
        minutes=minutes,
        note=note,
        billable=billable,
    )
    await repo.delete_timer(s, caller.member_id)
    row = await repo.get_time(s, entry_id)
    assert row is not None
    return row


async def start_timer(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID
) -> tuple[Row, Row | None, int | None]:
    """Starts your timer on this ticket: (running timer, entry logged for the timer it
    replaced, replaced ticket number). Starting on the ticket that already runs changes
    nothing. A forgotten timer (over 12 hours) is not logged by itself: the answer is 409
    `TimerStale` and you stop it with the real minutes."""
    _people_only(caller)
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await _ticket(s, ticket_id)
        if ticket["merged_into_id"] is not None:
            raise Conflict("This ticket was merged. Start the timer on the ticket it went into.")
        await repo.lock_timer(s, caller.member_id)
        current = await repo.get_timer(s, caller.member_id)
        stopped: Row | None = None
        if current is not None:
            if current["ticket_id"] == ticket_id:
                return current, None, None
            if rules.timer_is_stale(current["elapsed_seconds"]):
                raise _stale(current)
            stopped_ticket_number = current["ticket_number"]
            stopped = await _stop(
                s,
                caller,
                current,
                minutes=rules.timer_minutes(current["elapsed_seconds"]),
                note=None,
                billable=False,
            )
        else:
            stopped_ticket_number = None
        running = await repo.put_timer(
            s, caller.workspace_id, member_id=caller.member_id, ticket_id=ticket_id
        )
        return running, stopped, stopped_ticket_number


async def stop_timer(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    minutes: int | None,
    note: str | None,
    billable: bool,
) -> Row:
    """Stops your timer on this ticket and logs it. `minutes` replaces the clock (needed
    when the timer ran over 12 hours)."""
    _people_only(caller)
    require(caller, Action.reply)
    try:
        if minutes is not None:
            rules.check_minutes(minutes)
        text_note = rules.clean_text(note, "note", required=False)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.lock_timer(s, caller.member_id)
        timer = await repo.get_timer(s, caller.member_id)
        if timer is None or timer["ticket_id"] != ticket_id:
            # Not your timer: the usual checks, so a ticket you cannot see stays hidden.
            await scope.check(s, caller, ticket_id, edit=True)
            await _ticket(s, ticket_id)
            raise Conflict(TIMER_MISSING)
        # Your own timer can always be stopped, even when the ticket has since moved to a
        # team your role cannot edit: no access check here, or it could never be stopped.
        if minutes is None:
            if rules.timer_is_stale(timer["elapsed_seconds"]):
                raise _stale(timer)
            minutes = rules.timer_minutes(timer["elapsed_seconds"])
        return await _stop(s, caller, timer, minutes=minutes, note=text_note, billable=billable)


async def my_timer(sm: Sessionmaker, caller: Caller) -> Row | None:
    """Your running timer, on any ticket, or None. Light agents and API keys have none."""
    if caller.api_key_id is not None or not caller.can(Action.reply):
        return None
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.get_timer(s, caller.member_id)
