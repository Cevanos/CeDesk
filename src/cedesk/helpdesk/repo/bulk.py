"""SQL for bulk edits and their undo (whitespace task 4). Always run inside a
`workspace_session`."""

import json
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.bulk import UNDO_HOURS, UNDO_STALE_MINUTES

Row = RowMapping


async def insert_batch(
    session: AsyncSession, workspace_id: UUID, action: str, value: Any, created_by: UUID
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_bulk_batch (workspace_id, action, value, created_by) "
            "VALUES (:ws, :action, CAST(:value AS jsonb), :by) RETURNING id"
        ),
        {"ws": workspace_id, "action": action, "value": json.dumps(value), "by": created_by},
    )
    return UUID(str(result.scalar_one()))


async def insert_item(
    session: AsyncSession,
    workspace_id: UUID,
    batch_id: UUID,
    ticket_id: UUID,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    changed_tags: Sequence[str],
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_bulk_item "
            "(workspace_id, batch_id, ticket_id, before, after, changed_tags) "
            "VALUES (:ws, :batch, :ticket, CAST(:before AS jsonb), CAST(:after AS jsonb), "
            ":tags)"
        ),
        {
            "ws": workspace_id,
            "batch": batch_id,
            "ticket": ticket_id,
            "before": json.dumps(dict(before)),
            "after": json.dumps(dict(after)),
            "tags": list(changed_tags),
        },
    )


async def delete_batch(session: AsyncSession, batch_id: UUID) -> None:
    await session.execute(text("DELETE FROM hd_bulk_batch WHERE id = :id"), {"id": batch_id})


async def get_batch(session: AsyncSession, batch_id: UUID) -> Row | None:
    result = await session.execute(
        text(
            "SELECT id, action, value, created_by, created_at, undone_at, undone_by, "
            "undo_started_at, undo_started_at > now() - make_interval(mins => :stale) "
            "AS undo_running, "
            "created_at + make_interval(hours => :h) AS undo_until, "
            "now() < created_at + make_interval(hours => :h) AS undoable "
            "FROM hd_bulk_batch WHERE id = :id"
        ),
        {"id": batch_id, "h": UNDO_HOURS, "stale": UNDO_STALE_MINUTES},
    )
    return result.mappings().first()


async def claim_undo(session: AsyncSession, batch_id: UUID, member_id: UUID) -> bool:
    """Starts the undo, once at a time: False when it was undone already, another undo is
    running, or it is too old. An undo that started UNDO_STALE_MINUTES ago and never ended
    (the process stopped) can be started again; it then skips the tickets already put back."""
    result = await session.execute(
        text(
            "UPDATE hd_bulk_batch SET undo_started_at = now(), undone_by = :by "
            "WHERE id = :id AND undone_at IS NULL "
            "AND (undo_started_at IS NULL "
            "     OR undo_started_at <= now() - make_interval(mins => :stale)) "
            "AND now() < created_at + make_interval(hours => :h) RETURNING id"
        ),
        {"id": batch_id, "by": member_id, "h": UNDO_HOURS, "stale": UNDO_STALE_MINUTES},
    )
    return result.first() is not None


async def item_undone(session: AsyncSession, batch_id: UUID, ticket_id: UUID) -> None:
    """One ticket put back: a retried undo skips it."""
    await session.execute(
        text(
            "UPDATE hd_bulk_item SET undone_at = now() "
            "WHERE batch_id = :batch AND ticket_id = :ticket"
        ),
        {"batch": batch_id, "ticket": ticket_id},
    )


async def finish_undo(session: AsyncSession, batch_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_bulk_batch SET undone_at = now() WHERE id = :id"), {"id": batch_id}
    )


async def items(session: AsyncSession, batch_id: UUID) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT ticket_id, before, after, changed_tags FROM hd_bulk_item "
            "WHERE batch_id = :id AND undone_at IS NULL ORDER BY id"
        ),
        {"id": batch_id},
    )
    return result.mappings().all()


async def prune(session: AsyncSession, days: int) -> int:
    result = await session.execute(
        text(
            "DELETE FROM hd_bulk_batch WHERE created_at < now() - make_interval(days => :d) "
            "RETURNING id"
        ),
        {"d": days},
    )
    return len(result.all())
