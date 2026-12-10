"""The resolved chat setting (rules in domain/resolved_chats.py)."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import audit as audit_rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.resolved_chats import Setting
from cedesk.helpdesk.repo import cevanos as cevanos_repo
from cedesk.helpdesk.repo import resolved_chats as repo
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.members import require


async def resolve_message(s: AsyncSession, ticket_id: UUID) -> str | None:
    """What to send into the ticket's chat when it is resolved; None: nothing."""
    chat = await cevanos_repo.chat_by_ticket(s, ticket_id)
    if chat is None or not chat["auto_end"] or chat["taken_over_at"] is None:
        return None
    if chat["closed_at"] is not None:
        return None
    setting = await repo.setting(s)
    return setting.text if setting.message_on else None


async def get_setting(sm: Sessionmaker, caller: Caller) -> Setting:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.setting(s)


async def set_setting(
    sm: Sessionmaker,
    caller: Caller,
    *,
    end_after_days: int | None,
    message_on: bool,
    message: str | None,
) -> Setting:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        before = await repo.setting(s)
        await repo.save(
            s, caller.workspace_id, end_after_days=end_after_days, message_on=message_on,
            message=(message or "").strip() or None, by=caller.member_id,
        )  # fmt: skip
        after = await repo.setting(s)
        fields = ("end_after_days", "message_on", "message")
        changed = audit_rules.changes(before.__dict__, after.__dict__, fields=fields)
        if changed:
            await audit.record(
                s, caller, Area.auto_close, "changed", "Resolved chats",
                detail={"changes": changed},
            )  # fmt: skip
        return after
