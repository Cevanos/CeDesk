"""Weekly report summary (AI-native plan Feature 7)."""

import json
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.ai_log import SIMILAR_LOOKUP

_COLUMNS = (
    "SELECT id, period_start, period_end, state, numbers, text, suggestion, ai_action_id, "
    "error, tried_at, regenerated_at, created_at, updated_at FROM hd_ai_summary "
)


async def setting(session: AsyncSession) -> tuple[int, int] | None:
    result = await session.execute(
        text("SELECT weekly_summary_day, weekly_summary_hour FROM hd_ai_settings")
    )
    row = result.first()
    return (int(row[0]), int(row[1])) if row else None


async def save_setting(
    session: AsyncSession, workspace_id: UUID, *, day: int, hour: int, member_id: UUID
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, weekly_summary_day, weekly_summary_hour, "
            "updated_by) VALUES (:ws, :day, :hour, :by) ON CONFLICT (workspace_id) DO UPDATE "
            "SET weekly_summary_day = EXCLUDED.weekly_summary_day, "
            "weekly_summary_hour = EXCLUDED.weekly_summary_hour, "
            "updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {"ws": workspace_id, "day": day, "hour": hour, "by": member_id},
    )


async def get(session: AsyncSession, period_start: date) -> RowMapping | None:
    result = await session.execute(text(_COLUMNS + "WHERE period_start = :p"), {"p": period_start})
    return result.mappings().first()


async def by_id(session: AsyncSession, summary_id: UUID) -> RowMapping | None:
    result = await session.execute(text(_COLUMNS + "WHERE id = :id"), {"id": summary_id})
    return result.mappings().first()


async def latest(session: AsyncSession) -> RowMapping | None:
    """The newest week with something to show."""
    result = await session.execute(
        text(
            _COLUMNS + "WHERE text IS NOT NULL OR state = 'not_enough_data' "
            "ORDER BY period_start DESC LIMIT 1"
        )
    )
    return result.mappings().first()


async def ask(
    session: AsyncSession,
    workspace_id: UUID,
    period_start: date,
    numbers: Mapping[str, Any],
    *,
    now: datetime,
    state: str,
    regenerate: bool = False,
) -> UUID:
    """A week's row asked again (`waiting`) or found too small (`not_enough_data`). The
    text already there stays while a new one is asked for."""
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_summary (workspace_id, period_start, period_end, state, numbers, "
            "tried_at, regenerated_at) VALUES (:ws, CAST(:p AS date), CAST(:p AS date) + 6, "
            ":state, "
            "CAST(:n AS jsonb), CAST(:now AS timestamptz), "
            "CASE WHEN CAST(:regen AS boolean) THEN CAST(:now AS timestamptz) END) "
            "ON CONFLICT (workspace_id, period_start) DO UPDATE SET state = EXCLUDED.state, "
            "numbers = EXCLUDED.numbers, tried_at = EXCLUDED.tried_at, error = NULL, "
            "regenerated_at = coalesce(EXCLUDED.regenerated_at, hd_ai_summary.regenerated_at), "
            "updated_at = now() RETURNING id"
        ),
        {"ws": workspace_id, "p": period_start, "state": state,
         "n": json.dumps(dict(numbers)), "now": now, "regen": regenerate},
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def save_ready(
    session: AsyncSession, summary_id: UUID, *, text_: str, suggestion: str | None,
    action_id: UUID,
) -> None:  # fmt: skip
    await session.execute(
        text(
            "UPDATE hd_ai_summary SET state = 'ready', text = :t, suggestion = :s, "
            "ai_action_id = :a, error = NULL, updated_at = now() WHERE id = :id"
        ),
        {"id": summary_id, "t": text_, "s": suggestion, "a": action_id},
    )


async def note_error(session: AsyncSession, summary_id: UUID, error: str) -> None:
    await session.execute(
        text("UPDATE hd_ai_summary SET error = :e, updated_at = now() WHERE id = :id"),
        {"id": summary_id, "e": error[:300]},
    )


async def give_up(session: AsyncSession, period_start: date, error: str) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_summary SET state = CASE WHEN text IS NULL THEN 'failed' "
            "ELSE 'ready' END, error = :e, updated_at = now() "
            "WHERE period_start = :p AND state = 'waiting'"
        ),
        {"p": period_start, "e": error[:300]},
    )


async def ai_counts(session: AsyncSession, start: datetime, end: datetime) -> dict[str, int]:
    """AI actions in the week by how they ended."""
    result = await session.execute(
        text(
            "SELECT state, count(*) FROM hd_ai_action WHERE created_at >= :a AND created_at < :b "
            "AND kind <> :lookup GROUP BY state"
        ),
        {"a": start, "b": end, "lookup": SIMILAR_LOOKUP},
    )
    return {str(r[0]): int(r[1]) for r in result.all()}
