"""SQL for tickets shared with colleagues in the portal. RLS applies."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping


async def ticket(session: AsyncSession, ticket_id: UUID, *, lock: bool = False) -> Row | None:
    """The ticket and its customer. `lock`: for a change, so shares and merges take turns;
    reading who has access must not block replies and edits."""
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.contact_id, t.merged_into_id, t.source, "
            "c.erased_at AS contact_erased_at "
            "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE t.id = :id" + (" FOR UPDATE OF t" if lock else "")
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


_LIST = (
    "SELECT s.id, s.ticket_id, s.contact_id, s.role, s.created_at, c.email "
    "FROM hd_ticket_share s JOIN hd_contact c ON c.id = s.contact_id "
    "WHERE s.ticket_id = :t AND s.revoked_at IS NULL "
)


async def active_for_ticket(session: AsyncSession, ticket_id: UUID) -> Sequence[Row]:
    result = await session.execute(text(_LIST + "ORDER BY s.created_at, s.id"), {"t": ticket_id})
    return result.mappings().all()


async def active_for_person(session: AsyncSession, ticket_id: UUID, contact_id: UUID) -> Row | None:
    result = await session.execute(
        text(_LIST + "AND s.contact_id = :c"), {"t": ticket_id, "c": contact_id}
    )
    return result.mappings().first()


async def one(session: AsyncSession, ticket_id: UUID, share_id: UUID) -> Row | None:
    result = await session.execute(text(_LIST + "AND s.id = :id"), {"t": ticket_id, "id": share_id})
    return result.mappings().first()


async def active_count(session: AsyncSession, ticket_id: UUID) -> int:
    result = await session.execute(
        text("SELECT count(*) FROM hd_ticket_share WHERE ticket_id = :t AND revoked_at IS NULL"),
        {"t": ticket_id},
    )
    return int(result.scalar_one())


async def grant(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    contact_id: UUID,
    role: str,
    invited_by: UUID,
) -> tuple[UUID, bool]:
    """The grant's id, and whether it is new (False: the person already had access and
    only the role was set). Two invites at once make one row."""
    result = await session.execute(
        text(
            "INSERT INTO hd_ticket_share (workspace_id, ticket_id, contact_id, role, "
            "invited_by_contact_id) VALUES (:ws, :t, :c, :role, :by) "
            "ON CONFLICT (ticket_id, contact_id) WHERE revoked_at IS NULL "
            "DO UPDATE SET role = EXCLUDED.role RETURNING id, (xmax = 0) AS inserted"
        ),
        {"ws": workspace_id, "t": ticket_id, "c": contact_id, "role": role, "by": invited_by},
    )
    row = result.one()
    return UUID(str(row[0])), bool(row[1])


async def revoke(session: AsyncSession, share_id: UUID, by: str) -> None:
    await session.execute(
        text(
            "UPDATE hd_ticket_share SET revoked_at = now(), revoked_by = :by "
            "WHERE id = :id AND revoked_at IS NULL"
        ),
        {"id": share_id, "by": by},
    )


async def invites_since(session: AsyncSession, requester_id: UUID, since: datetime) -> int:
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_ticket_share "
            "WHERE invited_by_contact_id = :c AND created_at > :since"
        ),
        {"c": requester_id, "since": since},
    )
    return int(result.scalar_one())


async def workspace_invites_since(session: AsyncSession, since: datetime) -> int:
    result = await session.execute(
        text("SELECT count(*) FROM hd_ticket_share WHERE created_at > :since"), {"since": since}
    )
    return int(result.scalar_one())


async def move_contact(session: AsyncSession, duplicate_id: UUID, survivor_id: UUID) -> int:
    """A contact merge (run after the tickets moved, before the duplicate is deleted):
    the duplicate's grants become the survivor's. Where the survivor already has access to
    the same ticket, the higher role stays. A grant on the survivor's own ticket goes."""
    p = {"d": duplicate_id, "s": survivor_id}
    await session.execute(
        text(
            "UPDATE hd_ticket_share o SET role = 'reply' FROM hd_ticket_share d "
            "WHERE d.contact_id = :d AND d.revoked_at IS NULL AND d.role = 'reply' "
            "AND o.contact_id = :s AND o.revoked_at IS NULL AND o.ticket_id = d.ticket_id"
        ),
        p,
    )
    await session.execute(
        text(
            "DELETE FROM hd_ticket_share d WHERE d.contact_id = :d AND d.revoked_at IS NULL "
            "AND EXISTS (SELECT 1 FROM hd_ticket_share o WHERE o.ticket_id = d.ticket_id "
            "AND o.contact_id = :s AND o.revoked_at IS NULL)"
        ),
        p,
    )
    moved = await session.execute(
        text("UPDATE hd_ticket_share SET contact_id = :s WHERE contact_id = :d RETURNING id"), p
    )
    await session.execute(
        text(
            "UPDATE hd_ticket_share SET invited_by_contact_id = :s WHERE invited_by_contact_id = :d"
        ),
        p,
    )
    await session.execute(
        text(
            "DELETE FROM hd_ticket_share s USING hd_ticket t WHERE s.ticket_id = t.id "
            "AND s.contact_id = :s AND t.contact_id = :s AND s.revoked_at IS NULL"
        ),
        p,
    )
    return len(moved.all())
