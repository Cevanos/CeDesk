"""AI Triage, Phase 1 (plan sections 4-10). Rules in domain/ai_triage.py, SQL in
repo/ai_triage.py; jobs are queued by service/ai_triage_queue.py.

- `handle_job` (the worker's `triage_ticket` job): builds the request (customer words as
  data, closed lists of intents, topics, types, teams and tags; no agent names or notes),
  makes **one** Cevanos call with the job's Idempotency-Key (the same on every retry, so a
  retry is never charged twice), checks the answer field by field, then applies it:
  1. under the ticket's row lock: a newer customer message since the request makes the run
     `stale` (stored, not applied, one more run queued); a merged ticket `skipped_gone`;
  2. Observe: the run is stored, nothing on the ticket changes but its triage state;
  3. Suggest / Automatic: the AI data columns are written (intent, urgency, sentiment,
     emotion; topic and language unless a person set them); "AI Triage finished" rules
     run (Automatic, or Suggest when the Admin allows it), never on a person's field;
     the ticket is routed again if a rule moved its team (not when a person chose the
     assignee), its SLA refreshed, the change published;
  4. then priority, type, team and tags go through AI autonomy as proposals, each capped by
     the mode, the confidence and the precedence rules (person > rule > AI; lowering
     priority is never automatic).
  A failure leaves keyword triage, rules and routing exactly as they are (fallback).
- `retriage`: a person asks for a new run (1 a minute per ticket).
- `ticket_triage`: the card: latest run, history, proposals, feedback.
- `feedback`: accept / reject / correct one field; accepting an action proposal approves
  it through autonomy (logged, undoable), otherwise a person's change is made as them.
- settings and intents: `get_settings` / `save_settings`, `intents` / `create_intent` /
  `change_intent` / `delete_intent` (a used intent is made inactive, never deleted).
"""

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos, CevanosError
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_drafts as draft_rules
from cedesk.helpdesk.domain import ai_runtime as runtime
from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain import ai_triage_assist as assist
from cedesk.helpdesk.domain import ai_triage_signals as sig
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain import triage as keyword_rules
from cedesk.helpdesk.domain.ai_features import AiState, Feature
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.ai_triage import Mode, Source, Trigger
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import LANGUAGE, Priority, Sentiment
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_triage as repo
from cedesk.helpdesk.repo import ai_triage_signals as sig_repo
from cedesk.helpdesk.repo import articles as article_repo
from cedesk.helpdesk.repo import macros as macro_repo
from cedesk.helpdesk.repo import stream as stream_repo
from cedesk.helpdesk.service import ai_autonomy, ai_gate, ai_jobs, audit, automation, scope
from cedesk.helpdesk.service import ai_triage_assist as triage_assist
from cedesk.helpdesk.service import ai_triage_signals as signals
from cedesk.helpdesk.service import tickets as ticket_service
from cedesk.helpdesk.service import triage as keyword_triage
from cedesk.helpdesk.service.ai_provider import OwnKeys
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import (
    Conflict,
    Invalid,
    NotFound,
    ServiceError,
    TooManyAttempts,
)
from cedesk.helpdesk.service.members import require
from cedesk.settings import get_settings

logger = logging.getLogger("cedesk.ai")

HISTORY_DAYS = 90
TRIAGED_TRANSLATE = "translate_triaged"  # ai_cross_language.TRIAGED_KIND
RUNS_SHOWN = 10
KEEP_LATEST_RUNS = 20
NOT_FOUND = "Ticket not found."
NO_RUN = "This ticket has no AI Triage result to give feedback on."
TOO_SOON = "AI Triage ran for this ticket less than a minute ago. Try again in a minute."
WAITING = "AI Triage is already on its way for this ticket."
TRIAGE_OFF = "AI Triage is off. An Admin turns it on in Settings, AI, Triage."
INTENTS_FULL = f"A workspace has at most {rules.INTENTS_MAX} intents."
KEY_TAKEN = "Another intent already uses that key."
NOT_CONNECTED = (
    "Connect Cevanos or add your own AI key first (Settings, AI, Triage): without one, AI "
    "Triage stays off."
)


def automatic_allowed() -> bool:
    """Automatic is off on every server until the release gates are met (plan 15.6)."""
    return bool(getattr(get_settings(), "ai_triage_automatic", False))


# The job


@dataclass
class _Gathered:
    body: dict[str, Any]
    offer: rules.Offer
    source_text: str
    input_message_id: UUID | None
    newest_text: str
    trigger: Trigger
    requested_by: UUID | None
    previous: dict[str, Any] | None = None
    customer_messages: list[tuple[str, str]] = field(default_factory=list)  # (id, text)
    agent_text_since: str | None = None  # what agents wrote after the customer's last
    examples_used: int = 0
    backfill_id: UUID | None = None  # C33: an observe-only run of a backfill


def _author(kind: str) -> str:
    return "customer" if kind == "customer" else "agent"


async def _offered_fields(
    s: AsyncSession, ticket: Mapping[Any, Any] | None
) -> list[sig.OfferedField]:
    """C14: the ticket type's fields an Admin let AI fill, still empty on this ticket."""
    if ticket is None or ticket["type_id"] is None:
        return []
    values = dict(ticket["fields"] or {})
    return [
        sig.OfferedField(
            str(f["key"]),
            str(f["label"]),
            str(f["kind"]),
            tuple(str(o) for o in f.get("options") or ()),
        )
        for f in await sig_repo.type_fields(s, ticket["type_id"])
        if isinstance(f, dict) and f.get("ai_fill") and values.get(f.get("key")) in (None, "", [])
    ][: sig.FIELDS_OFFERED_MAX]


async def _offer(
    s: AsyncSession, now: datetime, ticket: Mapping[Any, Any] | None = None, *,
    wanted: frozenset[str] = frozenset(), query: str | None = None,
) -> rules.Offer:  # fmt: skip
    cfg = await keyword_triage.config(s)
    macros: list[assist.OfferedMacro] = []
    articles: list[assist.OfferedArticle] = []
    if wanted & {"next_action", "macro_suggestions"}:  # C28/C30: every macro is shared
        macros = assist.offered_macros(await macro_repo.list_macros(s))
    if "article_suggestions" in wanted and query:  # C31: the draft-ahead search, reused
        words = draft_rules.candidate_query(query)
        if words is not None:
            articles = assist.offered_articles(await article_repo.search(
                s, words, status="published", category_id=None,
                limit=assist.ARTICLES_OFFERED_MAX,
            ))  # fmt: skip
    categories = [*cfg.keywords, keyword_rules.GENERAL]
    intents = [
        rules.Intent(
            str(r["key"]),
            str(r["label"]),
            str(r["description"] or ""),
            r["category"],
            tuple(r["required_info"] or ()),
        )
        for r in await repo.intents(s, active_only=True)
    ][: rules.INTENTS_MAX]
    return rules.Offer(
        intents=intents,
        categories=list(dict.fromkeys(categories)),
        types={str(r["id"]): str(r["name"]) for r in await repo.types(s, rules.TYPES_MAX)},
        teams={str(r["id"]): str(r["name"]) for r in await repo.teams(s, rules.TEAMS_MAX)},
        tags=await repo.tags_in_use(s, now - timedelta(days=HISTORY_DAYS), rules.TAGS_OFFERED_MAX),
        fields=await _offered_fields(s, ticket),
        skills=await sig_repo.workspace_skills(s, sig.SKILLS_OFFERED_MAX),
        macros=macros,
        articles=articles,
    )


def _previous(row: Mapping[Any, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = {k: row[k] for k in _COMPARED}
    out["confidences"] = dict(row["confidences"] or {})  # C18: anti-flapping
    if row["complexity"] is not None:
        out["confidences"].setdefault("complexity", None)
    return out


_COMPARED = ("intent", "category", "urgency", "sentiment", "emotion", "language", "type_id",
             "suggested_team_id", "no_reply_needed", "complexity")  # fmt: skip


async def _gather(
    s: AsyncSession, ticket: RowMapping, cfg: rules.Settings, payload: Mapping[str, Any],
    now: datetime,
) -> _Gathered | None:  # fmt: skip
    ticket_id = ticket["id"]
    rows = list(await repo.messages(s, ticket_id, rules.MESSAGES_MAX))
    first = await repo.first_customer_message(s, ticket_id)
    if first is not None and all(r["id"] != first["id"] for r in rows):
        rows = [first, *rows[-(rules.MESSAGES_MAX - 1) :]]
    customer_rows = [r for r in rows if r["kind"] == "customer"]
    if not customer_rows:
        return None  # nothing the customer wrote: nothing to triage
    messages = [
        rules.Message(str(r["id"]), _author(str(r["kind"])), r["created_at"], str(r["body"] or ""))
        for r in rows
    ]
    newest_customer = str(customer_rows[-1]["body"] or "")
    offer = await _offer(
        s, now, ticket, wanted=frozenset(rules.want(cfg)),
        query=f"{ticket['subject'] or ''} {newest_customer}".strip() or None,
    )  # fmt: skip
    last_customer = max(i for i, r in enumerate(rows) if r["kind"] == "customer")
    agent_since = "\n".join(
        str(r["body"] or "") for r in rows[last_customer + 1 :] if r["kind"] == "agent"
    )
    examples = await signals.examples(s, cfg)
    customer: dict[str, Any] | None = None
    if cfg.send_history and ticket["contact_id"] is not None:
        facts = await repo.customer_facts(
            s, ticket["contact_id"], ticket_id, now - timedelta(days=HISTORY_DAYS)
        )
        if facts is not None:
            since = facts["customer_since"]
            customer = {
                "vip": bool(facts["vip"]),
                "tickets_90d": int(facts["tickets_90d"]),
                "open_tickets": int(facts["open_tickets"]),
                "csat_avg": round(float(facts["csat_avg"]), 2) if facts["csat_avg"] else None,
                "customer_since_days": (
                    (now.date() - (since.date() if isinstance(since, datetime) else since)).days
                    if since is not None
                    else None
                ),
                "last_intents": [str(x) for x in facts["last_intents"] or []],
            }
    previous_row = await repo.previous_stored(s, ticket_id)
    try:
        trigger = Trigger(str(payload.get("trigger") or "created"))
    except ValueError:
        trigger = Trigger.created
    body = rules.request_body(
        ticket_ref=str(ticket_id),
        channel=str(ticket["channel"]),
        subject=str(ticket["subject"] or ""),
        created_at=ticket["created_at"],
        trigger=trigger,
        status=str(ticket["status"]),
        current={
            "topic": ticket["topic"],
            "sentiment": ticket["sentiment"],
            "language": ticket["language"],
            "priority": ticket["priority"],
            "type_id": str(ticket["type_id"]) if ticket["type_id"] else None,
            "team_id": str(ticket["team_id"]) if ticket["team_id"] else None,
            "tags": list(ticket["tags"] or []),
            "agent_replied": ticket["first_reply_at"] is not None,
            "reopen_count": int(ticket["reopen_count"] or 0),
        },
        messages=messages,
        offer=offer,
        settings=cfg,
        customer=customer,
        previous=(
            {"intent": previous_row["intent"], "sentiment": previous_row["sentiment"]}
            if previous_row is not None
            else None
        ),
        examples=examples,
    )
    requested = payload.get("requested_by")
    return _Gathered(
        body=body,
        offer=offer,
        source_text=rules.customer_text(messages, str(ticket["subject"] or "")),
        input_message_id=customer_rows[-1]["id"],
        newest_text=str(customer_rows[-1]["body"] or ""),
        trigger=trigger,
        requested_by=UUID(str(requested)) if requested else None,
        previous=_previous(previous_row),
        customer_messages=[(str(r["id"]), str(r["body"] or "")) for r in customer_rows],
        agent_text_since=agent_since or None,
        examples_used=len(examples),
        backfill_id=(
            UUID(str(payload["backfill_id"]))
            if trigger is Trigger.backfill and payload.get("backfill_id")
            else None
        ),
    )


def _run_values(
    v: rules.Validated, g: _Gathered, *, seq: int, status: str, mode: Mode, job: ai_jobs.Job,
    store_summary: bool, resolvable_at: float = assist.RESOLVABLE_MIN,
) -> dict[str, Any]:  # fmt: skip
    p = v.values

    def val(name: str) -> str | None:
        return p[name].value if name in p else None

    confidences = {k: round(x.confidence, 4) for k, x in p.items()}
    if v.tags:
        confidences["tags"] = round(min(t.confidence for t in v.tags), 4)
    reasons = {k: x.reason for k, x in p.items() if x.reason}
    evidence = {k: list(x.evidence) for k, x in p.items() if x.evidence}
    no_reply = val("no_reply_needed")
    return {
        "ticket_id": job.target_id,
        "seq": seq,
        "trigger": g.trigger.value,
        "status": status,
        "mode": mode.value if mode is not Mode.off else Mode.observe.value,
        "job_id": job.id,
        "ai_action_id": job.action_id,
        "input_message_id": g.input_message_id,
        "input_hash": rules.input_hash(g.body),
        "contract_version": rules.CONTRACT_VERSION,
        "intent": val("intent"),
        "category": val("category"),
        "urgency": val("urgency"),
        "sentiment": val("sentiment"),
        "emotion": val("emotion"),
        "emotion_intensity": v.emotion_intensity,
        "language": val("language"),
        "type_id": UUID(p["type"].value) if "type" in p else None,
        "suggested_team_id": UUID(p["team"].value) if "team" in p else None,
        "tags": [{"value": t.value, "confidence": t.confidence, "reason": t.reason} for t in v.tags]
        or None,
        "summary": val("summary") if store_summary else None,
        "entities": [
            {"kind": e.kind, "value": e.value, "confidence": e.confidence} for e in v.entities
        ]
        or None,
        "no_reply_needed": None if no_reply is None else no_reply == "true",
        "no_reply_kind": v.no_reply_kind,
        "history_signals": v.history_signals,
        "confidences": confidences,
        "reasons": reasons,
        "evidence": evidence,
        "dropped": v.dropped,
        "requested_by": g.requested_by,
        # Phase 3 (contract v1.2)
        "next_action": a.next_action.stored() if (a := v.assist).next_action else None,
        "macro_suggestions": [p.stored() for p in a.macros] or None,
        "article_suggestions": [p.stored() for p in a.articles] or None,
        "ai_resolvable": a.resolvable.stored(resolvable_at) if a.resolvable else None,
        "backfill_id": g.backfill_id,
    }


def _stored_view(values: Mapping[str, Any]) -> dict[str, Any]:
    return {k: (str(values[k]) if isinstance(values[k], UUID) else values[k]) for k in _COMPARED}


async def _publish(s: AsyncSession, ticket_id: UUID) -> None:
    """Open ticket screens fetch the ticket again (ids only on the stream)."""
    await stream_repo.publish_for_ticket(
        s,
        ticket_id,
        agent=("ticket.updated", {"ticket_id": str(ticket_id), "changes": ["triage"]}),
    )


async def _record(
    sm: Sessionmaker, job: ai_jobs.Job, g: _Gathered | None, *, status: str, error: str,
    mode: Mode,
) -> None:  # fmt: skip
    """A run that got no usable answer (failed, out of credits, invalid)."""
    if job.target_id is None:
        return
    async with workspace_session(sm, job.workspace_id) as s:
        ticket = await repo.ticket(s, job.target_id, lock=True)
        if ticket is None:
            return
        values: dict[str, Any] = {
            "ticket_id": job.target_id,
            "seq": await repo.next_seq(s, job.target_id),
            "trigger": g.trigger.value if g else Trigger.created.value,
            "status": status,
            "mode": mode.value if mode is not Mode.off else Mode.observe.value,
            "job_id": job.id,
            "ai_action_id": job.action_id,
            "input_message_id": g.input_message_id if g else None,
            "input_hash": rules.input_hash(g.body) if g else None,
            "contract_version": rules.CONTRACT_VERSION,
            "error": runtime.short(error),
            "requested_by": g.requested_by if g else None,
        }
        if g is not None and g.backfill_id is not None:
            values["backfill_id"] = g.backfill_id
        await repo.insert_run(s, job.workspace_id, values)
        if g is not None and g.trigger is Trigger.backfill:
            return  # C33: observe-only, the ticket is left as it is
        await repo.set_state(s, job.target_id, "failed")
        cfg = rules.parse_settings(await repo.settings(s))
        await _floor_only(s, job.workspace_id, ticket, g, cfg, mode)
        await _publish(s, job.target_id)


async def handle_job(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """The worker's `triage_ticket` job. None: nothing to triage (no Cevanos call)."""
    if job.target_id is None:
        return None
    now = datetime.now(UTC)
    async with workspace_session(sm, job.workspace_id) as s:
        payload = await repo.job_payload(s, job.id)
        backfill = payload.get("trigger") == Trigger.backfill.value
        cfg = rules.parse_settings(await repo.settings(s))
        ticket = await repo.ticket(s, job.target_id)
        if ticket is None:
            return None
        if cfg.mode is Mode.off:
            if not backfill:
                await repo.set_state(s, job.target_id, "none")
            return None
        if ticket["merged_into_id"] is not None:
            await repo.insert_run(s, job.workspace_id, {
                "ticket_id": job.target_id, "seq": await repo.next_seq(s, job.target_id),
                "trigger": str(payload.get("trigger") or "created"), "status": "skipped_gone",
                "mode": rules.effective_mode(cfg.mode, automatic_allowed()).value,
                "job_id": job.id, "ai_action_id": job.action_id,
            })  # fmt: skip
            if not backfill:
                await repo.set_state(s, job.target_id, "none")
            return None
        g = await _gather(s, ticket, cfg, payload, now)
        if g is None:
            if not backfill:
                await repo.set_state(s, job.target_id, "none")
            return None
    # C33: a backfill only ever observes, whatever the workspace's mode.
    mode = Mode.observe if backfill else rules.effective_mode(cfg.mode, automatic_allowed())
    started = time.monotonic()
    try:
        raw = await job.api.triage_ticket(g.body, key=job.key)
    except CevanosError as exc:
        last_try = exc.permanent or job.attempt + 1 >= runtime.MAX_ATTEMPTS
        if exc.status == 402:
            await _record(sm, job, g, status="skipped_credits", error=str(exc), mode=mode)
        elif last_try and exc.status != 402:
            await _record(sm, job, g, status="failed", error=str(exc), mode=mode)
        raise
    latency = int((time.monotonic() - started) * 1000)
    data = raw.get("data") if isinstance(raw, dict) else None
    validated = rules.validate(
        data, g.offer, rules.want(cfg), source_text=g.source_text,
        message_ids=[m for m, _ in g.customer_messages],
    )  # fmt: skip
    meta = runtime.meta_of(raw)
    await _apply(
        sm,
        job,
        g,
        cfg,
        mode,
        validated,
        latency=latency,
        credits=float(meta.credits_used) if meta.credits_used is not None else None,
    )
    return raw  # fmt: skip


def _now_ticket(ticket: Mapping[Any, Any]) -> rules.TicketNow:
    return rules.TicketNow(
        status=str(ticket["status"]),
        priority=str(ticket["priority"]),
        team_id=str(ticket["team_id"]) if ticket["team_id"] else None,
        type_id=str(ticket["type_id"]) if ticket["type_id"] else None,
        assignee_id=str(ticket["assignee_id"]) if ticket["assignee_id"] else None,
        tags=tuple(ticket["tags"] or ()),
        topic=ticket["topic"],
        sentiment=ticket["sentiment"],
        language=ticket["language"],
        set_by=dict(ticket["set_by"] or {}),
        agent_replied=ticket["first_reply_at"] is not None,
        fields=dict(ticket["fields"] or {}),
    )


async def _apply(
    sm: Sessionmaker,
    job: ai_jobs.Job,
    g: _Gathered,
    cfg: rules.Settings,
    mode: Mode,
    v: rules.Validated,
    *,
    latency: int,
    credits: float | None,
) -> None:
    assert job.target_id is not None
    ticket_id = job.target_id
    ws = job.workspace_id
    now = datetime.now(UTC)
    # C13: CeDesk's own floor. "Thanks, but my refund is still missing" needs a reply.
    nr = v.values.get("no_reply_needed")
    if nr is not None and nr.value == "true":
        why = rules.no_reply_check(g.newest_text)
        if why is not None:
            v.values["no_reply_needed"] = rules.Prediction(
                "false", nr.confidence, f"CeDesk check: {why}", nr.evidence
            )
            v.no_reply_kind = None
    plan: rules.Plan | None = None
    p2: dict[str, Any] = {}
    run_id: UUID | None = None
    rule_changed: frozenset[str] = frozenset()
    async with workspace_session(sm, ws) as s:
        ticket = await repo.ticket(s, ticket_id, lock=True)  # the same lock as an agent's edit
        if ticket is None:
            return  # deleted meanwhile: nothing is stored about it
        seq = await repo.next_seq(s, ticket_id)
        newest = await repo.newest_customer_message(s, ticket_id)
        stale = rules.is_stale(
            str(g.input_message_id) if g.input_message_id else None,
            str(newest["id"]) if newest is not None else None,
        )
        backfill = g.trigger is Trigger.backfill
        if ticket["merged_into_id"] is not None:
            status = "skipped_gone"
        elif v.empty():
            status = "invalid"
        elif backfill:
            status = "stored_only"  # C33: never applied, never stale (old tickets)
        elif stale:
            status = "stale"
        elif mode is Mode.observe:
            status = "stored_only"
        else:
            status = "applied"
        values = _run_values(v, g, seq=seq, status=status, mode=mode, job=job,
                             store_summary=cfg.store_summary,
                             resolvable_at=cfg.threshold("ai_resolvable"))  # fmt: skip
        values["latency_ms"] = latency
        values["credits"] = credits
        intent_now = v.values["intent"].value if "intent" in v.values else ticket["ai_intent"]
        missing = signals.checklist(
            v, cfg, g.offer, intent=intent_now, fields=dict(ticket["fields"] or {}),
            agent_text_since=g.agent_text_since,
        )  # fmt: skip
        found = signals.sensitive(v, cfg, g.customer_messages)
        values.update(signals.run_columns(v, missing, found, g.examples_used))
        values["changed"] = rules.changed(_stored_view(values), g.previous)
        values["previous_run_id"] = None
        if status == "applied":
            values["applied_at"] = now
        run_id = await repo.insert_run(s, ws, values)
        if backfill:
            return  # C33: the run is stored; the ticket, its state and rules are untouched
        if status in ("skipped_gone",):
            await repo.set_state(s, ticket_id, "none")
        elif status == "invalid":
            await repo.set_state(s, ticket_id, "failed")
        elif status == "stale":
            # Stored, not applied; one more run for the newer message (plan 10.3).
            await repo.enqueue(
                s, ws, ticket_id, trigger=Trigger.reply.value,
                input_message_id=newest["id"] if newest is not None else None,
                requested_by=None, run_after=now + timedelta(seconds=cfg.debounce_seconds),
                again=True,
            )  # fmt: skip
            await repo.set_state(s, ticket_id, "pending")
        elif status == "stored_only":
            await repo.write_ticket(s, ticket_id, {}, run_id=run_id, seq=seq, state="done")
        else:
            # 1. The data fields first, so "AI Triage finished" rules see this run.
            first = rules.decide(v, _now_ticket(ticket), cfg, mode, previous=g.previous)
            await repo.write_ticket(s, ticket_id, first.data, run_id=run_id, seq=seq,
                                    state="done")  # fmt: skip
            await repo.merge_set_by(
                s,
                ticket_id,
                rules.marks(first.data_marks, Source.ai, now, extra={"run_id": str(run_id)}),
            )
            # 2. Phase 2 signals (C15, C16, C18, C23), before the rules so "AI Triage
            # finished" rules see this run's escalation and spam. `ticket` is still the
            # row from before this run (the intent change compares with it).
            p2 = await _apply_signals(s, ws, ticket, v, g, cfg, first.data, now)
            # 3. Rules (human > rules > AI): what a rule changes, AI leaves alone.
            if cfg.runs_rules():
                run = await automation.run_event(s, ws, ticket_id, engine.Event.ai_triaged)
                if run is not None:
                    rule_changed = frozenset(
                        k for k in ("priority", "team_id", "type_id", "status", "tags")
                        if run.before[k] != run.after[k]
                    )  # fmt: skip
                    person_assignee = rules.person_set(ticket["set_by"], "assignee_id")
                    await automation.settle(s, ws, ticket_id, run, reroute=not person_assignee)
                ticket = await repo.ticket(s, ticket_id, lock=True) or ticket
            # 4. The actions, against the ticket as it is now.
            plan = rules.decide(v, _now_ticket(ticket), cfg, mode, rule_changed=rule_changed,
                                previous=g.previous)  # fmt: skip
            plan.data, plan.data_marks = first.data, first.data_marks
        await _publish(s, ticket_id)
    if plan is None or run_id is None:
        return
    applied: dict[str, Any] = {"data": sorted(plan.data), "kept": plan.kept, "proposals": [],
                               "rules": sorted(rule_changed), **p2}  # fmt: skip
    for p in plan.proposals:
        try:
            made = await ai_autonomy.propose(
                sm, ws, feature=Feature.triage.value, kind=Kind(p.kind), ticket_id=ticket_id,
                proposed={"changes": p.changes}, confidence=p.confidence, reason=p.reason,
                cap=p.cap,
            )  # fmt: skip
            applied["proposals"].append({"kind": p.kind, "state": made.state, "cap": p.cap,
                                         "action_id": str(made.action_id) if made.action_id
                                         else None, "reasons": made.reasons})  # fmt: skip
        except ServiceError as exc:  # e.g. the ticket was merged meanwhile
            applied["proposals"].append({"kind": p.kind, "state": "failed",
                                         "error": runtime.short(exc.message)})  # fmt: skip
    async with workspace_session(sm, ws) as s:
        await repo.update_run(s, run_id, {"applied": applied})
        await _publish(s, ticket_id)


async def _apply_signals(
    s: AsyncSession, ws: UUID, ticket: RowMapping, v: rules.Validated, g: _Gathered,
    cfg: rules.Settings, data: Mapping[str, Any], now: datetime,
) -> dict[str, Any]:  # fmt: skip
    """Escalation, suspected spam and the intent change line, for an applied run."""
    out: dict[str, Any] = {}
    found = signals.escalation_reasons(v, cfg, ticket, g.newest_text)
    if found and (esc := await signals.escalate(s, ws, ticket, found, cfg, now)):
        out["escalation"] = esc
    if (kind := await signals.suspect_spam(s, ticket, v, cfg)) is not None:
        out["spam"] = kind
    lang = v.values.get("language")
    if (
        cfg.auto_translate
        and lang is not None
        and lang.confidence >= rules.TRANSLATE_AT
        and g.input_message_id is not None
    ):
        # C23: the worker translates it for the assignee (or the team) if they need it.
        queued = await ai_repo.enqueue(
            s, ws, feature=Feature.cross_language.value, kind=TRIAGED_TRANSLATE,
            target_id=g.input_message_id, dedupe_key=f"triage-translate:{g.input_message_id}",
            run_after=now,
        )  # fmt: skip
        if queued is not None:
            out["translate"] = lang.value
    before = ticket["ai_intent"]
    if "ai_intent" in data and before is not None and before != data["ai_intent"]:
        labels = {str(r["key"]): str(r["label"]) for r in await repo.intents(s)}
        if await signals.intent_changed(s, ws, ticket["id"], before, data["ai_intent"], labels):
            out["intent_changed"] = [before, data["ai_intent"]]
    return out


async def _floor_only(
    s: AsyncSession, ws: UUID, ticket: RowMapping, g: _Gathered | None, cfg: rules.Settings,
    mode: Mode,
) -> None:  # fmt: skip
    """C15: when the AI gave no usable answer, CeDesk's own escalation floor still runs."""
    if g is None or not signals.mode_runs_signals(mode):
        return
    found = signals.escalation_reasons(None, cfg, ticket, g.newest_text)
    if found:
        await signals.escalate(s, ws, ticket, found, cfg, datetime.now(UTC))


HANDLERS: dict[str, ai_jobs.Handler] = {repo.JOB_KIND: handle_job}


# Re-triage, reading, feedback


async def retriage(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID,
    own_keys: OwnKeys | None = None,
) -> UUID | None:  # fmt: skip
    """A new run now (the gate applies). The job's id."""
    require(caller, Action.change_fields)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        await ai_gate.require_triage(s, cevanos, own_keys, caller)
        cfg = rules.parse_settings(await repo.settings(s))
        if cfg.mode is Mode.off:
            raise Conflict(TRIAGE_OFF)
        last = await repo.last_manual(s, ticket_id)
        if last is not None and (now - last).total_seconds() < rules.MANUAL_EVERY_SECONDS:
            raise TooManyAttempts(TOO_SOON, retry_after=rules.MANUAL_EVERY_SECONDS)
        if await repo.job_waiting(s, ticket_id):
            raise Conflict(WAITING)
        newest = await repo.newest_customer_message(s, ticket_id)
        job = await repo.enqueue(
            s, caller.workspace_id, ticket_id, trigger=Trigger.manual.value,
            input_message_id=newest["id"] if newest is not None else None,
            requested_by=caller.member_id, run_after=now,
        )  # fmt: skip
        await repo.set_state(s, ticket_id, "pending")
        await _publish(s, ticket_id)
    return job


@dataclass(frozen=True)
class TicketTriage:
    state: str  # the ticket's triage_state
    mode: str
    visible: bool  # False: Observe and this person may not see predictions
    feature: str  # the AI gate's state for this person (available, locked, paused, ...)
    latest: RowMapping | None
    runs: Sequence[RowMapping] = ()
    proposals: Sequence[RowMapping] = ()
    feedback: Sequence[RowMapping] = ()
    set_by: Mapping[str, Any] = field(default_factory=dict)
    assist: Mapping[str, Any] = field(default_factory=dict)  # Phase 3 (C28-C31), checked


async def ticket_triage(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID,
    own_keys: OwnKeys | None = None,
) -> TicketTriage:  # fmt: skip
    """Anyone who may see the ticket sees its triage (Observe: Admins only, D21)."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        cfg = rules.parse_settings(await repo.settings(s))
        mode = rules.effective_mode(cfg.mode, automatic_allowed())
        _, views = await ai_gate.views(s, cevanos, caller, own_keys)
        feature = views[Feature.triage].state.value
        visible = (
            mode is not Mode.observe
            or cfg.observe_visible_to_agents
            or caller.can(Action.manage_ai)
        )
        if not visible:
            return TicketTriage(str(ticket["triage_state"]), mode.value, False, feature, None)
        history = await repo.runs(s, ticket_id, RUNS_SHOWN)
        latest = next((r for r in history if r["status"] in ("applied", "stored_only")), None)
        proposals = await repo.proposals(s, ticket_id, latest["created_at"]) if latest else []
        return TicketTriage(
            state=str(ticket["triage_state"]),
            mode=mode.value,
            visible=True,
            feature=feature,
            latest=latest,
            runs=history,
            proposals=proposals,
            feedback=await repo.feedback(s, ticket_id),
            set_by=dict(ticket["set_by"] or {}),
            assist=await triage_assist.view(s, ticket, latest, cfg),
        )


FEEDBACK_FIELDS = ("intent", "category", "urgency", "sentiment", "emotion", "language",
                   "priority", "type", "team", "tags", "summary", "entities",
                   "no_reply_needed")  # fmt: skip
VERDICTS = ("accept", "reject", "correct")
_DATA_COLUMN = {"intent": "ai_intent", "urgency": "ai_urgency", "emotion": "emotion",
                "sentiment": "sentiment", "category": "topic", "language": "language"}  # fmt: skip
_ACTION_KIND = {"priority": "priority", "type": "type", "team": "route", "tags": "tag"}
_RUN_VALUE = {"intent": "intent", "category": "category", "urgency": "urgency",
              "sentiment": "sentiment", "emotion": "emotion", "language": "language",
              "priority": "urgency", "type": "type_id", "team": "suggested_team_id",
              "summary": "summary", "no_reply_needed": "no_reply_needed"}  # fmt: skip


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)[:200]


async def _check_value(s: AsyncSession, name: str, value: Any) -> Any:
    """A person's correction, checked like any edit (closed lists here too)."""
    if name == "intent":
        keys = {str(r["key"]) for r in await repo.intents(s, active_only=True)}
        if value not in keys:
            raise Invalid("`value`: one of the workspace's active intents.")
        return value
    if name == "category":
        cfg = await keyword_triage.config(s)
        if value not in {*cfg.keywords, keyword_rules.GENERAL}:
            raise Invalid("`value`: one of the workspace's topics.")
        return value
    if name in ("urgency", "priority"):
        if value not in {p.value for p in Priority}:
            raise Invalid("`value`: low, medium, high or urgent.")
        return value
    if name == "sentiment":
        if value not in {x.value for x in Sentiment}:
            raise Invalid("`value`: positive, neutral or negative.")
        return value
    if name == "emotion":
        if value not in rules.EMOTIONS:
            raise Invalid(f"`value`: one of {', '.join(rules.EMOTIONS)}.")
        return value
    if name == "language":
        if not isinstance(value, str) or not LANGUAGE.match(value):
            raise Invalid("`value`: a language code such as en or es.")
        return value
    if name in ("type", "team"):
        try:
            return UUID(str(value))
        except ValueError:
            raise Invalid("`value`: an id.") from None
    if name == "tags":
        if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
            raise Invalid("`value`: a list of tags.")
        return value
    raise Invalid("This prediction can't be corrected, only accepted or rejected.")


async def feedback(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    field_name: str,
    verdict: str,
    value: Any = None,
    note: str | None = None,
    action_id: UUID | None = None,
) -> dict[str, Any]:
    """Accept / reject / correct one prediction of the latest run. Changing the ticket
    needs the same rights as editing it; it is then the person's value (`set_by`)."""
    if field_name not in FEEDBACK_FIELDS:
        raise Invalid(f"`field`: one of {', '.join(FEEDBACK_FIELDS)}.")
    if verdict not in VERDICTS:
        raise Invalid("`verdict`: accept, reject or correct.")
    require(caller, Action.read_ticket)
    if field_name in _ACTION_KIND or verdict == "correct" or field_name in _DATA_COLUMN:
        require(caller, Action.change_fields)
    note = (note or "").strip()[:300] or None
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        latest = await repo.latest_applied(s, ticket_id) or await repo.previous_stored(s, ticket_id)
        if latest is None:
            raise Conflict(NO_RUN)
        ai_value: Any = None
        if field_name == "tags":
            ai_value = [t["value"] for t in latest["tags"] or []]
        elif field_name in _RUN_VALUE:
            ai_value = latest[_RUN_VALUE[field_name]]
        checked = await _check_value(s, field_name, value) if verdict == "correct" else None
    out: dict[str, Any] = {"field": field_name, "verdict": verdict}
    # Action fields: approve or reject the autonomy proposal, else change as the person.
    if field_name in _ACTION_KIND and verdict in ("accept", "reject") and action_id is not None:
        if verdict == "accept":
            await ai_autonomy.approve(sm, caller, action_id)
        else:
            await ai_autonomy.reject(sm, caller, action_id, reason=note or "Rejected in AI Triage")
        out["action_id"] = str(action_id)
    elif field_name in _ACTION_KIND and verdict in ("accept", "correct"):
        target = checked if verdict == "correct" else ai_value
        if target is None or target == []:
            raise Conflict("There is no AI value to accept for this field.")
        changes: dict[str, Any] = {
            "priority": {"priority": target},
            "type": {"type_id": UUID(str(target))},
            "team": {"team_id": UUID(str(target))},
            "tags": {"add_tags": list(target)},
        }[field_name]
        await ticket_service.change_ticket(sm, caller, ticket_id, changes)
    async with workspace_session(sm, caller.workspace_id) as s:
        column = _DATA_COLUMN.get(field_name)
        if column is not None and verdict in ("accept", "correct", "reject"):
            # A person's decision on a data field: AI won't change it again on this ticket.
            data: dict[str, Any] = {}
            if verdict == "correct":
                data[column] = checked
            elif verdict == "accept":
                data[column] = ai_value
            elif column in ("ai_intent", "ai_urgency", "emotion"):
                data[column] = None  # rejected: no longer used by rules and filters
                if column == "emotion":
                    data["emotion_intensity"] = None
            if column == "sentiment" and "sentiment" in data:
                data["sentiment_by_cevanos"] = True  # keyword triage leaves it alone
            await repo.set_columns(s, ticket_id, data)
            await repo.merge_set_by(
                s, ticket_id, {column: {"src": Source.person.value, "at": now.isoformat(),
                                        "by": str(caller.member_id)}},
            )  # fmt: skip
        stored = await repo.insert_feedback(
            s, caller.workspace_id, ticket_id=ticket_id, run_id=latest["id"], field=field_name,
            verdict={"accept": "accepted", "reject": "rejected", "correct": "corrected"}[verdict],
            ai_value=_text(ai_value), correct_value=_text(checked if checked is not None else (
                value if verdict == "correct" else None)),
            note=note, member_id=caller.member_id,
        )  # fmt: skip
        await _publish(s, ticket_id)
    out["feedback_id"] = str(stored)
    return out


# Settings and intents (Admin: manage_ai)


@dataclass(frozen=True)
class SettingsView:
    settings: dict[str, Any]
    automatic_allowed: bool
    state: str  # the workspace's AI state for triage (not_connected, off, ok, ...)
    updated_at: datetime | None
    engine: str = "cevanos"  # what runs AI Triage: cevanos | own_key


async def get_settings_view(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, own_keys: OwnKeys | None = None
) -> SettingsView:
    require(caller, Action.manage_ai)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.settings(s)
        engine, state, _ = await ai_gate.triage_route(s, cevanos, own_keys, caller.workspace_id)
    return SettingsView(
        rules.dump_settings(rules.parse_settings(row)),
        automatic_allowed(),
        state.value,
        row["triage_updated_at"] if row is not None else None,
        engine,
    )


async def save_settings(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, body: Mapping[str, Any],
    own_keys: OwnKeys | None = None,
) -> SettingsView:  # fmt: skip
    """Turning AI Triage on (any mode but off) needs a Cevanos connection or a readable own
    AI key; turning it off always works. Audited."""
    require(caller, Action.manage_ai)
    async with workspace_session(sm, caller.workspace_id) as s:
        current = rules.parse_settings(await repo.settings(s))
        try:
            new = rules.change_settings(current, body, automatic_allowed=automatic_allowed())
        except rules.TriageError as exc:
            raise Invalid(str(exc)) from None
        if new.mode is not Mode.off and current.mode is Mode.off:
            _, state, _ = await ai_gate.triage_route(s, cevanos, own_keys, caller.workspace_id)
            if state in (AiState.not_connected, AiState.key_unreadable):
                raise Conflict(NOT_CONNECTED)
        values = rules.dump_settings(new)
        await repo.save_settings(s, caller.workspace_id, values, caller.member_id)
        before = rules.dump_settings(current)
        changed = {k: values[k] for k in values if values[k] != before[k]}
        if changed:
            await audit.record(s, caller, Area.ai, "triage_settings_changed", "AI Triage",
                               detail=changed)  # fmt: skip
    return await get_settings_view(sm, cevanos, caller, own_keys)


async def intents(sm: Sessionmaker, caller: Caller) -> Sequence[RowMapping]:
    """Everyone who reads tickets sees the intents (labels on the card and in filters)."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.intents(s)


async def create_intent(sm: Sessionmaker, caller: Caller, body: Mapping[str, Any]) -> RowMapping:
    require(caller, Action.manage_ai)
    try:
        values = rules.check_intent(body)
    except rules.TriageError as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.count_intents(s) >= rules.INTENTS_MAX:
            raise Conflict(INTENTS_FULL)
        if await repo.key_taken(s, values["key"]):
            raise Conflict(KEY_TAKEN)
        intent_id = await repo.insert_intent(s, caller.workspace_id, values, caller.member_id)
        await audit.record(s, caller, Area.ai, "triage_intent_created", values["key"],
                           target_id=intent_id)  # fmt: skip
        found = await repo.intent(s, intent_id)
    assert found is not None
    return found


async def change_intent(
    sm: Sessionmaker, caller: Caller, intent_id: UUID, body: Mapping[str, Any]
) -> RowMapping:
    """A used intent's key never changes (past runs and rules name it)."""
    require(caller, Action.manage_ai)
    try:
        values = rules.check_intent(body, partial=True)
    except rules.TriageError as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        found = await repo.intent(s, intent_id)
        if found is None:
            raise NotFound("Intent not found.")
        if "key" in values and values["key"] != found["key"]:
            if await repo.intent_used(s, str(found["key"])):
                raise Conflict("This intent is used already: its key can't change. "
                               "Make a new intent instead.")  # fmt: skip
            if await repo.key_taken(s, values["key"], but=intent_id):
                raise Conflict(KEY_TAKEN)
        await repo.update_intent(s, intent_id, values, caller.member_id)
        await audit.record(s, caller, Area.ai, "triage_intent_changed", str(found["key"]),
                           target_id=intent_id, detail=values)  # fmt: skip
        changed = await repo.intent(s, intent_id)
    assert changed is not None
    return changed


async def delete_intent(sm: Sessionmaker, caller: Caller, intent_id: UUID) -> bool:
    """True: deleted; False: it is used, so it was made inactive instead."""
    require(caller, Action.manage_ai)
    async with workspace_session(sm, caller.workspace_id) as s:
        found = await repo.intent(s, intent_id)
        if found is None:
            raise NotFound("Intent not found.")
        used = await repo.intent_used(s, str(found["key"]))
        if used:
            await repo.update_intent(s, intent_id, {"active": False}, caller.member_id)
        else:
            await repo.delete_intent(s, intent_id)
        await audit.record(s, caller, Area.ai, "triage_intent_deleted", str(found["key"]),
                           target_id=intent_id, detail={"deactivated": used})  # fmt: skip
    return not used


# Numbers (plan 13, M8): measured, never assumed


async def stats(sm: Sessionmaker, caller: Caller, days: int) -> dict[str, Any]:
    require(caller, Action.manage_ai)
    since = datetime.now(UTC) - timedelta(days=days)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.stats(s, since)
    return dict(row) if row is not None else {}


# Retention


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    from cedesk.helpdesk.repo import auth as auth_repo

    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for ws in ids:
        async with workspace_session(sm, ws) as s:
            cfg = rules.parse_settings(await repo.settings(s))
            gone += await repo.prune(s, now - timedelta(days=cfg.retention_days), KEEP_LATEST_RUNS)
    return gone
