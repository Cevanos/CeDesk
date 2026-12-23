"""Similar tickets (AI Triage C26; `domain/similar_tickets.py`).

The index lives in Cevanos (D16: summaries only), per workspace, only while an Admin has
`similar_index` on. Kept in step by background jobs, never by a request:

- `similar_sync` (queued by the worker every few minutes, and at once when a customer is
  erased): adds resolved tickets' summaries, removes tickets merged away or whose
  customer was erased; with the setting off it removes everything that was sent.
- `similar_check` (once a day): reads what the index holds, page by page, and removes
  what CeDesk no longer has (deleted tickets included), so nothing outlives its ticket.

`GET /tickets/{id}/similar` asks the index for this ticket's summary, then shows only
tickets that still exist and that this person may see; without the index it shows
CeDesk's own match (same intent, scored by a shared entity, the same customer, shared
words; `domain/similar_tickets.py`), which needs no Cevanos: also for own-key workspaces.
Without a Cevanos connection, no index job is queued (it could not run).
"""

import logging
from collections.abc import Callable, Coroutine, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos, CevanosError
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_triage as triage_rules
from cedesk.helpdesk.domain import similar_tickets as rules
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.ai_log import SIMILAR_LOOKUP
from cedesk.helpdesk.domain.ai_triage import Mode
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import similar_tickets as repo
from cedesk.helpdesk.service import ai_actions, ai_gate, ai_jobs, scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound, ServiceError
from cedesk.helpdesk.service.members import require

logger = logging.getLogger(__name__)

KIND_SYNC = "similar_sync"
KIND_CHECK = "similar_check"
SYNC_KEY = "similar:sync"
CHECK_KEY = "similar:check"
CHECK_PAGES_MAX = 50  # 50,000 indexed tickets checked a day per workspace


async def queue_sync(s: AsyncSession, workspace_id: UUID) -> None:
    """In the caller's transaction (e.g. a customer erased): a sync as soon as it can run."""
    await ai_repo.enqueue(
        s, workspace_id, feature=Feature.triage.value, kind=KIND_SYNC, target_id=None,
        dedupe_key=SYNC_KEY, run_after=datetime.now(UTC),
    )  # fmt: skip


async def plan_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """The worker: queue a sync where something waits to be added or removed, and the
    daily check where the index is on. How many jobs were queued."""
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    queued = 0
    for ws in ids:
        try:
            async with workspace_session(sm, ws) as s:
                if not await ai_repo.has_connection(s):
                    continue  # no index without Cevanos (e.g. an own AI key)
                cfg = triage_rules.parse_settings(await triage_repo.settings(s))
                waiting = bool(await repo.to_remove(s, 1, everything=not cfg.similar_index))
                if cfg.similar_index and cfg.mode is not Mode.off:
                    waiting = waiting or bool(await repo.to_index(s, 1))
                if waiting:
                    queued += 1 if await ai_repo.enqueue(
                        s, ws, feature=Feature.triage.value, kind=KIND_SYNC, target_id=None,
                        dedupe_key=SYNC_KEY, run_after=now,
                    ) else 0  # fmt: skip
                last = await repo.checked_at(s)
                due = last is None or now - last >= timedelta(hours=rules.CHECK_EVERY_HOURS)
                if cfg.similar_index and due:
                    queued += 1 if await ai_repo.enqueue(
                        s, ws, feature=Feature.triage.value, kind=KIND_CHECK, target_id=None,
                        dedupe_key=CHECK_KEY, run_after=now,
                    ) else 0  # fmt: skip
        except Exception:
            logger.exception("Planning the similar-ticket index failed",
                             extra={"event": "ai_triage"})  # fmt: skip
    return queued


async def handle_sync(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """One batch to add and one to remove. None: nothing to do (no Cevanos call)."""
    async with workspace_session(sm, job.workspace_id) as s:
        cfg = triage_rules.parse_settings(await triage_repo.settings(s))
        on = cfg.similar_index and cfg.mode is not Mode.off
        remove = await repo.to_remove(s, rules.DELETE_BATCH, everything=not cfg.similar_index)
        add = list(await repo.to_index(s, rules.INDEX_BATCH)) if on else []
    if not remove and not add:
        return None
    body = {
        "index": [rules.index_item(r["id"], str(r["summary"]), r["intent"], r["resolved_at"])
                  for r in add],
        "delete": [str(i) for i in remove],
    }  # fmt: skip
    raw = await job.api.similar_index(body, key=job.key)
    now = datetime.now(UTC)
    async with workspace_session(sm, job.workspace_id) as s:
        await repo.mark(s, [r["id"] for r in add], now)
        await repo.mark(s, remove, None)
    return raw


async def handle_check(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """The daily check: what the index holds that CeDesk no longer has is deleted."""
    after: str | None = None
    last: Any = None
    for page in range(CHECK_PAGES_MAX):
        last = await job.api.similar_refs({"after": after, "limit": rules.REFS_PAGE},
                                          key=f"{job.key}:p{page}")  # fmt: skip
        refs, after = rules.refs_page(last)
        async with workspace_session(sm, job.workspace_id) as s:
            stays = await repo.kept(s, refs)
        gone = [r for r in refs if r not in stays]
        if gone:
            await job.api.similar_index({"index": [], "delete": [str(g) for g in gone]},
                                        key=f"{job.key}:d{page}")  # fmt: skip
            async with workspace_session(sm, job.workspace_id) as s:
                await repo.mark(s, gone, None)
        if after is None:
            break
    async with workspace_session(sm, job.workspace_id) as s:
        await repo.set_checked_at(s, datetime.now(UTC))
    return last


HANDLERS: Mapping[str, Callable[[Sessionmaker, ai_jobs.Job], Coroutine[Any, Any, Any]]] = {
    KIND_SYNC: handle_sync,
    KIND_CHECK: handle_check,
}


def _row(r: Mapping[Any, Any], score: float | None) -> dict[str, Any]:
    return {"ticket_id": str(r["id"]), "number": r["number"], "subject": r["subject"],
            "status": r["status"],
            "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else None,
            "score": score}  # fmt: skip


async def similar(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID
) -> dict[str, Any]:
    """`{"source": index | fallback | none, "tickets": [...]}` (Observe: like the triage
    read, Admins only unless agents may see it, D21)."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await triage_repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound("Ticket not found.")
        cfg = triage_rules.parse_settings(await triage_repo.settings(s))
        hidden = cfg.mode is Mode.observe and not (
            cfg.observe_visible_to_agents or caller.can(Action.manage_ai)
        )
        if cfg.mode is Mode.off or hidden:
            return {"source": "none", "tickets": []}
        latest = await triage_repo.latest_applied(s, ticket_id)
        summary = str(latest["summary"]) if latest is not None and latest["summary"] else None
        intent = ticket["ai_intent"]
        link = None
        if cfg.similar_index and summary:
            try:
                link = await ai_gate.require(s, cevanos, caller, Feature.triage)
            except ServiceError:
                link = None  # locked, paused, out of credits: the fallback below
    found: list[tuple[UUID, float]] = []
    if link is not None:
        body = {"ref": str(ticket_id), "text": summary, "intent": intent, "limit": rules.ASKED}
        api = link.api
        try:
            raw = await ai_actions.call(
                sm, caller.workspace_id, Feature.triage,
                lambda key: api.similar_tickets(body, key=key),
                member_id=caller.member_id, ticket_id=ticket_id, kind=SIMILAR_LOOKUP,
            )  # fmt: skip
            found = rules.check_answer(raw, ticket_id)
        except CevanosError:
            found = []
    async with workspace_session(sm, caller.workspace_id) as s:
        if found:
            rows = await repo.shown(s, [i for i, _ in found])
            tickets = [_row(rows[i], score) for i, score in found
                       if i in rows and caller.access.sees(rows[i]["team_id"])]  # fmt: skip
            if tickets:
                return {"source": "index", "tickets": tickets[: rules.SHOWN]}
        if not intent:
            return {"source": "none", "tickets": []}
        values = rules.entity_values(latest["entities"] if latest is not None else None)
        words = rules.match_words(ticket["subject"], summary)
        rows_fb = await repo.fallback(
            s, ticket_id, str(intent), values,
            datetime.now(UTC) - timedelta(days=rules.FALLBACK_DAYS), rules.ASKED,
            contact_id=ticket["contact_id"], words=words,
        )  # fmt: skip
    tickets = [_row(r, None) for r in rows_fb if caller.access.sees(r["team_id"])]
    return {"source": "fallback" if tickets else "none", "tickets": tickets[: rules.SHOWN]}
