"""AI Triage, Phase 2 (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C14-C25, BE-11..BE-21).

What a triage run does beyond Phase 1, inside the same transaction and under the same
ticket lock as the Phase 1 fields (`ai_triage._apply`):

- escalation (C15): CeDesk's floor plus the AI's reasons; supervisors told once per reason
  a day; a person's "clear" is kept (those reasons are not raised again by AI);
- spam (C16): only ever *suspected* by AI (D13 is still open: Suggest only). A person
  marks it spam (resolved silently, never deleted) or "Not spam" (put back exactly);
- missing information (C17) and sensitive data (C24): stored on the run, shown as a
  checklist and a warning. Values of sensitive data are never stored;
- the intent change line (C18).

And the person-facing actions: clear an escalation, mark spam / not spam, redact a
message, accuracy (C25), and the bulk Undo (BE-21) built on the action log's own Undo.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain import ai_triage_signals as sig
from cedesk.helpdesk.domain.ai_triage import Mode, Source
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import Status
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_triage as repo
from cedesk.helpdesk.repo import ai_triage_signals as sig_repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai_log, audit, scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound, ServiceError
from cedesk.helpdesk.service.members import require

log = logging.getLogger(__name__)

NOT_FOUND = "Ticket not found."
NOTIFY_EVERY = timedelta(days=1)  # per reason per ticket
EXAMPLE_CHARS = 160
ACCURACY_DAYS_MAX = 180
UNDO_MAX = 200
UNDO_WINDOW_MAX = timedelta(days=7)
REASON_LABEL = {
    "legal": "legal threat",
    "churn": "may leave",
    "chargeback": "chargeback",
    "safety": "safety",
    "press": "press or public",
    "repeated_failure": "repeated failure",
    "abuse": "abuse",
}


# Inside a triage run


def checklist(
    v: rules.Validated,
    cfg: rules.Settings,
    offer: rules.Offer,
    *,
    intent: str | None,
    fields: Mapping[str, Any],
    agent_text_since: str | None,
) -> list[sig.Missing]:
    """C17: the intent's required items not given yet, then the AI's own gaps."""
    return sig.missing_info(
        offer.required_info(intent),
        entity_kinds=[e.kind for e in v.entities],
        fields=fields,
        ai=v.signals.missing,
        agent_text_since=agent_text_since,
        min_ai_confidence=cfg.threshold("missing_info"),
    )


def sensitive(
    v: rules.Validated, cfg: rules.Settings, customer_messages: Sequence[tuple[str, str]]
) -> list[sig.Sensitive]:
    """C24: CeDesk's patterns over the customer's messages, then the AI's finds."""
    found = [
        sig.Sensitive(kind, message_id, 1.0, "pattern")
        for message_id, body in customer_messages
        for kind in dict.fromkeys(k for k, _, _ in sig.sensitive_spans(body))
    ]
    return sig.merge_sensitive(found, v.signals.sensitive, cfg.threshold("sensitive"))


def run_columns(
    v: rules.Validated,
    missing: Sequence[sig.Missing],
    found: Sequence[sig.Sensitive],
    examples_used: int,
) -> dict[str, Any]:
    """The Phase 2 columns of `hd_ai_triage` (kinds and ids only for sensitive data)."""
    s = v.signals
    esc = s.escalation
    return {
        "fields": {
            k: {"value": p.value, "confidence": p.confidence, "evidence": list(p.evidence)}
            for k, p in s.fields.items()
        }
        or None,
        "escalation": (
            {
                "reasons": list(esc.reasons),
                "confidence": esc.confidence,
                "evidence": list(esc.evidence),
            }
            if esc is not None
            else None
        ),
        "spam": (
            {"kind": s.spam.kind, "confidence": s.spam.confidence, "reason": s.spam.reason}
            if s.spam is not None
            else None
        ),
        "missing_info": [
            {"item": m.item, "why": m.why, "confidence": m.confidence, "source": m.source}
            for m in missing
        ]
        or None,
        "complexity": s.complexity[0] if s.complexity else None,
        "required_skills": [{"value": k, "confidence": c} for k, c in s.skills] or None,
        "sensitive": [
            {
                "kind": f.kind,
                "message_id": f.message_id,
                "confidence": f.confidence,
                "source": f.source,
            }
            for f in found
        ]
        or None,
        "examples_used": examples_used,
    }


def _cleared(set_by: Mapping[str, Any] | None) -> frozenset[str]:
    """Reasons a person cleared: AI does not raise them again on this ticket."""
    entry = (set_by or {}).get("escalation")
    if isinstance(entry, dict) and entry.get("src") == Source.person.value:
        raw = entry.get("cleared")
        return (
            frozenset(r for r in raw if isinstance(r, str))
            if isinstance(raw, list)
            else (frozenset(sig.ESCALATION_REASONS))
        )
    return frozenset()


def escalation_reasons(
    v: rules.Validated | None, cfg: rules.Settings, ticket: Mapping[Any, Any], newest_text: str
) -> dict[str, str]:
    """reason -> why: CeDesk's floor and, at the escalation threshold, the AI's reasons."""
    floor = sig.escalation_floor(
        sig.FloorFacts(
            reopen_count=int(ticket["reopen_count"] or 0),
            vip=bool(ticket["contact_vip"]),
            sentiment=ticket["sentiment"],
            emotion_intensity=(
                float(ticket["emotion_intensity"])
                if ticket["emotion_intensity"] is not None
                else None
            ),
            text=f"{ticket['subject'] or ''}\n{newest_text}",
        ),
        cfg.escalation_keywords,
    )
    found = dict(floor)
    esc = v.signals.escalation if v is not None else None
    if esc is not None and esc.reasons and esc.confidence >= cfg.threshold("escalation"):
        for reason in esc.reasons:
            found.setdefault(reason, f"AI, {round(esc.confidence * 100)}% sure")
    return found


async def escalate(
    s: AsyncSession,
    ws: UUID,
    ticket: Mapping[Any, Any],
    found: Mapping[str, str],
    cfg: rules.Settings,
    now: datetime,
    *,
    by: str = "AI Triage",
) -> dict[str, Any]:
    """Flag the ticket and tell supervisors (once per reason a day). Idempotent: a
    repeated run adds nothing and tells nobody again. `by`: AI Triage, or a rule."""
    cleared = _cleared(ticket["set_by"])
    have = set(ticket["escalation_reasons"] or ())
    new = [r for r in found if r not in have and r not in cleared]
    if not new:
        return {}
    notified_raw = ticket["escalation_notified"] or {}
    due: list[str] = []
    for reason in new:
        last = notified_raw.get(reason)
        try:
            recent = last is not None and now - datetime.fromisoformat(last) < NOTIFY_EVERY
        except (TypeError, ValueError):
            recent = False
        if not recent:
            due.append(reason)
    told: list[UUID] = []
    if due and cfg.escalation_notify:
        told = await sig_repo.supervisors_or_admins(s, ticket["team_id"])
        if told:
            labels = ", ".join(REASON_LABEL.get(r, r) for r in due)
            await message_repo.notify(
                s,
                workspace_id=ws,
                member_ids=told,
                ticket_id=ticket["id"],
                kind="escalation",
                body=f"Escalation on #{ticket['number']}: {labels}",
            )
    await sig_repo.set_escalation(
        s,
        ticket["id"],
        new,
        now,
        {r: now.isoformat() for r in due} if told else {},
    )
    why = "; ".join(f"{REASON_LABEL.get(r, r)} ({found[r]})" for r in new)
    await _line(s, ws, ticket["id"], f"Escalated by {by}: {why}")
    return {"reasons": new, "told": len(told)}


async def suspect_spam(
    s: AsyncSession, ticket: Mapping[Any, Any], v: rules.Validated, cfg: rules.Settings
) -> str | None:
    """C16: Suggest only. Never a VIP, never once a person said "Not spam"."""
    spam = v.signals.spam
    if spam is None or spam.confidence < cfg.threshold("spam"):
        return None
    if ticket["contact_vip"] or ticket["spam_state"] != "none":
        return None
    if rules.person_set(ticket["set_by"], "spam"):
        return None
    await sig_repo.set_spam(s, ticket["id"], state="suspected", kind=spam.kind, previous=None)
    return spam.kind


async def _line(s: AsyncSession, ws: UUID, ticket_id: UUID, body: str) -> None:
    await ticket_repo.insert_message(
        s,
        workspace_id=ws,
        ticket_id=ticket_id,
        kind="system",
        body=body[:500],
        author_member_id=None,
        author_name=None,
    )


async def intent_changed(
    s: AsyncSession,
    ws: UUID,
    ticket_id: UUID,
    before: str | None,
    after: str | None,
    labels: Mapping[str, str],
) -> bool:
    """C18: "Intent changed: refund → cancellation" on the timeline."""
    if before is None or after is None or before == after:
        return False
    await _line(
        s,
        ws,
        ticket_id,
        f"Intent changed: {labels.get(before, before)} → {labels.get(after, after)}",
    )
    return True


async def examples(s: AsyncSession, cfg: rules.Settings) -> list[dict[str, Any]]:
    """C25: up to 10 of the workspace's own corrections, card numbers removed, cut short."""
    if not cfg.learn_from_corrections:
        return []
    rows = sorted(
        await sig_repo.examples(s, rules.EXAMPLES_MAX * 3),
        key=lambda r: r["created_at"],
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for r in rows[: rules.EXAMPLES_MAX]:
        excerpt = sig.outbound(str(r["subject"] or ""))[:EXAMPLE_CHARS]
        out.append(
            {
                "field": r["field"],
                "excerpt": excerpt,
                "ai_value": r["ai_value"],
                "correct_value": r["correct_value"],
            }
        )
    return out


# Person-facing actions


async def _ticket_for_change(s: AsyncSession, caller: Caller, ticket_id: UUID) -> RowMapping:
    await scope.check(s, caller, ticket_id, edit=True)
    ticket = await repo.ticket(s, ticket_id, lock=True)
    if ticket is None:
        raise NotFound(NOT_FOUND)
    return ticket


async def clear_escalation(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> None:
    """A Supervisor, an Admin or someone who may assign others clears it. AI does not
    raise those reasons again on this ticket (a person's decision wins)."""
    if not (caller.can(Action.assign_others) or caller.role.value in ("supervisor", "admin")):
        raise Forbidden("Only a Supervisor, an Admin or someone who assigns tickets can do this.")
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        ticket = await _ticket_for_change(s, caller, ticket_id)
        reasons = list(ticket["escalation_reasons"] or ())
        if ticket["escalated_at"] is None:
            raise Conflict("This ticket is not escalated.")
        await sig_repo.clear_escalation(s, ticket_id)
        await repo.merge_set_by(
            s,
            ticket_id,
            {
                "escalation": {
                    "src": Source.person.value,
                    "at": now.isoformat(),
                    "by": str(caller.member_id),
                    "cleared": sorted(set(reasons) | _cleared(ticket["set_by"])),
                }
            },
        )
        await _line(s, caller.workspace_id, ticket_id, "Escalation cleared")
        await audit.record(
            s,
            caller,
            Area.ai,
            "ai_triage_escalation_cleared",
            "Escalation",
            target_id=ticket_id,
            detail={"reasons": reasons},
        )


async def mark_spam(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> None:
    """Spam: resolved silently (no CSAT, no email, no rules), hidden from the usual
    lists, never deleted. What it was is kept for "Not spam"."""
    require(caller, Action.reply)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        t = await sig_repo.spam_ticket(s, ticket_id, lock=True)
        if t is None or t["merged_into_id"] is not None:
            raise NotFound(NOT_FOUND)
        if t["spam_state"] == "confirmed":
            raise Conflict("This ticket is already marked as spam.")
        previous = {
            "status": t["status"],
            "team_id": str(t["team_id"]) if t["team_id"] else None,
            "assignee_id": str(t["assignee_id"]) if t["assignee_id"] else None,
        }
        await sig_repo.set_spam(
            s, ticket_id, state="confirmed", kind=t["spam_kind"], previous=previous
        )
        if t["status"] != Status.resolved.value:
            await sig_repo.resolve_silently(s, ticket_id, now)
        await repo.merge_set_by(
            s,
            ticket_id,
            {
                "spam": {
                    "src": Source.person.value,
                    "at": now.isoformat(),
                    "by": str(caller.member_id),
                }
            },
        )
        await _line(s, caller.workspace_id, ticket_id, "Marked as spam")
        await audit.record(
            s,
            caller,
            Area.ai,
            "ai_triage_spam_marked",
            "Spam",
            target_id=ticket_id,
            detail={"was": previous, "ai_kind": t["spam_kind"]},
        )


async def not_spam(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> None:
    """Back exactly as it was (status, team, assignee); AI never flags it again."""
    require(caller, Action.reply)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        t = await sig_repo.spam_ticket(s, ticket_id, lock=True)
        if t is None or t["merged_into_id"] is not None:
            raise NotFound(NOT_FOUND)
        if t["spam_state"] not in ("suspected", "confirmed"):
            raise Conflict("This ticket is not marked or suspected as spam.")
        previous = dict(t["spam_previous"] or {})
        if t["spam_state"] == "confirmed" and previous:
            await sig_repo.restore(s, ticket_id, previous)
        await sig_repo.set_spam(s, ticket_id, state="cleared", kind=None, previous=None)
        await repo.merge_set_by(
            s,
            ticket_id,
            {
                "spam": {
                    "src": Source.person.value,
                    "at": now.isoformat(),
                    "by": str(caller.member_id),
                }
            },
        )
        await _line(s, caller.workspace_id, ticket_id, "Not spam")
        await audit.record(
            s,
            caller,
            Area.ai,
            "ai_triage_spam_cleared",
            "Spam",
            target_id=ticket_id,
            detail={"restored": previous or None},
        )


async def redact_message(
    sm: Sessionmaker, caller: Caller, message_id: UUID, *, kind: str, exact: str | None
) -> int:
    """C24, on a person's request only: CeDesk's matches (or the exact text given)
    replaced by "[<kind> removed]"; stored translations of the message dropped. The value
    is never written to the audit log. The number of places replaced."""
    require(caller, Action.change_fields)
    if kind not in sig.SENSITIVE_KINDS:
        raise Invalid(f"`kind`: one of {', '.join(sig.SENSITIVE_KINDS)}.")
    async with workspace_session(sm, caller.workspace_id) as s:
        msg = await sig_repo.message(s, message_id, lock=True)
        if msg is None:
            raise NotFound("Message not found.")
        await scope.check(s, caller, msg["ticket_id"], edit=True)
        body = str(msg["body"] or "")
        if exact:
            exact = exact.strip()
            if len(exact) < 3 or exact not in body:
                raise Invalid("That text is not in the message.")
            spans = []
            start = body.find(exact)
            while start != -1:
                spans.append((kind, start, start + len(exact)))
                start = body.find(exact, start + len(exact))
        else:
            spans = [x for x in sig.sensitive_spans(body) if x[0] == kind]
        if not spans:
            raise Conflict("Nothing of that kind was found in the message.")
        await sig_repo.redact(s, message_id, sig.redacted(body, spans))
        await ai_repo.stale_drafts(s, msg["ticket_id"])  # a ready draft may repeat the value
        await _line(
            s,
            caller.workspace_id,
            msg["ticket_id"],
            f"Sensitive data removed from a message ({kind.replace('_', ' ')})",
        )
        await audit.record(
            s,
            caller,
            Area.ai,
            "ai_triage_redacted",
            "Message",
            target_id=msg["ticket_id"],
            detail={"message_id": str(message_id), "kind": kind, "places": len(spans)},
        )
        return len(spans)


async def accuracy(sm: Sessionmaker, caller: Caller, days: int) -> dict[str, Any]:
    """C25: per field, how often people accepted, rejected, corrected or changed AI's
    value soon after. Reporting right (`reports`) or AI settings."""
    if not (caller.can(Action.reports) or caller.can(Action.manage_ai)):
        raise Forbidden("Reports are for Supervisors and Admins.")
    days = max(1, min(days, ACCURACY_DAYS_MAX))
    since = datetime.now(UTC) - timedelta(days=days)
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await sig_repo.accuracy(s, since)
        applied = await sig_repo.runs_applied(s, since)
    fields = []
    for r in rows:
        judged = (
            int(r["accepted"]) + int(r["rejected"]) + int(r["corrected"]) + int(r["edited_after"])
        )
        fields.append(
            {
                "field": r["field"],
                "accepted": int(r["accepted"]),
                "rejected": int(r["rejected"]),
                "corrected": int(r["corrected"]),
                "edited_after": int(r["edited_after"]),
                "accuracy": round(int(r["accepted"]) / judged, 3) if judged else None,
            }
        )
    return {"days": days, "runs_applied": applied, "fields": fields}


@dataclass(frozen=True)
class BulkUndo:
    found: list[dict[str, Any]]
    undone: list[str]
    skipped: list[dict[str, str]]
    confirmed: bool


async def undo_bulk(
    sm: Sessionmaker,
    caller: Caller,
    *,
    since: datetime,
    until: datetime,
    kinds: Sequence[str],
    team_id: UUID | None,
    confirm: bool,
) -> BulkUndo:
    """BE-21: AI Triage's actions in a window, undone one by one with the action log's
    own Undo (its checks included: an item a person changed since is skipped, with the
    reason). Without `confirm`: only the preview."""
    if not (caller.can(Action.manage_ai) or caller.can(Action.bulk_edit)):
        raise Forbidden("Bulk Undo is for Admins and people with bulk edit.")
    if until <= since or until - since > UNDO_WINDOW_MAX:
        raise Invalid("Choose a window of at most 7 days.")
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await sig_repo.undo_candidates(
            s, since=since, until=until, kinds=kinds, team_id=team_id, limit=UNDO_MAX
        )
        visible: list[RowMapping] = []
        for r in rows:
            try:
                await scope.check(s, caller, r["ticket_id"], edit=True)
            except ServiceError:
                continue  # a ticket this person may not change is left alone, unseen
            visible.append(r)
    found = [
        {
            "action_id": str(r["id"]),
            "kind": r["kind"],
            "ticket_id": str(r["ticket_id"]),
            "number": r["number"],
            "at": r["created_at"].isoformat(),
        }
        for r in visible
    ]
    if not confirm:
        return BulkUndo(found, [], [], False)
    undone: list[str] = []
    skipped: list[dict[str, str]] = []
    for r in visible:
        try:
            await ai_log.undo(sm, caller, r["id"])
            undone.append(str(r["id"]))
        except ServiceError as exc:
            skipped.append({"action_id": str(r["id"]), "reason": exc.message})
    async with workspace_session(sm, caller.workspace_id) as s:
        await audit.record(
            s,
            caller,
            Area.ai,
            "ai_triage_undo_bulk",
            "AI Triage",
            detail={
                "since": since.isoformat(),
                "until": until.isoformat(),
                "kinds": list(kinds),
                "team_id": str(team_id) if team_id else None,
                "undone": len(undone),
                "skipped": len(skipped),
            },
        )
    return BulkUndo(found, undone, skipped, True)


def mode_runs_signals(mode: Mode) -> bool:
    return mode in (Mode.suggest, Mode.automatic)
