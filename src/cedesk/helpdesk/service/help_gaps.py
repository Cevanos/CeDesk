"""Help-center gaps (AI-native plan Feature 9). Rules in domain/help_gaps.py.

Without Cevanos:
- `record_miss`: the public help center's search found nothing (from service/articles.py).
- `search_misses`: the list, for people who manage articles (`settings`).
- `vote_reasons`: why visitors said "not helpful".
- `prune_everywhere`: searches older than 90 days, daily.

With Cevanos:
- `run_due` (the worker): once a day per connected workspace (AI on), one `help_gaps` job.
- `handle_job`: ticket subjects (redacted), the searches and the article titles go to
  Cevanos `knowledge/gaps`; the checked gaps replace the open ones. Then, for at most 5
  articles with many "not helpful" votes, Cevanos `articles/draft` suggests an edit.
- `gaps`, `draft_article`, `dismiss`, `edit_suggestion`: for people with `settings`.
  "Create draft article" makes a draft through the normal article service: the AI never
  publishes.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import articles as article_rules
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain import help_gaps as rules
from cedesk.helpdesk.domain.ai_features import AiState, Feature, FeatureState, View
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.reports import in_utc
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import help_gaps as repo
from cedesk.helpdesk.service import ai_gate, ai_jobs, articles, scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import (
    AiOff,
    CevanosNotConnected,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
)
from cedesk.helpdesk.service.members import require

logger = logging.getLogger("cedesk.ai")

JOB_KIND = "help_gaps"
NO_GAP = "No such gap."


# Without Cevanos ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Miss:
    query: str
    count: int
    visitors: int
    last_at: datetime
    locales: list[str]


async def search_misses(
    sm: Sessionmaker, caller: Caller, start: datetime | None, end: datetime | None
) -> list[Miss]:
    require(caller, Action.settings)
    end = in_utc(end) or datetime.now(UTC)
    start = in_utc(start) or end - rules.LOOK_BACK
    if start >= end:
        raise Invalid("`from` must be before `to`.")
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.misses(s, start, end, 200)
    return [Miss(str(r["query"]), int(r["count"]), int(r["visitors"]), r["last_at"],
                 list(r["locales"] or [])) for r in rows]  # fmt: skip


async def vote_reasons(sm: Sessionmaker, caller: Caller, article_id: UUID) -> Sequence[RowMapping]:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.vote_reasons(s, article_id, 100)


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    before = (now or datetime.now(UTC)) - rules.MISS_KEEP
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for ws in ids:
        async with workspace_session(sm, ws) as s:
            gone += await repo.prune_misses(s, before)
    return gone


# The nightly check -------------------------------------------------------------------------


async def _workspace(
    sm: Sessionmaker, cevanos: Cevanos | None, workspace_id: UUID, now: datetime
) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        if not await ai_repo.has_connection(s):
            return False
        last = await repo.ran_at(s)
        if last is not None and now - last < rules.RUN_EVERY:
            return False
        state = await ai_gate.state(s, cevanos, workspace_id, now)
        if state not in (AiState.ok, AiState.down, AiState.daily_cap):
            return False
        await repo.set_ran_at(s, workspace_id, now)
    job = await ai_jobs.enqueue(sm, workspace_id, Feature.help_gaps, JOB_KIND,
                                dedupe_key=f"{JOB_KIND}:{now.date().isoformat()}")  # fmt: skip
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
            logger.exception("help-center gaps failed", extra={"workspace_id": ws})
    return queued


async def _body(s: AsyncSession, now: datetime) -> tuple[dict[str, Any], dict[str, int]]:
    since = now - rules.LOOK_BACK
    tickets = await repo.recent_subjects(s, since, rules.TICKETS_MAX)
    misses = await repo.misses(s, since, now, rules.SEARCHES_MAX)
    titles = await repo.article_titles(s, rules.ARTICLES_MAX)
    counts = {str(m["query"]): int(m["count"]) for m in misses}
    return {
        "tickets": [{"id": str(t["id"]), "subject": rules.subject(str(t["subject"]))}
                    for t in tickets],
        "searches": [{"query": q, "count": n} for q, n in counts.items()],
        "articles": [{"id": str(a["id"]), "title": str(a["title"])} for a in titles],
    }, counts  # fmt: skip


async def handle_job(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    now = datetime.now(UTC)
    async with workspace_session(sm, job.workspace_id) as s:
        body, counts = await _body(s, now)
        known = [a["title"] for a in body["articles"]] + await repo.kept_gap_titles(s)
    raw = None
    if body["tickets"] or body["searches"]:
        raw = await job.api.knowledge_gaps(body, key=job.key)
        answer = guardrails.read(guardrails.GapsAnswer, raw)
        offered = [UUID(t["id"]) for t in body["tickets"]]
        found = rules.check_gaps(answer.gaps, offered, counts, known)
        async with workspace_session(sm, job.workspace_id) as s:
            await repo.replace_open_gaps(s, job.workspace_id, found, job.action_id)
    async with workspace_session(sm, job.workspace_id) as s:
        weak = await repo.edit_candidates(s, now - rules.LOOK_BACK, rules.EDIT_MIN_NOT_HELPFUL,
                                          rules.EDITS_PER_NIGHT * 4)  # fmt: skip
    asked = 0
    for row in weak:
        if asked >= rules.EDITS_PER_NIGHT:
            break
        if not rules.needs_edit(int(row["helpful"]), int(row["not_helpful"])):
            continue
        async with workspace_session(sm, job.workspace_id) as s:
            reasons = [str(r["reason"]) for r in
                       await repo.vote_reasons(s, row["id"], rules.EDIT_REASONS)]  # fmt: skip
        sent = {"article": {"title": str(row["title"]), "body": str(row["body"])[:20_000]},
                "not_helpful": int(row["not_helpful"]), "helpful": int(row["helpful"]),
                "reasons": [ai_text.clean(r) for r in reasons]}  # fmt: skip
        asked += 1
        edit_raw = await job.api.article_draft(sent, key=f"{job.key}:e{asked}")
        try:
            edit = rules.check_edit(
                guardrails.read(guardrails.ArticleAnswer, edit_raw).model_dump()
            )
        except (guardrails.BadAnswer, ValueError):
            continue
        async with workspace_session(sm, job.workspace_id) as s:
            await repo.save_edit(
                s, job.workspace_id, row["id"], edit, not_helpful=int(row["not_helpful"]),
                action_id=job.action_id,
            )  # fmt: skip
        raw = raw or edit_raw
    return raw


HANDLERS: dict[str, ai_jobs.Handler] = {JOB_KIND: handle_job}


# People ------------------------------------------------------------------------------------

HIDDEN = (FeatureState.locked, FeatureState.off, FeatureState.no_access, FeatureState.not_built)


async def _view(s: AsyncSession, cevanos: Cevanos | None, caller: Caller) -> View:
    _, views = await ai_gate.views(s, cevanos, caller)
    return views[Feature.help_gaps]


def _usable(view: View) -> None:
    """Stored suggestions spend no credits, so only locked, off or no access refuse."""
    if view.state is FeatureState.locked:
        raise CevanosNotConnected(ai_text.NOT_CONNECTED)
    if view.state is FeatureState.off:
        raise AiOff(view.reason or "AI is switched off.")
    if view.state in (FeatureState.no_access, FeatureState.not_built):
        raise Forbidden(view.reason or "Your role can't use this.")


@dataclass(frozen=True)
class Example:
    id: UUID
    label: str
    subject: str


@dataclass(frozen=True)
class GapView:
    row: RowMapping
    examples: list[Example]  # the example tickets this person may open


@dataclass(frozen=True)
class Gaps:
    ai_state: str
    reason: str | None
    items: list[GapView]


async def _examples(s: AsyncSession, caller: Caller, ids: Sequence[UUID]) -> dict[UUID, Example]:
    rows = await repo.ticket_briefs(s, ids, scope.visible_team(caller))
    return {r["id"]: Example(r["id"], label(r["number"]), str(r["subject"])) for r in rows}


async def gaps(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, state: str | None
) -> Gaps:
    require(caller, Action.settings)
    if state is not None and state not in ("open", "drafted", "dismissed"):
        raise Invalid("state is open, drafted or dismissed.")
    async with workspace_session(sm, caller.workspace_id) as s:
        view = await _view(s, cevanos, caller)
        if view.state in HIDDEN:
            return Gaps(view.state.value, view.reason, [])
        rows = await repo.gaps(s, state)
        ids = {i for r in rows for i in r["example_ticket_ids"]}
        found = await _examples(s, caller, list(ids))
    items = [GapView(r, [found[i] for i in r["example_ticket_ids"] if i in found]) for r in rows]
    return Gaps(view.state.value, view.reason, items)


async def draft_article(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, gap_id: UUID
) -> RowMapping:
    """A draft article from the gap's draft, through the article service (never published)."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        _usable(await _view(s, cevanos, caller))
        row = await repo.gap(s, gap_id)
    if row is None:
        raise NotFound(NO_GAP)
    if row["state"] != "open":
        raise Conflict("This gap was already drafted or dismissed.")
    title = row["draft_title"] or row["title"]
    body = row["draft_body"] or ""
    article = await articles.create_article(
        sm, caller, title=title, body=body, status=article_rules.ArticleStatus.draft,
        category_id=None,
    )  # fmt: skip
    async with workspace_session(sm, caller.workspace_id) as s:
        locked = await repo.gap(s, gap_id, lock=True)
        if locked is None or locked["state"] != "open":
            raise Conflict("This gap was already drafted or dismissed.")
        await repo.set_gap_state(s, gap_id, "drafted", article["id"])
    return article


async def dismiss(sm: Sessionmaker, caller: Caller, gap_id: UUID) -> None:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.gap(s, gap_id, lock=True)
        if row is None:
            raise NotFound(NO_GAP)
        if row["state"] == "open":
            await repo.set_gap_state(s, gap_id, "dismissed")


async def edit_suggestion(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, article_id: UUID
) -> RowMapping:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        _usable(await _view(s, cevanos, caller))
        found = await repo.edit_for(s, article_id)
    if found is None:
        raise NotFound("No suggested edit for this article.")
    return found
