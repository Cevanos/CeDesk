"""AI Triage C27: who could take this ticket. Suggest-only and opt-in (the AI Triage
setting `agent_suggestions`, off by default); deterministic (`domain/agent_recommend.py`).

Needs the right to assign others. Locked like every AI Triage feature when Cevanos is not
connected; the ranking itself never calls Cevanos and sends nothing about agents.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import agent_recommend as rules
from cedesk.helpdesk.domain import ai_triage as triage_rules
from cedesk.helpdesk.domain.ai_features import Feature, FeatureState
from cedesk.helpdesk.domain.ai_triage import Mode
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import ai_triage_assist as repo
from cedesk.helpdesk.repo import ai_triage_signals as signals_repo
from cedesk.helpdesk.repo import catalog as catalog_repo
from cedesk.helpdesk.repo import routing as routing_repo
from cedesk.helpdesk.service import ai_gate, scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.routing import ai_skill_at


async def suggestions(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, ticket_id: UUID
) -> dict[str, Any]:
    """`{"enabled", "recommended": [{member_id, name, score, reasons}]}`."""
    require(caller, Action.assign_others)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await triage_repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound("Ticket not found.")
        cfg = triage_rules.parse_settings(await triage_repo.settings(s))
        _, views = await ai_gate.views(s, cevanos, caller)
        if (
            not cfg.agent_suggestions
            or cfg.mode is Mode.off
            or views[Feature.triage].state is FeatureState.locked
        ):
            return {"enabled": False, "recommended": []}
        team_id = ticket["team_id"]
        max_open = 0
        if team_id is not None:
            agents = list(await routing_repo.team_agents(s, team_id, ticket_id))
            team = await catalog_repo.get_team(s, team_id)
            max_open = int(team["max_open_per_agent"]) if team else 0
        else:  # no team yet: anyone whose role is not scoped to one team
            agents = [a for a in await routing_repo.agents(s) if a["works_on_team_id"] is None]
        ids = [UUID(str(a["id"])) for a in agents]
        intent = ticket["ai_intent"]
        history = await repo.agent_history(s, ids, intent,
                                           now - timedelta(days=rules.HISTORY_DAYS))  # fmt: skip
        away = await repo.on_leave_now(s, ids, now)
        needed: list[str] = []
        if ticket["type_id"] is not None:
            found_type = await catalog_repo.get_type(s, ticket["type_id"])
            if found_type is not None and found_type["required_skill"]:
                needed.append(str(found_type["required_skill"]))
        ai_skill = await signals_repo.ai_skill(s, ticket_id, await ai_skill_at(s))
        if ai_skill and ai_skill not in needed:
            needed.append(ai_skill)
    candidates = []
    for a in agents:
        mid = UUID(str(a["id"]))
        h = history.get(mid)
        open_now = sum(int(n) for n in dict(a["open_by_channel"] or {}).values())
        candidates.append(rules.Candidate(
            member_id=mid, name=str(a["name"]), is_active=bool(a["is_active"]),
            takes_tickets=bool(a["takes_tickets"]), fits_team=bool(a.get("fits_team", True)),
            on_leave=mid in away, status=str(a["status"]), skills=frozenset(a["skills"] or ()),
            open_now=open_now, max_open=max_open,
            same_intent_resolved=int(h["same_intent"]) if h else 0,
            csat_avg=float(h["csat_avg"]) if h and h["csat_avg"] is not None else None,
            csat_count=int(h["csat_count"]) if h else 0,
        ))  # fmt: skip
    found = rules.recommend(candidates, intent=intent, required_skills=needed)
    recommended = [
        {"member_id": str(r.member_id), "name": r.name, "score": r.score,
         "reasons": list(r.reasons)}
        for r in found
    ]  # fmt: skip
    return {"enabled": True, "recommended": recommended}
