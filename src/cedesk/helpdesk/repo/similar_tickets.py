"""SQL for similar tickets (AI Triage C26). Always inside a `workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import similar_tickets as rules

# A ticket that may be in the index: not merged away, its customer not erased.
_KEEP = (
    "t.merged_into_id IS NULL AND NOT EXISTS (SELECT 1 FROM hd_contact c "
    "WHERE c.id = t.contact_id AND c.erased_at IS NOT NULL)"
)
_SHOWN = "SELECT t.id, t.number, t.subject, t.status, t.team_id, t.resolved_at FROM hd_ticket t "


async def to_index(session: AsyncSession, limit: int) -> Sequence[RowMapping]:
    """Resolved tickets whose summary is not in the index yet (or is older than their
    last resolve), with the summary and intent of their latest stored run."""
    result = await session.execute(
        text(
            "SELECT t.id, t.resolved_at, r.summary, r.intent FROM hd_ticket t "  # noqa: S608
            "JOIN LATERAL (SELECT x.summary, x.intent FROM hd_ai_triage x "
            " WHERE x.ticket_id = t.id AND x.summary IS NOT NULL "
            " AND x.status IN ('applied', 'stored_only') ORDER BY x.seq DESC LIMIT 1) r ON true "
            f"WHERE t.status = 'resolved' AND {_KEEP} "
            "AND (t.indexed_at IS NULL OR t.indexed_at < t.resolved_at) "
            "ORDER BY t.resolved_at LIMIT :limit"
        ),
        {"limit": limit},
    )
    return result.mappings().all()


async def to_remove(session: AsyncSession, limit: int, *, everything: bool) -> list[UUID]:
    """Indexed tickets that must leave the index: merged away or the customer erased
    (`everything`: all of them, the index was switched off)."""
    where = "true" if everything else f"NOT ({_KEEP})"
    result = await session.execute(
        text(
            f"SELECT t.id FROM hd_ticket t WHERE t.indexed_at IS NOT NULL AND {where} "  # noqa: S608
            "LIMIT :limit"
        ),
        {"limit": limit},
    )
    return [UUID(str(x)) for x in result.scalars()]


async def mark(session: AsyncSession, ids: Sequence[UUID], at: datetime | None) -> None:
    """`indexed_at` for these tickets (None: no longer in the index)."""
    if ids:
        await session.execute(
            text("UPDATE hd_ticket SET indexed_at = :at WHERE id = ANY(:ids)"),
            {"ids": list(ids), "at": at},
        )


async def kept(session: AsyncSession, ids: Sequence[UUID]) -> set[UUID]:
    """Of these ids, the tickets that may stay in the index (exist, not merged, not erased)."""
    if not ids:
        return set()
    result = await session.execute(
        text(f"SELECT t.id FROM hd_ticket t WHERE t.id = ANY(:ids) AND {_KEEP}"),  # noqa: S608
        {"ids": list(ids)},
    )
    return {UUID(str(x)) for x in result.scalars()}


async def shown(session: AsyncSession, ids: Sequence[UUID]) -> dict[UUID, RowMapping]:
    if not ids:
        return {}
    result = await session.execute(
        text(_SHOWN + f"WHERE t.id = ANY(:ids) AND {_KEEP}"), {"ids": list(ids)}
    )
    return {UUID(str(r["id"])): r for r in result.mappings()}


async def fallback(
    session: AsyncSession, ticket_id: UUID, intent: str, values: Sequence[str],
    since: datetime, limit: int, *, contact_id: UUID | None = None,
    words: Sequence[str] = (),
) -> Sequence[RowMapping]:  # fmt: skip
    """CeDesk's own match (`domain/similar_tickets.py`): the newest same-intent tickets in
    the window, scored by a shared entity value, the same customer, shared words and
    being resolved; those at the minimum or above, best first."""
    result = await session.execute(
        text(
            "SELECT id, number, subject, status, team_id, resolved_at, score FROM ("  # noqa: S608
            "SELECT t.id, t.number, t.subject, t.status, t.team_id, t.resolved_at, "
            "t.created_at, "
            "(CASE WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(r.entities, "
            "'[]'::jsonb)) e WHERE lower(e->>'value') = ANY(:values)) THEN :p_entity ELSE 0 "
            "END) + (CASE WHEN t.contact_id = :contact THEN :p_contact ELSE 0 END) "
            "+ least(:p_words, (SELECT count(*) FROM unnest(CAST(:words AS text[])) w "
            "WHERE to_tsvector('simple', coalesce(t.subject, '') || ' ' || "
            "coalesce(r.summary, '')) @@ to_tsquery('simple', w))) "
            "+ (CASE WHEN t.status = 'resolved' THEN :p_resolved ELSE 0 END) AS score "
            "FROM hd_ticket t LEFT JOIN hd_ai_triage r ON r.id = t.ai_triage_id "
            f"WHERE t.id <> :id AND t.ai_intent = :intent AND t.created_at >= :since AND {_KEEP} "
            "ORDER BY t.created_at DESC LIMIT :candidates) x "
            "WHERE score >= :min ORDER BY score DESC, created_at DESC LIMIT :limit"
        ),
        {"id": ticket_id, "intent": intent, "values": list(values), "since": since,
         "limit": limit, "contact": contact_id, "words": list(words),
         "p_entity": rules.SHARES_ENTITY, "p_contact": rules.SAME_CONTACT,
         "p_words": rules.WORDS_POINTS_MAX, "p_resolved": rules.RESOLVED,
         "min": rules.LOCAL_SCORE_MIN, "candidates": rules.CANDIDATES},
    )  # fmt: skip
    return result.mappings().all()


async def checked_at(session: AsyncSession) -> datetime | None:
    result = await session.execute(text("SELECT index_checked_at FROM hd_triage_settings"))
    return result.scalar_one_or_none()


async def set_checked_at(session: AsyncSession, at: datetime) -> None:
    await session.execute(text("UPDATE hd_triage_settings SET index_checked_at = :at"),
                          {"at": at})  # fmt: skip
