"""SQL for one customer, one issue (differentiator plan #1): duplicate candidates, the
"not a duplicate" dismissals, and the tickets and messages of an issue. Always run inside
a `workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.duplicates import TEXT_CHARS, WINDOW_DEFAULT

Row = RowMapping

_FIRST_TEXT = (
    "(SELECT left(m.body, :chars) FROM hd_message m WHERE m.ticket_id = t.id "
    "AND m.kind = 'customer' ORDER BY m.created_at, m.id LIMIT 1) AS first_text"
)

_COLUMNS = (
    "SELECT t.id, t.number, t.subject, t.topic, t.channel, t.fields, t.status, t.language, "
    "t.ai_intent, "
    "t.contact_id, t.parent_id, t.team_id, t.assignee_id, a.name AS assignee_name, "
    "tm.name AS team_name, t.created_at, " + _FIRST_TEXT + " "
    "FROM hd_ticket t LEFT JOIN member a ON a.id = t.assignee_id "
    "LEFT JOIN hd_team tm ON tm.id = t.team_id "
)


async def window_days(session: AsyncSession) -> int:
    result = await session.execute(
        text("SELECT duplicate_window_days FROM hd_triage_settings"),
    )
    found = result.scalar_one_or_none()
    return int(found) if found is not None else WINDOW_DEFAULT


async def save_window(session: AsyncSession, workspace_id: UUID, days: int, by: UUID) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_triage_settings (workspace_id, duplicate_window_days, updated_by) "
            "VALUES (:ws, :days, :by) ON CONFLICT (workspace_id) DO UPDATE SET "
            "duplicate_window_days = EXCLUDED.duplicate_window_days, "
            "updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {"ws": workspace_id, "days": days, "by": by},
    )


async def facts(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(
        text(_COLUMNS + "WHERE t.id = :id"),
        {"id": ticket_id, "chars": TEXT_CHARS},
    )
    return result.mappings().first()


async def candidates(
    session: AsyncSession,
    ticket: Row,
    *,
    days: int,
    limit: int,
    visible_team: UUID | None,
) -> Sequence[Row]:
    """A `team_only` role sees only its team's tickets (`:vt`); None means every ticket.

    The same customer's other open or pending tickets from the last `days`, newest
    first: not merged, not this ticket's parent or child, not linked to it, and not
    dismissed with it. Only tickets the caller may see."""
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.topic, t.channel, t.fields, t.status, t.language, "
            "t.ai_intent, "
            "t.contact_id, t.parent_id, t.team_id, t.assignee_id, a.name AS assignee_name, "
            "tm.name AS team_name, t.created_at, "
            "(SELECT left(m.body, :chars) FROM hd_message m WHERE m.ticket_id = t.id "
            "AND m.kind = 'customer' ORDER BY m.created_at, m.id LIMIT 1) AS first_text "
            "FROM hd_ticket t LEFT JOIN member a ON a.id = t.assignee_id "
            "LEFT JOIN hd_team tm ON tm.id = t.team_id "
            "WHERE t.contact_id = :contact AND t.id <> :id "
            "AND t.status IN ('open', 'pending') AND t.merged_into_id IS NULL "
            "AND t.created_at >= now() - make_interval(days => :days) "
            "AND t.parent_id IS DISTINCT FROM :id "
            "AND t.id IS DISTINCT FROM CAST(:parent AS uuid) "
            "AND NOT EXISTS (SELECT 1 FROM hd_link l WHERE (l.ticket_a = :id "
            "  AND l.ticket_b = t.id) OR (l.ticket_b = :id AND l.ticket_a = t.id)) "
            "AND NOT EXISTS (SELECT 1 FROM hd_duplicate_dismissal d WHERE (d.ticket_a = :id "
            "  AND d.ticket_b = t.id) OR (d.ticket_b = :id AND d.ticket_a = t.id)) "
            "AND (CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid)) "
            "ORDER BY t.created_at DESC, t.id DESC LIMIT :limit"
        ),
        {
            "id": ticket["id"],
            "contact": ticket["contact_id"],
            "parent": ticket["parent_id"],
            "days": days,
            "limit": limit,
            "vt": visible_team,
            "chars": TEXT_CHARS,
        },
    )
    return result.mappings().all()


async def dismiss(
    session: AsyncSession, workspace_id: UUID, a: UUID, b: UUID, by: UUID | None
) -> bool:
    """False when the pair was already dismissed."""
    result = await session.execute(
        text(
            "INSERT INTO hd_duplicate_dismissal (workspace_id, ticket_a, ticket_b, dismissed_by) "
            "VALUES (:ws, :a, :b, :by) ON CONFLICT (workspace_id, ticket_a, ticket_b) "
            "DO NOTHING RETURNING id"
        ),
        {"ws": workspace_id, "a": a, "b": b, "by": by},
    )
    return result.first() is not None


async def group(
    session: AsyncSession, ticket_id: UUID, limit: int, visible_team: UUID | None
) -> Sequence[Row]:
    """The issue's tickets: this one, the ones linked to it, its children, and the ones
    merged into it, oldest first. Only the ones the caller may see (this one always:
    the caller opened it)."""
    result = await session.execute(
        text(
            "WITH g (id, relation) AS ("
            "  SELECT CAST(:id AS uuid), 'this' "
            "  UNION SELECT CASE WHEN l.ticket_a = :id THEN l.ticket_b ELSE l.ticket_a END, "
            "  'linked' FROM hd_link l WHERE l.ticket_a = :id OR l.ticket_b = :id "
            "  UNION SELECT c.id, 'child' FROM hd_ticket c WHERE c.parent_id = :id "
            "  UNION SELECT c.id, 'merged' FROM hd_ticket c WHERE c.merged_into_id = :id) "
            "SELECT DISTINCT ON (t.id) t.id, t.number, t.subject, t.status, t.channel, "
            "t.assignee_id, a.name AS assignee_name, t.team_id, t.merged_into_id, t.created_at, "
            "g.relation FROM g JOIN hd_ticket t ON t.id = g.id "
            "LEFT JOIN member a ON a.id = t.assignee_id "
            "WHERE g.relation = 'this' "
            "OR CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid) "
            "ORDER BY t.id, array_position(ARRAY['this', 'merged', 'linked', 'child'], "
            "g.relation) LIMIT :limit"
        ),
        {"id": ticket_id, "limit": limit, "vt": visible_team},
    )
    rows = list(result.mappings().all())
    rows.sort(key=lambda r: (r["created_at"], r["number"]))
    return rows


async def timeline(
    session: AsyncSession,
    ticket_ids: Sequence[UUID],
    *,
    limit: int,
    before: tuple[datetime, UUID] | None,
) -> Sequence[Row]:
    """The tickets' messages (not the grey system lines), newest first, `limit` + 1 so
    the caller knows if there is another page."""
    at, last_id = before if before is not None else (None, None)
    result = await session.execute(
        text(
            "SELECT m.id, m.ticket_id, t.number AS ticket_number, t.channel, m.kind, m.body, "
            "m.author_member_id, m.author_name, m.created_at "
            "FROM hd_message m JOIN hd_ticket t ON t.id = m.ticket_id "
            "WHERE m.ticket_id = ANY(:ids) AND m.kind <> 'system' "
            "AND (CAST(:at AS timestamptz) IS NULL "
            "     OR (m.created_at, m.id) < (CAST(:at AS timestamptz), CAST(:last AS uuid))) "
            "ORDER BY m.created_at DESC, m.id DESC LIMIT :limit"
        ),
        {"ids": list(ticket_ids), "at": at, "last": last_id, "limit": limit + 1},
    )
    return result.mappings().all()
