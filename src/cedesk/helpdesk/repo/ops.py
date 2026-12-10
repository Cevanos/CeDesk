"""SQL for the self-hosting control center (differentiator plan #10). Server-wide reads:
run with a plain session (no workspace), never inside a `workspace_session`."""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def beat(session: AsyncSession) -> None:
    """The worker finished a pass."""
    await session.execute(
        text(
            "INSERT INTO worker_heartbeat (id, at) VALUES (1, now()) "
            "ON CONFLICT (id) DO UPDATE SET at = EXCLUDED.at"
        )
    )


async def last_beat(session: AsyncSession) -> datetime | None:
    result = await session.execute(text("SELECT at FROM worker_heartbeat WHERE id = 1"))
    found = result.scalar_one_or_none()
    return found if isinstance(found, datetime) else None


async def migration(session: AsyncSession) -> str | None:
    result = await session.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
    found = result.scalar_one_or_none()
    return str(found) if found is not None else None


async def database_size(session: AsyncSession) -> int:
    result = await session.execute(text("SELECT pg_database_size(current_database())"))
    return int(result.scalar_one())


async def outbox_waiting(session: AsyncSession) -> tuple[int, datetime | None]:
    """One workspace's events not yet handed out (run inside its `workspace_session`)."""
    result = await session.execute(
        text(
            "SELECT count(*), min(occurred_at) FROM hd_outbox "
            "WHERE published_at IS NULL AND failed_at IS NULL"
        )
    )
    count, oldest = result.one()
    return int(count), oldest
