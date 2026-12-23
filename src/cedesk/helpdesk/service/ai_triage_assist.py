"""AI Triage, Phase 3: help for the agent on a ticket (C28 next action, C29 AI may
resolve, C30 macros, C31 articles). Suggest-only: nothing here changes a ticket.

What the latest run said is checked again when it is shown: a macro deleted or an
article unpublished since is left out, and each block needs its display threshold.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain import ai_triage_assist as assist
from cedesk.helpdesk.domain.ai_triage import Mode
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import ai_triage_assist as repo
from cedesk.helpdesk.service import scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound
from cedesk.helpdesk.service.members import require


def _ids(values: Any) -> list[UUID]:
    out: list[UUID] = []
    for value in values:
        try:
            out.append(UUID(str(value)))
        except ValueError:
            continue
    return out


async def _macros(
    s: AsyncSession, intent: str | None, ai_picks: list[Mapping[str, Any]], floor: float,
    now: datetime,
) -> list[dict[str, Any]]:  # fmt: skip
    history: list[Mapping[Any, Any]] = []
    if intent:
        history = list(await repo.macros_used_for(
            s, intent, now - timedelta(days=assist.MACRO_HISTORY_DAYS),
            min_uses=assist.MACRO_MIN_USES, limit=assist.SUGGESTIONS_MAX,
        ))  # fmt: skip
    names = await repo.macros_named(
        s, _ids([*(h["id"] for h in history), *(p.get("value") for p in ai_picks)])
    )
    return assist.merge_macros(ai_picks, history, names, floor)


async def view(
    s: AsyncSession, ticket: Mapping[Any, Any], latest: Mapping[Any, Any] | None,
    cfg: rules.Settings, now: datetime | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The Phase 3 block of the triage read."""
    now = now or datetime.now(UTC)
    run: Mapping[Any, Any] = latest or {}
    out: dict[str, Any] = {"next_action": None, "macros": [], "articles": [],
                           "ai_resolvable": run.get("ai_resolvable")}  # fmt: skip
    action = run.get("next_action")
    if isinstance(action, dict) and float(action.get("confidence") or 0) >= cfg.threshold(
        "next_action"
    ):
        shown = dict(action)
        if shown.get("macro_id") is not None:
            named = await repo.macros_named(s, _ids([shown["macro_id"]]))
            shown["macro_name"] = named.get(str(shown["macro_id"]))
        if shown.get("macro_id") is None or shown.get("macro_name") is not None:
            out["next_action"] = shown  # an action whose macro is gone is not shown
    out["macros"] = await _macros(
        s, ticket.get("ai_intent"), list(run.get("macro_suggestions") or []),
        cfg.threshold("macro_suggestions"), now,
    )  # fmt: skip
    picks = assist.shown(run.get("article_suggestions"), cfg.threshold("article_suggestions"))
    found = await repo.published_articles(s, _ids(p.get("value") for p in picks))
    out["articles"] = [
        {"article_id": str(p["value"]), "title": str(found[str(p["value"])]["title"]),
         "slug": found[str(p["value"])]["slug"], "confidence": p["confidence"]}
        for p in picks
        if str(p["value"]) in found
    ]  # fmt: skip
    return out


async def macro_suggestions(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID
) -> list[dict[str, Any]]:
    """GET /tickets/{id}/macro-suggestions: what people ran for this intent, and the AI's
    picks (never in Observe for those who may not see it, D21). Suggest-only."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await triage_repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound("Ticket not found.")
        cfg = rules.parse_settings(await triage_repo.settings(s))
        sees_ai = (
            cfg.mode is not Mode.observe
            or cfg.observe_visible_to_agents
            or caller.can(Action.manage_ai)
        )
        picks: list[Mapping[str, Any]] = []
        if sees_ai and cfg.mode is not Mode.off:
            latest = await triage_repo.latest_applied(s, ticket_id)
            if latest is not None:
                picks = list(latest["macro_suggestions"] or [])
        return await _macros(s, ticket["ai_intent"], picks,
                             cfg.threshold("macro_suggestions"), datetime.now(UTC))  # fmt: skip
