"""Share a portal ticket with colleagues (whitespace item 21).

The customer who opened a ticket lets other people read it, or read and reply, in the
portal. Each person signs in with the emailed code. Agents see who has access and can
remove anyone.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, CustomerDep, SessionmakerDep, fallback_sender
from cedesk.helpdesk.api.schemas import Body, Email
from cedesk.helpdesk.domain.ticket_share import MAX_ACTIVE, Role
from cedesk.helpdesk.service import ticket_share
from cedesk.helpdesk.service.ticket_share import Share
from cedesk.settings import Settings

router = APIRouter()


class TicketShareIn(Body):
    email: Email
    role: Role = Field(
        default="view",
        description="view: read the ticket. reply: read and reply. Inviting the same address "
        "again changes the role.",
    )


class TicketShareOut(BaseModel):
    id: UUID
    email: str
    role: Role
    created_at: datetime


def _out(share: Share) -> TicketShareOut:
    return TicketShareOut(
        id=share.id,
        email=share.email,
        role=share.role,
        created_at=share.created_at,
    )


@router.post(
    "/portal/tickets/{ticket_id}/shares",
    response_model=TicketShareOut,
    status_code=status.HTTP_201_CREATED,
    tags=["portal"],
    summary="Share my ticket with a colleague (customer)",
    description="Only the person who opened the ticket. The colleague gets an email that says "
    "a ticket was shared with them (nothing you typed) and signs in with a code. The "
    "address must be one the portal allows. A person who is already invited only gets the "
    f"new role. At most {MAX_ACTIVE} people per ticket. Emails already delivered can't be "
    "recalled when access is removed later.",
    responses={
        403: {"description": "A colleague can't share the ticket on"},
        404: {"description": "Not found, or not this customer's"},
        409: {"description": "Demo or merged ticket, erased customer, or 20 people already"},
        422: {"description": "Not an email, own address, or a domain the portal doesn't allow"},
        429: {"description": "Too many tickets shared; see Retry-After"},
    },
)
async def share(
    ticket_id: UUID,
    body: TicketShareIn,
    request: Request,
    customer: CustomerDep,
    sm: SessionmakerDep,
) -> TicketShareOut:
    settings: Settings = request.app.state.settings
    found = await ticket_share.invite(
        sm,
        customer,
        ticket_id,
        email=body.email,
        role=body.role,
        base_url=settings.portal_url or settings.app_url,
        fallback=fallback_sender(settings),
    )
    return _out(found)


@router.get(
    "/portal/tickets/{ticket_id}/shares",
    response_model=list[TicketShareOut],
    tags=["portal"],
    summary="Who can open my ticket (customer)",
    description="The customer who opened it sees everyone it is shared with. Anyone else it "
    "is shared with sees only themself.",
    responses={404: {"description": "Not found, or not shared with this customer"}},
)
async def people(
    ticket_id: UUID, customer: CustomerDep, sm: SessionmakerDep
) -> list[TicketShareOut]:
    return [_out(p) for p in await ticket_share.people(sm, customer, ticket_id)]


@router.delete(
    "/portal/tickets/{ticket_id}/shares/{share_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["portal"],
    summary="Remove someone's access, or leave a shared ticket (customer)",
    description="The customer who opened the ticket removes anyone; a colleague removes "
    "themself. It takes effect on their next request.",
    responses={
        403: {"description": "A colleague can only remove themself"},
        404: {"description": "Not found"},
    },
)
async def remove(
    ticket_id: UUID, share_id: UUID, customer: CustomerDep, sm: SessionmakerDep
) -> Response:
    await ticket_share.leave_or_remove(sm, customer, ticket_id, share_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/tickets/{ticket_id}/shares",
    response_model=list[TicketShareOut],
    tags=["tickets"],
    summary="Who the customer shared this ticket with",
    responses={404: {"description": "No such ticket, or another team's"}},
)
async def agent_people(
    ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> list[TicketShareOut]:
    return [_out(p) for p in await ticket_share.for_agent(sm, caller, ticket_id)]


@router.delete(
    "/tickets/{ticket_id}/shares/{share_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["tickets"],
    summary="Remove someone's access to this ticket",
    description="It takes effect on their next request. Emails already delivered can't be "
    "recalled.",
    responses={404: {"description": "No such ticket or person"}},
)
async def agent_remove(
    ticket_id: UUID, share_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> Response:
    await ticket_share.agent_revoke(sm, caller, ticket_id, share_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
