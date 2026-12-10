"""Autonomy tests on stored AI actions (Feature W2). Every query runs in a workspace
session (RLS)."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

_SELECT = (
    "SELECT s.id, s.settings, s.period_start, s.period_end, s.mode, s.state, s.counters, "
    "s.samples, s.cursor_at, s.cursor_id, s.error, s.created_by, s.created_at, s.started_at, "
    "s.finished_at, m.name AS created_by_name "
    "FROM hd_ai_simulation s LEFT JOIN member m ON m.id = s.created_by "
)


async def active(session: AsyncSession) -> UUID | None:
    result = await session.execute(
        text("SELECT id FROM hd_ai_simulation WHERE state IN ('queued', 'running') LIMIT 1")
    )
    found = result.scalar_one_or_none()
    return None if found is None else UUID(str(found))


async def insert(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    settings: Mapping[str, Any],
    period_start: datetime,
    period_end: datetime,
    created_by: UUID | None,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_simulation (workspace_id, settings, period_start, period_end, "
            "created_by) VALUES (:ws, CAST(:settings AS jsonb), :start, :end, :by) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "settings": json.dumps(dict(settings)),
            "start": period_start,
            "end": period_end,
            "by": created_by,
        },
    )
    return UUID(str(result.scalar_one()))


async def get(session: AsyncSession, simulation_id: UUID) -> RowMapping | None:
    result = await session.execute(text(_SELECT + "WHERE s.id = :id"), {"id": simulation_id})
    return result.mappings().first()


async def cancel(session: AsyncSession, simulation_id: UUID) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_ai_simulation SET state = 'cancelled', finished_at = now(), "
            "lease_until = NULL WHERE id = :id AND state IN ('queued', 'running') RETURNING id"
        ),
        {"id": simulation_id},
    )
    return result.first() is not None


async def claim(session: AsyncSession, lease_seconds: int) -> RowMapping | None:
    """The workspace's test to work on now (queued, or running and not held), leased."""
    result = await session.execute(
        text(
            _SELECT + "WHERE s.state = 'queued' OR (s.state = 'running' "
            "AND (s.lease_until IS NULL OR s.lease_until < now())) "
            "ORDER BY s.created_at LIMIT 1 FOR UPDATE OF s SKIP LOCKED"
        )
    )
    row = result.mappings().first()
    if row is None:
        return None
    await session.execute(
        text(
            "UPDATE hd_ai_simulation SET state = 'running', "
            "started_at = coalesce(started_at, now()), "
            "lease_until = now() + make_interval(secs => :s) WHERE id = :id"
        ),
        {"id": row["id"], "s": lease_seconds},
    )
    return row


async def lock_running(session: AsyncSession, simulation_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(_SELECT + "WHERE s.id = :id AND s.state = 'running' FOR UPDATE OF s"),
        {"id": simulation_id},
    )
    return result.mappings().first()


async def action_page(
    session: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    cursor_at: datetime | None,
    cursor_id: UUID | None,
    limit: int,
) -> Sequence[RowMapping]:
    """Stored AI actions that went through autonomy, oldest first, with their ticket's
    facts today (`t_id` NULL: the ticket is gone)."""
    result = await session.execute(
        text(
            "SELECT a.id, a.kind, a.state, a.autonomy, a.confidence, a.proposed, a.outcome, "
            "a.created_at, a.ticket_id, t.id AS t_id, t.number, t.team_id, t.sentiment, "
            "t.reopen_count, coalesce(c.vip, false) AS vip, "
            "NOT EXISTS (SELECT 1 FROM hd_ticket o WHERE o.contact_id = t.contact_id "
            "AND o.id <> t.id AND o.created_at < t.created_at) AS first_contact "
            "FROM hd_ai_action a "
            "LEFT JOIN hd_ticket t ON t.id = a.ticket_id "
            "LEFT JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE a.autonomy IS NOT NULL AND a.created_at >= :start AND a.created_at < :end "
            "AND (CAST(:cursor_at AS timestamptz) IS NULL "
            "OR (a.created_at, a.id) > "
            "(CAST(:cursor_at AS timestamptz), CAST(:cursor_id AS uuid))) "
            "ORDER BY a.created_at, a.id LIMIT :limit"
        ),
        {
            "start": start,
            "end": end,
            "cursor_at": cursor_at,
            "cursor_id": cursor_id,
            "limit": limit,
        },
    )
    return result.mappings().all()


async def save_page(
    session: AsyncSession,
    simulation_id: UUID,
    *,
    counters: Mapping[str, Any],
    samples: Sequence[Mapping[str, Any]],
    cursor_at: datetime | None,
    cursor_id: UUID | None,
    lease_seconds: int,
    done: bool,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_simulation SET counters = CAST(:counters AS jsonb), "
            "samples = CAST(:samples AS jsonb), cursor_at = :cursor_at, cursor_id = :cursor_id, "
            "lease_until = CASE WHEN :done THEN NULL "
            "ELSE now() + make_interval(secs => :s) END, "
            "state = CASE WHEN :done THEN 'done' ELSE state END, "
            "finished_at = CASE WHEN :done THEN now() ELSE finished_at END WHERE id = :id"
        ),
        {
            "id": simulation_id,
            "counters": json.dumps(dict(counters)),
            "samples": json.dumps(list(samples)),
            "cursor_at": cursor_at,
            "cursor_id": cursor_id,
            "s": lease_seconds,
            "done": done,
        },
    )


async def release(session: AsyncSession, simulation_id: UUID) -> None:
    """Let the next pass take it (the lease ends now)."""
    await session.execute(
        text("UPDATE hd_ai_simulation SET lease_until = NULL WHERE id = :id AND state = 'running'"),
        {"id": simulation_id},
    )


async def fail(session: AsyncSession, simulation_id: UUID, error: str) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_simulation SET state = 'failed', error = :e, finished_at = now(), "
            "lease_until = NULL WHERE id = :id AND state IN ('queued', 'running')"
        ),
        {"id": simulation_id, "e": error[:300]},
    )


async def prune(session: AsyncSession, keep_days: int) -> int:
    result = await session.execute(
        text(
            "DELETE FROM hd_ai_simulation WHERE state NOT IN ('queued', 'running') "
            "AND finished_at < now() - make_interval(days => :d) RETURNING id"
        ),
        {"d": keep_days},
    )
    return len(result.all())
