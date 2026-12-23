"""Today briefing reads (AI-native plan Feature 1). Each list is capped and filtered by the
person's team (`team`: None for every team) and to tickets that are theirs or nobody's."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.ai_log import SIMILAR_LOOKUP, Kind
from cedesk.helpdesk.domain.briefing import MAX_ITEMS

_MINE = (
    "(CAST(:team AS uuid) IS NULL OR t.team_id = CAST(:team AS uuid)) "
    "AND (t.assignee_id = :me OR t.assignee_id IS NULL) "
)


def _p(me: UUID, team: UUID | None, **extra: Any) -> dict[str, Any]:
    return {"me": me, "team": team, "limit": MAX_ITEMS, **extra}


async def sla_tickets(
    s: AsyncSession, me: UUID, team: UUID | None, now: datetime
) -> Sequence[RowMapping]:
    """Open tickets with an SLA due within the day or past it, soonest first."""
    result = await s.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.sla_due_at, t.created_at FROM hd_ticket t "  # noqa: S608
            "WHERE t.status = 'open' AND t.merged_into_id IS NULL AND t.sla_due_at IS NOT NULL "
            "AND t.sla_due_at < CAST(:now AS timestamptz) + interval '1 day' AND "
            + _MINE
            + "ORDER BY t.sla_due_at LIMIT :limit"
        ),
        _p(me, team, now=now),
    )  # fmt: skip
    return result.mappings().all()


async def escalated(s: AsyncSession, me: UUID, team: UUID | None) -> Sequence[RowMapping]:
    """AI Triage C15: unresolved escalated tickets, oldest escalation first."""
    result = await s.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.escalated_at, t.escalation_reasons "
            "FROM hd_ticket t WHERE t.escalated_at IS NOT NULL AND t.status <> 'resolved' "
            "AND t.merged_into_id IS NULL AND " + _MINE + "ORDER BY t.escalated_at LIMIT :limit"
        ),
        _p(me, team),
    )
    return result.mappings().all()


async def sla_at_risk(s: AsyncSession, me: UUID, team: UUID | None) -> Sequence[RowMapping]:
    """AI Triage C20: open tickets the risk pass scored high (not yet due within the day:
    those are already in `sla_tickets`)."""
    result = await s.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.sla_due_at, t.sla_risk_factors FROM hd_ticket t "  # noqa: S608
            "WHERE t.status = 'open' AND t.merged_into_id IS NULL AND t.sla_risk = 'high' "
            "AND t.sla_due_at >= now() + interval '1 day' AND "
            + _MINE
            + "ORDER BY t.sla_due_at LIMIT :limit"
        ),
        _p(me, team),
    )
    return result.mappings().all()


async def ready_drafts(s: AsyncSession, me: UUID, team: UUID | None) -> Sequence[RowMapping]:
    result = await s.execute(
        text(
            "SELECT d.id, d.ticket_id, d.confidence, d.created_at, t.number, t.subject "
            "FROM hd_ai_draft d JOIN hd_ticket t ON t.id = d.ticket_id "
            "WHERE d.state = 'ready' AND " + _MINE + "ORDER BY d.created_at LIMIT :limit"
        ),
        _p(me, team),
    )
    return result.mappings().all()


async def proposals(s: AsyncSession, me: UUID, team: UUID | None) -> Sequence[RowMapping]:
    """AI actions waiting for a person (replies are drafts: listed as drafts)."""
    result = await s.execute(
        text(
            "SELECT a.id, a.ticket_id, a.kind, a.reason, a.created_at, t.number, t.subject "
            "FROM hd_ai_action a JOIN hd_ticket t ON t.id = a.ticket_id "
            "WHERE a.state IN ('suggested', 'awaiting_approval') AND a.kind <> 'reply' AND "
            + _MINE + "ORDER BY a.created_at LIMIT :limit"
        ),
        _p(me, team),
    )  # fmt: skip
    return result.mappings().all()


async def incidents(s: AsyncSession, team: UUID | None) -> Sequence[RowMapping]:
    result = await s.execute(
        text(
            "SELECT i.id, i.number, i.title, i.state, i.created_at FROM hd_incident i "
            "WHERE i.state IN ('suggested', 'open') AND (CAST(:team AS uuid) IS NULL "
            "OR i.team_id IS NULL OR i.team_id = CAST(:team AS uuid)) "
            "ORDER BY i.created_at LIMIT :limit"
        ),
        {"team": team, "limit": MAX_ITEMS},
    )
    return result.mappings().all()


async def failed_actions(s: AsyncSession, since: datetime) -> Sequence[RowMapping]:
    """AI actions on tickets that failed (not assistant calls such as a summary)."""
    result = await s.execute(
        text(
            "SELECT a.id, a.ticket_id, a.kind, a.error, a.finished_at, t.number "
            "FROM hd_ai_action a LEFT JOIN hd_ticket t ON t.id = a.ticket_id "
            "WHERE a.state = 'failed' AND a.finished_at >= :since AND a.kind = ANY(:kinds) "
            "ORDER BY a.finished_at LIMIT :limit"
        ),
        {"since": since, "limit": MAX_ITEMS, "kinds": [k.value for k in Kind]},
    )
    return result.mappings().all()


async def numbers(s: AsyncSession, since: datetime) -> dict[str, int]:
    """The last 24 hours, for the "since yesterday" line (counts only)."""
    result = await s.execute(
        text(
            "SELECT "
            "(SELECT count(DISTINCT ticket_id) FROM hd_ai_action WHERE state IN "
            " ('done', 'undone') AND finished_at >= :since AND kind <> :lookup) AS handled, "
            "(SELECT count(*) FROM hd_ai_action WHERE state = 'done' AND kind = 'close' "
            " AND decided_by IS NULL AND finished_at >= :since) AS solved_alone, "
            "(SELECT count(*) FROM hd_ticket WHERE source = 'cevanos' AND created_at >= :since)"
            " AS handed_over, "
            "(SELECT count(*) FROM hd_ai_draft WHERE state = 'ready') AS drafts_ready, "
            "(SELECT count(*) FROM hd_ai_action WHERE state IN ('done', 'undone') "
            " AND autonomy = 'automatic' AND finished_at >= :since) AS auto_actions, "
            "(SELECT count(*) FROM hd_ai_action WHERE undone_at >= :since) AS undone"
        ),
        {"since": since, "lookup": SIMILAR_LOOKUP},
    )
    row = result.mappings().one()
    return {k: int(v or 0) for k, v in row.items()}


async def stored(s: AsyncSession) -> RowMapping | None:
    result = await s.execute(
        text("SELECT built_at, numbers, summary, ai_action_id FROM hd_ai_briefing")
    )
    return result.mappings().first()


async def save(
    s: AsyncSession, workspace_id: UUID, *, built_at: datetime, numbers: dict[str, int],
    summary: str | None,
) -> None:  # fmt: skip
    await s.execute(
        text(
            "INSERT INTO hd_ai_briefing (workspace_id, built_at, numbers, summary) "
            "VALUES (:ws, :at, CAST(:n AS jsonb), :summary) ON CONFLICT (workspace_id) DO "
            "UPDATE SET built_at = EXCLUDED.built_at, numbers = EXCLUDED.numbers, "
            "summary = EXCLUDED.summary"
        ),
        {"ws": workspace_id, "at": built_at, "n": json.dumps(numbers), "summary": summary},
    )
