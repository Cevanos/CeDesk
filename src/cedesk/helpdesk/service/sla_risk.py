"""SLA breach risk (plan C20): a worker pass over each workspace's open tickets. No AI
call and no Cevanos needed; the AI's complexity is used only when AI Triage gave one.
One workspace, one transaction; one workspace failing never stops the others."""

import logging
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import sla_risk as rules
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import sla_risk as repo
from cedesk.helpdesk.service.auth import Sessionmaker

logger = logging.getLogger(__name__)


async def score_workspace(sm: Sessionmaker, workspace_id: UUID, now: datetime | None = None) -> int:
    """How many tickets were scored."""
    now = now or datetime.now(UTC)
    async with workspace_session(sm, workspace_id) as s:
        rows = await repo.running(s, rules.TICKETS_PER_PASS)
        history = await repo.medians(s, now)
        free = await repo.agents_free(s)
        ahead: dict[str | None, int] = defaultdict(int)  # rows come soonest-due first
        scores: dict[UUID, tuple[str, dict[str, Any]]] = {}
        for r in rows:
            team = str(r["team_id"]) if r["team_id"] else None
            clock = "first_reply" if r["first_reply_at"] is None else "resolve"
            median, n = history.get((team, clock), (None, 0))
            found = rules.estimate(
                rules.Inputs(
                    time_left_minutes=(r["sla_due_at"] - now).total_seconds() / 60,
                    median_minutes=median,
                    history=n,
                    queue_ahead=ahead[team],
                    agents_free=free.get(team, 0) if team else 0,
                    complexity=r["complexity"],
                )
            )
            ahead[team] += 1
            if found is None:
                continue
            scores[r["id"]] = (found.risk.value, {
                "eta_minutes": found.eta_minutes,
                "time_left_minutes": found.time_left_minutes,
                "factors": list(found.factors),
            })  # fmt: skip
        await repo.save(s, scores, now)
    return len(scores)


async def score_everywhere(sm: Sessionmaker) -> int:
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    total = 0
    for ws in workspace_ids:
        try:
            total += await score_workspace(sm, ws)
        except Exception:  # one workspace never stops the others
            logger.exception("SLA risk pass failed", extra={"workspace_id": str(ws)})
    return total
