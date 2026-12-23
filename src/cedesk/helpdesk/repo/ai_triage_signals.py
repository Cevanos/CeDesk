"""SQL for AI Triage Phase 2 (escalation, spam, examples, accuracy, bulk undo)."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.ai_log import SIMILAR_LOOKUP


async def set_escalation(
    session: AsyncSession, ticket_id: UUID, reasons: Sequence[str], at: datetime,
    notified: Mapping[str, str],
) -> None:  # fmt: skip
    """The ticket's escalation: the first time kept, the reasons added to."""
    await session.execute(
        text(
            "UPDATE hd_ticket SET escalated_at = COALESCE(escalated_at, :at), "
            "escalation_reasons = ARRAY(SELECT DISTINCT unnest(escalation_reasons || "
            "CAST(:reasons AS text[])) ORDER BY 1), "
            "escalation_notified = escalation_notified || CAST(:notified AS jsonb) "
            "WHERE id = :id"
        ),
        {"id": ticket_id, "reasons": list(reasons), "at": at, "notified": json.dumps(notified)},
    )


async def clear_escalation(session: AsyncSession, ticket_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_ticket SET escalated_at = NULL, escalation_reasons = '{}' WHERE id = :id"),
        {"id": ticket_id},
    )


async def set_spam(
    session: AsyncSession, ticket_id: UUID, *, state: str, kind: str | None,
    previous: Mapping[str, Any] | None,
) -> None:  # fmt: skip
    await session.execute(
        text(
            "UPDATE hd_ticket SET spam_state = :state, spam_kind = :kind, "
            "spam_previous = CAST(:previous AS jsonb) WHERE id = :id"
        ),
        {"id": ticket_id, "state": state, "kind": kind,
         "previous": json.dumps(previous) if previous is not None else None},
    )  # fmt: skip


async def spam_ticket(session: AsyncSession, ticket_id: UUID, *, lock: bool) -> RowMapping | None:
    result = await session.execute(
        text(
            "SELECT t.id, t.status, t.team_id, t.assignee_id, t.spam_state, t.spam_kind, "  # noqa: S608
            "t.spam_previous, t.merged_into_id, t.resolved_at, "
            "(SELECT c.vip FROM hd_contact c WHERE c.id = t.contact_id) AS contact_vip "
            "FROM hd_ticket t WHERE t.id = :id" + (" FOR UPDATE OF t" if lock else "")
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def resolve_silently(session: AsyncSession, ticket_id: UUID, at: datetime) -> None:
    """Spam: resolved without the resolve side effects (no CSAT, no email, no rules, no
    SLA alert: the alert worker skips resolved tickets)."""
    await session.execute(
        text(
            "UPDATE hd_ticket SET status = 'resolved', resolved_at = COALESCE(resolved_at, :at), "
            "updated_at = now() WHERE id = :id"
        ),
        {"id": ticket_id, "at": at},
    )


async def restore(session: AsyncSession, ticket_id: UUID, previous: Mapping[str, Any]) -> None:
    """ "Not spam": the status, team and assignee it had before, exactly."""
    await session.execute(
        text(
            "UPDATE hd_ticket SET status = :status, team_id = :team, assignee_id = :assignee, "
            "resolved_at = CASE WHEN :status = 'resolved' THEN resolved_at END, "
            "updated_at = now() WHERE id = :id"
        ),
        {
            "id": ticket_id,
            "status": previous.get("status") or "open",
            "team": previous.get("team_id"),
            "assignee": previous.get("assignee_id"),
        },
    )


async def supervisors_or_admins(session: AsyncSession, team_id: UUID | None) -> list[UUID]:
    """Who hears about an escalation: the team's Supervisors, else the Admins."""
    if team_id is not None:
        result = await session.execute(
            text(
                "SELECT m.id FROM hd_team_member tm JOIN member m ON m.id = tm.member_id "
                "WHERE tm.team_id = :team AND m.is_active AND m.role = 'supervisor'"
            ),
            {"team": team_id},
        )
        found = [r[0] for r in result.all()]
        if found:
            return found
    result = await session.execute(
        text("SELECT id FROM member WHERE is_active AND role = 'admin' ORDER BY created_at")
    )
    return [r[0] for r in result.all()]


async def member_skills(session: AsyncSession, member_id: UUID) -> list[str]:
    result = await session.execute(
        text("SELECT skills FROM hd_agent_state WHERE member_id = :id"), {"id": member_id}
    )
    row = result.first()
    return [str(s).lower() for s in (row[0] or [])] if row is not None else []


async def workspace_skills(session: AsyncSession, limit: int) -> list[str]:
    """Skills the workspace's agents have (offered to the AI; never names of agents)."""
    result = await session.execute(
        text(
            "SELECT DISTINCT lower(s) FROM hd_agent_state a JOIN member m ON m.id = a.member_id, "
            "unnest(a.skills) AS s WHERE m.is_active ORDER BY 1 LIMIT :limit"
        ),
        {"limit": limit},
    )
    return [str(r[0]) for r in result.all()]


async def type_fields(session: AsyncSession, type_id: UUID) -> list[dict[str, Any]]:
    result = await session.execute(
        text("SELECT fields FROM hd_ticket_type WHERE id = :id"), {"id": type_id}
    )
    row = result.first()
    return list(row[0] or []) if row is not None else []


async def examples(session: AsyncSession, limit: int) -> Sequence[RowMapping]:
    """C25: corrections (a person's corrected value, or a change soon after), one per
    ticket and field, for the request's `examples`. The caller keeps the newest."""
    result = await session.execute(
        text(
            "SELECT DISTINCT ON (f.ticket_id, f.field) f.field, f.ai_value, f.correct_value, "
            "t.subject, f.created_at FROM hd_triage_feedback f "
            "JOIN hd_ticket t ON t.id = f.ticket_id "
            "WHERE f.verdict IN ('corrected', 'edited_after') AND f.correct_value IS NOT NULL "
            "AND t.merged_into_id IS NULL AND t.subject <> '(erased)' "
            "ORDER BY f.ticket_id, f.field, f.created_at DESC LIMIT :limit"
        ),
        {"limit": limit},
    )
    return result.mappings().all()


async def accuracy(session: AsyncSession, since: datetime) -> Sequence[RowMapping]:
    """Per field: AI values people confirmed, corrected, or changed soon after."""
    result = await session.execute(
        text(
            "SELECT field, "
            "count(*) FILTER (WHERE verdict = 'accepted') AS accepted, "
            "count(*) FILTER (WHERE verdict = 'rejected') AS rejected, "
            "count(*) FILTER (WHERE verdict = 'corrected') AS corrected, "
            "count(*) FILTER (WHERE verdict = 'edited_after') AS edited_after "
            "FROM hd_triage_feedback WHERE created_at >= :since GROUP BY field ORDER BY field"
        ),
        {"since": since},
    )
    return result.mappings().all()


async def runs_applied(session: AsyncSession, since: datetime) -> int:
    result = await session.execute(
        text("SELECT count(*) FROM hd_ai_triage WHERE status = 'applied' AND created_at >= :since"),
        {"since": since},
    )
    return int(result.scalar_one())


async def latest_run_signals(session: AsyncSession, ticket_id: UUID) -> RowMapping | None:
    """The newest run with an answer: the checklist, sensitive data and skills."""
    result = await session.execute(
        text(
            "SELECT id, missing_info, sensitive, required_skills, fields, escalation, spam, "
            "complexity, applied_at, created_at FROM hd_ai_triage "
            "WHERE ticket_id = :id AND status IN ('applied', 'stored_only') "
            "ORDER BY seq DESC LIMIT 1"
        ),
        {"id": ticket_id},
    )
    return result.mappings().first()


async def undo_candidates(
    session: AsyncSession, *, since: datetime, until: datetime, kinds: Sequence[str],
    team_id: UUID | None, limit: int,
) -> Sequence[RowMapping]:  # fmt: skip
    """BE-21: AI Triage actions carried out in the window and not undone yet."""
    result = await session.execute(
        text(
            "SELECT a.id, a.kind, a.ticket_id, a.created_at, t.number, t.subject "
            "FROM hd_ai_action a JOIN hd_ticket t ON t.id = a.ticket_id "
            "WHERE a.feature = 'triage' AND a.state = 'done' AND a.kind <> :lookup "
            "AND a.created_at >= :since AND a.created_at < :until "
            "AND (cardinality(CAST(:kinds AS text[])) = 0 OR a.kind = ANY(:kinds)) "
            "AND (CAST(:team AS uuid) IS NULL OR t.team_id = :team) "
            "ORDER BY a.created_at DESC LIMIT :limit"
        ),
        {
            "since": since,
            "until": until,
            "kinds": list(kinds),
            "team": team_id,
            "limit": limit,
            "lookup": SIMILAR_LOOKUP,
        },
    )
    return result.mappings().all()


async def message(session: AsyncSession, message_id: UUID, *, lock: bool) -> RowMapping | None:
    result = await session.execute(
        text(
            "SELECT id, ticket_id, kind, body FROM hd_message WHERE id = :id"  # noqa: S608
            + (" FOR UPDATE" if lock else "")
        ),
        {"id": message_id},
    )
    return result.mappings().first()


async def redact(session: AsyncSession, message_id: UUID, body: str) -> None:
    """The message's new text; its stored translations go (they hold the old words)."""
    await session.execute(
        text("UPDATE hd_message SET body = :body WHERE id = :id"),
        {"id": message_id, "body": body},
    )
    await session.execute(
        text("DELETE FROM hd_message_translation WHERE message_id = :id"), {"id": message_id}
    )


async def notified(session: AsyncSession, ticket_id: UUID) -> dict[str, str]:
    result = await session.execute(
        text("SELECT escalation_notified FROM hd_ticket WHERE id = :id"), {"id": ticket_id}
    )
    row = result.first()
    return dict(row[0] or {}) if row is not None else {}


async def mark_notified(session: AsyncSession, ticket_id: UUID, key: str, at: datetime) -> None:
    await session.execute(
        text(
            "UPDATE hd_ticket SET escalation_notified = escalation_notified || "
            "jsonb_build_object(CAST(:key AS text), CAST(:at AS text)) WHERE id = :id"
        ),
        {"id": ticket_id, "key": key, "at": at.isoformat()},
    )


async def ask_for(session: AsyncSession, ticket_id: UUID) -> list[str]:
    """The items of the checklist on the ticket's latest applied triage run (C17)."""
    result = await session.execute(
        text(
            "SELECT r.missing_info FROM hd_ticket t JOIN hd_ai_triage r ON r.id = t.ai_triage_id "
            "WHERE t.id = :id AND r.status = 'applied'"
        ),
        {"id": ticket_id},
    )
    row = result.first()
    items = row[0] if row is not None and isinstance(row[0], list) else []
    return [str(i["item"]) for i in items if isinstance(i, dict) and i.get("item")][:5]


async def ai_skill(session: AsyncSession, ticket_id: UUID, at: float) -> str | None:
    """The skill AI Triage is surest of (at least `at`) on the latest applied run."""
    result = await session.execute(
        text(
            "SELECT r.required_skills FROM hd_ticket t "
            "JOIN hd_ai_triage r ON r.id = t.ai_triage_id "
            "WHERE t.id = :id AND r.status = 'applied'"
        ),
        {"id": ticket_id},
    )
    row = result.first()
    skills = row[0] if row is not None and isinstance(row[0], list) else []
    best = sorted(
        (s for s in skills if isinstance(s, dict) and float(s.get("confidence") or 0) >= at),
        key=lambda s: -float(s["confidence"]),
    )
    return str(best[0]["value"]) if best else None


async def language_skills(session: AsyncSession) -> dict[str, str] | None:
    """The workspace's map, None when it never set one (the built-in default applies)."""
    result = await session.execute(text("SELECT language_skills FROM hd_triage_settings"))
    row = result.first()
    return dict(row[0]) if row is not None and isinstance(row[0], dict) else None
