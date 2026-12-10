"""SQL for replies kept until their scheduled send time. Uses a workspace session."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_COLUMNS = (
    "r.id, r.ticket_id, r.member_id AS author_id, m.name AS author_name, r.body, "
    "r.attachment_ids, r.send_at, r.hold_if_replied, r.resolved_when_scheduled, "
    "r.status, r.reason, r.armed_at"
)
_FROM = " FROM hd_scheduled_reply r LEFT JOIN member m ON m.id = r.member_id "


async def insert(
    session: AsyncSession,
    workspace_id: UUID,
    ticket_id: UUID,
    member_id: UUID,
    *,
    body: str,
    attachment_ids: Sequence[UUID],
    send_at: datetime,
    hold_if_replied: bool,
    resolved: bool,
) -> Row:
    result = await session.execute(
        text(
            "INSERT INTO hd_scheduled_reply (workspace_id, ticket_id, member_id, body, "
            "attachment_ids, send_at, hold_if_replied, resolved_when_scheduled) "
            "VALUES (:ws, :ticket, :member, :body, :files, :send_at, :hold, :resolved) "
            "RETURNING id"
        ),
        {
            "ws": workspace_id,
            "ticket": ticket_id,
            "member": member_id,
            "body": body,
            "files": list(attachment_ids),
            "send_at": send_at,
            "hold": hold_if_replied,
            "resolved": resolved,
        },
    )
    row = await get(session, UUID(str(result.scalar_one())))
    assert row is not None
    return row


async def get(session: AsyncSession, scheduled_id: UUID) -> Row | None:
    result = await session.execute(
        text("SELECT " + _COLUMNS + _FROM + "WHERE r.id = :id"),
        {"id": scheduled_id},
    )
    return result.mappings().first()


async def list_active(session: AsyncSession, ticket_id: UUID) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT "
            + _COLUMNS
            + _FROM
            + "WHERE r.ticket_id = :ticket AND r.status IN ('scheduled', 'returned') "
            "ORDER BY r.send_at, r.id"
        ),
        {"ticket": ticket_id},
    )
    return result.mappings().all()


async def lock_expected(
    session: AsyncSession, ticket_id: UUID, scheduled_id: UUID, statuses: Sequence[str]
) -> Row | None:
    result = await session.execute(
        text(
            "SELECT " + _COLUMNS + _FROM + "WHERE r.id = :id AND r.ticket_id = :ticket "
            "AND r.status = ANY(CAST(:statuses AS text[])) FOR UPDATE OF r"
        ),
        {"id": scheduled_id, "ticket": ticket_id, "statuses": list(statuses)},
    )
    return result.mappings().first()


async def lock_create_limits(
    session: AsyncSession, member_id: UUID, ticket_id: UUID
) -> tuple[int, int]:
    # The caller already holds the ticket lock. The member lock serialises their 100-row
    # limit; the ticket lock serialises the per-ticket limit across different authors.
    await session.execute(
        # NO KEY UPDATE serialises two creates of one author and, unlike FOR UPDATE, does not
        # block rows that point at the member (an insert takes a key share on it).
        text("SELECT id FROM member WHERE id = :id FOR NO KEY UPDATE"),
        {"id": member_id},
    )
    result = await session.execute(
        text(
            "SELECT count(*) FILTER (WHERE ticket_id = :ticket) AS ticket_count, count(*) "
            "FILTER (WHERE member_id = :member) AS author_count FROM hd_scheduled_reply "
            "WHERE status IN ('scheduled', 'returned') "
            "AND (ticket_id = :ticket OR member_id = :member)"
        ),
        {"ticket": ticket_id, "member": member_id},
    )
    row = result.one()
    return int(row.ticket_count), int(row.author_count)


async def attachment_in_use(
    session: AsyncSession, attachment_ids: Sequence[UUID], *, except_id: UUID | None = None
) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_scheduled_reply WHERE status IN ('scheduled', 'returned') "
            "AND attachment_ids && CAST(:ids AS uuid[]) "
            "AND (CAST(:except_id AS uuid) IS NULL OR id <> CAST(:except_id AS uuid)) LIMIT 1"
        ),
        {"ids": list(attachment_ids), "except_id": except_id},
    )
    return result.first() is not None


async def edit(
    session: AsyncSession,
    scheduled_id: UUID,
    expected: str,
    *,
    body: str,
    send_at: datetime,
    hold_if_replied: bool,
    resolved: bool,
    status: str,
) -> Row | None:
    changed = await session.execute(
        text(
            "UPDATE hd_scheduled_reply SET body = :body, send_at = :send_at, "
            "hold_if_replied = :hold, resolved_when_scheduled = :resolved, status = :status, "
            "reason = NULL, armed_at = clock_timestamp() "
            "WHERE id = :id AND status = :expected RETURNING id"
        ),
        {
            "id": scheduled_id,
            "expected": expected,
            "body": body,
            "send_at": send_at,
            "hold": hold_if_replied,
            "resolved": resolved,
            "status": status,
        },
    )
    if changed.first() is None:
        return None
    return await get(session, scheduled_id)


async def set_status(
    session: AsyncSession, scheduled_id: UUID, expected: str, status: str, reason: str | None
) -> Row | None:
    changed = await session.execute(
        text(
            "UPDATE hd_scheduled_reply SET status = :status, reason = :reason, "
            "armed_at = clock_timestamp() WHERE id = :id AND status = :expected RETURNING id"
        ),
        {"id": scheduled_id, "expected": expected, "status": status, "reason": reason},
    )
    if changed.first() is None:
        return None
    return await get(session, scheduled_id)


async def next_due(
    session: AsyncSession, now: datetime, excluded: Sequence[UUID] = ()
) -> Row | None:
    result = await session.execute(
        text(
            "SELECT " + _COLUMNS + _FROM + "WHERE r.status = 'scheduled' AND r.send_at <= :now "
            "AND NOT (r.id = ANY(CAST(:excluded AS uuid[]))) "
            "ORDER BY r.send_at, r.id LIMIT 1"
        ),
        {"now": now, "excluded": list(excluded)},
    )
    return result.mappings().first()


async def lock_due(
    session: AsyncSession, ticket_id: UUID, scheduled_id: UUID, now: datetime
) -> Row | None:
    """Locks a due row after its ticket is locked, re-checking the worker predicate."""
    result = await session.execute(
        text(
            "SELECT " + _COLUMNS + _FROM + "WHERE r.id = :id AND r.ticket_id = :ticket "
            "AND r.status = 'scheduled' AND r.send_at <= :now FOR UPDATE OF r SKIP LOCKED"
        ),
        {"id": scheduled_id, "ticket": ticket_id, "now": now},
    )
    return result.mappings().first()


async def customer_replied_after(
    session: AsyncSession, ticket_id: UUID, armed_at: datetime
) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_message WHERE ticket_id = :ticket AND kind = 'customer' "
            "AND created_at > :armed LIMIT 1"
        ),
        {"ticket": ticket_id, "armed": armed_at},
    )
    return result.first() is not None


async def cancel_for_merge(session: AsyncSession, ticket_id: UUID, reason: str) -> int:
    result = await session.execute(
        text(
            "UPDATE hd_scheduled_reply SET status = 'cancelled', reason = :reason, "
            "armed_at = clock_timestamp() WHERE ticket_id = :ticket "
            "AND status IN ('scheduled', 'returned')"
        ),
        {"ticket": ticket_id, "reason": reason},
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def prune(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(
        text(
            "DELETE FROM hd_scheduled_reply "
            "WHERE status IN ('sent', 'cancelled', 'failed', 'returned') "
            "AND armed_at < :before"
        ),
        {"before": before},
    )
    return int(result.rowcount)  # type: ignore[attr-defined]
