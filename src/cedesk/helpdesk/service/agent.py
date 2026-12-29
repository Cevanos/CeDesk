"""The universal AI agent interface (differentiator plan #8), contract 1; the rules are
in domain/agent.py, the contract for developers in docs/developers/ai-agent-contract-v1.md.

The agent side (an `ai_agent` API key; anything else gets 403):
- `agent_tickets`, `agent_ticket`: the tickets of the key's teams and one ticket's
  conversation (no private notes, no system lines, card numbers taken out) with a short
  customer card (no email, phone or attributes).
- `propose`: a reply, a note or a field change, for a person to decide.
- `request_action`: an approval request (a refund...), decided by anyone who may approve.
- `hand_over`: an internal note with the agent's summary, and the ticket back to its
  team's queue (unassigned).
Every agent call is audited (area `ai_agent`) with the key's id: ids only, never text.

The person's side: `ticket_proposals`, `approve` (sent or applied the normal way, as the
person; a reply may be edited first), `reject`. Each decision writes `proposal.decided`.
The worker expires proposals nobody decided in 24 hours (`expire_everywhere`).

The Cevanos AI flow and its credits are untouched: this needs no Cevanos connection.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import agent as rules
from cedesk.helpdesk.domain import events, paging
from cedesk.helpdesk.domain import ticket_tools as tool_rules
from cedesk.helpdesk.domain.agent import AgentError, ProposalKind, State
from cedesk.helpdesk.domain.ai_triage_signals import outbound, secrets_in
from cedesk.helpdesk.domain.api_keys import KeyAccess
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.ticket_tools import ToolError
from cedesk.helpdesk.domain.tickets import Status, label
from cedesk.helpdesk.repo import agent as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import outbox
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.repo.agent import Row
from cedesk.helpdesk.service import audit, messages, scope, tickets
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency, begin, remember
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.messages import MessageKind

NOT_AN_AGENT = "Only an AI agent key (access ai_agent) can use the agent routes."
TICKET_NOT_FOUND = "Ticket not found."
PROPOSAL_NOT_FOUND = "Proposal not found."
CURSOR_KIND = "agent_ticket"
LIST_LIMIT = 100
EXPIRE_BATCH = 500


def _invalid(exc: AgentError | ToolError) -> Invalid:
    return Invalid(str(exc))


def _agent(caller: Caller) -> UUID:
    if caller.api_key_id is None or caller.api_key_access != KeyAccess.ai_agent.value:
        raise Forbidden(NOT_AN_AGENT)
    return caller.api_key_id


async def _audit(
    s: AsyncSession,
    caller: Caller,
    action: str,
    target: str,
    ticket_id: UUID | None,
    detail: Mapping[str, Any] | None = None,
) -> None:
    await audit.record(
        s,
        caller,
        Area.ai_agent,
        action,
        target,
        target_id=ticket_id,
        detail={"key_id": str(caller.api_key_id), **(detail or {})},
    )


async def _agent_ticket(s: AsyncSession, caller: Caller, ticket_id: UUID) -> Row:
    """The ticket, when it is in the key's teams (another team's answers 404)."""
    detail = await ticket_repo.ticket_detail(s, ticket_id)
    if detail is None or detail["source"] == "demo":
        raise NotFound(TICKET_NOT_FOUND)
    assert caller.api_key_id is not None
    if not rules.in_scope(await repo.key_teams(s, caller.api_key_id), detail["team_id"]):
        raise NotFound(TICKET_NOT_FOUND)
    await scope.check(s, caller, ticket_id, edit=False)
    return detail


# --- The agent's side ---


@dataclass(frozen=True)
class TicketPage:
    tickets: Sequence[Mapping[str, Any]]
    next_cursor: str | None


async def agent_tickets(
    sm: Sessionmaker,
    caller: Caller,
    *,
    statuses: Sequence[Status],
    limit: int = paging.DEFAULT_LIMIT,
    cursor: str | None = None,
) -> TicketPage:
    key_id = _agent(caller)
    before: tuple[datetime, UUID] | None = None
    if cursor:
        try:
            before = paging.decode_time(cursor, CURSOR_KIND)
        except paging.CursorError as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        teams = await repo.key_teams(s, key_id)
        rows = list(
            await repo.tickets(
                s,
                teams=teams,
                statuses=[x.value for x in statuses],
                limit=limit,
                before=before,
            )
        )
        more = len(rows) > limit
        rows = rows[:limit]
        await _audit(s, caller, "listed", f"{len(rows)} tickets", None, {"count": len(rows)})
    nxt = paging.encode_time(CURSOR_KIND, rows[-1]["created_at"], rows[-1]["id"]) if more else None
    return TicketPage([_scrubbed(r) for r in rows], nxt)


def _scrubbed(ticket: Row, secrets: Sequence[tuple[str, str]] = ()) -> dict[str, Any]:
    return {**ticket, "subject": outbound(str(ticket["subject"] or ""), secrets)}


@dataclass(frozen=True)
class AgentTicket:
    ticket: Mapping[str, Any]
    messages: list[dict[str, Any]]  # oldest first, sensitive values taken out
    customer: Row | None


async def agent_ticket(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> AgentTicket:
    _agent(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        detail = await _agent_ticket(s, caller, ticket_id)
        rows = await repo.conversation(s, ticket_id, rules.MESSAGES_SHOWN)
        card = await repo.customer_card(s, detail["contact_id"])
        await _audit(s, caller, "read", label(int(detail["number"])), ticket_id)
    erased = card is not None and card["erased_at"] is not None
    # In a thread: long messages take a while to read, and the server answers others meanwhile.
    ticket, lines = await asyncio.to_thread(_without_secrets, detail, rows)
    return AgentTicket(ticket, lines, None if erased else card)


def _without_secrets(
    detail: Row, rows: Sequence[Row]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The ticket and its messages (`rows` newest first), oldest first, sensitive values out."""
    secrets = secrets_in([str(detail["subject"] or ""), *(str(m["body"] or "") for m in rows)])
    lines = [
        {
            "id": m["id"],
            "kind": m["kind"],
            "author_name": m["author_name"],
            "body": outbound(str(m["body"] or ""), secrets),
            "created_at": m["created_at"],
        }
        for m in reversed(rows)
    ]
    return _scrubbed(detail, secrets), lines


async def propose(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    kind: ProposalKind,
    body: Mapping[str, Any],
    *,
    idem: Idempotency | None = None,
) -> Row:
    key_id = _agent(caller)
    try:
        found = rules.proposal(kind, body)
    except AgentError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        detail = await _agent_ticket(s, caller, ticket_id)
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            again = await repo.get_proposal(s, earlier)
            if again is None:
                raise NotFound(PROPOSAL_NOT_FOUND)
            return again
        if detail["merged_into_id"] is not None:
            raise Conflict("This ticket was merged. Propose on the ticket it went into.")
        proposal_id = await repo.insert_proposal(
            s,
            caller.workspace_id,
            ticket_id=ticket_id,
            key_id=key_id,
            kind=kind.value,
            body=found.body,
        )
        await remember(s, caller, idem, proposal_id)
        await _audit(
            s,
            caller,
            "proposed",
            label(int(detail["number"])),
            ticket_id,
            {"proposal_id": str(proposal_id), "kind": kind.value},
        )
        row = await repo.get_proposal(s, proposal_id)
    assert row is not None
    return row


async def agent_proposals(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID | None
) -> Sequence[Row]:
    """The key's own proposals, newest first."""
    key_id = _agent(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        if ticket_id is not None:
            await _agent_ticket(s, caller, ticket_id)
        return await repo.key_proposals(s, key_id, ticket_id, LIST_LIMIT)


async def request_action(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    what: str | None,
    amount: Decimal | None,
    currency: str | None,
    idem: Idempotency | None = None,
) -> UUID:
    """An approval request nobody in particular is asked: anyone who may approve and
    sees the ticket decides (as a Cevanos hold)."""
    key_id = _agent(caller)
    try:
        value, code = tool_rules.check_amount(amount, currency)
        text_what = tool_rules.clean_text(what, "request", required=False)
    except ToolError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        detail = await _agent_ticket(s, caller, ticket_id)
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            return earlier
        text_what = text_what or tool_rules.default_what(
            value, code, detail["fields"].get("order_id")
        )
        if text_what is None:
            raise Invalid("Write what needs approving.")
        approval_id = await repo.insert_ai_request(
            s,
            caller.workspace_id,
            ticket_id=ticket_id,
            key_id=key_id,
            what=text_what,
            amount=value,
            currency=code,
        )
        await remember(s, caller, idem, approval_id)
        await _line(s, caller, ticket_id, f"Approval asked by {caller.api_key_name}: {text_what}")
        await _audit(
            s,
            caller,
            "approval_requested",
            label(int(detail["number"])),
            ticket_id,
            {"approval_id": str(approval_id)},
        )
    return approval_id


async def _line(s: AsyncSession, caller: Caller, ticket_id: UUID, body: str) -> None:
    await ticket_repo.insert_message(
        s,
        workspace_id=caller.workspace_id,
        ticket_id=ticket_id,
        kind="system",
        body=body[:50_000],
        author_member_id=None,
        author_name=None,
    )


async def hand_over(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID, *, summary: str, reason: str
) -> None:
    """An internal note with the summary and reason, then the ticket unassigned to wait
    in its team's queue (routing doesn't pick anyone: a person takes it)."""
    _agent(caller)
    try:
        text_summary = rules.clean_text(summary, "summary", rules.SUMMARY_MAX)
        text_reason = rules.clean_text(reason, "reason", rules.REASON_MAX)
    except AgentError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        detail = await _agent_ticket(s, caller, ticket_id)
        if detail["status"] == Status.resolved.value:
            raise Conflict("This ticket is resolved. Nothing to hand over.")
        await ticket_repo.lock_ticket(s, ticket_id)
        locked = await ticket_repo.ticket_detail(s, ticket_id)
        assert locked is not None
        body = f"Handed over by {caller.api_key_name}: {text_reason}\n\n{text_summary}"
        await messages.add_message(
            s, caller, locked, kind=MessageKind.note, body=body, who=caller.acting("AI agent")
        )
        await _audit(s, caller, "handed_over", label(int(detail["number"])), ticket_id)
    if detail["assignee_id"] is not None:
        await tickets.change_ticket(sm, caller, ticket_id, {"assignee_id": None})


# --- The person's side ---


async def ticket_proposals(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Sequence[Row]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        if await ticket_repo.ticket_detail(s, ticket_id) is None:
            raise NotFound(TICKET_NOT_FOUND)
        return await repo.ticket_proposals(s, ticket_id, LIST_LIMIT)


def _needs(kind: str) -> Action:
    return {
        ProposalKind.reply.value: Action.reply,
        ProposalKind.note.value: Action.private_note,
        ProposalKind.field_change.value: Action.change_fields,
    }[kind]


async def _decided_event(s: AsyncSession, caller: Caller, row: Row) -> None:
    detail = await ticket_repo.ticket_detail(s, row["ticket_id"])
    assert detail is not None
    extra = {
        "proposal": {
            "id": str(row["id"]),
            "kind": row["kind"],
            "state": row["state"],
            "key_id": str(row["key_id"]) if row["key_id"] else None,
        }
    }
    await outbox.add(
        s,
        caller.workspace_id,
        events.Event.proposal_decided.value,
        row["ticket_id"],
        events.payload(events.Event.proposal_decided, detail, extra),
    )


async def approve(
    sm: Sessionmaker, caller: Caller, proposal_id: UUID, *, edited_text: str | None
) -> Row:
    """Once: a second approve (or one after a reject) is a 409, and nothing is sent twice.
    A reply or note goes out in the same transaction as the decision. A field change is
    applied right after, through the normal change; if that is refused, the proposal is
    put back to `proposed` and the refusal is the answer."""
    if caller.api_key_id is not None:
        raise Forbidden("A person decides proposals, not an API key.")
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get_proposal(s, proposal_id, lock=True)
        if row is None:
            raise NotFound(PROPOSAL_NOT_FOUND)
        require(caller, _needs(str(row["kind"])))
        await scope.check(s, caller, row["ticket_id"], edit=True)
        if row["state"] != State.proposed.value:
            raise Conflict(f"This proposal was already {row['state'].replace('_', ' ')}.")
        try:
            state = rules.decided_state(str(row["kind"]), edited_text is not None)
            text = (
                rules.clean_text(edited_text, "reply")
                if edited_text is not None
                else row["body"].get("text")
            )
        except AgentError as exc:
            raise _invalid(exc) from exc
        body = dict(row["body"]) | ({"text": text} if edited_text is not None else {})
        await repo.decide(
            s, proposal_id, state=state.value, by=caller.member_id, reason=None, body=body
        )
        if row["kind"] in (ProposalKind.reply.value, ProposalKind.note.value):
            await ticket_repo.lock_ticket(s, row["ticket_id"])
            detail = await ticket_repo.ticket_detail(s, row["ticket_id"])
            assert detail is not None
            me = await ticket_repo.member_brief(s, caller.member_id)
            who = str(me["name"]) if me else "someone"
            is_reply = row["kind"] == ProposalKind.reply.value
            kind = MessageKind.reply if is_reply else MessageKind.note
            await messages.add_message(s, caller, detail, kind=kind, body=str(text), who=who)
        decided = await repo.get_proposal(s, proposal_id)
        assert decided is not None
        if row["kind"] != ProposalKind.field_change.value:
            await _decided_event(s, caller, decided)
    if row["kind"] == ProposalKind.field_change.value:
        try:
            await tickets.change_ticket(sm, caller, row["ticket_id"], rules.changes(row["body"]))
        except Exception:
            async with workspace_session(sm, caller.workspace_id) as s:
                await repo.undo_decision(s, proposal_id)
            raise
        async with workspace_session(sm, caller.workspace_id) as s:
            decided = await repo.get_proposal(s, proposal_id)
            assert decided is not None
            await _decided_event(s, caller, decided)
    return decided


async def reject(sm: Sessionmaker, caller: Caller, proposal_id: UUID, *, reason: str | None) -> Row:
    if caller.api_key_id is not None:
        raise Forbidden("A person decides proposals, not an API key.")
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get_proposal(s, proposal_id, lock=True)
        if row is None:
            raise NotFound(PROPOSAL_NOT_FOUND)
        require(caller, _needs(str(row["kind"])))
        await scope.check(s, caller, row["ticket_id"], edit=True)
        if row["state"] != State.proposed.value:
            raise Conflict(f"This proposal was already {row['state'].replace('_', ' ')}.")
        why = (reason or "").strip()[: rules.REASON_MAX] or None
        await repo.decide(
            s, proposal_id, state=State.rejected.value, by=caller.member_id, reason=why
        )
        decided = await repo.get_proposal(s, proposal_id)
        assert decided is not None
        await _decided_event(s, caller, decided)
        return decided


# --- The worker ---


async def expire_workspace(
    sm: Sessionmaker, workspace_id: UUID, now: datetime | None = None
) -> int:
    now = now or datetime.now(UTC)
    async with workspace_session(sm, workspace_id) as s:
        gone = await repo.expire_due(s, now - rules.EXPIRES_AFTER, EXPIRE_BATCH)
        for row in gone:
            decided = await repo.get_proposal(s, row["id"])
            assert decided is not None
            detail = await ticket_repo.ticket_detail(s, row["ticket_id"])
            assert detail is not None
            extra = {
                "proposal": {
                    "id": str(row["id"]),
                    "kind": row["kind"],
                    "state": State.expired.value,
                    "key_id": str(row["key_id"]) if row["key_id"] else None,
                }
            }
            await outbox.add(
                s,
                workspace_id,
                events.Event.proposal_decided.value,
                row["ticket_id"],
                events.payload(events.Event.proposal_decided, detail, extra),
            )
        return len(gone)


async def expire_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    return sum([await expire_workspace(sm, ws, now) for ws in workspace_ids])
