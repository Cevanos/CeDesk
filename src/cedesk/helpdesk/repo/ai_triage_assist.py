"""SQL for AI Triage Phase 3's agent help (C27, C28, C30, C31). Always inside a
`workspace_session` (RLS keeps every query to the workspace)."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession


async def insert_macro_use(
    session: AsyncSession, workspace_id: UUID, *, macro_id: UUID, ticket_id: UUID,
    member_id: UUID | None,
) -> None:  # fmt: skip
    """C30: a person ran this macro on this ticket; the ticket's AI intent is kept with it."""
    await session.execute(
        text(
            "INSERT INTO hd_macro_use (workspace_id, macro_id, ticket_id, member_id, intent) "
            "SELECT :ws, :macro, t.id, :member, t.ai_intent FROM hd_ticket t WHERE t.id = :ticket"
        ),
        {"ws": workspace_id, "macro": macro_id, "ticket": ticket_id, "member": member_id},
    )


async def macros_used_for(
    session: AsyncSession, intent: str, since: datetime, *, min_uses: int, limit: int
) -> Sequence[RowMapping]:
    """The macros people ran most on tickets of this intent (most used first)."""
    result = await session.execute(
        text(
            "SELECT m.id, m.name, count(*) AS uses FROM hd_macro_use u "
            "JOIN hd_macro m ON m.id = u.macro_id "
            "WHERE u.intent = :intent AND u.used_at >= :since "
            "GROUP BY m.id, m.name HAVING count(*) >= :min "
            "ORDER BY count(*) DESC, m.name LIMIT :limit"
        ),
        {"intent": intent, "since": since, "min": min_uses, "limit": limit},
    )
    return result.mappings().all()


async def macros_named(session: AsyncSession, ids: Sequence[UUID]) -> dict[str, str]:
    """id -> name, for the macros that still exist."""
    if not ids:
        return {}
    result = await session.execute(
        text("SELECT id, name FROM hd_macro WHERE id = ANY(:ids)"), {"ids": list(ids)}
    )
    return {str(r["id"]): str(r["name"]) for r in result.mappings()}


async def published_articles(session: AsyncSession, ids: Sequence[UUID]) -> dict[str, RowMapping]:
    """id -> (title, slug), for the articles that are still published."""
    if not ids:
        return {}
    result = await session.execute(
        text(
            "SELECT id, title, slug FROM hd_article WHERE id = ANY(:ids) AND status = 'published'"
        ),
        {"ids": list(ids)},
    )
    return {str(r["id"]): r for r in result.mappings()}


# C27: who could take this ticket (CeDesk's own data only)


async def agent_history(
    session: AsyncSession, ids: Sequence[UUID], intent: str | None, since: datetime
) -> dict[UUID, RowMapping]:
    """member id -> (same_intent resolved since, csat_avg, csat_count)."""
    if not ids:
        return {}
    result = await session.execute(
        text(
            "SELECT m.id AS member_id, "
            "(SELECT count(*) FROM hd_ticket t WHERE t.assignee_id = m.id "
            " AND t.status = 'resolved' AND t.resolved_at >= :since "
            " AND t.merged_into_id IS NULL AND t.ai_intent = CAST(:intent AS text)) "
            "AS same_intent, "
            "(SELECT avg(r.score) FROM hd_csat r JOIN hd_ticket t ON t.id = r.ticket_id "
            " WHERE t.assignee_id = m.id AND r.rated_at >= :since) AS csat_avg, "
            "(SELECT count(*) FROM hd_csat r JOIN hd_ticket t ON t.id = r.ticket_id "
            " WHERE t.assignee_id = m.id AND r.rated_at >= :since) AS csat_count "
            "FROM member m WHERE m.id = ANY(:ids)"
        ),
        {"ids": list(ids), "intent": intent, "since": since},
    )
    return {UUID(str(r["member_id"])): r for r in result.mappings()}


async def on_leave_now(session: AsyncSession, ids: Sequence[UUID], now: datetime) -> set[UUID]:
    if not ids:
        return set()
    result = await session.execute(
        text(
            "SELECT DISTINCT member_id FROM hd_agent_leave WHERE member_id = ANY(:ids) "
            "AND (status IN ('activating', 'active') "
            "     OR (status = 'scheduled' AND starts_at <= :now AND ends_at > :now))"
        ),
        {"ids": list(ids), "now": now},
    )
    return {UUID(str(x)) for x in result.scalars()}
