"""AI work in the background (AI-native plan 3.2, G0): never while a person waits, never
holding up a ticket. Rules in domain/ai_runtime.py.

- `enqueue`: a feature asks for work (e.g. "triage ticket X"). The same `dedupe_key` while
  one waits or runs is not queued again.
- `run_due` (the worker, every pass): per workspace, first the AI state:
  - no connection or an unreadable key, or AI switched off: the waiting jobs are
    `cancelled` (plan G5);
  - Cevanos out of credits: they are `skipped`;
  - Cevanos down: they wait for the next probe; today's cap reached
    (the workspace's, or the job's feature's own): they wait for midnight (UTC). Waiting
    spends none of their tries.
  - else up to 5 are claimed (20 per pass in all) and run by the handler for their
    `kind`. A job with no handler is `skipped`.
- A handler gets the workspace's Cevanos client and the job's Idempotency-Key, the same
  on every try (`ai:{action id}`: the action is made once, on the first try). It returns
  Cevanos's answer (its `meta` is recorded) or None. A Cevanos failure that may pass is
  tried again after 1, 5 and 15 minutes, then `failed`; any other failure is `failed`.
- A job a stopped worker held is released after 5 minutes. Ended jobs are kept 30 days.

No feature queues jobs yet: the first ones come with the AI features (PR 3 onwards).
"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping

from cedesk.cevanos_client import Cevanos, CevanosApi, CevanosError
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_runtime as rules
from cedesk.helpdesk.domain.ai_features import AiState, Feature
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.service import ai_actions, ai_gate, ai_state
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import ServiceError

logger = logging.getLogger("cedesk.ai")

NOT_CONNECTED = "Cevanos is not connected any more."
SWITCHED_OFF = "AI was switched off."
NO_CREDITS = "The Cevanos AI credits were used up."
NO_HANDLER = "Nothing runs this kind of AI work on this server."


@dataclass(frozen=True)
class Job:
    """What a handler gets."""

    id: UUID
    workspace_id: UUID
    feature: Feature
    kind: str
    target_id: UUID | None
    attempt: int
    action_id: UUID
    key: str  # Idempotency-Key for every Cevanos AI call it makes
    api: CevanosApi


Handler = Callable[[Sessionmaker, Job], Awaitable[Any]]


async def enqueue(
    sm: Sessionmaker,
    workspace_id: UUID,
    feature: Feature,
    kind: str,
    *,
    dedupe_key: str,
    target_id: UUID | None = None,
    delay: timedelta = timedelta(0),
) -> UUID | None:
    """The job's id; None when the same work already waits or runs."""
    async with workspace_session(sm, workspace_id) as s:
        return await repo.enqueue(
            s, workspace_id, feature=feature.value, kind=kind, target_id=target_id,
            dedupe_key=dedupe_key, run_after=datetime.now(UTC) + delay,
        )  # fmt: skip


async def _hold_until(sm: Sessionmaker, workspace_id: UUID, state: AiState, now: datetime) -> None:
    async with workspace_session(sm, workspace_id) as s:
        if state is AiState.daily_cap:
            until = now + timedelta(seconds=rules.resets_in(now))
        else:
            health = await repo.health(s)
            until = health.next_probe_at if health and health.next_probe_at else now
        await repo.delay_waiting(s, until=max(until, now + timedelta(seconds=1)))


async def _gate(
    sm: Sessionmaker, cevanos: Cevanos | None, workspace_id: UUID, now: datetime
) -> bool:
    """Whether this workspace's jobs may run now; ends or holds them when not."""
    async with workspace_session(sm, workspace_id) as s:
        await repo.release_stale(s, now)
        if not await repo.has_due(s, now):
            return False
        state = await ai_gate.state(s, cevanos, workspace_id, now)
        if state in (AiState.not_connected, AiState.key_unreadable):
            await repo.end_waiting(s, state="cancelled", error=NOT_CONNECTED, now=now)
            return False
        if state is AiState.off:
            await repo.end_waiting(s, state="cancelled", error=SWITCHED_OFF, now=now)
            return False
        if state is AiState.credits_exhausted:
            await repo.end_waiting(s, state="skipped", error=NO_CREDITS, now=now)
            return False
    if state is not AiState.ok:
        await _hold_until(sm, workspace_id, state, now)
        return False
    return True


async def _run_one(
    sm: Sessionmaker,
    cevanos: Cevanos,
    row: RowMapping,
    handlers: Mapping[str, Handler],
) -> str:
    ws = UUID(str(row["workspace_id"]))
    job_id = UUID(str(row["id"]))
    now = datetime.now(UTC)
    handler = handlers.get(str(row["kind"]))
    try:
        feature = Feature(str(row["feature"]))
    except ValueError:
        handler = None
    if handler is None:
        async with workspace_session(sm, ws) as s:
            await repo.finish_job(s, job_id, state="skipped", now=now, error=NO_HANDLER)
        return "skipped"
    async with workspace_session(sm, ws) as s:
        if await ai_gate.refusal(s, AiState.ok, feature, now) is not None:  # its own cap
            until = now + timedelta(seconds=rules.resets_in(now))
            await repo.unclaim(s, job_id, run_after=until)
            return "held"
        action_id = row["ai_action_id"]
        if action_id is None:  # the first try: the action (and its key) for every try
            action_id = await ai_actions.start(
                s, ws, feature, kind=str(row["kind"]), member_id=None, ticket_id=None
            )
            await repo.set_job_action(s, job_id, action_id)
        try:
            link = await ai_gate.link_for_work(s, cevanos, ws)
        except ServiceError as exc:
            line = rules.short(exc.message)
            await repo.finish_job(s, job_id, state="cancelled", now=now, error=line)
            await ai_actions.finish(s, action_id, now, error=exc.message)
            return "cancelled"
    action = UUID(str(action_id))
    job = Job(job_id, ws, feature, str(row["kind"]), row["target_id"], int(row["attempts"]),
              action, ai_actions.idempotency_key(action), link.api)  # fmt: skip
    try:
        raw = await handler(sm, job)
    except CevanosError as exc:
        now = datetime.now(UTC)
        passes = not exc.permanent or ai_state.credits_exhausted(exc)  # 402: credits come back
        again = rules.retry_at(job.attempt, now) if passes else None
        async with workspace_session(sm, ws) as s:
            await ai_actions.record(s, ws, feature, now, error=exc)
            if again is not None:
                await repo.retry_job(s, job_id, run_after=again, error=rules.short(str(exc)))
                return "retry"
            await repo.finish_job(s, job_id, state="failed", now=now, error=rules.short(str(exc)))
            await ai_actions.finish(s, job.action_id, now, error=str(exc))
        return "failed"
    except Exception as exc:
        logger.exception("An AI job failed", extra={"event": "ai_job"})
        now = datetime.now(UTC)
        line = f"This AI work failed ({type(exc).__name__})."
        async with workspace_session(sm, ws) as s:
            await repo.finish_job(s, job_id, state="failed", now=now, error=line)
            await ai_actions.finish(s, job.action_id, now, error=line)
        return "failed"
    now = datetime.now(UTC)
    meta = rules.meta_of(raw) if raw is not None else None
    async with workspace_session(sm, ws) as s:
        if raw is not None:
            await ai_actions.record(s, ws, feature, now, meta=meta)
        await repo.finish_job(s, job_id, state="done", now=now)
        await ai_actions.finish(s, job.action_id, now, meta=meta)
    return "done"


async def run_due(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    handlers: Mapping[str, Handler],
    now: datetime | None = None,
) -> dict[str, int]:
    """The worker, every pass: how many jobs ended how (`done`, `retry`, `failed`, ...)."""
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    counts: dict[str, int] = {}
    budget = rules.JOBS_PER_PASS
    for ws in ids:
        if budget <= 0:
            break
        try:
            if not await _gate(sm, cevanos, ws, now):
                continue
            assert cevanos is not None  # `_gate` said ok: there is a client
            async with workspace_session(sm, ws) as s:
                rows = await repo.claim(s, now, min(rules.JOBS_PER_WORKSPACE, budget))
            budget -= len(rows)
            for row in rows:
                ended = await _run_one(sm, cevanos, row, handlers)
                counts[ended] = counts.get(ended, 0) + 1
        except Exception:
            logger.exception("Running AI jobs failed", extra={"event": "ai_job"})
    return counts


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Ended jobs past their 30 days."""
    before = (now or datetime.now(UTC)) - rules.KEEP_JOBS
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for ws in ids:
        async with workspace_session(sm, ws) as s:
            gone += await repo.prune_jobs(s, before)
    return gone
