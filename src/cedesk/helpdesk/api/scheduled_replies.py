"""Replies that agents schedule for a ticket and send later."""

from datetime import datetime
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
from cedesk.helpdesk.domain.attachments import PER_MESSAGE_MAX
from cedesk.helpdesk.domain.scheduled_replies import ReplyStatus
from cedesk.helpdesk.service import scheduled_replies

router = APIRouter()

MessageText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50000)]
TIMING = "Sends happen within about a minute of `send_at`."
CONFLICT = "A 409 means the reply was already sent, cancelled, failed or changed."


class ScheduledReplyIn(Body):
    body: MessageText = Field(
        default="",
        description="Reply text. May be empty only when files are included. Supports "
        "{{customer.first_name}}, {{customer.name}}, {{agent.name}}, {{fields.<key>}} and "
        "{{ticket.link}}.",
    )
    send_at: datetime
    hold_if_replied: bool = False
    attachment_ids: list[UUID] = Field(
        default=[],
        max_length=PER_MESSAGE_MAX,
        description="Files already uploaded to this ticket by the author and not yet sent.",
    )


class ScheduledReplyPatch(Body):
    body: MessageText | None = None
    send_at: datetime | None = None
    hold_if_replied: bool | None = None


class ScheduledReplyOut(BaseModel):
    id: UUID
    ticket_id: UUID
    author_id: UUID
    author_name: str
    body: str
    attachment_ids: list[UUID]
    send_at: datetime
    hold_if_replied: bool
    status: ReplyStatus
    reason: str | None


class ScheduledReplyListOut(BaseModel):
    items: list[ScheduledReplyOut] = Field(description="Soonest first.")


@router.post(
    "/tickets/{ticket_id}/messages/scheduled",
    response_model=ScheduledReplyOut,
    status_code=status.HTTP_201_CREATED,
    tags=["scheduled replies"],
    summary="Schedule a reply to the customer",
    description=f"{TIMING} {CONFLICT}",
    responses={409: {"description": "A file is reserved by another scheduled reply"}},
)
async def create_scheduled_reply(
    ticket_id: UUID,
    body: ScheduledReplyIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> ScheduledReplyOut:
    scope = f"POST /tickets/{ticket_id}/messages/scheduled"
    idem = idempotency(idempotency_key, scope, body.model_dump_json().encode())
    row = await scheduled_replies.create(
        sm,
        caller,
        ticket_id,
        body=body.body,
        send_at=body.send_at,
        hold_if_replied=body.hold_if_replied,
        attachment_ids=body.attachment_ids,
        idem=idem,
    )
    mark_replayed(idem, response)
    return ScheduledReplyOut.model_validate(dict(row))


@router.get(
    "/tickets/{ticket_id}/messages/scheduled",
    response_model=ScheduledReplyListOut,
    tags=["scheduled replies"],
    summary="List active scheduled replies on a ticket",
    description=f"Scheduled and returned replies, soonest first. {TIMING} {CONFLICT}",
)
async def list_scheduled_replies(
    ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> ScheduledReplyListOut:
    rows = await scheduled_replies.list_for_ticket(sm, caller, ticket_id)
    return ScheduledReplyListOut(
        items=[ScheduledReplyOut.model_validate(dict(row)) for row in rows]
    )


@router.patch(
    "/tickets/{ticket_id}/messages/scheduled/{scheduled_id}",
    response_model=ScheduledReplyOut,
    tags=["scheduled replies"],
    summary="Edit or reschedule a scheduled reply",
    description=f"Editing resets its customer-reply baseline. {TIMING} {CONFLICT}",
    responses={409: {"description": "The reply is no longer active"}},
)
async def edit_scheduled_reply(
    ticket_id: UUID,
    scheduled_id: UUID,
    body: ScheduledReplyPatch,
    caller: CallerDep,
    sm: SessionmakerDep,
) -> ScheduledReplyOut:
    row = await scheduled_replies.edit(
        sm,
        caller,
        ticket_id,
        scheduled_id,
        body=body.body,
        send_at=body.send_at,
        hold_if_replied=body.hold_if_replied,
    )
    return ScheduledReplyOut.model_validate(dict(row))


@router.delete(
    "/tickets/{ticket_id}/messages/scheduled/{scheduled_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["scheduled replies"],
    summary="Cancel a scheduled reply",
    description=f"Cancels a scheduled or returned reply. {TIMING} {CONFLICT}",
    responses={409: {"description": "The reply is no longer active"}},
)
async def cancel_scheduled_reply(
    ticket_id: UUID, scheduled_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> None:
    await scheduled_replies.cancel(sm, caller, ticket_id, scheduled_id)


@router.post(
    "/tickets/{ticket_id}/messages/scheduled/{scheduled_id}/send-now",
    response_model=ScheduledReplyOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["scheduled replies"],
    summary="Send a scheduled reply now",
    description=f"Runs the same checks and send transaction as the worker. {TIMING} {CONFLICT}",
    responses={409: {"description": "The reply is no longer scheduled"}},
)
async def send_scheduled_reply_now(
    ticket_id: UUID, scheduled_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> ScheduledReplyOut:
    row = await scheduled_replies.send_now(sm, caller, ticket_id, scheduled_id)
    return ScheduledReplyOut.model_validate(dict(row))
