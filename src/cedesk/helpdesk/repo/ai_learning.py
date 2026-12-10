"""SQL for learning from edits (AI-native plan Feature 12). Always run inside a
`workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping


async def enabled(session: AsyncSession) -> bool:
    result = await session.execute(text("SELECT learning_enabled FROM hd_ai_settings"))
    return bool(result.scalar_one_or_none())


async def set_enabled(session: AsyncSession, workspace_id: UUID, on: bool, by: UUID | None) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, learning_enabled, updated_by) "
            "VALUES (:ws, :on, :by) ON CONFLICT (workspace_id) DO UPDATE SET "
            "learning_enabled = EXCLUDED.learning_enabled, updated_by = EXCLUDED.updated_by, "
            "updated_at = now()"
        ),
        {"ws": workspace_id, "on": on, "by": by},
    )


async def add_example(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    draft_id: UUID,
    ticket_id: UUID,
    before: str,
    after: str,
    by: UUID | None,
) -> None:
    """With the ticket's topic, language and type as they are now."""
    await session.execute(
        text(
            "INSERT INTO hd_ai_edit_example (workspace_id, draft_id, ticket_id, topic, language, "
            "type_id, before, after, created_by) SELECT :ws, :draft, t.id, t.topic, t.language, "
            "t.type_id, :before, :after, :by FROM hd_ticket t WHERE t.id = :ticket "
            "ON CONFLICT (workspace_id, draft_id) DO NOTHING"
        ),
        {"ws": workspace_id, "draft": draft_id, "ticket": ticket_id, "before": before,
         "after": after, "by": by},
    )  # fmt: skip


async def pick(
    session: AsyncSession, topic: str | None, language: str | None, limit: int
) -> Sequence[Row]:
    """The newest examples with the same topic and language (rule 3)."""
    result = await session.execute(
        text(
            "SELECT id, before, after FROM hd_ai_edit_example "
            "WHERE topic IS NOT DISTINCT FROM CAST(:topic AS text) "
            "AND language IS NOT DISTINCT FROM CAST(:lang AS text) "
            "ORDER BY created_at DESC, id DESC LIMIT :limit"
        ),
        {"topic": topic, "lang": language, "limit": limit},
    )
    return result.mappings().all()


async def examples(
    session: AsyncSession, *, before: tuple[datetime, UUID] | None, limit: int
) -> Sequence[Row]:
    at, row_id = before if before else (None, None)
    result = await session.execute(
        text(
            "SELECT e.id, e.draft_id, e.ticket_id, t.number AS ticket_number, e.topic, "
            "e.language, e.before, e.after, e.created_by, m.name AS created_by_name, "
            "e.created_at FROM hd_ai_edit_example e JOIN hd_ticket t ON t.id = e.ticket_id "
            "LEFT JOIN member m ON m.id = e.created_by "
            "WHERE CAST(:at AS timestamptz) IS NULL "
            "OR (e.created_at, e.id) < (CAST(:at AS timestamptz), CAST(:row AS uuid)) "
            "ORDER BY e.created_at DESC, e.id DESC LIMIT :limit"
        ),
        {"at": at, "row": row_id, "limit": limit},
    )
    return result.mappings().all()


async def delete_example(session: AsyncSession, example_id: UUID) -> bool:
    result = await session.execute(
        text("DELETE FROM hd_ai_edit_example WHERE id = :id RETURNING id"), {"id": example_id}
    )
    return result.first() is not None


async def prune(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(
        text("DELETE FROM hd_ai_edit_example WHERE created_at < :before RETURNING id"),
        {"before": before},
    )
    return len(result.all())
