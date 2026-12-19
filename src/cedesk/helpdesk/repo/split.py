"""SQL for splitting a ticket. Always run inside a `workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping


async def lock_messages(
    session: AsyncSession, ticket_id: UUID, ids: Sequence[UUID]
) -> Sequence[Row]:
    """The chosen messages that are on this ticket, locked."""
    result = await session.execute(
        text(
            "SELECT id, kind, created_at FROM hd_message "
            "WHERE ticket_id = :t AND id = ANY(CAST(:ids AS uuid[])) "
            "ORDER BY created_at, id FOR UPDATE"
        ),
        {"t": ticket_id, "ids": list(ids)},
    )
    return result.mappings().all()


async def remaining_customer_messages(
    session: AsyncSession, ticket_id: UUID, ids: Sequence[UUID]
) -> int:
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_message WHERE ticket_id = :t AND kind = 'customer' "
            "AND NOT (id = ANY(CAST(:ids AS uuid[])))"
        ),
        {"t": ticket_id, "ids": list(ids)},
    )
    return int(result.scalar_one())


async def merge_copies(session: AsyncSession, ids: Sequence[UUID]) -> set[UUID]:
    """Those of `ids` that a merge still in force made as copies."""
    result = await session.execute(
        text(
            "SELECT DISTINCT c FROM hd_merge m, unnest(m.copied_message_ids) AS c "
            "WHERE m.undone_at IS NULL AND c = ANY(CAST(:ids AS uuid[]))"
        ),
        {"ids": list(ids)},
    )
    return {UUID(str(r[0])) for r in result.all()}


async def move_messages(
    session: AsyncSession, source_id: UUID, new_id: UUID, ids: Sequence[UUID]
) -> None:
    """The messages keep their ids and times. What carries its own ticket id moves with
    them: their files, the emails sent for them, the AI drafts about them. Mentions and
    translations hang on the message and follow by themselves."""
    params = {"src": source_id, "new": new_id, "ids": list(ids)}
    await session.execute(
        text(
            "UPDATE hd_message SET ticket_id = :new "
            "WHERE ticket_id = :src AND id = ANY(CAST(:ids AS uuid[]))"
        ),
        params,
    )
    await session.execute(
        text(
            "UPDATE hd_attachment SET ticket_id = :new WHERE message_id = ANY(CAST(:ids AS uuid[]))"
        ),
        params,
    )
    await session.execute(
        text(
            "UPDATE hd_email_out SET ticket_id = :new WHERE message_id = ANY(CAST(:ids AS uuid[]))"
        ),
        params,
    )
    await session.execute(
        text(
            "UPDATE hd_ai_draft SET ticket_id = :new WHERE ticket_id = :src AND "
            "(for_message_id = ANY(CAST(:ids AS uuid[])) "
            "OR sent_message_id = ANY(CAST(:ids AS uuid[])))"
        ),
        params,
    )


async def set_created_at(session: AsyncSession, ticket_id: UUID, at: datetime) -> None:
    await session.execute(
        text("UPDATE hd_ticket SET created_at = :at WHERE id = :t"), {"t": ticket_id, "at": at}
    )


async def recompute(session: AsyncSession, ticket_id: UUID, *, first_reply: bool) -> None:
    """What a move leaves stale (the database keeps `waiting_since` on insert and delete,
    not on update): when the customer has been waiting since, the first agent reply and
    the touch time. `first_reply` False leaves the first reply as it is."""
    await session.execute(
        text(
            "UPDATE hd_ticket t SET updated_at = now(), "
            "waiting_since = (SELECT min(m.created_at) FROM hd_message m "
            "WHERE m.ticket_id = t.id AND m.kind = 'customer' "
            "AND m.created_at > coalesce((SELECT max(a.created_at) FROM hd_message a "
            "WHERE a.ticket_id = t.id AND a.kind IN ('agent', 'ai')), '-infinity'::timestamptz)), "
            "first_reply_at = CASE WHEN :first THEN (SELECT min(a.created_at) FROM hd_message a "
            "WHERE a.ticket_id = t.id AND a.kind = 'agent') ELSE t.first_reply_at END "
            "WHERE t.id = :t"
        ),
        {"t": ticket_id, "first": first_reply},
    )
    # What time-passed rules count from (migration 0128), kept on insert and delete too.
    await session.execute(text("SELECT hd_ticket_refresh_reply_anchors(:t)"), {"t": ticket_id})


async def insert(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    source_id: UUID,
    new_id: UUID,
    message_ids: Sequence[UUID],
    created_by: UUID,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_split (workspace_id, source_ticket_id, new_ticket_id, message_ids, "
            "created_by) VALUES (:ws, :src, :new, CAST(:ids AS uuid[]), :by)"
        ),
        {
            "ws": workspace_id,
            "src": source_id,
            "new": new_id,
            "ids": list(message_ids),
            "by": created_by,
        },
    )


async def moved_count(session: AsyncSession, new_id: UUID) -> int | None:
    """How many messages the split that made this ticket moved; None: it was not a split."""
    result = await session.execute(
        text("SELECT cardinality(message_ids) FROM hd_split WHERE new_ticket_id = :t"),
        {"t": new_id},
    )
    value = result.scalar_one_or_none()
    return int(value) if value is not None else None
