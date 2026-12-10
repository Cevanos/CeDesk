"""A ticket's context card (differentiator plan #2, the smart agent workspace): one call
for the side panel."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import context

router = APIRouter(tags=["tickets"])


class ContextCustomerOut(BaseModel):
    name: str
    email: str
    vip: bool
    organization: str | None
    customer_since: datetime | None
    tickets: int = Field(description="All their tickets.")
    csat_average: Decimal | None = Field(description="Their average rating; null: none yet.")


class ContextTicketOut(BaseModel):
    id: UUID
    label: str
    subject: str
    status: str
    channel: str
    updated_at: datetime
    waiting_since: datetime | None


class ContextIncidentOut(BaseModel):
    id: UUID
    label: str


class ContextOut(BaseModel):
    ticket_id: UUID
    waiting_since: datetime | None = Field(
        description="Since when the customer waits for us; null: they don't."
    )
    customer: ContextCustomerOut | None = Field(description="null: the customer was erased.")
    other_open_tickets: list[ContextTicketOut] = Field(
        description="The customer's other unresolved tickets, latest change first (5 at most)."
    )
    open_tasks: int
    overdue_tasks: int
    waiting_approvals: int
    ai_proposals: int
    open_children: int
    incident: ContextIncidentOut | None
    possible_duplicates: int
    needs: list[str] = Field(
        description="What still holds the ticket, most pressing first, as sentences."
    )


@router.get(
    "/tickets/{ticket_id}/context",
    response_model=ContextOut,
    summary="The side panel: the customer, their other tickets, and what holds this one",
)
async def ticket_context(ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> ContextOut:
    found = await context.context(sm, caller, ticket_id)
    h = found.holds
    return ContextOut(
        ticket_id=found.ticket_id,
        waiting_since=found.waiting_since,
        customer=ContextCustomerOut(**found.customer) if found.customer else None,
        other_open_tickets=[
            ContextTicketOut(
                label=label(int(t["number"])),
                **{k: t[k] for k in ("id", "subject", "status", "channel", "updated_at",
                                     "waiting_since")},
            )
            for t in found.other_open
        ],
        open_tasks=int(h["open_tasks"]),
        overdue_tasks=int(h["overdue_tasks"]),
        waiting_approvals=int(h["waiting_approvals"]),
        ai_proposals=int(h["ai_proposals"]),
        open_children=int(h["open_children"]),
        incident=ContextIncidentOut(id=h["incident_id"], label=f"INC-{h['incident_number']}")
        if h["incident_id"] is not None else None,
        possible_duplicates=found.possible_duplicates,
        needs=found.needs,
    )  # fmt: skip
