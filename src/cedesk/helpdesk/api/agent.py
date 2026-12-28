"""The universal AI agent interface (differentiator plan #8), contract version 1.

`/agent/...`: for an API key with access `ai_agent` only. `/tickets/{id}/proposals` and
`/proposals/{id}/...`: for the people who decide. The contract is described in
docs/developers/ai-agent-contract-v1.md."""

import hashlib
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from cedesk.helpdesk.api.deps import (
    CallerDep,
    IdempotencyKey,
    SessionmakerDep,
    idempotency,
    mark_replayed,
    within,
)
from cedesk.helpdesk.domain import agent as rules
from cedesk.helpdesk.domain.agent import AgentError, ProposalKind
from cedesk.helpdesk.domain.paging import DEFAULT_LIMIT, MAX_LIMIT
from cedesk.helpdesk.domain.tickets import Status, label
from cedesk.helpdesk.service import agent
from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.idempotency import Idempotency

router = APIRouter(tags=["ai agent"])

ContractHeader = Annotated[
    str | None,
    Header(
        alias=rules.CONTRACT_HEADER,
        description=f"Optional. The contract the agent was built for: {rules.CONTRACT}.",
    ),
]


def _contract(request: Request, response: Response, sent: str | None) -> None:
    """Refuses another contract version, counts the key's own budget, and marks the
    answer with the contract."""
    try:
        rules.check_contract(sent)
    except AgentError as exc:
        raise Invalid(str(exc)) from exc
    response.headers[rules.CONTRACT_HEADER] = rules.CONTRACT


def _budget(request: Request, key_id: UUID | None) -> None:
    if key_id is not None:
        within(request.app.state.agent_requests, str(key_id), "requests with this agent key")


def _once(key: str | None, key_id: UUID | None, scope: str, body: BaseModel) -> Idempotency | None:
    """Idempotency keys are kept per member, and an Admin may have made several agents'
    keys: each API key gets its own, so two agents never meet in one."""
    idem = idempotency(key, scope, body.model_dump_json().encode())
    if idem is not None:
        idem.key = hashlib.sha256(f"{key_id}:{idem.key}".encode()).hexdigest()
    return idem


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentTicketRow(BaseModel):
    id: UUID
    label: str
    subject: str
    status: str
    channel: str
    priority: str
    topic: str | None
    team_id: UUID | None
    team_name: str | None
    created_at: datetime
    updated_at: datetime


class AgentTicketPage(BaseModel):
    tickets: list[AgentTicketRow]
    next_cursor: str | None


@router.get(
    "/agent/tickets",
    response_model=AgentTicketPage,
    summary="Agent: the tickets of the key's teams, newest first",
)
async def agent_tickets(
    request: Request,
    response: Response,
    caller: CallerDep,
    sm: SessionmakerDep,
    contract: ContractHeader = None,
    status_: Annotated[list[Status] | None, Query(alias="status")] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> AgentTicketPage:
    _contract(request, response, contract)
    _budget(request, caller.api_key_id)
    statuses = status_ or [Status.open, Status.pending]
    page = await agent.agent_tickets(sm, caller, statuses=statuses, limit=limit, cursor=cursor)
    return AgentTicketPage(
        tickets=[
            AgentTicketRow(
                label=label(int(t["number"])),
                **{k: t[k] for k in AgentTicketRow.model_fields if k != "label"},
            )
            for t in page.tickets
        ],
        next_cursor=page.next_cursor,
    )


class AgentMessageOut(BaseModel):
    id: UUID
    kind: str = Field(description="customer, agent or ai. Private notes are never shown.")
    author_name: str | None
    body: str = Field(description="Card numbers taken out.")
    created_at: datetime


class AgentCustomerOut(BaseModel):
    name: str
    vip: bool
    organization: str | None
    customer_since: Any | None
    tickets: int
    open_tickets: int


class AgentTicketOut(AgentTicketRow):
    messages: list[AgentMessageOut] = Field(description="The latest 50, oldest first.")
    customer: AgentCustomerOut | None = Field(description="null when the customer was erased.")


@router.get(
    "/agent/tickets/{ticket_id}",
    response_model=AgentTicketOut,
    summary="Agent: one ticket's conversation and its customer card",
)
async def agent_ticket(
    ticket_id: UUID,
    request: Request,
    response: Response,
    caller: CallerDep,
    sm: SessionmakerDep,
    contract: ContractHeader = None,
) -> AgentTicketOut:
    _contract(request, response, contract)
    _budget(request, caller.api_key_id)
    found = await agent.agent_ticket(sm, caller, ticket_id)
    t = found.ticket
    card = found.customer
    return AgentTicketOut(
        label=label(int(t["number"])),
        **{k: t[k] for k in AgentTicketRow.model_fields if k not in ("label", "team_name")},
        team_name=t.get("team_name"),
        messages=[AgentMessageOut(**m) for m in found.messages],
        customer=AgentCustomerOut(**{k: card[k] for k in AgentCustomerOut.model_fields})
        if card is not None
        else None,
    )


class ProposalIn(_In):
    kind: ProposalKind
    body: dict[str, Any] = Field(
        description='reply or note: {"text": "..."}. field_change: any of priority, tags '
        "(to add), fields (custom field values), type_id."
    )


class ProposalOut(BaseModel):
    id: UUID
    ticket_id: UUID
    ticket_label: str
    key_id: UUID | None
    key_name: str | None = Field(description="The AI agent (its API key's name).")
    kind: ProposalKind
    body: dict[str, Any]
    state: str = Field(description="proposed, approved, edited_and_sent, rejected or expired.")
    reason: str | None = Field(description="Why it was rejected, when the person said.")
    decided_by_name: str | None
    decided_at: datetime | None
    created_at: datetime


def _proposal(r: Any) -> ProposalOut:
    return ProposalOut(
        ticket_label=label(int(r["ticket_number"])),
        **{k: r[k] for k in ProposalOut.model_fields if k != "ticket_label"},
    )


@router.post(
    "/agent/tickets/{ticket_id}/proposals",
    response_model=ProposalOut,
    status_code=status.HTTP_201_CREATED,
    summary="Agent: propose a reply, a note or a field change for a person to decide",
)
async def propose(
    ticket_id: UUID,
    body: ProposalIn,
    request: Request,
    response: Response,
    caller: CallerDep,
    sm: SessionmakerDep,
    contract: ContractHeader = None,
    idempotency_key: IdempotencyKey = None,
) -> ProposalOut:
    _contract(request, response, contract)
    _budget(request, caller.api_key_id)
    scope = f"POST /agent/tickets/{ticket_id}/proposals"
    idem = _once(idempotency_key, caller.api_key_id, scope, body)
    row = await agent.propose(sm, caller, ticket_id, body.kind, body.body, idem=idem)
    mark_replayed(idem, response)
    return _proposal(row)


@router.get(
    "/agent/proposals",
    response_model=list[ProposalOut],
    summary="Agent: its own proposals and their decisions, newest first (at most 100)",
)
async def agent_proposals(
    request: Request,
    response: Response,
    caller: CallerDep,
    sm: SessionmakerDep,
    contract: ContractHeader = None,
    ticket_id: UUID | None = None,
) -> list[ProposalOut]:
    _contract(request, response, contract)
    _budget(request, caller.api_key_id)
    return [_proposal(r) for r in await agent.agent_proposals(sm, caller, ticket_id)]


class ActionRequestIn(_In):
    what: Annotated[str, Field(max_length=1000)] | None = Field(
        default=None, description="What needs approving. Default: from the amount and order."
    )
    amount: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    currency: Annotated[str, Field(pattern="^[A-Z]{3}$")] | None = None


class ActionRequestOut(BaseModel):
    approval_id: UUID = Field(
        description="Decided by anyone who may approve; you get approval.decided on your webhook."
    )


@router.post(
    "/agent/tickets/{ticket_id}/action-requests",
    response_model=ActionRequestOut,
    status_code=status.HTTP_201_CREATED,
    summary="Agent: ask a person to approve an action (a refund, cancelling an order)",
)
async def request_action(
    ticket_id: UUID,
    body: ActionRequestIn,
    request: Request,
    response: Response,
    caller: CallerDep,
    sm: SessionmakerDep,
    contract: ContractHeader = None,
    idempotency_key: IdempotencyKey = None,
) -> ActionRequestOut:
    _contract(request, response, contract)
    _budget(request, caller.api_key_id)
    scope = f"POST /agent/tickets/{ticket_id}/action-requests"
    idem = _once(idempotency_key, caller.api_key_id, scope, body)
    approval_id = await agent.request_action(
        sm,
        caller,
        ticket_id,
        what=body.what,
        amount=body.amount,
        currency=body.currency,
        idem=idem,
    )
    mark_replayed(idem, response)
    return ActionRequestOut(approval_id=approval_id)


class HandoverIn(_In):
    summary: Annotated[str, Field(max_length=rules.SUMMARY_MAX * 2)]
    reason: Annotated[str, Field(max_length=rules.REASON_MAX * 2)]


@router.post(
    "/agent/tickets/{ticket_id}/handover",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Agent: hand the ticket to people, with a summary (an internal note)",
)
async def hand_over(
    ticket_id: UUID,
    body: HandoverIn,
    request: Request,
    response: Response,
    caller: CallerDep,
    sm: SessionmakerDep,
    contract: ContractHeader = None,
) -> None:
    _contract(request, response, contract)
    _budget(request, caller.api_key_id)
    await agent.hand_over(sm, caller, ticket_id, summary=body.summary, reason=body.reason)


# --- The person's side ---


@router.get(
    "/tickets/{ticket_id}/proposals",
    response_model=list[ProposalOut],
    summary="AI agents' proposals on this ticket, newest first (at most 100)",
)
async def ticket_proposals(
    ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> list[ProposalOut]:
    return [_proposal(r) for r in await agent.ticket_proposals(sm, caller, ticket_id)]


class ApproveIn(_In):
    text: Annotated[str, Field(max_length=rules.TEXT_MAX * 2)] | None = Field(
        default=None, description="A reply only: send this instead (edited_and_sent)."
    )


@router.post(
    "/proposals/{proposal_id}/approve",
    response_model=ProposalOut,
    summary="Approve a proposal: the reply or note is sent, the change applied, as you",
    responses={409: {"description": "Already decided"}},
)
async def approve(
    proposal_id: UUID, caller: CallerDep, sm: SessionmakerDep, body: ApproveIn | None = None
) -> ProposalOut:
    text = body.text if body is not None else None
    return _proposal(await agent.approve(sm, caller, proposal_id, edited_text=text))


class RejectIn(_In):
    reason: Annotated[str, Field(max_length=rules.REASON_MAX)] | None = None


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=ProposalOut,
    summary="Reject a proposal",
    responses={409: {"description": "Already decided"}},
)
async def reject(
    proposal_id: UUID, caller: CallerDep, sm: SessionmakerDep, body: RejectIn | None = None
) -> ProposalOut:
    return _proposal(
        await agent.reject(sm, caller, proposal_id, reason=body.reason if body else None)
    )
