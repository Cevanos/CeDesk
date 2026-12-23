"""Replies drafted in advance (AI-native plan Feature 2). Rules in domain/ai_drafts.py.

- `handle_job` (the worker's `draft_ticket` job, queued by service/ai_draft_queue.py): for
  a ticket that waits on us, the conversation without notes and up to 5 candidate
  articles go to Cevanos; its draft is checked (guardrails, sources only from the
  candidates), then goes through reply autonomy (Feature 4): Suggest by default, so it
  waits on the ticket for a person. It is sent by itself only when reply autonomy is
  Automatic, confidence is over the limit and every check passed.
- `current`: the ticket's draft, for anyone who may see the ticket. Never locked: reading
  a stored draft needs no Cevanos.
- `refresh`: a new draft now (the gate applies: locked, off, paused).
- `reject`: with a reason; counts in the outcomes.
- `send`: a reply sent from the draft (`ai_draft_id`): outcome `used` (with the AI label)
  or `edited` (the person's own words: no label).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import ai_drafts as rules
from cedesk.helpdesk.domain import ai_log as log_rules
from cedesk.helpdesk.domain import autonomy as autonomy_rules
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.ai_triage_signals import outbound, secrets_in
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.repo import ai_triage_signals as triage_signals_repo
from cedesk.helpdesk.repo import articles as article_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import (
    ai_autonomy,
    ai_gate,
    ai_jobs,
    ai_learning,
    idempotency,
    messages,
    scope,
)
from cedesk.helpdesk.service.ai_draft_queue import JOB_KIND, dedupe_key
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency
from cedesk.helpdesk.service.members import require

NOT_FOUND = "No such AI draft on this ticket."
NOT_READY = "This AI draft was used, rejected or replaced already."
REASON = "Drafted after the customer's message"


def _candidate(article: RowMapping) -> dict[str, str]:
    excerpt = ai_text.clean(str(article["body"] or ""))[:600]
    return {"id": str(article["id"]), "title": str(article["title"]), "excerpt": excerpt}


async def _ticket_view(sm: Sessionmaker, workspace_id: UUID, ticket_id: UUID) -> Any:
    async with workspace_session(sm, workspace_id) as s:
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        if detail is None:
            return None
        rows = list(reversed(await ticket_repo.messages(s, ticket_id, limit=ai_text.MESSAGES_MAX)))
        last = rules.last_customer(rows)
        why = rules.waits_on_us(detail, "customer" if last is not None else "other")
        if why is not None or last is None or await repo.drafted_for(s, last["id"]):
            return None
        lines = [ai_text.Line(kind=str(m["kind"]), author=m["author_name"],
                              body=str(m["body"] or "")) for m in rows]  # fmt: skip
        query = rules.candidate_query(str(last["body"] or ""))
        found: Sequence[RowMapping] = []
        if query is not None:
            found = await article_repo.search(
                s, query, status="published", category_id=None, limit=rules.CANDIDATES
            )
        candidates = [_candidate(a) for a in found]
        subject = str(detail["subject"] or "")
        secrets = secrets_in([subject, *(line.body for line in lines)])
        body: dict[str, Any] = {
            "customer_text": outbound(str(last["body"] or ""), secrets),
            "conversation": ai_text.conversation(lines, notes=False, subject=subject),
            "language": detail["language"],
            "candidates": candidates,
            "examples": await ai_learning.for_draft(s, detail["topic"], detail["language"]),
        }
        # AI Triage's checklist (C17): what to ask the customer for. Sent only when there
        # is something to ask (a Cevanos without it gets the request it always got).
        ask_for = await triage_signals_repo.ask_for(s, ticket_id)
        if ask_for:
            body["ask_for"] = ask_for
        return {"detail": detail, "message_id": last["id"], "body": body}


async def handle_job(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """The worker's `draft_ticket` job. None: nothing to draft (no AI call was made)."""
    if job.target_id is None:
        return None
    if await ai_autonomy.level_now(sm, job.workspace_id, Kind.reply) is autonomy_rules.Level.off:
        return None
    found = await _ticket_view(sm, job.workspace_id, job.target_id)
    if found is None:
        return None
    raw = await job.api.draft_ahead(found["body"], key=job.key)
    answer = guardrails.read(guardrails.DraftAnswer, raw)
    offered = [c["id"] for c in found["body"]["candidates"]]
    sources = guardrails.check_ids(answer.sources, offered)
    proposal = await ai_autonomy.propose(
        sm, job.workspace_id, feature=Feature.drafts_ahead.value, kind=Kind.reply,
        ticket_id=job.target_id, proposed={"text": answer.text}, confidence=answer.confidence,
        reason=REASON, sources=sources,
    )  # fmt: skip
    if proposal.state in ("blocked", "off", "failed"):
        return raw
    async with workspace_session(sm, job.workspace_id) as s:
        rails = guardrails.parse(await repo.guardrails(s))
        body = guardrails.check_reply(answer.text, rails, own_hosts=await ai_autonomy.own_hosts(s))
        await repo.stale_drafts(s, job.target_id)
        await repo.insert_draft(
            s, job.workspace_id, ticket_id=job.target_id, for_message_id=found["message_id"],
            body=body.text,
            confidence=answer.confidence, sources=sources,
            state="used" if proposal.state == "done" else "ready",
            ai_action_id=proposal.action_id, examples_used=len(found["body"]["examples"]),
        )  # fmt: skip
    return raw


HANDLERS: dict[str, ai_jobs.Handler] = {JOB_KIND: handle_job}


@dataclass(frozen=True)
class Current:
    draft: RowMapping | None
    state: str  # ready | none, or why none can be made now (GET /me's feature state)


async def current(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID
) -> Current:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        if await ticket_repo.ticket_detail(s, ticket_id) is None:
            raise NotFound("Ticket not found.")
        row = await repo.ready_draft(s, ticket_id)
        if row is not None:
            return Current(row, "ready")
        _, views = await ai_gate.views(s, cevanos, caller)
    feature = views.get(Feature.drafts_ahead)
    state = feature.state.value if feature is not None else "none"
    return Current(None, "none" if state == "available" else state)


async def refresh(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID
) -> UUID | None:
    """A new draft now: the job's id (None: one is already on its way)."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        if await ticket_repo.ticket_detail(s, ticket_id) is None:
            raise NotFound("Ticket not found.")
        await ai_gate.require(s, cevanos, caller, Feature.drafts_ahead)
        await repo.stale_drafts(s, ticket_id)
    return await ai_jobs.enqueue(
        sm, caller.workspace_id, Feature.drafts_ahead, JOB_KIND,
        dedupe_key=dedupe_key(ticket_id), target_id=ticket_id,
    )  # fmt: skip


async def _locked(s: AsyncSession, ticket_id: UUID, draft_id: UUID) -> RowMapping:
    """The draft, locked with its AI action, ready to be decided. Locks the action first,
    then the draft (as the action log's approve does), so the two never wait on each other.
    A second click waits here for the first, then finds the draft decided: 409."""
    row = await repo.draft(s, draft_id)
    if row is None or row["ticket_id"] != ticket_id:
        raise NotFound(NOT_FOUND)
    if row["ai_action_id"] is not None:
        await repo.log_entry(s, row["ai_action_id"], lock=True)
    row = await repo.draft(s, draft_id, lock=True)
    if row is None or row["state"] != "ready":
        raise Conflict(NOT_READY)
    return row


async def reject(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID, draft_id: UUID, *, reason: str,
    note: str | None,
) -> RowMapping:  # fmt: skip
    """The draft and its suggestion in the action log are rejected together, or neither."""
    require(caller, Action.read_ticket)
    if reason not in rules.REJECT_REASONS:
        raise Invalid(f"`reason`: one of {', '.join(rules.REJECT_REASONS)}.")
    now = datetime.now(UTC)
    note = (note or "").strip()[:300] or None
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        row = await _locked(s, ticket_id, draft_id)
        await repo.decide_draft(s, draft_id, state="rejected", member_id=caller.member_id,
                                now=now, reason=reason, note=note)  # fmt: skip
        if row["ai_action_id"] is not None:
            try:
                await ai_autonomy.reject_in(s, caller, row["ai_action_id"], reason=reason,
                                            now=now)  # fmt: skip
            except Conflict:
                pass  # the suggestion ended already (expired): the draft still says why
        found = await repo.draft(s, draft_id)
    assert found is not None
    return found


async def send(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    draft_id: UUID,
    *,
    body: str,
    mention_ids: list[UUID],
    attachment_ids: list[UUID],
    idem: Idempotency | None = None,
) -> RowMapping:
    """POST /tickets/{id}/messages with `ai_draft_id`: the reply as the person wrote it,
    and what became of the draft, in one transaction. A draft is sent once: a second
    click, or a new Idempotency-Key for a used draft, gets 409; a repeat with the same key
    gives back the first reply."""
    kind = messages.MessageKind.reply
    body, mentions = messages.check_input(caller, kind, body, mention_ids, attachment_ids)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        made = await idempotency.begin(s, caller, idem)
        if made is not None:
            return await messages.earlier_message(s, made)
        row = await _locked(s, ticket_id, draft_id)
        action = row["ai_action_id"]
        if action is not None:
            entry = await repo.log_entry(s, action)
            if entry is None or entry["state"] not in ("suggested", "awaiting_approval"):
                raise Conflict(NOT_READY)  # decided in the action log already
        outcome = autonomy_rules.outcome(str(row["body"]), body)
        _, label_text = await repo.undo_settings(s)
        label = log_rules.label(label_text) if outcome == "used" else None
        message = await messages.post_in(
            s, caller, ticket_id, kind=kind, body=body, mentions=mentions,
            attachment_ids=attachment_ids,
            ai=messages.AiSent(action, label) if action is not None else None,
        )  # fmt: skip
        if outcome == "edited":  # Feature 12: kept only when learning is on
            await ai_learning.after_edit(
                s, caller.workspace_id, draft_id=draft_id, ticket_id=ticket_id,
                before=str(row["body"]), after=body, by=caller.member_id,
            )  # fmt: skip
        distance = 0.0 if outcome == "used" else 1 - _similar(str(row["body"]), body)
        await repo.decide_draft(
            s, draft_id, state=outcome, member_id=caller.member_id, now=now,
            sent_message_id=message["id"], edit_distance=round(distance, 3),
        )  # fmt: skip
        if action is not None:
            await repo.finish_proposal(
                s, action, state="done", now=now, decided_by=caller.member_id,
                from_states=("suggested", "awaiting_approval"),
            )  # fmt: skip
            await repo.set_outcome(s, action, outcome, now)
        await idempotency.remember(s, caller, idem, message["id"])
    return message


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, " ".join(a.split()), " ".join(b.split()), autojunk=False).ratio()
