"""SQL for incidents (differentiator plan #6). Always run inside a `workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.incidents import THRESHOLD_DEFAULT, WINDOW_DEFAULT

Row = RowMapping

RECENT_MAX = 5_000  # tickets read per detection pass


async def settings(session: AsyncSession) -> tuple[int, int]:
    """(threshold, window minutes)."""
    result = await session.execute(
        text("SELECT incident_threshold, incident_window_minutes FROM hd_triage_settings")
    )
    row = result.first()
    if row is None:
        return THRESHOLD_DEFAULT, WINDOW_DEFAULT
    return int(row[0]), int(row[1])


async def save_settings(
    session: AsyncSession, workspace_id: UUID, threshold: int, window: int, by: UUID
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_triage_settings (workspace_id, incident_threshold, "
            "incident_window_minutes, updated_by) VALUES (:ws, :threshold, :window, :by) "
            "ON CONFLICT (workspace_id) DO UPDATE SET "
            "incident_threshold = EXCLUDED.incident_threshold, "
            "incident_window_minutes = EXCLUDED.incident_window_minutes, "
            "updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {"ws": workspace_id, "threshold": threshold, "window": window, "by": by},
    )


async def recent_tickets(session: AsyncSession, minutes: int) -> Sequence[Row]:
    """The open tickets created in the last `minutes` that are in no active incident,
    newest first."""
    result = await session.execute(
        text(
            "SELECT t.id, t.topic, t.tags, t.ai_intent FROM hd_ticket t "
            "WHERE t.created_at >= now() - make_interval(mins => :minutes) "
            "AND t.status <> 'resolved' AND t.merged_into_id IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM hd_incident_ticket i "
            "                WHERE i.ticket_id = t.id AND i.active) "
            "ORDER BY t.created_at DESC, t.id DESC LIMIT :limit"
        ),
        {"minutes": minutes, "limit": RECENT_MAX},
    )
    return result.mappings().all()


async def active_keys(session: AsyncSession) -> list[tuple[str, str]]:
    result = await session.execute(
        text(
            "SELECT kind, value FROM hd_incident "
            "WHERE state IN ('suggested', 'open') AND kind IS NOT NULL"
        )
    )
    return [(str(r[0]), str(r[1])) for r in result.all()]


async def next_number(session: AsyncSession, workspace_id: UUID) -> int:
    """INC-1, INC-2, ... The row lock makes two creates in parallel take turns."""
    result = await session.execute(
        text(
            "INSERT INTO hd_counter (workspace_id, next_incident_number) VALUES (:ws, 2) "
            "ON CONFLICT (workspace_id) DO UPDATE "
            "SET next_incident_number = hd_counter.next_incident_number + 1, "
            "updated_at = now() RETURNING next_incident_number - 1"
        ),
        {"ws": workspace_id},
    )
    return int(result.scalar_one())


async def insert(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    number: int,
    title: str,
    state: str,
    kind: str | None,
    value: str | None,
    owner_id: UUID | None,
    team_id: UUID | None,
    by: UUID | None,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_incident (workspace_id, number, title, state, kind, value, "
            "owner_id, team_id, created_by) VALUES (:ws, :number, :title, :state, :kind, "
            ":value, :owner, :team, :by) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "number": number,
            "title": title,
            "state": state,
            "kind": kind,
            "value": value,
            "owner": owner_id,
            "team": team_id,
            "by": by,
        },
    )
    return UUID(str(result.scalar_one()))


async def add_tickets(
    session: AsyncSession,
    workspace_id: UUID,
    incident_id: UUID,
    ticket_ids: Sequence[UUID],
    by: UUID | None,
) -> list[UUID]:
    """Adds the tickets that are in no active incident yet; returns the ones added."""
    result = await session.execute(
        text(
            "INSERT INTO hd_incident_ticket (workspace_id, incident_id, ticket_id, added_by) "
            "SELECT :ws, :incident, t.id, :by FROM hd_ticket t WHERE t.id = ANY(:ids) "
            "ON CONFLICT DO NOTHING RETURNING ticket_id"
        ),
        {"ws": workspace_id, "incident": incident_id, "ids": list(ticket_ids), "by": by},
    )
    return [r[0] for r in result.all()]


async def matching_new(
    session: AsyncSession, incident: Row, window_minutes: int, limit: int
) -> list[UUID]:
    """Open tickets with the incident's topic or tag, created since its window began, in
    no active incident."""
    result = await session.execute(
        text(
            "SELECT t.id FROM hd_ticket t "
            "WHERE t.created_at >= CAST(:since AS timestamptz) "
            "  - make_interval(mins => :minutes) "
            "AND t.status <> 'resolved' AND t.merged_into_id IS NULL "
            "AND ((:kind = 'topic' AND t.topic = :value) "
            "  OR (:kind = 'intent' AND t.ai_intent = :value) "
            "  OR (:kind = 'tag' AND EXISTS (SELECT 1 FROM unnest(t.tags) g "
            "                                WHERE lower(g) = lower(:value)))) "
            "AND NOT EXISTS (SELECT 1 FROM hd_incident_ticket i "
            "                WHERE i.ticket_id = t.id AND i.active) "
            "ORDER BY t.created_at, t.id LIMIT :limit"
        ),
        {
            "since": incident["created_at"],
            "minutes": window_minutes,
            "kind": incident["kind"],
            "value": incident["value"],
            "limit": limit,
        },
    )
    return [r[0] for r in result.all()]


async def active_with_key(session: AsyncSession) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT id, number, kind, value, created_at FROM hd_incident "
            "WHERE state IN ('suggested', 'open') AND kind IS NOT NULL "
            "ORDER BY created_at, id"
        )
    )
    return result.mappings().all()


async def remove_ticket(session: AsyncSession, incident_id: UUID, ticket_id: UUID) -> bool:
    result = await session.execute(
        text(
            "DELETE FROM hd_incident_ticket WHERE incident_id = :i AND ticket_id = :t "
            "RETURNING ticket_id"
        ),
        {"i": incident_id, "t": ticket_id},
    )
    return result.first() is not None


async def set_active(session: AsyncSession, incident_id: UUID, active: bool) -> int:
    """Returns how many of its tickets changed; reactivating skips (and drops) tickets
    another active incident took meanwhile."""
    if not active:
        result = await session.execute(
            text(
                "UPDATE hd_incident_ticket SET active = false "
                "WHERE incident_id = :i AND active RETURNING ticket_id"
            ),
            {"i": incident_id},
        )
        return len(result.all())
    await session.execute(
        text(
            "DELETE FROM hd_incident_ticket x WHERE x.incident_id = :i AND NOT x.active "
            "AND EXISTS (SELECT 1 FROM hd_incident_ticket y WHERE y.ticket_id = x.ticket_id "
            "            AND y.active)"
        ),
        {"i": incident_id},
    )
    result = await session.execute(
        text(
            "UPDATE hd_incident_ticket SET active = true "
            "WHERE incident_id = :i AND NOT active RETURNING ticket_id"
        ),
        {"i": incident_id},
    )
    return len(result.all())


_INCIDENT = (
    "SELECT i.id, i.number, i.title, i.state, i.kind, i.value, i.owner_id, "
    "o.name AS owner_name, i.team_id, tm.name AS team_name, i.customer_update, "
    "i.updates_sent, i.created_by, c.name AS created_by_name, i.created_at, i.updated_at, "
    "i.resolved_at, "
    "(SELECT count(*) FROM hd_incident_ticket x WHERE x.incident_id = i.id) AS ticket_count, "
    "(SELECT count(*) FROM hd_incident_ticket x JOIN hd_ticket t ON t.id = x.ticket_id "
    " WHERE x.incident_id = i.id AND t.status <> 'resolved') AS open_ticket_count "
    "FROM hd_incident i LEFT JOIN member o ON o.id = i.owner_id "
    "LEFT JOIN hd_team tm ON tm.id = i.team_id LEFT JOIN member c ON c.id = i.created_by "
)


async def get(session: AsyncSession, incident_id: UUID, *, lock: bool = False) -> Row | None:
    if lock:
        await session.execute(
            text("SELECT 1 FROM hd_incident WHERE id = :id FOR UPDATE"), {"id": incident_id}
        )
    result = await session.execute(text(_INCIDENT + "WHERE i.id = :id"), {"id": incident_id})
    return result.mappings().first()


async def page(
    session: AsyncSession,
    *,
    state: str | None,
    limit: int,
    before: tuple[datetime, UUID] | None,
) -> Sequence[Row]:
    """Newest first, `limit` + 1."""
    at, last = before if before is not None else (None, None)
    result = await session.execute(
        text(
            _INCIDENT + "WHERE (CAST(:state AS text) IS NULL OR i.state = CAST(:state AS text)) "
            "AND (CAST(:at AS timestamptz) IS NULL "
            "     OR (i.created_at, i.id) < (CAST(:at AS timestamptz), CAST(:last AS uuid))) "
            "ORDER BY i.created_at DESC, i.id DESC LIMIT :limit"
        ),
        {"state": state, "at": at, "last": last, "limit": limit + 1},
    )
    return result.mappings().all()


async def tickets(session: AsyncSession, incident_id: UUID, limit: int) -> Sequence[Row]:
    """The incident's tickets, oldest first, with what an update or a resolve needs."""
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.status, t.channel, t.team_id, "
            "t.merged_into_id, t.accepted, a.name AS assignee_name, x.added_at, "
            "c.erased_at IS NOT NULL AS customer_erased "
            "FROM hd_incident_ticket x JOIN hd_ticket t ON t.id = x.ticket_id "
            "JOIN hd_contact c ON c.id = t.contact_id "
            "LEFT JOIN member a ON a.id = t.assignee_id "
            "WHERE x.incident_id = :i ORDER BY t.created_at, t.id LIMIT :limit"
        ),
        {"i": incident_id, "limit": limit},
    )
    return result.mappings().all()


async def update(
    session: AsyncSession,
    incident_id: UUID,
    *,
    title: str,
    state: str,
    owner_id: UUID | None,
    team_id: UUID | None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_incident SET title = :title, state = :state, owner_id = :owner, "
            "team_id = :team, updated_at = now(), "
            "resolved_at = CASE WHEN :state = 'resolved' THEN coalesce(resolved_at, now()) "
            "ELSE NULL END WHERE id = :id"
        ),
        {"id": incident_id, "title": title, "state": state, "owner": owner_id, "team": team_id},
    )


async def record_update(session: AsyncSession, incident_id: UUID, body: str, sent: int) -> None:
    await session.execute(
        text(
            "UPDATE hd_incident SET customer_update = :body, "
            "updates_sent = updates_sent + :sent, updated_at = now() WHERE id = :id"
        ),
        {"id": incident_id, "body": body, "sent": sent},
    )


async def managers(session: AsyncSession) -> list[UUID]:
    """The active Admins and Supervisors, who hear of a suggested incident."""
    result = await session.execute(
        text("SELECT id FROM member WHERE is_active AND role IN ('admin', 'supervisor')")
    )
    return [r[0] for r in result.all()]


async def ticket_incident(session: AsyncSession, ticket_id: UUID) -> Row | None:
    """The active incident a ticket is in, for the ticket page."""
    result = await session.execute(
        text(
            "SELECT i.id, i.number, i.title, i.state FROM hd_incident_ticket x "
            "JOIN hd_incident i ON i.id = x.incident_id "
            "WHERE x.ticket_id = :t AND x.active"
        ),
        {"t": ticket_id},
    )
    return result.mappings().first()
