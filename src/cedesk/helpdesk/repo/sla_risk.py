"""SQL for the SLA breach risk pass (plan C20). Reads the SLA data; writes only the
`sla_risk*` columns."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.reports import IMPORT_SOURCES

HISTORY = timedelta(days=30)


async def running(session: AsyncSession, limit: int) -> Sequence[RowMapping]:
    """Open tickets whose SLA clock runs (Pending waits on the customer: not scored)."""
    result = await session.execute(
        text(
            "SELECT id, team_id, complexity, sla_due_at, first_reply_at FROM hd_ticket "
            "WHERE status = 'open' AND sla_due_at IS NOT NULL AND merged_into_id IS NULL "
            "AND spam_state <> 'confirmed' "
            "AND (source IS NULL OR source <> ALL(CAST(:imported AS text[]))) "
            "ORDER BY sla_due_at LIMIT :limit"
        ),
        {"imported": list(IMPORT_SOURCES), "limit": limit},
    )
    return result.mappings().all()


async def medians(
    session: AsyncSession, now: datetime
) -> dict[tuple[str | None, str], tuple[float, int]]:
    """(team id, clock) -> (median minutes used when met, how many) over 30 days."""
    result = await session.execute(
        text(
            "SELECT team_id, clock, "
            "percentile_cont(0.5) WITHIN GROUP (ORDER BY used_minutes) AS median, "
            "count(*) AS n FROM hd_sla_outcome WHERE outcome = 'met' AND recorded_at >= :since "
            "GROUP BY team_id, clock"
        ),
        {"since": now - HISTORY},
    )
    return {
        (str(r["team_id"]) if r["team_id"] else None, str(r["clock"])): (
            float(r["median"]),
            int(r["n"]),
        )
        for r in result.mappings().all()
    }


async def agents_free(session: AsyncSession) -> dict[str, int]:
    """team id -> its active members available now."""
    result = await session.execute(
        text(
            "SELECT tm.team_id, count(*) AS n FROM hd_team_member tm "
            "JOIN member m ON m.id = tm.member_id "
            "JOIN hd_agent_state a ON a.member_id = tm.member_id "
            "WHERE m.is_active AND a.status = 'available' GROUP BY tm.team_id"
        )
    )
    return {str(r["team_id"]): int(r["n"]) for r in result.mappings().all()}


async def save(
    session: AsyncSession, scores: Mapping[UUID, tuple[str, Mapping[str, Any]]], at: datetime
) -> None:
    """The new scores; tickets no longer scored lose theirs."""
    ids = list(scores)
    await session.execute(
        text(
            "UPDATE hd_ticket t SET sla_risk = v.risk, sla_risk_at = :at, "
            "sla_risk_factors = CAST(v.factors AS jsonb) "
            "FROM unnest(CAST(:ids AS uuid[]), CAST(:risks AS text[]), CAST(:factors AS text[])) "
            "AS v(id, risk, factors) WHERE t.id = v.id "
            "AND (t.sla_risk IS DISTINCT FROM v.risk OR t.sla_risk_factors IS DISTINCT FROM "
            "CAST(v.factors AS jsonb))"
        ),
        {
            "ids": ids,
            "risks": [scores[i][0] for i in ids],
            "factors": [json.dumps(scores[i][1]) for i in ids],
            "at": at,
        },
    )
    await session.execute(
        text(
            "UPDATE hd_ticket SET sla_risk = NULL, sla_risk_at = NULL, sla_risk_factors = NULL "
            "WHERE sla_risk IS NOT NULL AND id <> ALL(CAST(:ids AS uuid[]))"
        ),
        {"ids": ids},
    )
