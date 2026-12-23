"""SQL for AI Triage (domain/ai_triage.py has the rules). Every query runs inside a
workspace session, so row-level security keeps each workspace to its own rows."""

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.ai_log import SIMILAR_LOOKUP

FEATURE = "triage"
JOB_KIND = "triage_ticket"


def dedupe_key(ticket_id: UUID) -> str:
    return f"triage:{ticket_id}"


def _known(cols: Iterable[str], allowed: str | frozenset[str]) -> list[str]:
    """Column names only from fixed lists (never from request data): the guard behind every
    f-string below."""
    names = (
        allowed
        if isinstance(allowed, frozenset)
        else frozenset(c.strip() for c in allowed.split(","))
    )
    out = list(cols)
    unknown = [c for c in out if c not in names]
    if unknown:
        raise ValueError(f"unknown columns: {unknown}")
    return out


# Settings

_SETTINGS = (
    "mode, capabilities, thresholds, channels, send_history, store_summary, retention_days, "
    "debounce_seconds, max_runs_per_ticket_day, retriage_on_reply, rules_in_suggest, "
    "observe_visible_to_agents, triage_updated_at, updated_by, retriage_on_reopen, "
    "escalation_notify, escalation_keywords, language_skills, auto_translate, "
    "learn_from_corrections, similar_index, agent_suggestions"
)
_SETTINGS_JSON = frozenset({"thresholds", "escalation_keywords", "language_skills"})


async def settings(session: AsyncSession) -> RowMapping | None:
    result = await session.execute(text(f"SELECT {_SETTINGS} FROM hd_triage_settings"))  # noqa: S608
    return result.mappings().first()


async def save_settings(
    session: AsyncSession, workspace_id: UUID, values: Mapping[str, Any], member_id: UUID | None
) -> None:
    cols = _known(values, _SETTINGS)
    params: dict[str, Any] = {"ws": workspace_id, "by": member_id}
    for col in cols:
        value = values[col]
        params[col] = json.dumps(value) if col in _SETTINGS_JSON else value
    names = ", ".join(cols)
    marks = ", ".join(f"CAST(:{c} AS jsonb)" if c in _SETTINGS_JSON else f":{c}" for c in cols)
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols)
    await session.execute(
        text(
            f"INSERT INTO hd_triage_settings (workspace_id, {names}, updated_by, "  # noqa: S608
            f"triage_updated_at) VALUES (:ws, {marks}, :by, now()) "
            f"ON CONFLICT (workspace_id) DO UPDATE SET {sets}, updated_by = EXCLUDED.updated_by, "
            "triage_updated_at = now()"
        ),
        params,
    )


# Intents

_INTENT = (
    "id, key, label, description, category, team_id, active, position, created_at, "
    "updated_at, required_info"
)


async def intents(session: AsyncSession, *, active_only: bool = False) -> Sequence[RowMapping]:
    where = " WHERE active" if active_only else ""
    result = await session.execute(
        text(f"SELECT {_INTENT} FROM hd_triage_intent{where} ORDER BY position, key")  # noqa: S608
    )
    return result.mappings().all()


async def intent(session: AsyncSession, intent_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(f"SELECT {_INTENT} FROM hd_triage_intent WHERE id = :id"),  # noqa: S608
        {"id": intent_id},
    )
    return result.mappings().first()


async def count_intents(session: AsyncSession) -> int:
    return int((await session.execute(text("SELECT count(*) FROM hd_triage_intent"))).scalar_one())


async def key_taken(session: AsyncSession, key: str, but: UUID | None = None) -> bool:
    result = await session.execute(
        text("SELECT 1 FROM hd_triage_intent WHERE key = :key AND id IS DISTINCT FROM :but"),
        {"key": key, "but": but},
    )
    return result.first() is not None


async def insert_intent(
    session: AsyncSession, workspace_id: UUID, values: Mapping[str, Any], member_id: UUID | None
) -> UUID:
    cols = _known(values, _INTENT)
    result = await session.execute(
        text(
            f"INSERT INTO hd_triage_intent (workspace_id, {', '.join(cols)}, created_by, "  # noqa: S608
            f"updated_by) VALUES (:ws, {', '.join(':' + c for c in cols)}, :by, :by) "
            "RETURNING id"
        ),
        {"ws": workspace_id, "by": member_id, **values},
    )
    return UUID(str(result.scalar_one()))


async def update_intent(
    session: AsyncSession, intent_id: UUID, values: Mapping[str, Any], member_id: UUID | None
) -> None:
    sets = ", ".join(f"{c} = :{c}" for c in _known(values, _INTENT))
    await session.execute(
        text(
            f"UPDATE hd_triage_intent SET {sets}{', ' if sets else ''}updated_by = :by, "  # noqa: S608
            "updated_at = now() WHERE id = :id"
        ),
        {"id": intent_id, "by": member_id, **values},
    )


async def intent_used(session: AsyncSession, key: str) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_ticket WHERE ai_intent = :key "
            "UNION ALL SELECT 1 FROM hd_ai_triage WHERE intent = :key LIMIT 1"
        ),
        {"key": key},
    )
    return result.first() is not None


async def delete_intent(session: AsyncSession, intent_id: UUID) -> None:
    await session.execute(text("DELETE FROM hd_triage_intent WHERE id = :id"), {"id": intent_id})


# Jobs


async def enqueue(
    session: AsyncSession,
    workspace_id: UUID,
    ticket_id: UUID,
    *,
    trigger: str,
    input_message_id: UUID | None,
    requested_by: UUID | None,
    run_after: datetime,
    again: bool = False,
) -> UUID | None:
    """The job's id; None when a triage job for this ticket already waits or runs (the
    waiting one triages the newest messages when it runs: dedupe). `again`: the follow-up
    a stale run queues while its own job still runs (a key of its own, also deduped)."""
    payload = {
        "trigger": trigger,
        "input_message_id": str(input_message_id) if input_message_id else None,
        "requested_by": str(requested_by) if requested_by else None,
    }
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_job (workspace_id, feature, kind, target_id, dedupe_key, "
            "run_after, payload) VALUES (:ws, :feature, :kind, :target, :key, :after, "
            "CAST(:payload AS jsonb)) "
            "ON CONFLICT (workspace_id, dedupe_key) WHERE state IN ('queued', 'running') "
            "DO NOTHING RETURNING id"
        ),
        {"ws": workspace_id, "feature": FEATURE, "kind": JOB_KIND, "target": ticket_id,
         "key": dedupe_key(ticket_id) + (":again" if again else ""), "after": run_after,
         "payload": json.dumps(payload)},
    )  # fmt: skip
    found = result.scalar_one_or_none()
    return UUID(str(found)) if found is not None else None


async def job_payload(session: AsyncSession, job_id: UUID) -> dict[str, Any]:
    result = await session.execute(
        text("SELECT payload FROM hd_ai_job WHERE id = :id"), {"id": job_id}
    )
    found = result.scalar_one_or_none()
    return dict(found) if isinstance(found, dict) else {}


async def job_waiting(session: AsyncSession, ticket_id: UUID) -> bool:
    result = await session.execute(
        text("SELECT 1 FROM hd_ai_job WHERE dedupe_key = :key AND state IN ('queued', 'running')"),
        {"key": dedupe_key(ticket_id)},
    )
    return result.first() is not None


# Tickets

_TICKET = (
    "t.id, t.number, t.subject, t.status, t.priority, t.channel, t.type_id, t.team_id, "
    "t.assignee_id, t.tags, t.topic, t.sentiment, t.language, t.set_by, t.first_reply_at, "
    "t.merged_into_id, t.created_at, t.contact_id, t.reopen_count, t.source, t.triage_state, "
    "t.ai_triage_id, t.ai_triage_seq, t.ai_intent, t.ai_urgency, t.emotion, "
    "t.emotion_intensity, t.sentiment_by_cevanos, t.fields, t.escalated_at, "
    "t.escalation_reasons, t.escalation_notified, t.spam_state, t.spam_kind, t.complexity, "
    "(SELECT c.vip FROM hd_contact c WHERE c.id = t.contact_id) AS contact_vip"
)


async def ticket(
    session: AsyncSession, ticket_id: UUID, *, lock: bool = False
) -> RowMapping | None:
    lock_sql = " FOR UPDATE OF t" if lock else ""
    result = await session.execute(
        text(f"SELECT {_TICKET} FROM hd_ticket t WHERE t.id = :id{lock_sql}"),  # noqa: S608
        {"id": ticket_id},
    )
    return result.mappings().first()


async def messages(session: AsyncSession, ticket_id: UUID, limit: int) -> Sequence[RowMapping]:
    """Customer and agent messages (never notes or system lines), newest `limit`, oldest
    first. The agent's name is not read: it is never sent."""
    result = await session.execute(
        text(
            "SELECT id, kind, body, created_at FROM ("
            "  SELECT id, kind, body, created_at FROM hd_message "
            "  WHERE ticket_id = :id AND kind IN ('customer', 'agent', 'ai') "
            "  ORDER BY created_at DESC, id DESC LIMIT :limit"
            ") m ORDER BY created_at, id"
        ),
        {"id": ticket_id, "limit": limit},
    )
    return result.mappings().all()


async def first_customer_message(session: AsyncSession, ticket_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(
            "SELECT id, kind, body, created_at FROM hd_message WHERE ticket_id = :id "
            "AND kind = 'customer' ORDER BY created_at, id LIMIT 1"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def newest_customer_message(session: AsyncSession, ticket_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(
            "SELECT id, body, created_at FROM hd_message WHERE ticket_id = :id "
            "AND kind = 'customer' ORDER BY created_at DESC, id DESC LIMIT 1"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def set_state(session: AsyncSession, ticket_id: UUID, state: str) -> None:
    await session.execute(
        text("UPDATE hd_ticket SET triage_state = :state WHERE id = :id"),
        {"id": ticket_id, "state": state},
    )


_AI_COLUMNS = frozenset({
    "ai_intent", "ai_urgency", "emotion", "emotion_intensity", "sentiment",
    "sentiment_by_cevanos", "topic", "language", "complexity",
})  # fmt: skip


async def write_ticket(
    session: AsyncSession,
    ticket_id: UUID,
    data: Mapping[str, Any],
    *,
    run_id: UUID,
    seq: int,
    state: str,
) -> None:
    """The AI data columns of a fresh run, and which run they came from. `updated_at` is
    left alone: these are not edits anyone made."""
    cols = [c for c in data if c in _AI_COLUMNS]
    sets = "".join(f", {c} = :{c}" for c in cols)
    await session.execute(
        text(
            "UPDATE hd_ticket SET ai_triage_id = :run, ai_triage_seq = :seq, "  # noqa: S608
            f"triage_state = :state{sets} WHERE id = :id AND ai_triage_seq < :seq"
        ),
        {"id": ticket_id, "run": run_id, "seq": seq, "state": state,
         **{c: data[c] for c in cols}},
    )  # fmt: skip


async def merge_set_by(
    session: AsyncSession,
    ticket_id: UUID,
    entries: Mapping[str, Any],
    *,
    removed: Sequence[str] = (),
    added: Sequence[str] = (),
) -> None:
    """Records who set these fields. `removed`: tags a person took off (AI never adds them
    back on this ticket); `added`: tags a person put back on (no longer remembered as
    removed)."""
    if not entries and not removed and not added:
        return
    await session.execute(
        text(
            "UPDATE hd_ticket SET set_by = jsonb_set("
            "  set_by || CAST(:entries AS jsonb), '{tags_removed}', "
            "  COALESCE((SELECT jsonb_agg(DISTINCT x ORDER BY x) FROM ("
            "    SELECT jsonb_array_elements_text(COALESCE(set_by->'tags_removed', '[]')) AS x "
            "    UNION SELECT unnest(CAST(:removed AS text[]))) r "
            "    WHERE x <> ALL (CAST(:added AS text[]))), '[]'), true) "
            "WHERE id = :id"
        ),
        {"id": ticket_id, "entries": json.dumps(dict(entries)), "removed": list(removed),
         "added": list(added)},
    )  # fmt: skip


async def set_columns(session: AsyncSession, ticket_id: UUID, data: Mapping[str, Any]) -> None:
    """A person's decision on an AI data column (feedback)."""
    cols = [c for c in data if c in _AI_COLUMNS | {"emotion_intensity"}]
    if not cols:
        return
    await session.execute(
        text(f"UPDATE hd_ticket SET {', '.join(f'{c} = :{c}' for c in cols)} WHERE id = :id"),  # noqa: S608
        {"id": ticket_id, **{c: data[c] for c in cols}},
    )


# Offered lists


async def teams(session: AsyncSession, limit: int) -> Sequence[RowMapping]:
    result = await session.execute(
        text("SELECT id, name FROM hd_team ORDER BY name LIMIT :limit"), {"limit": limit}
    )
    return result.mappings().all()


async def types(session: AsyncSession, limit: int) -> Sequence[RowMapping]:
    result = await session.execute(
        text("SELECT id, name FROM hd_ticket_type ORDER BY position, name LIMIT :limit"),
        {"limit": limit},
    )
    return result.mappings().all()


async def tags_in_use(session: AsyncSession, since: datetime, limit: int) -> list[str]:
    """Tags used on tickets in the period, most used first (D5: no tag catalogue)."""
    result = await session.execute(
        text(
            "SELECT tag FROM (SELECT unnest(tags) AS tag FROM hd_ticket "
            "WHERE created_at >= :since) t GROUP BY tag ORDER BY count(*) DESC, tag "
            "LIMIT :limit"
        ),
        {"since": since, "limit": limit},
    )
    return [str(r[0]) for r in result.all()]


async def customer_facts(
    session: AsyncSession, contact_id: UUID, ticket_id: UUID, since: datetime
) -> RowMapping | None:
    """Facts only (D11): no names, emails or other tickets' words."""
    result = await session.execute(
        text(
            "SELECT c.vip, c.customer_since, "
            "  (SELECT count(*) FROM hd_ticket t WHERE t.contact_id = c.id "
            "     AND t.created_at >= :since) AS tickets_90d, "
            "  (SELECT count(*) FROM hd_ticket t WHERE t.contact_id = c.id "
            "     AND t.status <> 'resolved' AND t.id <> :ticket) AS open_tickets, "
            "  (SELECT avg(score) FROM hd_csat s WHERE s.contact_id = c.id) AS csat_avg, "
            "  ARRAY(SELECT t.ai_intent FROM hd_ticket t WHERE t.contact_id = c.id "
            "     AND t.id <> :ticket AND t.ai_intent IS NOT NULL "
            "     ORDER BY t.created_at DESC LIMIT 3) AS last_intents "
            "FROM hd_contact c WHERE c.id = :contact"
        ),
        {"contact": contact_id, "ticket": ticket_id, "since": since},
    )
    return result.mappings().first()


# Runs

_RUN = (
    "id, ticket_id, seq, trigger, status, mode, job_id, ai_action_id, input_message_id, "
    "input_hash, contract_version, intent, category, urgency, impact, sentiment, emotion, "
    "emotion_intensity, language, type_id, suggested_team_id, tags, summary, entities, "
    "no_reply_needed, no_reply_kind, history_signals, confidences, reasons, evidence, "
    "dropped, changed, applied, previous_run_id, credits, latency_ms, error, requested_by, "
    "created_at, applied_at, fields, escalation, spam, missing_info, complexity, "
    "required_skills, sensitive, examples_used, next_action, macro_suggestions, "
    "article_suggestions, ai_resolvable, backfill_id"
)
_JSON = frozenset({"tags", "entities", "history_signals", "confidences", "reasons", "evidence",
                   "applied", "fields", "escalation", "spam", "missing_info",
                   "required_skills", "sensitive", "next_action", "macro_suggestions",
                   "article_suggestions", "ai_resolvable"})  # fmt: skip


async def runs_since(session: AsyncSession, ticket_id: UUID, since: datetime) -> int:
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_ai_triage WHERE ticket_id = :id AND created_at >= :since "
            "AND trigger <> 'manual'"
        ),
        {"id": ticket_id, "since": since},
    )
    return int(result.scalar_one())


async def last_manual(session: AsyncSession, ticket_id: UUID) -> datetime | None:
    result = await session.execute(
        text(
            "SELECT max(created_at) FROM hd_ai_triage WHERE ticket_id = :id AND trigger = 'manual'"
        ),
        {"id": ticket_id},
    )
    found = result.scalar_one_or_none()
    return found if isinstance(found, datetime) else None


async def next_seq(session: AsyncSession, ticket_id: UUID) -> int:
    result = await session.execute(
        text("SELECT COALESCE(max(seq), 0) + 1 FROM hd_ai_triage WHERE ticket_id = :id"),
        {"id": ticket_id},
    )
    return int(result.scalar_one())


async def insert_run(session: AsyncSession, workspace_id: UUID, values: Mapping[str, Any]) -> UUID:
    cols = _known(values, _RUN)
    marks = ", ".join(f"CAST(:{c} AS jsonb)" if c in _JSON else f":{c}" for c in cols)
    params = {c: (json.dumps(values[c]) if c in _JSON and values[c] is not None else values[c])
              for c in cols}  # fmt: skip
    result = await session.execute(
        text(
            f"INSERT INTO hd_ai_triage (workspace_id, {', '.join(cols)}) "  # noqa: S608
            f"VALUES (:ws, {marks}) RETURNING id"
        ),
        {"ws": workspace_id, **params},
    )
    return UUID(str(result.scalar_one()))


async def update_run(session: AsyncSession, run_id: UUID, values: Mapping[str, Any]) -> None:
    sets = ", ".join(
        f"{c} = CAST(:{c} AS jsonb)" if c in _JSON else f"{c} = :{c}" for c in _known(values, _RUN)
    )
    params = {c: (json.dumps(v) if c in _JSON and v is not None else v) for c, v in values.items()}
    await session.execute(
        text(f"UPDATE hd_ai_triage SET {sets} WHERE id = :id"),  # noqa: S608
        {"id": run_id, **params},
    )


async def run(session: AsyncSession, run_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(f"SELECT {_RUN} FROM hd_ai_triage WHERE id = :id"),  # noqa: S608
        {"id": run_id},
    )
    return result.mappings().first()


async def runs(session: AsyncSession, ticket_id: UUID, limit: int) -> Sequence[RowMapping]:
    result = await session.execute(
        text(
            f"SELECT {_RUN} FROM hd_ai_triage WHERE ticket_id = :id ORDER BY seq DESC LIMIT :limit"  # noqa: S608
        ),
        {"id": ticket_id, "limit": limit},
    )
    return result.mappings().all()


async def previous_stored(session: AsyncSession, ticket_id: UUID) -> RowMapping | None:
    """The last run whose prediction was kept (applied or stored only)."""
    result = await session.execute(
        text(
            f"SELECT {_RUN} FROM hd_ai_triage WHERE ticket_id = :id "  # noqa: S608
            "AND status IN ('applied', 'stored_only') ORDER BY seq DESC LIMIT 1"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def latest_facts(
    session: AsyncSession, ticket_id: UUID
) -> tuple[dict[str, float], bool | None]:
    """The confidences and "no reply needed" of the ticket's latest applied run (rule
    facts); empty when AI Triage has not applied a run."""
    result = await session.execute(
        text(
            "SELECT r.confidences, r.no_reply_needed FROM hd_ticket t "
            "JOIN hd_ai_triage r ON r.id = t.ai_triage_id "
            "WHERE t.id = :id AND r.status = 'applied'"
        ),
        {"id": ticket_id},
    )
    row = result.mappings().first()
    if row is None:
        return {}, None
    found = {k: float(v) for k, v in dict(row["confidences"] or {}).items()
             if isinstance(v, int | float)}  # fmt: skip
    return found, row["no_reply_needed"]


async def latest_signals(session: AsyncSession, ticket_id: UUID) -> RowMapping | None:
    """Phase 2 rule facts from the ticket's latest applied run."""
    result = await session.execute(
        text(
            "SELECT r.trigger, r.changed, "
            "(r.missing_info IS NOT NULL AND jsonb_array_length(r.missing_info) > 0) AS missing, "
            "(r.sensitive IS NOT NULL AND jsonb_array_length(r.sensitive) > 0) AS sensitive, "
            "coalesce((r.ai_resolvable->>'eligible')::boolean, false) AS resolvable "
            "FROM hd_ticket t JOIN hd_ai_triage r ON r.id = t.ai_triage_id "
            "WHERE t.id = :id AND r.status = 'applied'"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def latest_applied(session: AsyncSession, ticket_id: UUID) -> RowMapping | None:
    result = await session.execute(
        text(
            f"SELECT {', '.join('r.' + c.strip() for c in _RUN.split(','))} FROM hd_ticket t "  # noqa: S608
            "JOIN hd_ai_triage r ON r.id = t.ai_triage_id WHERE t.id = :id"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


# Feedback


async def insert_feedback(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    run_id: UUID | None,
    field: str,
    verdict: str,
    ai_value: str | None,
    correct_value: str | None,
    note: str | None,
    member_id: UUID | None,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_triage_feedback (workspace_id, ticket_id, run_id, field, verdict, "
            "ai_value, correct_value, note, member_id) VALUES (:ws, :ticket, :run, :field, "
            ":verdict, :ai, :correct, :note, :member) RETURNING id"
        ),
        {"ws": workspace_id, "ticket": ticket_id, "run": run_id, "field": field,
         "verdict": verdict, "ai": ai_value, "correct": correct_value, "note": note,
         "member": member_id},
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def feedback(session: AsyncSession, ticket_id: UUID) -> Sequence[RowMapping]:
    result = await session.execute(
        text(
            "SELECT id, run_id, field, verdict, ai_value, correct_value, note, member_id, "
            "created_at FROM hd_triage_feedback WHERE ticket_id = :id ORDER BY created_at DESC"
        ),
        {"id": ticket_id},
    )
    return result.mappings().all()


async def proposals(session: AsyncSession, ticket_id: UUID, run_started: datetime) -> Sequence[
    RowMapping
]:  # fmt: skip
    """The autonomy proposals the triage run made (action log rows of feature triage)."""
    result = await session.execute(
        text(
            "SELECT id, kind, state, autonomy, confidence, reason, proposed, before, after, "
            "created_at FROM hd_ai_action WHERE ticket_id = :id AND feature = 'triage' "
            "AND kind NOT IN ('triage_ticket', :lookup) AND created_at >= :since "
            "ORDER BY created_at"
        ),
        {"id": ticket_id, "since": run_started, "lookup": SIMILAR_LOOKUP},
    )
    return result.mappings().all()


async def stats(session: AsyncSession, since: datetime) -> RowMapping | None:
    """Measured numbers for the period (plan 13): runs by status, latency, credits, and the
    time from a ticket's creation to its first stored run."""
    result = await session.execute(
        text(
            "SELECT count(*) AS runs, "
            "  count(*) FILTER (WHERE status = 'applied') AS applied, "
            "  count(*) FILTER (WHERE status = 'stored_only') AS stored_only, "
            "  count(*) FILTER (WHERE status = 'stale') AS stale, "
            "  count(*) FILTER (WHERE status = 'invalid') AS invalid, "
            "  count(*) FILTER (WHERE status = 'failed') AS failed, "
            "  count(*) FILTER (WHERE status = 'skipped_credits') AS skipped_credits, "
            "  percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS latency_p50_ms, "
            "  percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS latency_p95_ms, "
            "  sum(credits) AS credits, "
            "  (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY d) FROM ("
            "     SELECT extract(epoch FROM (min(r.created_at) - t.created_at)) AS d "
            "     FROM hd_ai_triage r JOIN hd_ticket t ON t.id = r.ticket_id "
            "     WHERE r.created_at >= :since AND r.trigger = 'created' "
            "     GROUP BY t.id, t.created_at) x) AS created_to_stored_p50_s, "
            "  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY d) FROM ("
            "     SELECT extract(epoch FROM (min(r.created_at) - t.created_at)) AS d "
            "     FROM hd_ai_triage r JOIN hd_ticket t ON t.id = r.ticket_id "
            "     WHERE r.created_at >= :since AND r.trigger = 'created' "
            "     GROUP BY t.id, t.created_at) x) AS created_to_stored_p95_s "
            "FROM hd_ai_triage WHERE created_at >= :since"
        ),
        {"since": since},
    )
    return result.mappings().first()


# Retention and erasure


async def prune(session: AsyncSession, before: datetime, keep_latest: int) -> int:
    """Runs older than `before`, except each ticket's latest `keep_latest`; feedback too."""
    result = await session.execute(
        text(
            "DELETE FROM hd_ai_triage r WHERE r.created_at < :before AND r.id <> ALL ("
            "  SELECT COALESCE(t.ai_triage_id, '00000000-0000-0000-0000-000000000000'::uuid) "
            "  FROM hd_ticket t WHERE t.id = r.ticket_id) "
            "AND r.seq <= (SELECT max(seq) FROM hd_ai_triage x WHERE x.ticket_id = r.ticket_id)"
            " - :keep"
        ),
        {"before": before, "keep": keep_latest},
    )
    gone = int(getattr(result, "rowcount", 0) or 0)
    result = await session.execute(
        text("DELETE FROM hd_triage_feedback WHERE created_at < :before"), {"before": before}
    )
    return gone + int(getattr(result, "rowcount", 0) or 0)


async def erase_for_tickets(session: AsyncSession, ticket_ids: Sequence[UUID]) -> int:
    """Privacy erase: the AI's words about these tickets (summary, entities, reasons,
    evidence, field values, escalation quotes, missing-info and spam reasons, notes) are
    blanked; the runs stay as counted records. Sensitive-data entries hold kinds and
    message ids only, so they stay."""
    if not ticket_ids:
        return 0
    result = await session.execute(
        text(
            "UPDATE hd_ai_triage SET summary = NULL, entities = NULL, reasons = '{}', "
            "evidence = '{}', fields = NULL, escalation = NULL, spam = NULL, "
            "missing_info = NULL WHERE ticket_id = ANY(:ids) "
            "AND (summary IS NOT NULL OR entities IS NOT NULL OR reasons <> '{}' "
            "     OR evidence <> '{}' OR fields IS NOT NULL OR escalation IS NOT NULL "
            "     OR spam IS NOT NULL OR missing_info IS NOT NULL)"
        ),
        {"ids": list(ticket_ids)},
    )
    runs_erased = int(getattr(result, "rowcount", 0) or 0)
    result = await session.execute(
        text(
            "UPDATE hd_triage_feedback SET note = NULL, ai_value = NULL, correct_value = NULL "
            "WHERE ticket_id = ANY(:ids) AND (note IS NOT NULL OR ai_value IS NOT NULL "
            "OR correct_value IS NOT NULL)"
        ),
        {"ids": list(ticket_ids)},
    )
    return runs_erased + int(getattr(result, "rowcount", 0) or 0)


def as_row(row: Row[Any] | RowMapping) -> dict[str, Any]:
    return dict(row._mapping) if isinstance(row, Row) else dict(row)
