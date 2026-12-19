"""SQL for Microsoft 365 connections of support addresses. Always run inside a
`workspace_session` (RLS)."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_COLUMNS = (
    "id, workspace_id, address_id, tenant_id, mailbox, status, status_detail, delta_link, "
    "connected_since, last_polled_at, last_received_at, poll_failures, claimed_until, "
    "connected_by, created_at, updated_at"
)


async def get(session: AsyncSession, address_id: UUID) -> Row | None:
    result = await session.execute(
        text(f"SELECT {_COLUMNS} FROM hd_email_connection WHERE address_id = :a"),  # noqa: S608
        {"a": address_id},
    )
    return result.mappings().first()


async def other_workspace_has_tenant(
    session: AsyncSession, workspace_id: UUID, tenant_id: str
) -> bool:
    """True when another workspace already connected this Microsoft company. Reads the
    directory (the connection table itself only shows this workspace's rows)."""
    result = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM microsoft_tenant_directory "
            "WHERE tenant_id = :t AND workspace_id <> :ws)"
        ),
        {"t": tenant_id, "ws": workspace_id},
    )
    return bool(result.scalar_one())


async def insert(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    address_id: UUID,
    tenant_id: str,
    mailbox: str,
    delta_link: str,
    connected_by: UUID,
) -> UUID:
    """`connected_since` is now: only mail that arrives after this is ever read."""
    result = await session.execute(
        text(
            "INSERT INTO hd_email_connection (workspace_id, address_id, provider, tenant_id, "
            "mailbox, status, delta_link, connected_since, connected_by) VALUES (:ws, :a, "
            "'microsoft', :t, :mailbox, 'connected', :delta, now(), :by) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "a": address_id,
            "t": tenant_id,
            "mailbox": mailbox,
            "delta": delta_link,
            "by": connected_by,
        },
    )
    return UUID(str(result.scalar_one()))


async def delete(session: AsyncSession, address_id: UUID) -> bool:
    result = await session.execute(
        text("DELETE FROM hd_email_connection WHERE address_id = :a RETURNING id"),
        {"a": address_id},
    )
    return result.first() is not None


async def fail_pending_sends(session: AsyncSession, mailbox: str, error: str) -> Sequence[Row]:
    """Emails from this mailbox still waiting to go through Microsoft become failed (so they
    show in Failed emails and can be sent again). Returns them, for the ticket lines."""
    result = await session.execute(
        text(
            "UPDATE hd_email_out SET status = 'failed', last_error = :error, "
            "body_text = CASE WHEN sensitive THEN '(removed after sending)' ELSE body_text END, "
            "body_html = CASE WHEN sensitive THEN NULL ELSE body_html END "
            "WHERE status = 'pending' AND via = 'microsoft' AND from_address = :mailbox "
            "RETURNING id, workspace_id, ticket_id, to_addresses"
        ),
        {"mailbox": mailbox, "error": error[:500]},
    )
    return result.mappings().all()


async def campaigns_using_address(session: AsyncSession, address_id: UUID) -> int:
    """Campaigns that still send or will send from this address."""
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_campaign WHERE from_address_id = :a "
            "AND state IN ('scheduled', 'sending', 'paused')"
        ),
        {"a": address_id},
    )
    return int(result.scalar_one())


async def for_mailbox(session: AsyncSession, mailbox: str) -> Row | None:
    result = await session.execute(
        text(f"SELECT {_COLUMNS} FROM hd_email_connection WHERE mailbox = :a"),  # noqa: S608
        {"a": mailbox},
    )
    return result.mappings().first()


async def claim_poll(session: AsyncSession) -> Row | None:
    result = await session.execute(
        text(
            "UPDATE hd_email_connection SET claimed_until = now() + interval '5 minutes' "
            "WHERE id = (SELECT id FROM hd_email_connection WHERE status = 'connected' "
            "AND next_poll_at <= now() AND (claimed_until IS NULL OR claimed_until <= now()) "
            "ORDER BY next_poll_at, id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *"
        )
    )
    return result.mappings().first()


async def finish_poll(
    session: AsyncSession, row: Row, link: str, interval: int, *, received: bool
) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_connection SET delta_link = :link, claimed_until = NULL, "
            "next_poll_at = now() + make_interval(secs => :interval), last_polled_at = now(), "
            "last_received_at = CASE WHEN :received THEN now() ELSE last_received_at END, "
            "poll_failures = 0, updated_at = now() "
            "WHERE id = :id AND claimed_until = :lease AND status = 'connected'"
        ),
        {
            "id": row["id"],
            "lease": row["claimed_until"],
            "link": link,
            "interval": interval,
            "received": received,
        },
    )


async def poll_failed(
    session: AsyncSession, row: Row, *, retry_at: datetime, failures: int
) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_connection SET claimed_until = NULL, poll_failures = :failures, "
            "next_poll_at = :retry_at, updated_at = now() "
            "WHERE id = :id AND claimed_until = :lease AND status = 'connected'"
        ),
        {
            "id": row["id"],
            "lease": row["claimed_until"],
            "failures": failures,
            "retry_at": retry_at,
        },
    )


async def stop_connection(
    session: AsyncSession, connection_id: UUID, status: str, detail: str
) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_email_connection SET status = :status, status_detail = :detail, "
            "claimed_until = NULL, updated_at = now() "
            "WHERE id = :id AND status = 'connected' RETURNING id"
        ),
        {"id": connection_id, "status": status, "detail": detail},
    )
    return result.first() is not None
