"""SQL for recorded SLA outcomes (whitespace task 5). Always run inside a
`workspace_session`."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_FIELDS = (
    "outcome", "source", "due_at", "stopped_at", "policy_name", "target_minutes",
    "used_minutes", "paused_minutes", "calendar", "assignee_id", "assignee_name", "team_id",
    "team_name", "reply_kind", "reply_author", "reply_at",
)  # fmt: skip

# What a clock reads from a ticket, with its owner's names.
_TICKET = (
    "SELECT t.id, t.priority, t.channel, t.created_at, c.vip AS contact_vip, "
    "t.first_reply_at, t.resolved_at, t.source, t.sla_started_at, "
    "t.assignee_id, a.name AS assignee_name, "
    "t.team_id, tm.name AS team_name "
    "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
    "LEFT JOIN member a ON a.id = t.assignee_id LEFT JOIN hd_team tm ON tm.id = t.team_id "
)


async def upsert(
    session: AsyncSession,
    workspace_id: UUID,
    ticket_id: UUID,
    clock: str,
    values: Mapping[str, Any],
) -> None:
    """One ticket's clock: inserted, or replaced as a whole (`values` has every field)."""
    cols = ", ".join(_FIELDS)
    params = ", ".join("CAST(:calendar AS jsonb)" if f == "calendar" else f":{f}" for f in _FIELDS)
    sets = ", ".join(f"{f} = EXCLUDED.{f}" for f in _FIELDS)
    await session.execute(
        text(
            f"INSERT INTO hd_sla_outcome (workspace_id, ticket_id, clock, {cols}) "  # noqa: S608
            f"VALUES (:ws, :ticket, :clock, {params}) "
            f"ON CONFLICT (ticket_id, clock) DO UPDATE SET {sets}, recorded_at = now()"
        ),
        {
            "ws": workspace_id,
            "ticket": ticket_id,
            "clock": clock,
            **{f: values[f] for f in _FIELDS if f != "calendar"},
            "calendar": json.dumps(values["calendar"]),
        },
    )


async def for_tickets(session: AsyncSession, ticket_ids: Sequence[UUID]) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT ticket_id, clock, " + ", ".join(_FIELDS) + ", recorded_at "
            "FROM hd_sla_outcome WHERE ticket_id = ANY(:ids)"
        ),
        {"ids": list(ticket_ids)},
    )
    return result.mappings().all()


async def ticket(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(text(_TICKET + "WHERE t.id = :id"), {"id": ticket_id})
    return result.mappings().first()


async def tickets(session: AsyncSession, ticket_ids: Sequence[UUID]) -> Sequence[Row]:
    result = await session.execute(
        text(_TICKET + "WHERE t.id = ANY(:ids)"), {"ids": list(ticket_ids)}
    )
    return result.mappings().all()


async def stopped_without_record(
    session: AsyncSession, since: datetime, limit: int, imported: Sequence[str]
) -> Sequence[Row]:
    """Tickets with a clock that stopped after `since` and has no record for that stop
    yet. A clock that stopped earlier is never picked, even when the ticket is touched
    now (a tag, a note): recording it would use today's settings for an old result.
    `updated_at` (every clock stop changes it) only narrows the scan. Merged and imported
    tickets are left out, as in the breach alerts and the team report."""
    result = await session.execute(
        text(
            _TICKET  # noqa: S608 (constant SQL only)
            + "WHERE t.updated_at > :since "
            "AND t.merged_into_id IS NULL "
            "AND NOT coalesce(t.source = ANY(CAST(:imported AS text[])), false) AND ("
            "(coalesce(t.first_reply_at, t.resolved_at) > :since "
            "AND NOT EXISTS (SELECT 1 FROM hd_sla_outcome o "
            "WHERE o.ticket_id = t.id AND o.clock = 'first_reply' "
            "AND o.stopped_at = coalesce(t.first_reply_at, t.resolved_at))) "
            "OR (t.resolved_at > :since AND NOT EXISTS (SELECT 1 FROM hd_sla_outcome o "
            "WHERE o.ticket_id = t.id AND o.clock = 'resolve' "
            "AND o.stopped_at = t.resolved_at))) "
            "ORDER BY t.updated_at LIMIT :limit"
        ),
        {"since": since, "limit": limit, "imported": list(imported)},
    )
    return result.mappings().all()


async def first_reply(session: AsyncSession, ticket_id: UUID) -> Row | None:
    """The agent reply that stopped the first-reply clock: the first one (messages are
    stamped a moment after `first_reply_at`, so no time bound)."""
    result = await session.execute(
        text(
            "SELECT msg.kind, coalesce(m.name, msg.author_name) AS author, msg.created_at "
            "FROM hd_message msg LEFT JOIN member m ON m.id = msg.author_member_id "
            "WHERE msg.ticket_id = :id AND msg.kind = 'agent' "
            "ORDER BY msg.created_at LIMIT 1"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()
