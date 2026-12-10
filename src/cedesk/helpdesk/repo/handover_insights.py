"""SQL for handover insights (AI-native plan Feature W1). Always run inside a
`workspace_session`."""

import json
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_COLUMNS = (
    "SELECT id, week, reason, topic, count, example_ticket_ids, suggestion, state, "
    "cevanos_suggestion_id, sent_by, sent_at, created_at FROM hd_ai_handover_insight "
)


async def handovers(
    session: AsyncSession, start: datetime, end: datetime, limit: int
) -> Sequence[Row]:
    """Rule 1: resolved Cevanos tickets in the week, newest first."""
    result = await session.execute(
        text(
            "SELECT t.id, t.handover ->> 'reason' AS reason, t.topic, t.subject, "
            "c.name AS contact_name FROM hd_ticket t LEFT JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE t.source = 'cevanos' AND t.resolved_at >= :start AND t.resolved_at < :end "
            "ORDER BY t.resolved_at DESC, t.id DESC LIMIT :limit"
        ),
        {"start": start, "end": end, "limit": limit},
    )
    return result.mappings().all()


async def done_week(session: AsyncSession) -> date | None:
    result = await session.execute(text("SELECT handover_insights_week FROM hd_ai_settings"))
    value = result.scalar_one_or_none()
    return value if isinstance(value, date) else None


async def set_done_week(session: AsyncSession, workspace_id: UUID, week: date) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, handover_insights_week) VALUES (:ws, :w) "
            "ON CONFLICT (workspace_id) DO UPDATE SET "
            "handover_insights_week = EXCLUDED.handover_insights_week"
        ),
        {"ws": workspace_id, "w": week},
    )


async def save(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    week: date,
    reason: str,
    topic: str,
    count: int,
    ticket_ids: Sequence[UUID],
    suggestion: dict[str, Any] | None,
    action_id: UUID | None,
) -> None:
    """A group of the week; again for the same week keeps a sent or dismissed one's state."""
    await session.execute(
        text(
            "INSERT INTO hd_ai_handover_insight (workspace_id, week, reason, topic, count, "
            "example_ticket_ids, suggestion, ai_action_id) VALUES (:ws, :week, :reason, :topic, "
            ":count, CAST(:ids AS uuid[]), CAST(:suggestion AS jsonb), :action) "
            "ON CONFLICT (workspace_id, week, reason, topic) DO UPDATE SET count = EXCLUDED.count, "
            "example_ticket_ids = EXCLUDED.example_ticket_ids, "
            "suggestion = EXCLUDED.suggestion, ai_action_id = EXCLUDED.ai_action_id "
            "WHERE hd_ai_handover_insight.state = 'new'"
        ),
        {"ws": workspace_id, "week": week, "reason": reason, "topic": topic, "count": count,
         "ids": [str(i) for i in ticket_ids],
         "suggestion": json.dumps(suggestion) if suggestion is not None else None,
         "action": action_id},
    )  # fmt: skip


async def insights(session: AsyncSession, week: date | None) -> Sequence[Row]:
    """`week` None: the newest week there is."""
    result = await session.execute(
        text(
            "SELECT i.id, i.week, i.reason, i.topic, i.count, i.example_ticket_ids, i.suggestion, "
            "i.state, i.cevanos_suggestion_id, i.sent_by, i.sent_at, i.created_at "
            "FROM hd_ai_handover_insight i WHERE i.week = COALESCE(CAST(:week AS date), "
            "(SELECT max(n.week) FROM hd_ai_handover_insight n)) "
            "ORDER BY i.count DESC, i.reason, i.topic"
        ),
        {"week": week},
    )
    return result.mappings().all()


async def insight(session: AsyncSession, insight_id: UUID, *, lock: bool = False) -> Row | None:
    sql = _COLUMNS + "WHERE id = :id" + (" FOR UPDATE" if lock else "")
    result = await session.execute(text(sql), {"id": insight_id})
    return result.mappings().first()


async def mark_sent(
    session: AsyncSession, insight_id: UUID, *, suggestion_id: str, by: UUID | None, at: datetime
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_handover_insight SET state = 'sent', cevanos_suggestion_id = :sid, "
            "sent_by = :by, sent_at = :at WHERE id = :id"
        ),
        {"id": insight_id, "sid": suggestion_id, "by": by, "at": at},
    )


async def dismiss(session: AsyncSession, insight_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_ai_handover_insight SET state = 'dismissed' WHERE id = :id"),
        {"id": insight_id},
    )
