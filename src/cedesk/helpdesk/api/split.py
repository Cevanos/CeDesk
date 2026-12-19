"""Split a ticket (whitespace item 18)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field, StringConstraints

from cedesk.helpdesk.api.deps import (
    CallerDep,
    IdempotencyKey,
    SessionmakerDep,
    idempotency,
    mark_replayed,
)
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain.split import MAX_MESSAGES, SUBJECT_MAX
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import split as split_service

router = APIRouter()

Subject = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SUBJECT_MAX)
]


class SplitIn(Body):
    message_ids: list[UUID] = Field(
        min_length=1,
        max_length=MAX_MESSAGES,
        description="The messages to move: customer messages, replies or notes of this ticket "
        "(not system lines). At least one is from the customer, and the ticket keeps at "
        "least one customer message.",
    )
    subject: Subject | None = Field(
        default=None, description="The new ticket's subject. Default: 'Split from T-n: ...'."
    )
    assignee_id: UUID | None = Field(
        default=None,
        description="Who gets the new ticket; send null to have it routed. Left out: the "
        "source's assignee, when you may give it to them, else it is routed.",
    )


class SplitOut(BaseModel):
    ticket_id: UUID
    label: str = Field(description="The new ticket's number, such as T-1043.")
    moved: int = Field(description="How many messages moved.")


@router.post(
    "/tickets/{ticket_id}/split",
    response_model=SplitOut,
    status_code=status.HTTP_201_CREATED,
    tags=["ticket tools"],
    summary="Split a ticket: move chosen messages to a new ticket",
    description=(
        "The messages move (they keep their ids, times and files), so a customer replying to "
        "a moved email lands on the new ticket. The new ticket has the same customer, channel, "
        "priority, type, team, fields and tags; its SLA clock starts at the earliest moved "
        "message (not for imported history, which gives no SLA); "
        "its 'ticket created' rules do not run and it does not count toward the "
        "plan's tickets a month. The two tickets are linked and each gets a line. The customer "
        "is not told. Not for live chats, demo tickets, merged tickets or erased customers "
        "(409). Needs the reply, change-fields and create-ticket rights."
    ),
    responses={409: {"description": "This ticket can't be split"}},
)
async def split_ticket(
    ticket_id: UUID,
    body: SplitIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> SplitOut:
    scope = f"POST /tickets/{ticket_id}/split"
    idem = idempotency(idempotency_key, scope, body.model_dump_json().encode())
    result = await split_service.split(
        sm,
        caller,
        ticket_id,
        message_ids=body.message_ids,
        subject=body.subject,
        assignee_id=body.assignee_id,
        keep_assignee="assignee_id" not in body.model_fields_set,
        idem=idem,
    )
    mark_replayed(idem, response)
    return SplitOut(ticket_id=result.ticket_id, label=label(result.number), moved=result.moved)
