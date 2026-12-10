"""SQL for the resolved chat setting (migration 0127)."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.resolved_chats import Setting


async def setting(session: AsyncSession) -> Setting:
    result = await session.execute(
        text(
            "SELECT r.end_after_days, r.message_on, r.message, r.updated_at, "
            "m.name AS updated_by_name "
            "FROM hd_resolved_chat r LEFT JOIN member m ON m.id = r.updated_by"
        )
    )
    row = result.mappings().first()
    return Setting() if row is None else Setting(**row)


async def save(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    end_after_days: int | None,
    message_on: bool,
    message: str | None,
    by: UUID,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_resolved_chat "
            "(workspace_id, end_after_days, message_on, message, updated_by) "
            "VALUES (:ws, :days, :on, :message, :by) ON CONFLICT (workspace_id) DO UPDATE "
            "SET end_after_days = EXCLUDED.end_after_days, message_on = EXCLUDED.message_on, "
            "message = EXCLUDED.message, updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {
            "ws": workspace_id,
            "days": end_after_days,
            "on": message_on,
            "message": message,
            "by": by,
        },
    )
