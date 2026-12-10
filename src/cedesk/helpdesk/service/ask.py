"""The "ask or tell" box (AI-native plan Feature 6). Rules in domain/ask.py.

- `ask`: the gate first (locked without Cevanos), 30 a minute per person. Cevanos gets the
  sentence, the intent schema and the team and member names, never ticket or customer
  data, and answers an intent. CeDesk runs it as the person (rule 2):
  - `search`: the matching tickets in the person's team scope (count and the newest 50);
  - `question`: the report, needing `reports` (403 otherwise); Cevanos then phrases the
    numbers CeDesk worked out. A phrase with a number CeDesk didn't work out is not shown:
    CeDesk's own plain sentence is (rule 5). Phrasing failing changes nothing either.
  - `change`: needs `bulk_edit` and the right for that change; a preview (count, the
    newest 50) and a proposal; more than 200 tickets is 422 (rule 3).
- `confirm` (never locked: no AI call): the same person, within 30 minutes, once. Each
  ticket is changed through the ticket's own rules as that person; each changed one gets
  an action in the AI action log (feature `ask`) with Undo (rule 4). Failures are listed.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import ai_log as log_rules
from cedesk.helpdesk.domain import ask as rules
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ask as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai, ai_gate, report_engine, scope, tickets
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import (
    Conflict,
    Forbidden,
    Gone,
    Invalid,
    NotFound,
    ServiceError,
    TooManyAttempts,
)
from cedesk.helpdesk.service.members import require

TOO_FAST = "That's a lot of questions: wait a minute."
NO_REPORTS = "Your role can't see reports, so I can't answer that."
NO_BULK = "Your role can't change many tickets at once."
NOT_FOUND = "No such proposal."
DONE_ALREADY = "This change was confirmed already."
EXPIRED = "This proposal is older than 30 minutes: ask again."
GROUPS_SENT = 10


def _read_intent(raw: Any) -> guardrails.IntentAnswer:
    try:
        return guardrails.read(guardrails.IntentAnswer, raw)
    except guardrails.BadAnswer as exc:
        raise ai_text.BadAnswer(str(exc)) from None


def _read_sentence(raw: Any) -> guardrails.SentenceAnswer:
    try:
        return guardrails.read(guardrails.SentenceAnswer, raw)
    except guardrails.BadAnswer as exc:
        raise ai_text.BadAnswer(str(exc)) from None


@dataclass(frozen=True)
class Answer:
    id: UUID
    type: str
    message: str | None = None
    filter: dict[str, Any] | None = None
    list_filter: dict[str, Any] | None = None
    count: int | None = None
    tickets: list[RowMapping] = field(default_factory=list)
    report: dict[str, Any] | None = None
    phrased_by_ai: bool = False
    change: dict[str, Any] | None = None
    proposal_id: UUID | None = None
    reversible: bool = False


def _names(offered: Mapping[str, list[dict[str, str]]]) -> rules.Names:
    return rules.Names(
        teams=frozenset(t["id"] for t in offered["teams"]),
        members=frozenset(m["id"] for m in offered["members"]),
    )


def _may_change(caller: Caller, change: rules.Change) -> None:
    if not caller.can(Action.bulk_edit):
        raise Forbidden(NO_BULK)
    if change.kind is Kind.assign:
        mine = change.value == str(caller.member_id)
        require(caller, Action.assign_self if mine else Action.assign_others)
    else:
        require(caller, Action.change_fields)
        if change.kind is Kind.route:
            require(caller, Action.assign_others)


async def ask(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    caller: Caller,
    *,
    text: str,
    report_timeout_ms: int,
    slots: report_engine.ReportSlots | None,
) -> Answer:
    require(caller, Action.read_ticket)
    try:
        sentence = rules.check_text(text)
    except rules.BadIntent as exc:
        raise Invalid(str(exc)) from None
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        link = await ai_gate.require(s, cevanos, caller, Feature.ask)
        if await repo.asked_since(s, caller.member_id, now - timedelta(minutes=1)) >= (
            rules.PER_MINUTE
        ):
            raise TooManyAttempts(TOO_FAST, retry_after=60)
        ask_id = await repo.insert(s, caller.workspace_id, caller.member_id, sentence)
        offered = await repo.names(s)
    body = {"text": sentence, "schema": rules.SCHEMA, "names": offered,
            "today": now.date().isoformat()}  # fmt: skip
    try:
        answer = await ai.run(
            sm, caller, Feature.ask, lambda key: link.api.ask_classify(body, key=key),
            _read_intent, ai_text.AI_ASSIST,
        )  # fmt: skip
        intent = rules.parse_intent(answer.model_dump(), _names(offered))
        if intent.type == "search":
            return await _search(sm, caller, ask_id, intent)
        if intent.type == "question":
            return await _question(sm, caller, ask_id, intent, sentence, link.api,
                                   report_timeout_ms, slots)  # fmt: skip
        if intent.type == "change":
            return await _change(sm, caller, ask_id, intent)
    except Exception:
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.fail(s, ask_id)
        raise
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.save(s, ask_id, type_=intent.type, intent=intent.stored(), outcome="answered")
    return Answer(ask_id, intent.type, message=intent.reason)


async def _search(sm: Sessionmaker, caller: Caller, ask_id: UUID, intent: rules.Intent) -> Answer:
    assert intent.filter is not None
    async with workspace_session(sm, caller.workspace_id) as s:
        count, rows = await repo.matching(
            s, intent.filter, me=caller.member_id, visible_team=scope.visible_team(caller),
            limit=rules.SHOWN,
        )  # fmt: skip
        await repo.save(s, ask_id, type_="search", intent=intent.stored(), outcome="answered")
    return Answer(ask_id, "search", filter=intent.filter.stored(),
                  list_filter=intent.filter.list_filter(), count=count,
                  tickets=list(rows))  # fmt: skip


def _numbers(result: report_engine.Result) -> dict[str, Any]:
    return {
        "metric": result.label, "unit": result.unit, "group_by": result.group_by,
        "from": result.start.date().isoformat() if result.start else None,
        "to": result.end.date().isoformat() if result.end else None,
        "total": result.total, "count": result.total_n,
        "groups": [{"label": g.label, "value": g.value} for g in result.groups[:GROUPS_SENT]],
    }  # fmt: skip


async def _question(
    sm: Sessionmaker, caller: Caller, ask_id: UUID, intent: rules.Intent, sentence: str,
    api: Any, timeout_ms: int, slots: report_engine.ReportSlots | None,
) -> Answer:  # fmt: skip
    assert intent.report is not None
    if not caller.can(Action.reports):
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.save(s, ask_id, type_="question", intent=intent.stored(),
                            outcome="answered")  # fmt: skip
        raise Forbidden(NO_REPORTS)
    result = await report_engine.run(sm, caller, intent.report, timeout_ms=timeout_ms,
                                     slots=slots)  # fmt: skip
    numbers = _numbers(result)
    period = f"from {numbers['from']} to {numbers['to']}" if numbers["from"] else "now"
    text = rules.plain_answer(result.label, result.unit, result.total, period)
    phrased = False
    values = [result.total, result.total_n, *[g.value for g in result.groups[:GROUPS_SENT]],
              *[g.n for g in result.groups[:GROUPS_SENT]]]  # fmt: skip
    allowed = rules.numbers_in(values, sentence, str(numbers["from"]), str(numbers["to"]))
    try:
        said = await ai.run(
            sm, caller, Feature.ask,
            lambda key: api.ask_phrase({"question": sentence, "numbers": numbers}, key=key),
            _read_sentence, ai_text.AI_ASSIST,
        )  # fmt: skip
        if not rules.invented(said.text, allowed):
            text, phrased = said.text, True
    except ServiceError:
        pass  # the numbers are the answer; the sentence is only nicer
    report = {"definition": intent.report.stored(), **numbers, "groups": [
        {"key": g.key, "label": g.label, "value": g.value, "n": g.n} for g in result.groups
    ]}  # fmt: skip
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.save(s, ask_id, type_="question", intent=intent.stored(), outcome="answered")
    return Answer(ask_id, "question", message=text, report=report, phrased_by_ai=phrased)


async def _change(sm: Sessionmaker, caller: Caller, ask_id: UUID, intent: rules.Intent) -> Answer:
    assert intent.filter is not None and intent.change is not None
    try:
        _may_change(caller, intent.change)
    except Forbidden:
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.save(s, ask_id, type_="change", intent=intent.stored(), outcome="answered")
        raise
    async with workspace_session(sm, caller.workspace_id) as s:
        count, rows = await repo.matching(
            s, intent.filter, me=caller.member_id, visible_team=scope.visible_team(caller),
            limit=rules.CHANGE_MAX,
        )  # fmt: skip
        if count > rules.CHANGE_MAX:
            await repo.save(s, ask_id, type_="change", intent=intent.stored(), outcome="answered")
    if count > rules.CHANGE_MAX:
        raise Invalid(f"{count} tickets match. At most {rules.CHANGE_MAX} can be changed at "
                      "once: narrow it down.")  # fmt: skip
    ids = [r["id"] for r in rows]
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.save(s, ask_id, type_="change", intent=intent.stored(),
                        outcome="proposed" if ids else "answered", ticket_ids=ids)  # fmt: skip
    change = {"kind": intent.change.kind.value, **intent.change.stored()}
    return Answer(ask_id, "change", filter=intent.filter.stored(), count=count,
                  tickets=list(rows[: rules.SHOWN]), change=change,
                  proposal_id=ask_id if ids else None, reversible=True)  # fmt: skip


# Confirm


@dataclass(frozen=True)
class Confirmed:
    done: int
    unchanged: int
    failed: list[dict[str, Any]]
    action_ids: list[UUID]


_IDS = ("team_id", "assignee_id")


def _typed(changes: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(changes)
    for key in _IDS:
        if key in out and out[key] is not None:
            out[key] = UUID(str(out[key]))
    return out


async def confirm(sm: Sessionmaker, caller: Caller, proposal_id: UUID) -> Confirmed:
    require(caller, Action.read_ticket)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get(s, proposal_id, lock=True)
        if row is None or row["member_id"] != caller.member_id or row["type"] != "change":
            raise NotFound(NOT_FOUND)
        if row["outcome"] != "proposed":
            raise Conflict(DONE_ALREADY)
        if now - row["created_at"] > rules.PROPOSAL_TTL:
            raise Gone(EXPIRED)
        offered = await repo.names(s)
        stored = dict(row["intent"]["change"])
        stored.pop("kind", None)
        try:
            change = rules.parse_change(stored, _names(offered))
        except rules.BadIntent as exc:  # a team or member removed since
            raise Conflict(f"This change can't run any more: {exc}") from None
        _may_change(caller, change)
        await repo.confirm(s, proposal_id, now)
    done: list[UUID] = []
    unchanged = 0
    failed: list[dict[str, Any]] = []
    for ticket_id in row["ticket_ids"]:
        try:
            action = await _apply(sm, caller, ticket_id, change, str(row["text"]))
        except ServiceError as exc:
            failed.append({"ticket_id": str(ticket_id), "code": exc.code or type(exc).__name__,
                           "message": exc.message})  # fmt: skip
            continue
        if action is None:
            unchanged += 1
        else:
            done.append(action)
    result = {"done": len(done), "unchanged": unchanged, "failed": failed}
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.set_result(s, proposal_id, result)
    return Confirmed(len(done), unchanged, failed, done)


async def _apply(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID, change: rules.Change, sentence: str
) -> UUID | None:
    """One ticket, as the person; the action id, or None when it already had the value."""
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await ticket_repo.ticket_detail(s, ticket_id)
        if row is None:
            raise NotFound("Ticket not found.")
        before = log_rules.snapshot(row, change.keys)
    changes = change.ticket_changes()
    await tickets.change_ticket(sm, caller, ticket_id, _typed(changes))
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await ticket_repo.ticket_detail(s, ticket_id)
        assert row is not None
        after = log_rules.snapshot(row, change.keys)
        if after == before:
            return None
        return await ai_repo.log_action(
            s, caller.workspace_id, feature=Feature.ask.value, kind=change.kind.value,
            state="done", now=now, ticket_id=ticket_id, member_id=caller.member_id,
            reason=f"Asked: {sentence}"[:1000], proposed={"changes": changes}, before=before,
            after=after, reversible=True, decided_by=caller.member_id, verified=True,
        )  # fmt: skip


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Asks past their 30 days (the worker's daily sweep)."""
    before = (now or datetime.now(UTC)) - timedelta(days=rules.KEEP_DAYS)
    async with sm() as s, s.begin():
        ids: Sequence[UUID] = await auth_repo.all_workspace_ids(s)
    gone = 0
    for ws in ids:
        async with workspace_session(sm, ws) as s:
            gone += await repo.prune(s, before)
    return gone
