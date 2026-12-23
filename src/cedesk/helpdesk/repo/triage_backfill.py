"""SQL for triaging old tickets (AI Triage C33). Always inside a `workspace_session`."""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.domain.triage_backfill import Range
from cedesk.helpdesk.repo.ai_triage import FEATURE, JOB_KIND, dedupe_key

# Tickets a backfill takes: in the range, not merged away, the customer not erased, never
# triaged before, and imported ones only when asked.
_ELIGIBLE = """
    t.created_at >= :start AND t.created_at < :end AND t.merged_into_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM hd_contact c WHERE c.id = t.contact_id
                    AND c.erased_at IS NOT NULL)
    AND NOT EXISTS (SELECT 1 FROM hd_ai_triage r WHERE r.ticket_id = t.id
                    AND r.status IN ('applied', 'stored_only'))
    AND (:imported OR NOT coalesce(t.source = ANY(CAST(:sources AS text[])), false))
"""
_BACKFILL = (
    "SELECT id, state, range_start, range_end, include_imported, total, queued, "
    "estimate_credits, estimate_basis, engine, estimate_tokens, after_created, after_id, "
    "confirmed_by, stopped_by, "
    "created_at, finished_at, "
    "(SELECT count(*) FROM hd_ai_triage r WHERE r.backfill_id = b.id) AS runs, "
    "(SELECT count(*) FROM hd_ai_triage r WHERE r.backfill_id = b.id "
    " AND r.status = 'stored_only') AS stored "
    "FROM hd_triage_backfill b"
)


def _range(r: Range) -> dict[str, object]:
    return {"start": r.start, "end": r.end, "imported": r.include_imported,
            "sources": list(IMPORT_SOURCES)}  # fmt: skip


async def count_eligible(session: AsyncSession, r: Range) -> int:
    result = await session.execute(
        text(f"SELECT count(*) FROM hd_ticket t WHERE {_ELIGIBLE}"),  # noqa: S608
        _range(r),
    )
    return int(result.scalar_one())


async def average_credits(session: AsyncSession, last: int) -> tuple[Decimal | None, int]:
    """The average credits of the workspace's last `last` live runs, and how many."""
    result = await session.execute(
        text(
            "SELECT avg(credits), count(*) FROM (SELECT credits FROM hd_ai_triage "
            "WHERE credits IS NOT NULL AND trigger <> 'backfill' "
            "ORDER BY created_at DESC LIMIT :n) x"
        ),
        {"n": last},
    )
    avg, n = result.one()
    return (Decimal(str(avg)) if avg is not None else None), int(n)


async def insert(
    session: AsyncSession, workspace_id: UUID, r: Range, *, total: int,
    credits: Decimal | None, basis: int, member_id: UUID | None,
    engine: str = "cevanos", tokens: int | None = None,
) -> UUID:  # fmt: skip
    result = await session.execute(
        text(
            "INSERT INTO hd_triage_backfill (workspace_id, range_start, range_end, "
            "include_imported, total, estimate_credits, estimate_basis, confirmed_by, engine, "
            "estimate_tokens) VALUES (:ws, :start, :end, :imported, :total, :credits, :basis, "
            ":by, :engine, :tokens) RETURNING id"
        ),
        {"ws": workspace_id, "start": r.start, "end": r.end, "imported": r.include_imported,
         "total": total, "credits": credits, "basis": basis, "by": member_id,
         "engine": engine, "tokens": tokens},
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def get(session: AsyncSession, backfill_id: UUID, *, lock: bool = False) -> RowMapping | None:
    if lock:
        await session.execute(
            text("SELECT 1 FROM hd_triage_backfill WHERE id = :id FOR UPDATE"),
            {"id": backfill_id},
        )
    result = await session.execute(text(_BACKFILL + " WHERE b.id = :id"), {"id": backfill_id})
    return result.mappings().first()


async def running(session: AsyncSession) -> RowMapping | None:
    result = await session.execute(text(_BACKFILL + " WHERE b.state = 'running'"))
    return result.mappings().first()


async def recent(session: AsyncSession, limit: int) -> Sequence[RowMapping]:
    result = await session.execute(
        text(_BACKFILL + " ORDER BY b.created_at DESC LIMIT :n"), {"n": limit}
    )
    return result.mappings().all()


async def next_tickets(session: AsyncSession, b: RowMapping, limit: int) -> Sequence[RowMapping]:
    """The next eligible tickets after the backfill's cursor, oldest first."""
    r = Range(b["range_start"], b["range_end"], bool(b["include_imported"]))
    result = await session.execute(
        text(
            f"SELECT t.id, t.created_at FROM hd_ticket t WHERE {_ELIGIBLE} "  # noqa: S608
            "AND (CAST(:after_at AS timestamptz) IS NULL "
            "     OR (t.created_at, t.id) > (CAST(:after_at AS timestamptz), "
            "                                CAST(:after_id AS uuid))) "
            "ORDER BY t.created_at, t.id LIMIT :limit"
        ),
        {**_range(r), "after_at": b["after_created"], "after_id": b["after_id"],
         "limit": limit},
    )  # fmt: skip
    return result.mappings().all()


async def advance(
    session: AsyncSession, backfill_id: UUID, *, after_created: datetime, after_id: UUID, n: int
) -> None:
    await session.execute(
        text(
            "UPDATE hd_triage_backfill SET after_created = :at, after_id = :aid, "
            "queued = queued + :n WHERE id = :id"
        ),
        {"id": backfill_id, "at": after_created, "aid": after_id, "n": n},
    )


async def end(
    session: AsyncSession, backfill_id: UUID, *, state: str, member_id: UUID | None,
    now: datetime,
) -> None:  # fmt: skip
    await session.execute(
        text(
            "UPDATE hd_triage_backfill SET state = :state, finished_at = :now, "
            "stopped_by = :by WHERE id = :id AND state = 'running'"
        ),
        {"id": backfill_id, "state": state, "by": member_id, "now": now},
    )


async def resume(session: AsyncSession, backfill_id: UUID) -> None:
    await session.execute(
        text(
            "UPDATE hd_triage_backfill SET state = 'running', finished_at = NULL, "
            "stopped_by = NULL WHERE id = :id AND state = 'stopped'"
        ),
        {"id": backfill_id},
    )


async def enqueue(
    session: AsyncSession, workspace_id: UUID, ticket_id: UUID, backfill_id: UUID, now: datetime
) -> bool:
    """One observe-only triage job (its own key: a live job for the ticket is not held up)."""
    payload = {"trigger": "backfill", "backfill_id": str(backfill_id),
               "input_message_id": None, "requested_by": None}  # fmt: skip
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_job (workspace_id, feature, kind, target_id, dedupe_key, "
            "run_after, payload) VALUES (:ws, :feature, :kind, :target, :key, :after, "
            "CAST(:payload AS jsonb)) "
            "ON CONFLICT (workspace_id, dedupe_key) WHERE state IN ('queued', 'running') "
            "DO NOTHING RETURNING id"
        ),
        {"ws": workspace_id, "feature": FEATURE, "kind": JOB_KIND, "target": ticket_id,
         "key": dedupe_key(ticket_id) + ":backfill", "after": now,
         "payload": json.dumps(payload)},
    )  # fmt: skip
    return result.scalar_one_or_none() is not None


async def queued_since(session: AsyncSession, since: datetime) -> int:
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_ai_job WHERE kind = :kind AND created_at >= :since "
            "AND payload->>'trigger' = 'backfill'"
        ),
        {"kind": JOB_KIND, "since": since},
    )
    return int(result.scalar_one())


async def backfill_waiting(session: AsyncSession) -> int:
    """Backfill jobs queued or running: not yet in today's own-key calls."""
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_ai_job WHERE kind = :kind AND state IN ('queued', "
            "'running') AND payload->>'trigger' = 'backfill'"
        ),
        {"kind": JOB_KIND},
    )
    return int(result.scalar_one())


async def live_waiting(session: AsyncSession) -> bool:
    """Live triage work is queued: a backfill waits for it (low priority)."""
    result = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM hd_ai_job WHERE kind = :kind AND state = 'queued' "
            "AND coalesce(payload->>'trigger', '') <> 'backfill')"
        ),
        {"kind": JOB_KIND},
    )
    return bool(result.scalar_one())


async def cancel_queued(session: AsyncSession, backfill_id: UUID, now: datetime) -> int:
    result = await session.execute(
        text(
            "UPDATE hd_ai_job SET state = 'cancelled', finished_at = :now, "
            "last_error = 'The backfill was stopped.' WHERE state = 'queued' "
            "AND kind = :kind AND payload->>'backfill_id' = :id"
        ),
        {"id": str(backfill_id), "kind": JOB_KIND, "now": now},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def hour_ago(now: datetime) -> datetime:
    return now - timedelta(hours=1)
