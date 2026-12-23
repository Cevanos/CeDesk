"""SQL for suggested rules (AI Triage C32). Always inside a `workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.rule_suggest import Suggestion

# Per intent: how many triaged tickets, and how many of them got this team, priority or
# type from a person (`set_by`); merged tickets are left out.
_COUNTS = """
WITH base AS (
    SELECT t.ai_intent AS intent, t.team_id, t.priority, t.type_id, t.set_by
    FROM hd_ticket t
    WHERE t.ai_intent IS NOT NULL AND t.ai_triage_id IS NOT NULL
      AND t.created_at >= :since AND t.merged_into_id IS NULL
), totals AS (
    SELECT intent, count(*) AS total FROM base GROUP BY intent
)
SELECT b.intent, b.field, b.value, count(*) AS n, tt.total FROM (
    SELECT intent, 'team' AS field, CAST(team_id AS text) AS value FROM base
     WHERE team_id IS NOT NULL AND set_by->'team_id'->>'src' = 'person'
    UNION ALL
    SELECT intent, 'priority', priority FROM base
     WHERE set_by->'priority'->>'src' = 'person'
    UNION ALL
    SELECT intent, 'type', CAST(type_id AS text) FROM base
     WHERE type_id IS NOT NULL AND set_by->'type_id'->>'src' = 'person'
) b JOIN totals tt ON tt.intent = b.intent
GROUP BY b.intent, b.field, b.value, tt.total
"""

_SUGGESTION = (
    "SELECT id, intent, field, value, share, tickets, state, rule_id, decided_by, "
    "decided_at, mined_at, created_at FROM hd_rule_suggestion"
)


async def counts(session: AsyncSession, since: datetime) -> Sequence[RowMapping]:
    result = await session.execute(text(_COUNTS), {"since": since})
    return result.mappings().all()


async def save(session: AsyncSession, workspace_id: UUID, found: Suggestion, now: datetime) -> None:
    """New, or the open one's numbers refreshed; an accepted or dismissed one stays as
    it is (a dismissed suggestion is not offered again)."""
    await session.execute(
        text(
            "INSERT INTO hd_rule_suggestion (workspace_id, intent, field, value, share, "
            "tickets, mined_at) VALUES (:ws, :intent, :field, :value, :share, :tickets, :now) "
            "ON CONFLICT (workspace_id, intent, field, value) DO UPDATE SET "
            "share = EXCLUDED.share, tickets = EXCLUDED.tickets, mined_at = EXCLUDED.mined_at "
            "WHERE hd_rule_suggestion.state = 'open'"
        ),
        {"ws": workspace_id, "intent": found.intent, "field": found.field,
         "value": found.value, "share": found.share, "tickets": found.tickets, "now": now},
    )  # fmt: skip


async def drop_unconfirmed(session: AsyncSession, mined_at: datetime) -> int:
    """Open suggestions this mining no longer found (the pattern went away)."""
    result = await session.execute(
        text("DELETE FROM hd_rule_suggestion WHERE state = 'open' AND mined_at < :at"),
        {"at": mined_at},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def open_ones(session: AsyncSession) -> Sequence[RowMapping]:
    result = await session.execute(
        text(_SUGGESTION + " WHERE state = 'open' ORDER BY share DESC, intent, field")
    )
    return result.mappings().all()


async def lock(session: AsyncSession, suggestion_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(_SUGGESTION + " WHERE id = :id FOR UPDATE"), {"id": suggestion_id}
    )
    return result.mappings().first()


async def decide(
    session: AsyncSession, suggestion_id: UUID, *, state: str, rule_id: UUID | None,
    member_id: UUID | None, now: datetime,
) -> None:  # fmt: skip
    await session.execute(
        text(
            "UPDATE hd_rule_suggestion SET state = :state, rule_id = :rule, "
            "decided_by = :by, decided_at = :now WHERE id = :id"
        ),
        {"id": suggestion_id, "state": state, "rule": rule_id, "by": member_id, "now": now},
    )


async def mined_at(session: AsyncSession) -> datetime | None:
    result = await session.execute(text("SELECT rules_mined_at FROM hd_triage_settings"))
    return result.scalar_one_or_none()


async def set_mined_at(session: AsyncSession, now: datetime) -> None:
    await session.execute(text("UPDATE hd_triage_settings SET rules_mined_at = :now"),
                          {"now": now})  # fmt: skip
