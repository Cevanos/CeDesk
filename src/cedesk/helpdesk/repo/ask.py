"""The "ask or tell" box (Feature 6). Every query runs in a workspace session (RLS).

`matching` is one static query: every filter is "parameter is NULL or matches", so nothing
is ever built from the AI's answer."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.ask import Filter

_MATCH = (
    "FROM hd_ticket t LEFT JOIN hd_contact c ON c.id = t.contact_id "
    "WHERE t.merged_into_id IS NULL "
    "AND (CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid)) "
    "AND (CAST(:status AS text) IS NULL OR t.status = CAST(:status AS text)) "
    "AND (CAST(:priority AS text) IS NULL OR t.priority = CAST(:priority AS text)) "
    "AND (CAST(:team AS uuid) IS NULL OR t.team_id = CAST(:team AS uuid)) "
    "AND (CAST(:who AS text) IS NULL "
    "OR (CAST(:who AS text) = 'none' AND t.assignee_id IS NULL) "
    "OR (CAST(:who AS text) = 'id' AND t.assignee_id = CAST(:assignee AS uuid))) "
    "AND (CAST(:tag AS text) IS NULL OR CAST(:tag AS text) = ANY (t.tags)) "
    "AND (CAST(:vip AS boolean) IS NULL OR coalesce(c.vip, false) = CAST(:vip AS boolean)) "
    "AND (CAST(:waiting AS boolean) IS NULL OR "
    "(t.waiting_since IS NOT NULL AND t.status <> 'resolved') = CAST(:waiting AS boolean)) "
    "AND (CAST(:older AS integer) IS NULL "
    "OR t.created_at < now() - make_interval(hours => CAST(:older AS integer))) "
)


def _params(f: Filter, *, me: UUID, visible_team: UUID | None) -> dict[str, Any]:
    who: str | None = None
    assignee: UUID | None = None
    if f.assignee == "none":
        who = "none"
    elif f.assignee is not None:
        who, assignee = "id", me if f.assignee == "me" else UUID(f.assignee)
    return {
        "vt": visible_team, "status": f.status.value if f.status else None,
        "priority": f.priority.value if f.priority else None, "team": f.team_id, "who": who,
        "assignee": assignee, "tag": f.tag, "vip": f.vip, "waiting": f.waiting,
        "older": f.older_than_hours,
    }  # fmt: skip


async def matching(
    session: AsyncSession, f: Filter, *, me: UUID, visible_team: UUID | None, limit: int
) -> tuple[int, Sequence[RowMapping]]:
    """How many tickets match, and the newest `limit` of them."""
    params = _params(f, me=me, visible_team=visible_team)
    count = await session.execute(text("SELECT count(*) " + _MATCH), params)
    rows = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.status, t.priority, t.team_id, t.assignee_id, "
            "t.created_at " + _MATCH + "ORDER BY t.created_at DESC, t.id DESC LIMIT :limit"
        ),
        {**params, "limit": limit},
    )
    return int(count.scalar_one()), rows.mappings().all()


async def names(session: AsyncSession) -> dict[str, list[dict[str, str]]]:
    """What the sentence may point at: team and member names (never ticket content)."""
    found: dict[str, list[dict[str, str]]] = {}
    for key, sql in (
        ("teams", "SELECT id, name FROM hd_team ORDER BY name"),
        ("members", "SELECT id, name FROM member WHERE is_active ORDER BY name"),
    ):
        result = await session.execute(text(sql))
        found[key] = [{"id": str(r[0]), "name": str(r[1])} for r in result.all()]
    return found


async def asked_since(session: AsyncSession, member_id: UUID, since: datetime) -> int:
    result = await session.execute(
        text("SELECT count(*) FROM hd_ai_ask WHERE member_id = :m AND created_at >= :since"),
        {"m": member_id, "since": since},
    )
    return int(result.scalar_one())


async def insert(session: AsyncSession, workspace_id: UUID, member_id: UUID, sentence: str) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_ask (workspace_id, member_id, text) VALUES (:ws, :m, :t) "
            "RETURNING id"
        ),
        {"ws": workspace_id, "m": member_id, "t": sentence},
    )
    return UUID(str(result.scalar_one()))


async def save(
    session: AsyncSession,
    ask_id: UUID,
    *,
    type_: str,
    intent: Mapping[str, Any],
    outcome: str,
    ticket_ids: Sequence[UUID] = (),
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_ask SET type = :type, intent = CAST(:intent AS jsonb), "
            "outcome = :outcome, ticket_ids = CAST(:ids AS uuid[]) WHERE id = :id"
        ),
        {
            "id": ask_id,
            "type": type_,
            "intent": json.dumps(dict(intent)),
            "outcome": outcome,
            "ids": [str(i) for i in ticket_ids],
        },
    )


async def fail(session: AsyncSession, ask_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_ai_ask SET outcome = 'failed' WHERE id = :id AND outcome = 'asked'"),
        {"id": ask_id},
    )


_GET = (
    "SELECT id, member_id, text, type, intent, outcome, ticket_ids, result, created_at, "
    "confirmed_at FROM hd_ai_ask WHERE id = :id"
)
_LOCK = _GET + " FOR UPDATE"


async def get(session: AsyncSession, ask_id: UUID, *, lock: bool = False) -> RowMapping | None:
    sql = _LOCK if lock else _GET
    result = await session.execute(text(sql), {"id": ask_id})
    return result.mappings().first()


async def confirm(session: AsyncSession, ask_id: UUID, now: datetime) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_ask SET outcome = 'confirmed', confirmed_at = :now "
            "WHERE id = :id AND outcome = 'proposed'"
        ),
        {"id": ask_id, "now": now},
    )


async def set_result(session: AsyncSession, ask_id: UUID, result: Mapping[str, Any]) -> None:
    await session.execute(
        text("UPDATE hd_ai_ask SET result = CAST(:r AS jsonb) WHERE id = :id"),
        {"id": ask_id, "r": json.dumps(dict(result))},
    )


async def prune(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(
        text("DELETE FROM hd_ai_ask WHERE created_at < :before RETURNING id"), {"before": before}
    )
    return len(result.all())
