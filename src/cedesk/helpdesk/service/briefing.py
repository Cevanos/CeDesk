"""Today briefing (AI-native plan Feature 1). Ranking in domain/briefing.py.

`GET /briefing` reads the "needs you" list from CeDesk data each time, with the caller's
rights and team, so it loads while Cevanos is down (`state` then says why the sentence is
missing). The one-sentence summary is written by a worker job (`briefing_summary`) at
most every 10 minutes, and only for a workspace someone opened the briefing in: opening
it is what queues the job, so idle workspaces cost no AI calls.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import briefing as rules
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain.ai_features import AiState, Feature, FeatureState
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.briefing import Button, Item, Rank
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import briefing as repo
from cedesk.helpdesk.service import ai_gate, ai_jobs, scope, ticket_tools
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.members import require

JOB_KIND = "briefing_summary"
API = "/api/v1"


@dataclass(frozen=True)
class Briefing:
    state: str
    built_at: datetime | None
    summary: str | None
    since: dict[str, int]
    needs_you: list[Item]
    next_cursor: str | None


def _ticket(n: Any) -> str:
    return f"#{n}" if n is not None else "a ticket"


def _open(ticket_id: UUID) -> Button:
    return Button("Open", "GET", f"{API}/tickets/{ticket_id}")


async def _items(sm: Sessionmaker, caller: Caller, team: UUID | None, now: datetime) -> list[Item]:
    items: list[Item] = []
    for a in await ticket_tools.waiting_approvals(sm, caller):  # theirs, or holds (`approve`)
        money = f" ({a['amount']} {a['currency']})" if a["amount"] is not None else ""
        decide = Button("Decide", "POST", f"{API}/approvals/{a['id']}/decide")
        items.append(Item(
            "approval", a["id"], a["ticket_id"], f"{a['what']}{money}",
            f"Waiting for your decision on {_ticket(a['ticket_number'])}", Rank.approval,
            a["created_at"], (decide, _open(a["ticket_id"])),
        ))  # fmt: skip
    async with workspace_session(sm, caller.workspace_id) as s:
        me = caller.member_id
        for t in await repo.sla_tickets(s, me, team, now):
            due, created = t["sla_due_at"], t["created_at"]
            if due <= now:
                rank, why = Rank.sla_breached, "SLA breached"
            elif rules.sla_close(due, created, now):
                rank, why = Rank.sla_close, "SLA due soon"
            else:
                continue
            title = f"#{t['number']} {t['subject']}"
            items.append(Item("sla", t["id"], t["id"], title, why, rank, due, (_open(t["id"]),)))
        for t in await repo.escalated(s, me, team):
            reasons = ", ".join(r.replace("_", " ") for r in t["escalation_reasons"] or ())
            items.append(Item(
                "escalation", t["id"], t["id"], f"#{t['number']} {t['subject']}",
                f"Escalated: {reasons or 'needs a supervisor'}", Rank.sla_breached,
                t["escalated_at"], (_open(t["id"]),),
            ))  # fmt: skip
        for t in await repo.sla_at_risk(s, me, team):
            items.append(Item(
                "sla_risk", t["id"], t["id"], f"#{t['number']} {t['subject']}",
                "SLA likely to be missed", Rank.sla_close, t["sla_due_at"], (_open(t["id"]),),
            ))  # fmt: skip
        for d in await repo.ready_drafts(s, me, team):
            low = float(d["confidence"]) < rules.LOW
            items.append(Item(
                "draft", d['id'], d['ticket_id'], f"#{d['number']} {d['subject']}",
                "AI draft to check: low confidence" if low else "AI draft ready to send",
                Rank.draft_low if low else Rank.draft, d['created_at'],
                (Button("Review draft", "GET", f"{API}/tickets/{d['ticket_id']}/ai-draft"),),
            ))  # fmt: skip
        for p in await repo.proposals(s, me, team):
            path = f"{API}/ai/actions/{p['id']}"
            items.append(Item(
                "proposal", p['id'], p['ticket_id'], f"#{p['number']} {p['subject']}",
                f"The AI suggests: {p['kind']}" + (f" ({p['reason']})" if p['reason'] else ""),
                Rank.proposal, p['created_at'],
                (Button("Approve", "POST", f"{path}/approve"),
                 Button("Reject", "POST", f"{path}/reject")),
            ))  # fmt: skip
        for i in await repo.incidents(s, team):
            items.append(Item(
                "incident", i['id'], None, f"Incident {i['number']}: {i['title']}",
                "Suggested incident to confirm" if i['state'] == "suggested" else "Open incident",
                Rank.incident, i['created_at'],
                (Button("Open", "GET", f"{API}/incidents/{i['id']}"),),
            ))  # fmt: skip
        if caller.can(Action.manage_ai):
            for f in await repo.failed_actions(s, now - timedelta(days=1)):
                items.append(Item(
                    "ai_failed", f["id"], f["ticket_id"],
                    f"AI {f['kind']} on {_ticket(f['number'])} failed",
                    str(f["error"] or "It could not be carried out"), Rank.ai_failed,
                    f["finished_at"],
                    (Button("See", "GET", f"{API}/ai/actions/{f['id']}"),),
                ))  # fmt: skip
    return rules.ranked(items)


def _state(found: AiState, views: dict[Feature, Any]) -> str:
    if found is not AiState.ok:
        return found.value
    view = views.get(Feature.briefing)
    if view is None or view.state is FeatureState.available:
        return "ok"
    return str(view.state.value)


async def today(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    caller: Caller,
    *,
    team_id: UUID | None = None,
    cursor: str | None = None,
) -> Briefing:
    require(caller, Action.read_ticket)
    now = datetime.now(UTC)
    team = scope.visible_team(caller) or team_id
    items, next_cursor = rules.page(await _items(sm, caller, team, now), cursor)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.stored(s)
        found, views = await ai_gate.views(s, cevanos, caller)
        since = rules.facts(dict(row["numbers"]) if row is not None else {})
        if row is None:
            since = rules.facts(await repo.numbers(s, now - timedelta(days=1)))
    state = _state(found, views)
    stale = row is None or (now - row["built_at"]).total_seconds() >= rules.REFRESH_SECONDS
    if state == "ok" and stale:
        await ai_jobs.enqueue(sm, caller.workspace_id, Feature.briefing, JOB_KIND,
                              dedupe_key="briefing")  # fmt: skip
    return Briefing(
        state=state,
        built_at=row["built_at"] if row is not None else None,
        summary=row["summary"] if row is not None and state == "ok" else None,
        since=since,
        needs_you=items,
        next_cursor=next_cursor,
    )


async def handle_job(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """The worker's `briefing_summary` job: counts → Cevanos's sentence → stored."""
    now = datetime.now(UTC)
    async with workspace_session(sm, job.workspace_id) as s:
        numbers = rules.facts(await repo.numbers(s, now - timedelta(days=1)))
    raw = await job.api.briefing({"numbers": numbers, "period_hours": 24}, key=job.key)
    answer = guardrails.read(guardrails.SentenceAnswer, raw)
    summary = guardrails.check_reply(answer.text, guardrails.DEFAULT)
    async with workspace_session(sm, job.workspace_id) as s:
        await repo.save(s, job.workspace_id, built_at=now, numbers=numbers,
                        summary=summary.text[:600] if not summary.problems else None)  # fmt: skip
    return raw


HANDLERS: dict[str, ai_jobs.Handler] = {JOB_KIND: handle_job}
