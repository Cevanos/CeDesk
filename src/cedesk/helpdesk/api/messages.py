"""Replies and private notes on a ticket, and the signed-in member's notifications."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field, StringConstraints

from cedesk.helpdesk.api.deps import (
    CallerDep,
    IdempotencyKey,
    SessionmakerDep,
    idempotency,
    mark_replayed,
)
from cedesk.helpdesk.api.schemas import Body, Email
from cedesk.helpdesk.api.ticket_schemas import MessageOut
from cedesk.helpdesk.domain.attachments import PER_MESSAGE_MAX
from cedesk.helpdesk.domain.paging import DEFAULT_LIMIT, MAX_LIMIT
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import ai_drafts, messages, reply_bounces
from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.messages import MessageKind

router = APIRouter()

MessageText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50000)]


class MessageIn(Body):
    kind: MessageKind = Field(description="reply: to the customer. note: team only.")
    body: MessageText = Field(
        default="",
        description="Replies fill {{customer.first_name}}, {{customer.name}}, {{agent.name}}, "
        "{{fields.<key>}} and {{ticket.link}} (the customer's page for this ticket in the "
        'portal) ("—" when empty). May be empty only when sending files.',
    )
    mention_ids: list[UUID] = Field(
        default=[], max_length=20, description="Notes only: members to notify."
    )
    attachment_ids: list[UUID] = Field(
        default=[],
        max_length=PER_MESSAGE_MAX,
        description="Files to send with it: upload each to the ticket first "
        "(POST /tickets/{id}/attachments), then list their ids here. Only your own files "
        "not sent yet. With files, `body` may be empty.",
    )
    ai_draft_id: UUID | None = Field(
        default=None,
        description="Replies only: the AI draft (GET /tickets/{id}/ai-draft) this reply comes "
        'from. Sent as drafted (at most 2 % changed): labelled "Sent by AI"; changed: yours, '
        "no label. Either way the draft's outcome is recorded.",
    )


class NotificationOut(BaseModel):
    id: UUID
    kind: str
    text: str
    ticket_id: UUID | None
    ticket_label: str | None
    read_at: datetime | None
    created_at: datetime


class InboxOut(BaseModel):
    notifications: list[NotificationOut]
    unread: int
    next_cursor: str | None = Field(description="Send as `cursor` for the next page.")


class MessagePageOut(BaseModel):
    messages: list[MessageOut] = Field(description="Newest first.")
    next_cursor: str | None = Field(description="Send as `cursor` for older messages.")


Cursor = Annotated[
    str | None, Query(max_length=200, description="`next_cursor` from the previous page.")
]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


@router.post(
    "/tickets/{ticket_id}/messages",
    response_model=MessageOut,
    status_code=status.HTTP_201_CREATED,
    tags=["tickets"],
    summary="Reply to the customer or add a private note (with @mentions)",
)
async def post_message(
    ticket_id: UUID,
    body: MessageIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> MessageOut:
    scope = f"POST /tickets/{ticket_id}/messages"
    idem = idempotency(idempotency_key, scope, body.model_dump_json().encode())
    if body.ai_draft_id is not None:
        if body.kind is not MessageKind.reply:
            raise Invalid("`ai_draft_id` goes with a reply.")
        row = await ai_drafts.send(
            sm, caller, ticket_id, body.ai_draft_id, body=body.body,
            mention_ids=body.mention_ids, attachment_ids=body.attachment_ids, idem=idem,
        )  # fmt: skip
        mark_replayed(idem, response)
        return MessageOut.model_validate(dict(row))
    row = await messages.post_message(
        sm,
        caller,
        ticket_id,
        kind=body.kind,
        body=body.body,
        mention_ids=body.mention_ids,
        attachment_ids=body.attachment_ids,
        idem=idem,
    )
    mark_replayed(idem, response)
    return MessageOut.model_validate(dict(row))


@router.get(
    "/tickets/{ticket_id}/messages",
    response_model=MessagePageOut,
    tags=["tickets"],
    summary="A ticket's messages, newest first (to load older ones)",
)
async def list_messages(
    ticket_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> MessagePageOut:
    page = await messages.ticket_messages(sm, caller, ticket_id, cursor=cursor, limit=limit)
    return MessagePageOut(
        messages=[MessageOut.model_validate(dict(m)) for m in page.messages],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/notifications",
    response_model=InboxOut,
    tags=["notifications"],
    summary="Your notifications, newest first",
)
async def list_notifications(
    caller: CallerDep,
    sm: SessionmakerDep,
    unread: bool = False,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> InboxOut:
    box = await messages.inbox(sm, caller, unread_only=unread, cursor=cursor, limit=limit)
    return InboxOut(
        notifications=[
            NotificationOut.model_validate(
                {
                    **dict(n),
                    "ticket_label": label(n["ticket_number"]) if n["ticket_number"] else None,
                }
            )
            for n in box.notifications
        ],
        unread=box.unread,
        next_cursor=box.next_cursor,
    )


@router.post(
    "/notifications/read-all",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["notifications"],
    summary="Mark all your notifications read",
)
async def read_all(caller: CallerDep, sm: SessionmakerDep) -> None:
    await messages.mark_all_read(sm, caller)


@router.post(
    "/notifications/{notification_id}/read",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["notifications"],
    summary="Mark one notification read",
)
async def read_one(notification_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await messages.mark_read(sm, caller, notification_id)


# Bounced replies (whitespace batch 3, PDF item 13)


class ResendIn(Body):
    to: Email | None = Field(
        default=None,
        description="A corrected address, in place of the one that bounced (or the first To "
        "address of a failed reply). The customer's saved email is not changed.",
    )


class ResendOut(BaseModel):
    to: list[str] = Field(
        description="Who it is being sent to: after a bounce, only the address that bounced "
        "(or the corrected one); after a failure, everyone it was for."
    )


@router.post(
    "/tickets/{ticket_id}/messages/{message_id}/resend",
    response_model=ResendOut,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["tickets"],
    summary="Send a bounced or failed reply again",
    description="A copy of the email as it was sent, with a new Message-ID. After a bounce "
    "it goes only to the address that bounced, or `to` in its place: the others on the "
    "reply have it already. After a failure (never sent) it goes to everyone it was for, "
    "with `to` in place of the first To address. Needs the reply right and edit access to "
    "the ticket. A line on the ticket says who sent it again, and to whom.",
    responses={
        404: {"description": "No such reply on this ticket"},
        409: {"description": "The reply didn't bounce or fail"},
    },
)
async def resend_reply(
    ticket_id: UUID, message_id: UUID, caller: CallerDep, sm: SessionmakerDep,
    body: ResendIn | None = None,
) -> ResendOut:  # fmt: skip
    to = await reply_bounces.resend(sm, caller, ticket_id, message_id, body.to if body else None)
    return ResendOut(to=to)
