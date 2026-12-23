"""SQL for the AI foundation tables (`hd_ai_*`, migration 0095). Always inside a
`workspace_session` (forced RLS)."""

import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.ai_log import SIMILAR_LOOKUP
from cedesk.helpdesk.domain.ai_runtime import CLAIM_FOR, MAX_ATTEMPTS, Health, HealthRow

Row = RowMapping

# Settings and health


async def settings(session: AsyncSession) -> Row | None:
    result = await session.execute(
        text(
            "SELECT off, off_reason, off_by, off_at, daily_cap, feature_caps, updated_by, "
            "updated_at, learning_enabled FROM hd_ai_settings"
        )
    )
    return result.mappings().first()


async def save_caps(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    daily_cap: int,
    feature_caps: Mapping[str, int],
    member_id: UUID | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, daily_cap, feature_caps, updated_by) "
            "VALUES (:ws, :cap, CAST(:caps AS jsonb), :by) ON CONFLICT (workspace_id) DO UPDATE "
            "SET daily_cap = EXCLUDED.daily_cap, feature_caps = EXCLUDED.feature_caps, "
            "updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {"ws": workspace_id, "cap": daily_cap, "caps": json.dumps(dict(feature_caps)),
         "by": member_id},
    )  # fmt: skip


async def guardrails(session: AsyncSession) -> dict[str, Any]:
    result = await session.execute(text("SELECT guardrails FROM hd_ai_settings"))
    found = result.scalar_one_or_none()
    return dict(found) if found else {}


async def save_guardrails(
    session: AsyncSession, workspace_id: UUID, values: Mapping[str, Any], member_id: UUID | None
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, guardrails, updated_by) "
            "VALUES (:ws, CAST(:g AS jsonb), :by) ON CONFLICT (workspace_id) DO UPDATE "
            "SET guardrails = EXCLUDED.guardrails, updated_by = EXCLUDED.updated_by, "
            "updated_at = now()"
        ),
        {"ws": workspace_id, "g": json.dumps(dict(values)), "by": member_id},
    )


async def set_off(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    off: bool,
    reason: str | None,
    member_id: UUID | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings "
            "(workspace_id, off, off_reason, off_by, off_at, updated_by) "
            "VALUES (:ws, :off, :reason, :by, CASE WHEN :off THEN now() END, :by) "
            "ON CONFLICT (workspace_id) DO UPDATE SET off = EXCLUDED.off, "
            "off_reason = EXCLUDED.off_reason, off_by = EXCLUDED.off_by, "
            "off_at = EXCLUDED.off_at, updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {"ws": workspace_id, "off": off, "reason": reason, "by": member_id},
    )


async def health_row(session: AsyncSession) -> Row | None:
    result = await session.execute(
        text(
            "SELECT health, since, failures, next_probe_at, reason, credits_remaining, "
            "credits_checked_at FROM hd_ai_state"
        )
    )
    return result.mappings().first()


async def credits(session: AsyncSession) -> Row | None:
    result = await session.execute(
        text(
            "SELECT credits_remaining, credits_checked_at, credits_high, low_credits_at "
            "FROM hd_ai_state"
        )
    )
    return result.mappings().first()


async def save_low_credits(
    session: AsyncSession, *, high: Decimal, notified_at: datetime | None
) -> None:
    await session.execute(
        text("UPDATE hd_ai_state SET credits_high = :high, low_credits_at = :at"),
        {"high": high, "at": notified_at},
    )


async def ai_managers(session: AsyncSession) -> list[UUID]:
    """Active members who manage AI: Admins and custom roles with the `ai` right."""
    result = await session.execute(
        text(
            "SELECT m.id FROM member m LEFT JOIN hd_role r ON r.id = m.role_id "
            "WHERE m.is_active AND (m.role = 'admin' OR (m.role = 'custom' AND r.ai)) "
            "ORDER BY m.id"
        )
    )
    return [UUID(str(v)) for v in result.scalars().all()]


async def notify_members(
    session: AsyncSession, workspace_id: UUID, member_ids: Sequence[UUID], kind: str, body: str
) -> None:
    """A bell notice with no ticket (AI notices)."""
    if not member_ids:
        return
    await session.execute(
        text(
            "INSERT INTO hd_notification (workspace_id, member_id, ticket_id, kind, text) "
            "SELECT :ws, unnest(CAST(:ids AS uuid[])), NULL, :kind, :text"
        ),
        {"ws": workspace_id, "ids": list(member_ids), "kind": kind, "text": body},
    )
    await session.execute(
        text(
            "INSERT INTO hd_event_log (workspace_id, kind, ticket_id, target_member_id, payload) "
            "SELECT :ws, 'notification', NULL, m, "
            "jsonb_build_object('ticket_id', NULL, 'notification', CAST(:kind AS text)) "
            "FROM unnest(CAST(:ids AS uuid[])) AS m"
        ),
        {"ws": workspace_id, "ids": list(member_ids), "kind": kind},
    )


async def health(session: AsyncSession) -> HealthRow | None:
    result = await session.execute(
        text("SELECT health, failures, first_failure_at, next_probe_at, reason FROM hd_ai_state")
    )
    row = result.mappings().first()
    if row is None:
        return None
    return HealthRow(
        Health(row["health"]),
        int(row["failures"]),
        row["first_failure_at"],
        row["next_probe_at"],
        row["reason"],
    )


async def save_health(
    session: AsyncSession, workspace_id: UUID, row: HealthRow, now: datetime
) -> None:
    """Writes the health; `since` moves only when the health itself changes."""
    await session.execute(
        text(
            "INSERT INTO hd_ai_state (workspace_id, health, since, failures, first_failure_at, "
            "next_probe_at, reason, updated_at) "
            "VALUES (:ws, :health, :now, :failures, :first, :probe, :reason, :now) "
            "ON CONFLICT (workspace_id) DO UPDATE SET "
            "since = CASE WHEN hd_ai_state.health = EXCLUDED.health THEN hd_ai_state.since "
            "ELSE EXCLUDED.since END, "
            "health = EXCLUDED.health, failures = EXCLUDED.failures, "
            "first_failure_at = EXCLUDED.first_failure_at, "
            "next_probe_at = EXCLUDED.next_probe_at, reason = EXCLUDED.reason, "
            "updated_at = EXCLUDED.updated_at"
        ),
        {"ws": workspace_id, "health": row.health.value, "now": now, "failures": row.failures,
         "first": row.first_failure_at, "probe": row.next_probe_at, "reason": row.reason},
    )  # fmt: skip


async def save_credits(
    session: AsyncSession, workspace_id: UUID, remaining: Decimal, now: datetime
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_state (workspace_id, credits_remaining, credits_checked_at) "
            "VALUES (:ws, :left, :now) ON CONFLICT (workspace_id) DO UPDATE SET "
            "credits_remaining = EXCLUDED.credits_remaining, "
            "credits_checked_at = EXCLUDED.credits_checked_at"
        ),
        {"ws": workspace_id, "left": remaining, "now": now},
    )


async def probe_due(session: AsyncSession, now: datetime) -> bool:
    result = await session.execute(
        text("SELECT 1 FROM hd_ai_state WHERE health <> 'ok' AND next_probe_at <= :now"),
        {"now": now},
    )
    return result.first() is not None


# Usage


async def feature_calls_on(session: AsyncSession, day: date, feature: str) -> int:
    result = await session.execute(
        text("SELECT coalesce(sum(calls), 0) FROM hd_ai_usage WHERE day = :day AND feature = :f"),
        {"day": day, "f": feature},
    )
    return int(result.scalar_one())


async def usage(session: AsyncSession, start: date, end: date) -> Sequence[Row]:
    result = await session.execute(
        text(
            "SELECT day, feature, calls, failed, credits FROM hd_ai_usage "
            "WHERE day BETWEEN :start AND :end ORDER BY day, feature"
        ),
        {"start": start, "end": end},
    )
    return result.mappings().all()


async def calls_on(session: AsyncSession, day: date) -> int:
    result = await session.execute(
        text("SELECT coalesce(sum(calls), 0) FROM hd_ai_usage WHERE day = :day"), {"day": day}
    )
    return int(result.scalar_one())


async def add_usage(
    session: AsyncSession,
    workspace_id: UUID,
    day: date,
    feature: str,
    *,
    failed: bool,
    credits: Decimal | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_usage (workspace_id, day, feature, calls, failed, credits) "
            "VALUES (:ws, :day, :feature, 1, :failed, :credits) "
            "ON CONFLICT (workspace_id, day, feature) DO UPDATE SET "
            "calls = hd_ai_usage.calls + 1, failed = hd_ai_usage.failed + EXCLUDED.failed, "
            "credits = hd_ai_usage.credits + EXCLUDED.credits"
        ),
        {"ws": workspace_id, "day": day, "feature": feature, "failed": int(failed),
         "credits": credits or Decimal(0)},
    )  # fmt: skip


# Actions


async def start_action(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    feature: str,
    kind: str,
    member_id: UUID | None,
    ticket_id: UUID | None,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_action (workspace_id, feature, kind, member_id, ticket_id) "
            "VALUES (:ws, :feature, :kind, :member, :ticket) RETURNING id"
        ),
        {"ws": workspace_id, "feature": feature, "kind": kind, "member": member_id,
         "ticket": ticket_id},
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def finish_action(
    session: AsyncSession,
    action_id: UUID,
    *,
    state: str,
    now: datetime,
    credits: Decimal | None = None,
    request_id: str | None = None,
    error: str | None = None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_action SET state = :state, finished_at = :now, credits = :credits, "
            "request_id = :request_id, error = :error WHERE id = :id AND state = 'requested'"
        ),
        {"id": action_id, "state": state, "now": now, "credits": credits,
         "request_id": request_id, "error": error},
    )  # fmt: skip


async def action(session: AsyncSession, action_id: UUID) -> Row | None:
    result = await session.execute(
        text("SELECT * FROM hd_ai_action WHERE id = :id"), {"id": action_id}
    )
    return result.mappings().first()


# Jobs

_JOB = (
    "id, workspace_id, feature, kind, target_id, dedupe_key, state, run_after, attempts, "
    "claimed_until, last_error, ai_action_id, created_at, finished_at"
)


async def enqueue(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    feature: str,
    kind: str,
    target_id: UUID | None,
    dedupe_key: str,
    run_after: datetime,
) -> UUID | None:
    """The new job's id; None when the same work already waits or runs."""
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_job (workspace_id, feature, kind, target_id, dedupe_key, "
            "run_after) VALUES (:ws, :feature, :kind, :target, :key, :after) "
            "ON CONFLICT (workspace_id, dedupe_key) WHERE state IN ('queued', 'running') "
            "DO NOTHING RETURNING id"
        ),
        {"ws": workspace_id, "feature": feature, "kind": kind, "target": target_id,
         "key": dedupe_key, "after": run_after},
    )  # fmt: skip
    found = result.scalar_one_or_none()
    return UUID(str(found)) if found is not None else None


async def release_stale(session: AsyncSession, now: datetime) -> int:
    """Jobs a worker claimed and never finished (it stopped): queued again, or failed when
    they had their last try."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_job SET claimed_until = NULL, "
            "state = CASE WHEN attempts >= :max THEN 'failed' ELSE 'queued' END, "
            "finished_at = CASE WHEN attempts >= :max THEN :now END, "
            "last_error = 'The worker stopped while running this.', run_after = :now "
            "WHERE state = 'running' AND claimed_until < :now"
        ),
        {"now": now, "max": MAX_ATTEMPTS},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def claim(
    session: AsyncSession, now: datetime, limit: int, *, kinds: Sequence[str] | None = None
) -> Sequence[Row]:
    """Up to `limit` due jobs, oldest first; only these `kinds` when given."""
    only = "AND kind = ANY(:kinds) " if kinds is not None else ""
    result = await session.execute(
        text(
            "UPDATE hd_ai_job SET state = 'running', attempts = attempts + 1, "  # noqa: S608 (fixed column list)
            "claimed_until = :until WHERE id IN (SELECT id FROM hd_ai_job "
            f"WHERE state = 'queued' AND run_after <= :now {only}ORDER BY run_after, created_at "
            f"LIMIT :limit FOR UPDATE SKIP LOCKED) RETURNING {_JOB}"
        ),
        {
            "now": now,
            "until": now + CLAIM_FOR,
            "limit": limit,
            **({"kinds": list(kinds)} if kinds is not None else {}),
        },
    )
    return sorted(result.mappings().all(), key=lambda r: (r["run_after"], r["created_at"]))


async def unclaim(session: AsyncSession, job_id: UUID, *, run_after: datetime) -> None:
    """A claimed job put back unrun (its feature's cap is reached): the try isn't spent."""
    await session.execute(
        text(
            "UPDATE hd_ai_job SET state = 'queued', claimed_until = NULL, run_after = :after, "
            "attempts = greatest(attempts - 1, 0) WHERE id = :id AND state = 'running'"
        ),
        {"id": job_id, "after": run_after},
    )


async def set_job_action(session: AsyncSession, job_id: UUID, action_id: UUID) -> None:
    """The job's AI action, made on its first try: every retry sends its key."""
    await session.execute(
        text("UPDATE hd_ai_job SET ai_action_id = :action WHERE id = :id"),
        {"id": job_id, "action": action_id},
    )


async def finish_job(
    session: AsyncSession,
    job_id: UUID,
    *,
    state: str,
    now: datetime,
    error: str | None = None,
    action_id: UUID | None = None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_job SET state = :state, finished_at = :now, claimed_until = NULL, "
            "last_error = :error, ai_action_id = coalesce(:action, ai_action_id) "
            "WHERE id = :id AND state IN ('queued', 'running')"
        ),
        {"id": job_id, "state": state, "now": now, "error": error, "action": action_id},
    )


async def retry_job(
    session: AsyncSession,
    job_id: UUID,
    *,
    run_after: datetime,
    error: str,
    action_id: UUID | None = None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_job SET state = 'queued', claimed_until = NULL, run_after = :after, "
            "last_error = :error, ai_action_id = coalesce(:action, ai_action_id) "
            "WHERE id = :id AND state = 'running'"
        ),
        {"id": job_id, "after": run_after, "error": error, "action": action_id},
    )


async def end_waiting(
    session: AsyncSession, *, state: str, error: str, now: datetime,
    except_kinds: Sequence[str] = (),
) -> int:  # fmt: skip
    """Every queued job of the workspace ends (`cancelled` or `skipped`), with why; jobs of
    `except_kinds` stay queued."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_job SET state = :state, finished_at = :now, last_error = :error "
            "WHERE state = 'queued' AND NOT (kind = ANY(:keep))"
        ),
        {"state": state, "now": now, "error": error, "keep": list(except_kinds)},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def delay_waiting(
    session: AsyncSession, *, until: datetime, kinds: Sequence[str] | None = None
) -> int:
    """Queued jobs (only these `kinds` when given) wait until `until` (Cevanos is checked
    again, or the daily limit resets)."""
    only = " AND kind = ANY(:kinds)" if kinds is not None else ""
    result = await session.execute(
        text(
            "UPDATE hd_ai_job SET run_after = :until "  # noqa: S608 (fixed text)
            f"WHERE state = 'queued' AND run_after < :until{only}"
        ),
        {"until": until, **({"kinds": list(kinds)} if kinds is not None else {})},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def has_due(session: AsyncSession, now: datetime) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_ai_job WHERE (state = 'queued' AND run_after <= :now) "
            "OR (state = 'running' AND claimed_until < :now) LIMIT 1"
        ),
        {"now": now},
    )
    return result.first() is not None


async def job(session: AsyncSession, job_id: UUID) -> Row | None:
    result = await session.execute(
        text(f"SELECT {_JOB} FROM hd_ai_job WHERE id = :id"),  # noqa: S608 (fixed column list)
        {"id": job_id},
    )
    return result.mappings().first()


async def prune_jobs(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(
        text("DELETE FROM hd_ai_job WHERE finished_at < :before"), {"before": before}
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def job_counts(session: AsyncSession, since: datetime) -> Row:
    """For the control center: waiting jobs, the oldest one's time, failed since `since`."""
    result = await session.execute(
        text(
            "SELECT count(*) FILTER (WHERE state = 'queued') AS queued, "
            "min(run_after) FILTER (WHERE state = 'queued') AS oldest, "
            "count(*) FILTER (WHERE state = 'failed' AND finished_at >= :since) AS failed "
            "FROM hd_ai_job"
        ),
        {"since": since},
    )
    return result.mappings().one()


async def health_name(session: AsyncSession) -> str | None:
    result = await session.execute(text("SELECT health FROM hd_ai_state"))
    found = result.scalar_one_or_none()
    return str(found) if found is not None else None


# The action log (Feature A)

_LOG = (
    "SELECT a.id, a.feature, a.kind, a.state, a.ticket_id, t.number AS ticket_number, "
    "a.member_id, m.name AS member_name, a.autonomy, a.reason, a.confidence, a.sources, "
    "a.target, a.proposed, a.before, a.after, a.reversible, a.decided_by, "
    "d.name AS decided_by_name, a.decided_at, a.verified_at, a.undone_by, "
    "u.name AS undone_by_name, a.undone_at, a.undo_of, a.credits, a.request_id, a.error, "
    "a.created_at, a.finished_at "
    "FROM hd_ai_action a "
    "LEFT JOIN hd_ticket t ON t.id = a.ticket_id "
    "LEFT JOIN member m ON m.id = a.member_id "
    "LEFT JOIN member d ON d.id = a.decided_by "
    "LEFT JOIN member u ON u.id = a.undone_by "
)


async def log_action(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    feature: str,
    kind: str,
    state: str,
    now: datetime,
    ticket_id: UUID | None,
    member_id: UUID | None = None,
    autonomy: str | None = None,
    reason: str | None = None,
    confidence: float | None = None,
    sources: list[str] | None = None,
    target: Mapping[str, Any] | None = None,
    proposed: Mapping[str, Any] | None = None,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    reversible: bool = False,
    decided_by: UUID | None = None,
    verified: bool = False,
    error: str | None = None,
) -> UUID:
    """One logged AI action (Feature A rule 1: blocked and failed ones too)."""

    def js(value: Any) -> str | None:
        return None if value is None else json.dumps(value)

    open_state = state in {"requested", "suggested", "awaiting_approval", "approved",
                           "executing"}  # fmt: skip
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_action (workspace_id, feature, kind, state, member_id, "
            "ticket_id, autonomy, reason, confidence, sources, target, proposed, before, "
            "after, reversible, decided_by, decided_at, verified_at, error, created_at, "
            "finished_at) VALUES (:ws, :feature, :kind, :state, :member, :ticket, :autonomy, "
            ":reason, :confidence, CAST(:sources AS jsonb), CAST(:target AS jsonb), "
            "CAST(:proposed AS jsonb), CAST(:before AS jsonb), CAST(:after AS jsonb), "
            ":reversible, :decided_by, CASE WHEN CAST(:decided_by AS uuid) IS NOT NULL "
            "THEN CAST(:now AS timestamptz) END, CASE WHEN :verified THEN "
            "CAST(:now AS timestamptz) END, :error, :now, CASE WHEN :open THEN NULL "
            "ELSE CAST(:now AS timestamptz) END) RETURNING id"
        ),
        {"ws": workspace_id, "feature": feature, "kind": kind, "state": state,
         "member": member_id, "ticket": ticket_id, "autonomy": autonomy,
         "reason": reason[:1000] if reason else None, "confidence": confidence,
         "sources": json.dumps(list(sources or [])), "target": js(target),
         "proposed": js(proposed), "before": js(before), "after": js(after),
         "reversible": reversible, "decided_by": decided_by, "verified": verified,
         "error": error[:300] if error else None, "now": now, "open": open_state},
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def log_page(
    session: AsyncSession,
    *,
    ticket_id: UUID | None,
    feature: str | None,
    state: str | None,
    start: datetime | None,
    end: datetime | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> Sequence[Row]:
    where = ["a.kind <> :lookup"]
    p: dict[str, Any] = {"limit": limit, "lookup": SIMILAR_LOOKUP}
    if ticket_id is not None:
        where.append("a.ticket_id = :ticket")
        p["ticket"] = ticket_id
    if feature is not None:
        where.append("a.feature = :feature")
        p["feature"] = feature
    if state is not None:
        where.append("a.state = :state")
        p["state"] = state
    if start is not None:
        where.append("a.created_at >= :start")
        p["start"] = start
    if end is not None:
        where.append("a.created_at < :end")
        p["end"] = end
    if before is not None:
        where.append("(a.created_at, a.id) < (:b_at, :b_id)")
        p["b_at"], p["b_id"] = before
    result = await session.execute(
        text(
            _LOG + "WHERE " + " AND ".join(where)
            + " ORDER BY a.created_at DESC, a.id DESC LIMIT :limit"
        ),
        p,
    )  # fmt: skip
    return result.mappings().all()


async def log_entry(session: AsyncSession, action_id: UUID, *, lock: bool = False) -> Row | None:
    if lock:
        await session.execute(
            text("SELECT 1 FROM hd_ai_action WHERE id = :id FOR UPDATE"), {"id": action_id}
        )
    result = await session.execute(text(_LOG + "WHERE a.id = :id"), {"id": action_id})
    return result.mappings().first()


async def set_undone(
    session: AsyncSession, action_id: UUID, member_id: UUID, now: datetime
) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_ai_action SET state = 'undone', undone_by = :by, undone_at = :now "
            "WHERE id = :id AND state = 'done' RETURNING id"
        ),
        {"id": action_id, "by": member_id, "now": now},
    )
    return result.first() is not None


async def unset_undone(session: AsyncSession, action_id: UUID) -> None:
    """The ticket change behind an Undo failed: the action is `done` again."""
    await session.execute(
        text(
            "UPDATE hd_ai_action SET state = 'done', undone_by = NULL, undone_at = NULL "
            "WHERE id = :id AND state = 'undone'"
        ),
        {"id": action_id},
    )


async def undo_settings(session: AsyncSession) -> tuple[int, str | None]:
    result = await session.execute(text("SELECT undo_days, label_text FROM hd_ai_settings"))
    row = result.first()
    return (int(row[0]), row[1]) if row else (7, None)


async def erase_actions(session: AsyncSession, contact_id: UUID, ticket_ids: list[UUID]) -> int:
    """Privacy erase: the log's text on this customer's tickets, live or archived."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_action SET reason = NULL, target = NULL, proposed = NULL, "
            "before = NULL, after = NULL, error = NULL WHERE ticket_id = ANY(:ids) "
            "OR ticket_id IN (SELECT id FROM hd_ticket_archive WHERE contact_id = :c)"
        ),
        {"ids": ticket_ids, "c": contact_id},
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def link_message(
    session: AsyncSession, message_id: UUID, action_id: UUID | None, *, sent_by_ai: bool
) -> None:
    await session.execute(
        text("UPDATE hd_message SET sent_by_ai = :sent, ai_action_id = :a WHERE id = :id"),
        {"id": message_id, "a": action_id, "sent": sent_by_ai},
    )


async def mark_sent_by_ai(session: AsyncSession, message_id: UUID, action_id: UUID | None) -> None:
    await link_message(session, message_id, action_id, sent_by_ai=True)


# Autonomy (Feature 4) and outcomes (G6)


async def autonomy_rows(session: AsyncSession) -> Sequence[Row]:
    result = await session.execute(
        text("SELECT kind, level, limits, updated_by, updated_at FROM hd_ai_autonomy")
    )
    return result.mappings().all()


async def autonomy_row(session: AsyncSession, kind: str, *, lock: bool = False) -> Row | None:
    result = await session.execute(
        text(
            "SELECT kind, level, limits, updated_by, updated_at FROM hd_ai_autonomy "  # noqa: S608
            "WHERE kind = :kind" + (" FOR UPDATE" if lock else "")
        ),
        {"kind": kind},
    )
    return result.mappings().first()


async def save_autonomy(
    session: AsyncSession,
    workspace_id: UUID,
    kind: str,
    level: str,
    limits: Mapping[str, Any],
    member_id: UUID,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_autonomy (workspace_id, kind, level, limits, updated_by) "
            "VALUES (:ws, :kind, :level, CAST(:limits AS jsonb), :by) "
            "ON CONFLICT (workspace_id, kind) DO UPDATE SET level = EXCLUDED.level, "
            "limits = EXCLUDED.limits, updated_by = EXCLUDED.updated_by, "
            "updated_at = clock_timestamp()"
        ),
        {"ws": workspace_id, "kind": kind, "level": level, "limits": json.dumps(dict(limits)),
         "by": member_id},
    )  # fmt: skip


async def track_record(session: AsyncSession, since: datetime) -> Sequence[Row]:
    """Per kind: AI proposals made, and what became of them."""
    result = await session.execute(
        text(
            "SELECT kind, count(*) AS proposed, "
            "count(*) FILTER (WHERE outcome = 'used') AS used, "
            "count(*) FILTER (WHERE outcome = 'edited') AS edited, "
            "count(*) FILTER (WHERE outcome = 'rejected') AS rejected, "
            "count(*) FILTER (WHERE outcome = 'expired') AS expired, "
            "count(*) FILTER (WHERE state = 'undone') AS undone "
            "FROM hd_ai_action WHERE autonomy IS NOT NULL AND created_at >= :since "
            "GROUP BY kind"
        ),
        {"since": since},
    )
    return result.mappings().all()


async def outcomes(
    session: AsyncSession, start: datetime, end: datetime, group_by: str
) -> Sequence[Row]:
    group = {"kind": "a.kind", "team": "coalesce(tm.name, '(no team)')"}[group_by]
    result = await session.execute(
        text(
            f"SELECT {group} AS grp, count(*) AS proposed, "  # noqa: S608 (constants only)
            "count(*) FILTER (WHERE a.outcome = 'used') AS used, "
            "count(*) FILTER (WHERE a.outcome = 'edited') AS edited, "
            "count(*) FILTER (WHERE a.outcome = 'rejected') AS rejected, "
            "count(*) FILTER (WHERE a.outcome = 'expired') AS expired, "
            "count(*) FILTER (WHERE a.state = 'undone') AS undone, "
            "count(*) FILTER (WHERE a.outcome IS NULL AND a.state <> 'undone') AS open "
            "FROM hd_ai_action a LEFT JOIN hd_ticket t ON t.id = a.ticket_id "
            "LEFT JOIN hd_team tm ON tm.id = t.team_id "
            "WHERE a.autonomy IS NOT NULL AND a.created_at >= :start AND a.created_at < :end "
            f"GROUP BY {group} ORDER BY 1"
        ),
        {"start": start, "end": end},
    )
    return result.mappings().all()


async def set_outcome(
    session: AsyncSession, action_id: UUID, outcome: str, now: datetime, reason: str | None = None
) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_ai_action SET outcome = :outcome, outcome_reason = :reason, "
            "outcome_at = :now WHERE id = :id AND outcome IS NULL RETURNING id"
        ),
        {"id": action_id, "outcome": outcome, "reason": reason, "now": now},
    )
    return result.first() is not None


async def claim_proposal(
    session: AsyncSession, action_id: UUID, member_id: UUID, now: datetime
) -> bool:
    """A person approves: `suggested`/`awaiting_approval` → `executing` (once)."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_action SET state = 'executing', decided_by = :by, decided_at = :now "
            "WHERE id = :id AND state IN ('suggested', 'awaiting_approval') RETURNING id"
        ),
        {"id": action_id, "by": member_id, "now": now},
    )
    return result.first() is not None


async def finish_proposal(
    session: AsyncSession,
    action_id: UUID,
    *,
    state: str,
    now: datetime,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    reversible: bool = False,
    verified: bool = False,
    error: str | None = None,
    from_states: tuple[str, ...] = ("executing",),
    decided_by: UUID | None = None,
) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_ai_action SET state = :state, finished_at = :now, "
            "before = coalesce(CAST(:before AS jsonb), before), "
            "after = coalesce(CAST(:after AS jsonb), after), reversible = :reversible, "
            "verified_at = CASE WHEN :verified THEN CAST(:now AS timestamptz) END, "
            "error = :error, decided_by = coalesce(CAST(:by AS uuid), decided_by), "
            "decided_at = CASE WHEN CAST(:by AS uuid) IS NOT NULL THEN "
            "CAST(:now AS timestamptz) ELSE decided_at END "
            "WHERE id = :id AND state = ANY(:from) RETURNING id"
        ),
        {"id": action_id, "state": state, "now": now,
         "before": None if before is None else json.dumps(dict(before)),
         "after": None if after is None else json.dumps(dict(after)),
         "reversible": reversible, "verified": verified,
         "error": error[:300] if error else None, "from": list(from_states), "by": decided_by},
    )  # fmt: skip
    return result.first() is not None


async def expire_waiting(session: AsyncSession, before: datetime, now: datetime) -> int:
    """Suggestions and proposals nobody acted on within the day (any workspace's: the
    worker's sweep, run without a workspace by the owner role)."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_action SET state = 'expired', finished_at = :now, outcome = 'expired', "
            "outcome_at = :now WHERE state IN ('suggested', 'awaiting_approval') "
            "AND created_at < :before"
        ),
        {"before": before, "now": now},
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def ticket_facts(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(
        text(
            "SELECT t.team_id, t.sentiment, t.reopen_count, coalesce(c.vip, false) AS vip, "
            "t.escalated_at IS NOT NULL AS escalated, "
            "coalesce((SELECT (r.ai_resolvable->>'eligible')::boolean FROM hd_ai_triage r "
            "WHERE r.id = t.ai_triage_id AND r.status = 'applied'), false) AS ai_resolvable, "
            "NOT EXISTS (SELECT 1 FROM hd_ticket o WHERE o.contact_id = t.contact_id "
            "AND o.id <> t.id AND o.created_at < t.created_at) AS first_contact "
            "FROM hd_ticket t LEFT JOIN hd_contact c ON c.id = t.contact_id WHERE t.id = :id"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


# Drafts written in advance (Feature 2)

_DRAFT = (
    "SELECT id, ticket_id, for_message_id, body, confidence, sources, state, reject_reason, "
    "reject_note, ai_action_id, examples_used, sent_message_id, edit_distance, decided_by, "
    "decided_at, created_at FROM hd_ai_draft "
)


async def ready_draft(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(
        text(_DRAFT + "WHERE ticket_id = :t AND state = 'ready'"), {"t": ticket_id}
    )
    return result.mappings().first()


async def latest_draft(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(
        text(_DRAFT + "WHERE ticket_id = :t ORDER BY created_at DESC, id DESC LIMIT 1"),
        {"t": ticket_id},
    )
    return result.mappings().first()


async def draft(session: AsyncSession, draft_id: UUID, *, lock: bool = False) -> Row | None:
    result = await session.execute(
        text(_DRAFT + "WHERE id = :id" + (" FOR UPDATE" if lock else "")),
        {"id": draft_id},
    )
    return result.mappings().first()


async def drafted_for(session: AsyncSession, message_id: UUID) -> bool:
    result = await session.execute(
        text("SELECT 1 FROM hd_ai_draft WHERE for_message_id = :m AND state <> 'stale' LIMIT 1"),
        {"m": message_id},
    )
    return result.first() is not None


async def stale_drafts(session: AsyncSession, ticket_id: UUID) -> list[UUID]:
    """A new customer message: the ready draft no longer answers it. Its suggestion in the
    action log is discarded too."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_draft SET state = 'stale' WHERE ticket_id = :t AND state = 'ready' "
            "RETURNING ai_action_id"
        ),
        {"t": ticket_id},
    )
    actions = [UUID(str(r[0])) for r in result.all() if r[0] is not None]
    if actions:
        await session.execute(
            text(
                "UPDATE hd_ai_action SET state = 'discarded', finished_at = now() "
                "WHERE id = ANY(:ids) AND state IN ('suggested', 'awaiting_approval')"
            ),
            {"ids": actions},
        )
    return actions


async def insert_draft(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    for_message_id: UUID,
    body: str,
    confidence: float,
    sources: list[str],
    state: str,
    ai_action_id: UUID | None,
    examples_used: int = 0,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_draft (workspace_id, ticket_id, for_message_id, body, "
            "confidence, sources, state, ai_action_id, examples_used) VALUES (:ws, :t, :m, "
            ":body, :conf, CAST(:sources AS jsonb), :state, :action, :examples) RETURNING id"
        ),
        {"ws": workspace_id, "t": ticket_id, "m": for_message_id, "body": body,
         "conf": confidence, "sources": json.dumps(sources), "state": state,
         "action": ai_action_id, "examples": examples_used},
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def decide_draft(
    session: AsyncSession,
    draft_id: UUID,
    *,
    state: str,
    member_id: UUID,
    now: datetime,
    sent_message_id: UUID | None = None,
    edit_distance: float | None = None,
    reason: str | None = None,
    note: str | None = None,
) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_ai_draft SET state = :state, decided_by = :by, decided_at = :now, "
            "sent_message_id = :sent, edit_distance = :dist, reject_reason = :reason, "
            "reject_note = :note WHERE id = :id AND state = 'ready' RETURNING id"
        ),
        {"id": draft_id, "state": state, "by": member_id, "now": now, "sent": sent_message_id,
         "dist": edit_distance, "reason": reason, "note": note},
    )  # fmt: skip
    return result.first() is not None


async def expire_drafts(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(
        text("UPDATE hd_ai_draft SET state = 'expired' WHERE state = 'ready' AND created_at < :b"),
        {"b": before},
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def has_connection(session: AsyncSession) -> bool:
    result = await session.execute(text("SELECT 1 FROM hd_cevanos_connection LIMIT 1"))
    return result.first() is not None


async def rule_names(session: AsyncSession) -> dict[str, list[dict[str, str]]]:
    """The names a rule may point at (rules in plain words, Feature 5): never ticket content."""
    found: dict[str, list[dict[str, str]]] = {}
    for key, sql in (
        ("teams", "SELECT id, name FROM hd_team ORDER BY name"),
        ("ticket_types", "SELECT id, name FROM hd_ticket_type ORDER BY name"),
        ("members", "SELECT id, name FROM member WHERE is_active ORDER BY name"),
    ):
        result = await session.execute(text(sql))
        found[key] = [{"id": str(r[0]), "name": str(r[1])} for r in result.all()]
    return found


async def close_draft_of(
    session: AsyncSession,
    action_id: UUID,
    *,
    state: str,
    member_id: UUID,
    now: datetime,
    reason: str | None = None,
    note: str | None = None,
) -> None:
    """The ready draft of an AI action decided in the action log: it can't be sent again."""
    await session.execute(
        text(
            "UPDATE hd_ai_draft SET state = :state, decided_by = :by, decided_at = :now, "
            "reject_reason = :reason, reject_note = :note "
            "WHERE ai_action_id = :a AND state = 'ready'"
        ),
        {"a": action_id, "state": state, "by": member_id, "now": now,
         "reason": reason if state == "rejected" else None,
         "note": (note or None) if state == "rejected" else None},
    )  # fmt: skip
