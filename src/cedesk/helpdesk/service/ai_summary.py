"""Weekly report summary (AI-native plan Feature 7). Rules in domain/ai_summary.py.

- `run_due` (the worker): for each workspace connected to Cevanos, once the chosen day
  and hour of the week has come, works out last week's numbers and queues one
  `weekly_summary` AI job; a week with too few tickets is stored as "Not enough data
  yet" with no Cevanos call. With no answer (Cevanos down, a bad answer) it asks again
  every hour for 24 hours, then gives up; the week before stays visible with its date.
- `card` (`GET /reports/ai-summary`): for people with the reports right who see every
  team (the numbers are the whole workspace's).
- `regenerate`: at most once an hour.
- `email_text`: what a scheduled report email that opted in adds; nothing if missing.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_summary as rules
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain.ai_features import AiState, Feature
from cedesk.helpdesk.domain.auth import AI_MEMBER, Caller
from cedesk.helpdesk.domain.permissions import Access, Action, Role
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_summary as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.service import ai_admin, ai_gate, ai_jobs, reports, scope, sla
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Forbidden, Invalid, NotFound, TooManyAttempts
from cedesk.helpdesk.service.members import require

logger = logging.getLogger("cedesk.ai")

JOB_KIND = "weekly_summary"
WHOLE_WORKSPACE = "The weekly summary covers every team, so only people who see every team see it."
GAVE_UP = "Cevanos gave no usable summary within 24 hours."


def _reader(workspace_id: UUID) -> Caller:
    """Who works out the numbers in the worker: the reports right and nothing else."""
    access = Access(Role.custom, frozenset({Action.reports}), role_name="Weekly summary")
    return Caller(workspace_id, AI_MEMBER, Role.custom, AI_MEMBER, access=access)


async def _timezone(s: AsyncSession) -> str:
    return (await sla.config(s)).calendar.timezone


async def _setting(s: AsyncSession) -> tuple[int, int]:
    return await repo.setting(s) or (rules.DAY_DEFAULT, rules.HOUR_DEFAULT)


async def numbers_for_week(
    sm: Sessionmaker, workspace_id: UUID, start: date, timezone: str
) -> dict[str, Any]:
    """Only numbers, team names and topics (rule 1): the reports' agent rows are left out."""
    caller = _reader(workspace_id)
    a, b = rules.bounds(start, timezone)
    before_a, before_b = rules.bounds(start - timedelta(days=7), timezone)
    team = await reports.team_report(sm, caller, start=a, end=b)
    before = await reports.team_report(sm, caller, start=before_a, end=before_b)
    metrics = await reports.metrics_report(sm, caller, start=a, end=b)
    async with workspace_session(sm, workspace_id) as s:
        ai = await repo.ai_counts(s, a, b)
    now, was = team.summary, before.summary
    return {
        "period": {"from": start.isoformat(), "to": (start + timedelta(days=6)).isoformat()},
        "tickets": {
            "created": now.created, "created_week_before": was.created,
            "created_change_percent": rules.change_percent(now.created, was.created),
            "resolved": now.resolved, "resolved_week_before": was.resolved,
            "open_now": now.open, "open_breaching_sla": now.open_breaching,
        },
        "first_reply_minutes": now.avg_first_response_minutes,
        "first_reply_minutes_week_before": was.avg_first_response_minutes,
        "resolution_minutes": now.avg_resolution_minutes,
        "first_reply_sla_met_percent": now.first_reply_sla_met_percent,
        "csat": {"ratings": now.csat.ratings, "average": now.csat.average,
                 "happy_percent": now.csat.happy_percent},
        "one_touch_percent": metrics.summary.one_touch_percent,
        "reopen_rate_percent": metrics.summary.reopen_rate_percent,
        "teams": [
            {"name": t.name, "created": t.created, "resolved": t.resolved, "open": t.open,
             "first_reply_minutes": t.avg_first_response_minutes}
            for t in sorted(team.teams, key=lambda t: -t.created)[: rules.TEAMS_MAX]
        ],
        "topics": [
            {"topic": t.label, "created": t.created}
            for t in sorted(metrics.topics, key=lambda t: -t.created)
            if t.value is not None and t.created
        ][: rules.TOPICS_MAX],
        "ai_actions": ai,
    }  # fmt: skip


async def _ask(
    sm: Sessionmaker, workspace_id: UUID, start: date, timezone: str, now: datetime,
    *, regenerate: bool = False,
) -> UUID | None:  # fmt: skip
    """Works the week out and queues the job; None when there is too little data."""
    numbers = await numbers_for_week(sm, workspace_id, start, timezone)
    enough = numbers["tickets"]["created"] >= rules.MIN_TICKETS
    async with workspace_session(sm, workspace_id) as s:
        summary_id = await repo.ask(
            s, workspace_id, start, numbers, now=now,
            state="waiting" if enough else "not_enough_data", regenerate=regenerate,
        )  # fmt: skip
    if not enough:  # rule 6: no Cevanos call, no credits
        return None
    return await ai_jobs.enqueue(
        sm, workspace_id, Feature.weekly_summary, JOB_KIND, target_id=summary_id,
        dedupe_key=f"{JOB_KIND}:{start.isoformat()}",
    )  # fmt: skip


async def _workspace(
    sm: Sessionmaker, cevanos: Cevanos | None, workspace_id: UUID, now: datetime
) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        if not await ai_repo.has_connection(s):
            return False
        timezone = await _timezone(s)
        day, hour = await _setting(s)
        start = rules.last_week(now, timezone)
        due = rules.due_at(start, timezone, day, hour)
        if now < due:
            return False
        row = await repo.get(s, start)
        if row is not None and row["state"] in ("ready", "not_enough_data", "failed"):
            return False
        # The 24 hours of asking again start at the latest ask: a regenerate of an older
        # week gets its own retries instead of being given up on at the next pass.
        if row is not None:
            asked_at = max(row["created_at"], row["regenerated_at"] or row["created_at"])
            if asked_at < now - timedelta(hours=rules.GIVE_UP_HOURS):
                await repo.give_up(s, start, GAVE_UP)
                return False
        tried = row["tried_at"] if row is not None else None
        if tried is not None and now - tried < timedelta(seconds=rules.RETRY_SECONDS):
            return False
        state = await ai_gate.state(s, cevanos, workspace_id, now)
        if state not in (AiState.ok, AiState.down, AiState.daily_cap):
            return False  # not connected, off, out of credits: no job
    await _ask(sm, workspace_id, start, timezone, now)
    return True


async def run_due(sm: Sessionmaker, cevanos: Cevanos | None, now: datetime | None = None) -> int:
    """The worker: how many workspaces were asked for their summary."""
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    asked = 0
    for ws in ids:
        try:
            asked += await _workspace(sm, cevanos, ws, now)
        except Exception:
            logger.exception("weekly summary failed", extra={"workspace_id": ws})
    return asked


async def handle_job(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """The worker's `weekly_summary` job: the stored numbers → Cevanos → checked → stored."""
    assert job.target_id is not None
    async with workspace_session(sm, job.workspace_id) as s:
        row = await repo.by_id(s, job.target_id)
    if row is None:
        return None
    numbers = dict(row["numbers"])
    raw = await job.api.report_summary({"numbers": numbers}, key=job.key)
    try:
        answer = guardrails.read(guardrails.ReportSummaryAnswer, raw)
        shown, suggestion = rules.checked(answer.text, answer.suggestion, numbers)
    except (guardrails.BadAnswer, ValueError) as exc:
        async with workspace_session(sm, job.workspace_id) as s:
            await repo.note_error(s, row["id"], str(exc))
        raise
    async with workspace_session(sm, job.workspace_id) as s:
        await repo.save_ready(s, row["id"], text_=shown, suggestion=suggestion,
                              action_id=job.action_id)  # fmt: skip
    return raw


HANDLERS: dict[str, ai_jobs.Handler] = {JOB_KIND: handle_job}


# People ------------------------------------------------------------------------------------


def _whole_workspace(caller: Caller) -> None:
    require(caller, Action.reports)
    if scope.visible_team(caller) is not None:
        raise Forbidden(WHOLE_WORKSPACE)


@dataclass(frozen=True)
class Card:
    ai_state: str  # the feature for this person: available, locked, off, paused, ...
    reason: str | None
    period_start: date
    period_end: date
    state: str  # waiting, ready, not_enough_data, failed
    text: str | None
    suggestion: str | None
    numbers: dict[str, Any]
    created_at: datetime
    updated_at: datetime


async def card(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, week: date | None
) -> Card:
    _whole_workspace(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        _, views = await ai_gate.views(s, cevanos, caller)
        row = await (repo.get(s, rules.week_of(week)) if week else repo.latest(s))
    if row is None:
        raise NotFound("No summary for that week yet.")
    view = views[Feature.weekly_summary]
    hidden = view.state.value in ("locked", "off", "no_access", "not_built")
    return Card(
        view.state.value, view.reason, row["period_start"], row["period_end"], row["state"],
        None if hidden else row["text"], None if hidden else row["suggestion"],
        dict(row["numbers"]), row["created_at"], row["updated_at"],
    )  # fmt: skip


async def regenerate(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller
) -> tuple[UUID | None, str]:
    """Last week's summary asked for again: (the job, the row's state)."""
    _whole_workspace(caller)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await ai_gate.require(s, cevanos, caller, Feature.weekly_summary)
        timezone = await _timezone(s)
        start = rules.last_week(now, timezone)
        row = await repo.get(s, start)
    last = row["regenerated_at"] if row is not None else None
    if last is not None and now - last < timedelta(seconds=rules.REGENERATE_SECONDS):
        wait = rules.REGENERATE_SECONDS - int((now - last).total_seconds())
        raise TooManyAttempts("The summary can be made again once an hour.", retry_after=wait)
    job = await _ask(sm, caller.workspace_id, start, timezone, now, regenerate=True)
    return job, "waiting" if job is not None else "not_enough_data"


@dataclass(frozen=True)
class Setting:
    day: int
    hour: int
    timezone: str


async def setting(sm: Sessionmaker, caller: Caller) -> Setting:
    require(caller, Action.reports)
    async with workspace_session(sm, caller.workspace_id) as s:
        day, hour = await _setting(s)
        return Setting(day, hour, await _timezone(s))


async def save_setting(sm: Sessionmaker, caller: Caller, *, day: int, hour: int) -> Setting:
    ai_admin.can_manage(caller)
    try:
        rules.check_setting(day, hour)
    except rules.BadSetting as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.save_setting(s, caller.workspace_id, day=day, hour=hour,
                                member_id=caller.member_id)  # fmt: skip
        return Setting(day, hour, await _timezone(s))


async def email_text(s: AsyncSession, now: datetime) -> str | None:
    """Last week's summary for a scheduled report email that opted in; None if missing."""
    if not await ai_repo.has_connection(s):
        return None
    row = await repo.get(s, rules.last_week(now, await _timezone(s)))
    if row is None or row["text"] is None:
        return None
    lines = [f"Summary of the week {row['period_start']} to {row['period_end']} (AI):",
             str(row["text"])]  # fmt: skip
    if row["suggestion"]:
        lines.append(f"Suggestion: {row['suggestion']}")
    return "\n".join(lines)
