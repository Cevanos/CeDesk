"""SQL for a ticket's context card (differentiator plan #2): the customer, their other open
tickets, and what still holds the ticket. Always run inside a `workspace_session`."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping


async def ticket(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.status, t.contact_id, t.waiting_since, t.team_id, "
            "c.name, c.email, c.vip, c.customer_since, c.erased_at, "
            "(SELECT name FROM hd_company WHERE id = c.company_id) AS organization, "
            "(SELECT count(*) FROM hd_ticket x WHERE x.contact_id = c.id) AS tickets, "
            "(SELECT round(avg(r.score)::numeric, 1) FROM hd_csat r "
            " JOIN hd_ticket x ON x.id = r.ticket_id WHERE x.contact_id = c.id "
            " AND r.score IS NOT NULL) AS csat_average "
            "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id WHERE t.id = :id"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def other_open(
    session: AsyncSession,
    contact_id: UUID,
    ticket_id: UUID,
    limit: int,
    visible_team: UUID | None,
) -> Sequence[Row]:
    """The customer's other unresolved tickets, most recently changed first."""
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.status, t.channel, t.updated_at, "
            "t.waiting_since FROM hd_ticket t "
            "WHERE t.contact_id = :c AND t.id <> :id AND t.status <> 'resolved' "
            "AND t.merged_into_id IS NULL "
            "AND (CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid)) "
            "ORDER BY t.updated_at DESC, t.id DESC LIMIT :limit"
        ),
        {"c": contact_id, "id": ticket_id, "limit": limit, "vt": visible_team},
    )
    return result.mappings().all()


async def holds(session: AsyncSession, ticket_id: UUID) -> Row:
    """What still holds the ticket: counts of open work on it."""
    result = await session.execute(
        text(
            "SELECT "
            "(SELECT count(*) FROM hd_task k WHERE k.ticket_id = :id AND k.done_at IS NULL) "
            "  AS open_tasks, "
            "(SELECT count(*) FROM hd_task k WHERE k.ticket_id = :id AND k.done_at IS NULL "
            "  AND k.due_at < now()) AS overdue_tasks, "
            "(SELECT count(*) FROM hd_approval p WHERE p.ticket_id = :id "
            "  AND p.state = 'pending') AS waiting_approvals, "
            "(SELECT count(*) FROM hd_ai_proposal p WHERE p.ticket_id = :id "
            "  AND p.state = 'proposed') AS ai_proposals, "
            "(SELECT count(*) FROM hd_ticket ch WHERE ch.parent_id = :id "
            "  AND ch.status <> 'resolved' AND ch.merged_into_id IS NULL) AS open_children, "
            "(SELECT i.number FROM hd_incident_ticket x JOIN hd_incident i "
            "  ON i.id = x.incident_id WHERE x.ticket_id = :id AND x.active) AS incident_number, "
            "(SELECT i.id FROM hd_incident_ticket x JOIN hd_incident i "
            "  ON i.id = x.incident_id WHERE x.ticket_id = :id AND x.active) AS incident_id"
        ),
        {"id": ticket_id},
    )
    return result.mappings().one()
