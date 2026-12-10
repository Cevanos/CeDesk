"""SQL for help-center gaps (AI-native plan Feature 9). Always run inside a
`workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.help_gaps import Edit, Gap

Row = RowMapping


# Searches that found nothing (no AI) -------------------------------------------------------


async def add_miss(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    query: str,
    locale: str | None,
    visitor_hash: bytes | None,
    now: datetime,
    repeat_after: datetime,
) -> bool:
    """False when this visitor searched the same words since `repeat_after`."""
    result = await session.execute(
        text(
            "INSERT INTO hd_search_miss (workspace_id, query, locale, visitor_hash, at) "
            "SELECT :ws, :q, :locale, CAST(:visitor AS bytea), :now WHERE CAST(:visitor AS bytea) "
            "IS NULL OR NOT EXISTS (SELECT 1 FROM hd_search_miss m WHERE m.query = :q "
            "AND m.visitor_hash = CAST(:visitor AS bytea) AND m.at >= :since) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "q": query,
            "locale": locale,
            "visitor": visitor_hash,
            "now": now,
            "since": repeat_after,
        },
    )
    return result.first() is not None


async def misses(
    session: AsyncSession, start: datetime, end: datetime, limit: int
) -> Sequence[Row]:
    """The searches that found nothing in [start, end), most asked first."""
    result = await session.execute(
        text(
            "SELECT query, count(*) AS count, count(DISTINCT visitor_hash) AS visitors, "
            "max(at) AS last_at, array_remove(array_agg(DISTINCT locale), NULL) AS locales "
            "FROM hd_search_miss WHERE at >= :start AND at < :end GROUP BY query "
            "ORDER BY count(*) DESC, max(at) DESC LIMIT :limit"
        ),
        {"start": start, "end": end, "limit": limit},
    )
    return result.mappings().all()


async def prune_misses(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(
        text("DELETE FROM hd_search_miss WHERE at < :before"), {"before": before}
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def vote_reasons(session: AsyncSession, article_id: UUID, limit: int) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT reason, locale, voted_at FROM hd_article_vote WHERE article_id = :id "
            "AND reason IS NOT NULL ORDER BY voted_at DESC LIMIT :limit"
        ),
        {"id": article_id, "limit": limit},
    )
    return result.mappings().all()


# What the nightly check sends --------------------------------------------------------------


async def recent_subjects(session: AsyncSession, since: datetime, limit: int) -> Sequence[Row]:
    """The newest tickets' ids and subjects (not merged, not of an erased customer)."""
    result = await session.execute(
        text(
            "SELECT t.id, t.subject FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE t.created_at >= :since AND t.merged_into_id IS NULL AND c.erased_at IS NULL "
            "ORDER BY t.created_at DESC, t.id DESC LIMIT :limit"
        ),
        {"since": since, "limit": limit},
    )
    return result.mappings().all()


async def article_titles(session: AsyncSession, limit: int) -> Sequence[Row]:
    result = await session.execute(
        text("SELECT id, title, status FROM hd_article ORDER BY updated_at DESC LIMIT :limit"),
        {"limit": limit},
    )
    return result.mappings().all()


async def kept_gap_titles(session: AsyncSession) -> list[str]:
    """Gaps a person drafted or dismissed: not suggested again."""
    result = await session.execute(
        text("SELECT title FROM hd_ai_gap WHERE state IN ('drafted', 'dismissed')")
    )
    return [str(t) for t in result.scalars().all()]


async def replace_open_gaps(
    session: AsyncSession, workspace_id: UUID, gaps: Sequence[Gap], action_id: UUID | None
) -> int:
    """Tonight's gaps replace the open ones (drafted and dismissed ones stay)."""
    await session.execute(text("DELETE FROM hd_ai_gap WHERE state = 'open'"))
    for g in gaps:
        await session.execute(
            text(
                "INSERT INTO hd_ai_gap (workspace_id, title, question_count, example_ticket_ids, "
                "example_searches, draft_title, draft_body, confidence, ai_action_id) VALUES "
                "(:ws, :title, :count, CAST(:ids AS uuid[]), CAST(:searches AS text[]), "
                ":dt, :db, :conf, :action)"
            ),
            {
                "ws": workspace_id,
                "title": g.title,
                "count": g.question_count,
                "ids": list(g.ticket_ids),
                "searches": list(g.searches),
                "dt": g.draft_title,
                "db": g.draft_body,
                "conf": g.confidence,
                "action": action_id,
            },
        )
    return len(gaps)


async def edit_candidates(
    session: AsyncSession, since: datetime, min_not_helpful: int, limit: int
) -> Sequence[Row]:
    """Articles with many "not helpful" votes since `since` and no suggestion newer than
    their last vote."""
    result = await session.execute(
        text(
            "SELECT a.id, a.title, a.body, "
            "count(*) FILTER (WHERE v.helpful) AS helpful, "
            "count(*) FILTER (WHERE NOT v.helpful) AS not_helpful "
            "FROM hd_article a JOIN hd_article_vote v ON v.article_id = a.id "
            "LEFT JOIN hd_ai_article_edit e ON e.article_id = a.id "
            "WHERE v.voted_at >= :since GROUP BY a.id, a.title, a.body, e.created_at "
            "HAVING count(*) FILTER (WHERE NOT v.helpful) >= :min "
            "AND (e.created_at IS NULL OR e.created_at < max(v.voted_at)) "
            "ORDER BY count(*) FILTER (WHERE NOT v.helpful) DESC LIMIT :limit"
        ),
        {"since": since, "min": min_not_helpful, "limit": limit},
    )
    return result.mappings().all()


async def save_edit(
    session: AsyncSession,
    workspace_id: UUID,
    article_id: UUID,
    edit: Edit,
    *,
    not_helpful: int,
    action_id: UUID | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_article_edit (workspace_id, article_id, title, body, reason, "
            "not_helpful, ai_action_id) VALUES (:ws, :id, :title, :body, :reason, :n, :action) "
            "ON CONFLICT (workspace_id, article_id) DO UPDATE SET title = EXCLUDED.title, "
            "body = EXCLUDED.body, reason = EXCLUDED.reason, not_helpful = EXCLUDED.not_helpful, "
            "ai_action_id = EXCLUDED.ai_action_id, created_at = now()"
        ),
        {
            "ws": workspace_id,
            "id": article_id,
            "title": edit.title,
            "body": edit.body,
            "reason": edit.reason,
            "n": not_helpful,
            "action": action_id,
        },
    )


async def edit_for(session: AsyncSession, article_id: UUID) -> Row | None:
    result = await session.execute(
        text(
            "SELECT article_id, title, body, reason, not_helpful, created_at "
            "FROM hd_ai_article_edit WHERE article_id = :id"
        ),
        {"id": article_id},
    )
    return result.mappings().first()


# Gaps for people ---------------------------------------------------------------------------


async def gaps(session: AsyncSession, state: str | None) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT id, title, question_count, example_ticket_ids, example_searches, "
            "draft_title, draft_body, article_id, state, confidence, created_at, updated_at "
            "FROM hd_ai_gap WHERE CAST(:state AS text) IS NULL OR state = CAST(:state AS text) "
            "ORDER BY state = 'open' DESC, question_count DESC, created_at DESC LIMIT 100"
        ),
        {"state": state},
    )
    return result.mappings().all()


async def gap(session: AsyncSession, gap_id: UUID, *, lock: bool = False) -> Row | None:
    sql = (
        "SELECT * FROM hd_ai_gap WHERE id = :id FOR UPDATE"
        if lock
        else "SELECT * FROM hd_ai_gap WHERE id = :id"
    )
    result = await session.execute(text(sql), {"id": gap_id})
    return result.mappings().first()


async def ticket_briefs(
    session: AsyncSession, ids: Sequence[UUID], visible_team: UUID | None
) -> Sequence[Row]:
    """The example tickets the person may open (a `team_only` role: its team's)."""
    if not ids:
        return []
    result = await session.execute(
        text(
            "SELECT id, number, subject FROM hd_ticket WHERE id = ANY(:ids) "
            "AND (CAST(:vt AS uuid) IS NULL OR team_id = CAST(:vt AS uuid))"
        ),
        {"ids": list(ids), "vt": visible_team},
    )
    return result.mappings().all()


async def set_gap_state(
    session: AsyncSession, gap_id: UUID, state: str, article_id: UUID | None = None
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_gap SET state = :state, article_id = coalesce(:article, article_id), "
            "updated_at = now() WHERE id = :id"
        ),
        {"id": gap_id, "state": state, "article": article_id},
    )


async def ran_at(session: AsyncSession) -> datetime | None:
    result = await session.execute(text("SELECT help_gaps_at FROM hd_ai_settings"))
    found = result.scalar_one_or_none()
    return found if isinstance(found, datetime) else None


async def set_ran_at(session: AsyncSession, workspace_id: UUID, at: datetime) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, help_gaps_at) VALUES (:ws, :at) "
            "ON CONFLICT (workspace_id) DO UPDATE SET help_gaps_at = EXCLUDED.help_gaps_at"
        ),
        {"ws": workspace_id, "at": at},
    )
