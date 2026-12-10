"""SQL for the AI agent interface (differentiator plan #8): what an agent reads, its
proposals, and the approvals it asks for. Always run inside a `workspace_session`."""

import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping


async def key_teams(session: AsyncSession, key_id: UUID) -> tuple[UUID, ...]:
    result = await session.execute(
        text("SELECT team_ids FROM hd_api_key WHERE id = :id"), {"id": key_id}
    )
    found = result.scalar_one_or_none()
    return tuple(found or ())


async def tickets(
    session: AsyncSession,
    *,
    teams: Sequence[UUID],
    statuses: Sequence[str],
    limit: int,
    before: tuple[datetime, UUID] | None,
) -> Sequence[Row]:
    """Newest first, `limit` + 1. `teams` empty: every team. Demo tickets are left out."""
    at, last = before if before is not None else (None, None)
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.status, t.channel, t.priority, t.topic, "
            "t.team_id, tm.name AS team_name, t.created_at, t.updated_at "
            "FROM hd_ticket t LEFT JOIN hd_team tm ON tm.id = t.team_id "
            "WHERE t.status = ANY(:statuses) AND t.merged_into_id IS NULL "
            "AND t.source IS DISTINCT FROM 'demo' "
            "AND (cardinality(CAST(:teams AS uuid[])) = 0 "
            "     OR t.team_id = ANY(CAST(:teams AS uuid[]))) "
            "AND (CAST(:at AS timestamptz) IS NULL "
            "     OR (t.created_at, t.id) < (CAST(:at AS timestamptz), CAST(:last AS uuid))) "
            "ORDER BY t.created_at DESC, t.id DESC LIMIT :limit"
        ),
        {
            "statuses": list(statuses),
            "teams": list(teams),
            "at": at,
            "last": last,
            "limit": limit + 1,
        },
    )
    return result.mappings().all()


async def conversation(session: AsyncSession, ticket_id: UUID, limit: int) -> Sequence[Row]:
    """The customer's, agents' and AI's messages, newest first: no private notes and no
    system lines."""
    result = await session.execute(
        text(
            "SELECT m.id, m.kind, m.body, m.author_name, m.created_at FROM hd_message m "
            "WHERE m.ticket_id = :id AND m.kind IN ('customer', 'agent', 'ai') "
            "ORDER BY m.created_at DESC, m.id DESC LIMIT :limit"
        ),
        {"id": ticket_id, "limit": limit},
    )
    return result.mappings().all()


async def customer_card(session: AsyncSession, contact_id: UUID) -> Row | None:
    """What an agent may know of the customer: no email, phone or custom attributes."""
    result = await session.execute(
        text(
            "SELECT c.name, c.vip, c.customer_since, c.erased_at, "
            "(SELECT name FROM hd_company WHERE id = c.company_id) AS organization, "
            "(SELECT count(*) FROM hd_ticket t WHERE t.contact_id = c.id) AS tickets, "
            "(SELECT count(*) FROM hd_ticket t WHERE t.contact_id = c.id "
            " AND t.status <> 'resolved') AS open_tickets "
            "FROM hd_contact c WHERE c.id = :id"
        ),
        {"id": contact_id},
    )
    return result.mappings().first()


# --- Proposals ---

_PROPOSAL = (
    "SELECT p.id, p.ticket_id, t.number AS ticket_number, p.key_id, k.name AS key_name, "
    "p.kind, p.body, p.state, p.reason, p.decided_by, d.name AS decided_by_name, "
    "p.decided_at, p.created_at "
    "FROM hd_ai_proposal p JOIN hd_ticket t ON t.id = p.ticket_id "
    "LEFT JOIN hd_api_key k ON k.id = p.key_id LEFT JOIN member d ON d.id = p.decided_by "
)


async def insert_proposal(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    key_id: UUID,
    kind: str,
    body: dict[str, Any],
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_proposal (workspace_id, ticket_id, key_id, kind, body) "
            "VALUES (:ws, :t, :k, :kind, CAST(:body AS jsonb)) RETURNING id"
        ),
        {"ws": workspace_id, "t": ticket_id, "k": key_id, "kind": kind, "body": json.dumps(body)},
    )
    return UUID(str(result.scalar_one()))


async def get_proposal(
    session: AsyncSession, proposal_id: UUID, *, lock: bool = False
) -> Row | None:
    sql = _PROPOSAL + "WHERE p.id = :id" + (" FOR UPDATE OF p" if lock else "")
    result = await session.execute(text(sql), {"id": proposal_id})
    return result.mappings().first()


async def ticket_proposals(session: AsyncSession, ticket_id: UUID, limit: int) -> Sequence[Row]:
    result = await session.execute(
        text(
            _PROPOSAL + "WHERE p.ticket_id = :t ORDER BY p.created_at DESC, p.id DESC LIMIT :limit"
        ),
        {"t": ticket_id, "limit": limit},
    )
    return result.mappings().all()


async def key_proposals(
    session: AsyncSession, key_id: UUID, ticket_id: UUID | None, limit: int
) -> Sequence[Row]:
    result = await session.execute(
        text(
            _PROPOSAL + "WHERE p.key_id = :k "
            "AND (CAST(:t AS uuid) IS NULL OR p.ticket_id = CAST(:t AS uuid)) "
            "ORDER BY p.created_at DESC, p.id DESC LIMIT :limit"
        ),
        {"k": key_id, "t": ticket_id, "limit": limit},
    )
    return result.mappings().all()


async def decide(
    session: AsyncSession,
    proposal_id: UUID,
    *,
    state: str,
    by: UUID | None,
    reason: str | None,
    body: dict[str, Any] | None = None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_proposal SET state = :state, decided_by = :by, decided_at = now(), "
            "reason = :reason, body = coalesce(CAST(:body AS jsonb), body) WHERE id = :id"
        ),
        {
            "id": proposal_id,
            "state": state,
            "by": by,
            "reason": reason,
            "body": json.dumps(body) if body is not None else None,
        },
    )


async def undo_decision(session: AsyncSession, proposal_id: UUID) -> None:
    """Back to `proposed`, when applying an approval failed."""
    await session.execute(
        text(
            "UPDATE hd_ai_proposal SET state = 'proposed', decided_by = NULL, "
            "decided_at = NULL, reason = NULL WHERE id = :id"
        ),
        {"id": proposal_id},
    )


async def expire_due(session: AsyncSession, before: datetime, limit: int) -> list[Row]:
    """Proposals nobody decided since `before`, marked expired. Locked (SKIP LOCKED)."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_proposal SET state = 'expired', decided_at = now() WHERE id IN ("
            "  SELECT id FROM hd_ai_proposal WHERE state = 'proposed' AND created_at < :before "
            "  ORDER BY created_at LIMIT :limit FOR UPDATE SKIP LOCKED) "
            "RETURNING id, ticket_id, key_id, kind"
        ),
        {"before": before, "limit": limit},
    )
    return list(result.mappings().all())


async def insert_ai_request(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    key_id: UUID,
    what: str,
    amount: Decimal | None,
    currency: str | None,
) -> UUID:
    """An approval an agent asked for: no requester or approver, as a Cevanos hold."""
    result = await session.execute(
        text(
            "INSERT INTO hd_approval (workspace_id, ticket_id, ai_key_id, what, amount, "
            "currency) VALUES (:ws, :t, :k, :what, :amount, :currency) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "t": ticket_id,
            "k": key_id,
            "what": what,
            "amount": amount,
            "currency": currency,
        },
    )
    return UUID(str(result.scalar_one()))


async def proposals_of(session: AsyncSession, ticket_ids: Sequence[UUID]) -> Sequence[Row]:
    """For the privacy export."""
    result = await session.execute(
        text(
            "SELECT ticket_id, kind, body, state, created_at, decided_at FROM hd_ai_proposal "
            "WHERE ticket_id = ANY(:ids) ORDER BY created_at"
        ),
        {"ids": list(ticket_ids)},
    )
    return result.mappings().all()
