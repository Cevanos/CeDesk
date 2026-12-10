"""Every handover teaches Cevanos (AI-native plan Feature W1). Rules in
domain/handover_insights.py.

- `run_due` (the worker): once a week per connected workspace (AI on), after the week ends
  in the workspace's time zone, one `handover_insights` job.
- `handle_job`: last week's resolved Cevanos tickets, grouped by reason and topic, with at
  most 5 redacted examples each, go to Cevanos `handovers/insights`; the groups and their
  suggestions are stored.
- `insights`, `send`, `dismiss`: for Admins (`manage_ai`). `send` hands one suggestion to
  Cevanos (`suggestions`, Idempotency-Key = the insight's id); a Cevanos Admin decides.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import ai_summary as weeks
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain import handover_insights as rules
from cedesk.helpdesk.domain.ai_features import AiState, Feature, FeatureState, View
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import handover_insights as repo
from cedesk.helpdesk.repo import help_gaps as gap_repo
from cedesk.helpdesk.service import ai, ai_admin, ai_gate, ai_jobs, scope, sla
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound

logger = logging.getLogger("cedesk.ai")

JOB_KIND = "handover_insights"
NO_INSIGHT = "No such insight."


async def _timezone(s: AsyncSession) -> str:
    return (await sla.config(s)).calendar.timezone


# The weekly job ----------------------------------------------------------------------------


async def _workspace(
    sm: Sessionmaker, cevanos: Cevanos | None, workspace_id: UUID, now: datetime
) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        if not await ai_repo.has_connection(s):
            return False
        week = weeks.last_week(now, await _timezone(s))
        if await repo.done_week(s) == week:
            return False
        state = await ai_gate.state(s, cevanos, workspace_id, now)
        if state not in (AiState.ok, AiState.down, AiState.daily_cap):
            return False
        await repo.set_done_week(s, workspace_id, week)
    job = await ai_jobs.enqueue(sm, workspace_id, Feature.handover_insights, JOB_KIND,
                                dedupe_key=f"{JOB_KIND}:{week.isoformat()}")  # fmt: skip
    return job is not None


async def run_due(sm: Sessionmaker, cevanos: Cevanos | None, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    queued = 0
    for ws in ids:
        try:
            queued += await _workspace(sm, cevanos, ws, now)
        except Exception:
            logger.exception("handover insights failed", extra={"workspace_id": ws})
    return queued


async def handle_job(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    async with workspace_session(sm, job.workspace_id) as s:
        week = await repo.done_week(s)
        if week is None:
            return None
        start, end = weeks.bounds(week, await _timezone(s))
        rows = await repo.handovers(s, start, end, rules.TICKETS_MAX)
    found = rules.groups(
        rules.Handover(r["id"], r["reason"], r["topic"], str(r["subject"] or ""),
                       r["contact_name"]) for r in rows
    )  # fmt: skip
    if not found:
        return None  # no handovers last week: nothing to ask
    raw = await job.api.handover_insights(rules.body(found, week.isoformat()), key=job.key)
    answer = guardrails.read(guardrails.HandoverInsightsAnswer, raw)
    picked = rules.suggestions(answer.insights, found)
    async with workspace_session(sm, job.workspace_id) as s:
        for g in found:
            await repo.save(
                s, job.workspace_id, week=week, reason=g.reason, topic=g.topic, count=g.count,
                ticket_ids=g.ticket_ids, suggestion=picked.get(g.key), action_id=job.action_id,
            )  # fmt: skip
    return raw


HANDLERS: dict[str, ai_jobs.Handler] = {JOB_KIND: handle_job}


# People ------------------------------------------------------------------------------------

HIDDEN = (FeatureState.locked, FeatureState.off, FeatureState.no_access, FeatureState.not_built)


async def _view(s: AsyncSession, cevanos: Cevanos | None, caller: Caller) -> View:
    _, views = await ai_gate.views(s, cevanos, caller)
    return views[Feature.handover_insights]


@dataclass(frozen=True)
class Example:
    id: UUID
    label: str
    subject: str


@dataclass(frozen=True)
class InsightView:
    row: RowMapping
    examples: list[Example]


@dataclass(frozen=True)
class Insights:
    ai_state: str
    reason: str | None
    week: date | None
    items: list[InsightView]


async def _examples(s: AsyncSession, caller: Caller, ids: Sequence[UUID]) -> dict[UUID, Example]:
    rows = await gap_repo.ticket_briefs(s, ids, scope.visible_team(caller))
    return {r["id"]: Example(r["id"], label(r["number"]), str(r["subject"])) for r in rows}


async def insights(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, week: date | None
) -> Insights:
    ai_admin.can_manage(caller)
    if week is not None and week.weekday() != 0:
        raise Invalid("`week` is a Monday, e.g. 2026-11-23.")
    async with workspace_session(sm, caller.workspace_id) as s:
        view = await _view(s, cevanos, caller)
        if view.state in HIDDEN:
            return Insights(view.state.value, view.reason, week, [])
        rows = await repo.insights(s, week)
        found = await _examples(s, caller, list({i for r in rows for i in r["example_ticket_ids"]}))
    items = [InsightView(r, [found[i] for i in r["example_ticket_ids"] if i in found])
             for r in rows]  # fmt: skip
    return Insights(view.state.value, view.reason, rows[0]["week"] if rows else week, items)


def _suggestion_id(raw: Any) -> str:
    try:
        return guardrails.read(guardrails.SuggestionAnswer, raw).id
    except guardrails.BadAnswer as exc:
        raise ai_text.BadAnswer(str(exc)) from None


async def send(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, insight_id: UUID
) -> RowMapping:
    """Rule 4: sent twice, one suggestion (the second gives back the first)."""
    ai_admin.can_manage(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.insight(s, insight_id)
        if row is None:
            raise NotFound(NO_INSIGHT)
        if row["state"] == "sent":
            return row
        if row["state"] == "dismissed":
            raise Conflict("This insight was dismissed.")
        if row["suggestion"] is None:
            raise Conflict("Cevanos made no suggestion for this group.")
        link = await ai_gate.require(s, cevanos, caller, Feature.handover_insights)
    suggestion = dict(row["suggestion"])
    sent = {
        "source": "cedesk_handover_insight", "week": row["week"].isoformat(),
        "reason": row["reason"], "topic": row["topic"], "count": int(row["count"]),
        "text": suggestion.get("text"), "kind": suggestion.get("kind"),
        "article_title": suggestion.get("article_title"),
    }  # fmt: skip

    async def call(_key: str) -> Any:
        return await link.api.send_suggestion(sent, key=f"insight:{insight_id}")

    suggestion_id = await ai.run(sm, caller, Feature.handover_insights, call, _suggestion_id,
                                 ai_text.AI_ASSIST)  # fmt: skip
    async with workspace_session(sm, caller.workspace_id) as s:
        locked = await repo.insight(s, insight_id, lock=True)
        if locked is not None and locked["state"] == "new":
            await repo.mark_sent(s, insight_id, suggestion_id=suggestion_id,
                                 by=caller.member_id, at=datetime.now(UTC))  # fmt: skip
        found = await repo.insight(s, insight_id)
    assert found is not None
    return found


async def dismiss(sm: Sessionmaker, caller: Caller, insight_id: UUID) -> None:
    ai_admin.can_manage(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.insight(s, insight_id, lock=True)
        if row is None:
            raise NotFound(NO_INSIGHT)
        if row["state"] == "sent":
            raise Conflict("This suggestion was already sent to Cevanos.")
        await repo.dismiss(s, insight_id)
