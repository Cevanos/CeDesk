"""Cevanos widget chats after a ticket is resolved: the workspace's setting."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field, StringConstraints

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain import resolved_chats as rules
from cedesk.helpdesk.service import resolved_chats

router = APIRouter(prefix="/resolved-chats", tags=["resolved-chats"])

Message = Annotated[str, StringConstraints(max_length=rules.MESSAGE_MAX)]


class ResolvedChatsOut(BaseModel):
    end_after_days: int | None = Field(description="Days after resolving; null: never.")
    message_on: bool
    message: str | None = Field(description="The Admin's own text; null: `default_message`.")
    default_message: str
    updated_at: datetime | None
    updated_by_name: str | None


class ResolvedChatsIn(Body):
    end_after_days: int | None = Field(
        ge=0,
        le=rules.MAX_DAYS,
        description="0: the chat ends within minutes of resolving. null: never.",
    )
    message_on: bool
    message: Message | None = None


DESCRIPTION = (
    "Widget chats handed over to the built-in help desk. After a ticket is resolved the chat "
    "stays open for `end_after_days`: a customer message that needs something reopens the "
    "ticket, a thank-you does not. Then the chat ends and the next message starts a new "
    "conversation. With `message_on`, resolving one ticket by hand also sends a message into "
    "its chat."
)


def _out(setting: rules.Setting) -> ResolvedChatsOut:
    return ResolvedChatsOut(
        **setting.__dict__, default_message=rules.default_message(setting.end_after_days)
    )


@router.get("", response_model=ResolvedChatsOut, summary="The resolved chats setting (Settings)")
async def get_setting(caller: CallerDep, sm: SessionmakerDep) -> ResolvedChatsOut:
    return _out(await resolved_chats.get_setting(sm, caller))


@router.put(
    "",
    response_model=ResolvedChatsOut,
    summary="Set when resolved chats end, and the resolve message (Settings; audited)",
    description=DESCRIPTION,
)
async def set_setting(
    body: ResolvedChatsIn, caller: CallerDep, sm: SessionmakerDep
) -> ResolvedChatsOut:
    saved = await resolved_chats.set_setting(
        sm, caller, end_after_days=body.end_after_days, message_on=body.message_on,
        message=body.message,
    )  # fmt: skip
    return _out(saved)
