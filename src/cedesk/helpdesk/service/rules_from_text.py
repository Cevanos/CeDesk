"""Rules in plain words (AI-native plan Feature 5).

"VIP refund emails go to Billing as urgent" → a draft rule for the rule builder, with what
it would have done on last week's tickets (a replay). The rights to make a rule
(`settings`) are checked before Cevanos is asked (rule 1). Cevanos gets the sentence, the
rule format and the workspace's team, type and member names, never ticket content (rule
2). The answer goes through the normal rule checks; anything that doesn't pass is listed
in `problems`, and an unknown name is reported, never created (rule 3). Nothing is saved:
the person saves the rule with the normal button (rule 4). A rule that calls a webhook is
still an Admin's to save (rule 5, `automation.check_saved`).
"""

from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.service import ai, ai_gate, automation, replay
from cedesk.helpdesk.service import rules as rule_service
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid
from cedesk.helpdesk.service.members import require

TEXT_MAX = 500
REPLAY_TICKETS = 500
REPLAY_BUSY = "Replay busy: another one is running in this workspace. Try the rule there later."
FORMAT = {
    "events": [e.value for e in engine.Event],
    "conditions": list(engine.CONDITION_KINDS),
    "actions": list(engine.ACTION_KINDS),
    "rule": "{name, event, conditions: [{kind, ...}], actions: [{kind, ...}]}; ids from names",
}


@dataclass(frozen=True)
class Composed:
    rule: dict[str, Any]
    explanation: str
    unsure: list[str]
    confidence: float
    problems: list[str] = field(default_factory=list)
    replay_id: UUID | None = None
    replay_note: str | None = None


def _read(raw: Any) -> guardrails.RuleAnswer:
    try:
        return guardrails.read(guardrails.RuleAnswer, raw)
    except guardrails.BadAnswer as exc:
        raise ai_text.BadAnswer(str(exc)) from None


async def compose(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, *, text: str,
    event: str | None = None, include_resolved: bool = False,
) -> Composed:  # fmt: skip
    require(caller, Action.settings)  # rule 1: before any Cevanos call
    sentence = " ".join(text.split())
    if not 1 <= len(sentence) <= TEXT_MAX:
        raise Invalid(f"Describe the rule in 1-{TEXT_MAX} characters.")
    if event is not None and event not in {e.value for e in engine.Event}:
        raise Invalid("`event` is created, customer_replied, sla_breached or snooze_ended.")
    async with workspace_session(sm, caller.workspace_id) as s:
        link = await ai_gate.require(s, cevanos, caller, Feature.nl_rules)
        names = await repo.rule_names(s)
    body = {"text": sentence, "event": event, "format": FORMAT, "names": names}
    answer = await ai.run(
        sm, caller, Feature.nl_rules, lambda key: link.api.compose_rule(body, key=key), _read,
        ai_text.AI_ASSIST,
    )  # fmt: skip
    raw = answer.rule
    rule = {
        "name": str(raw.get("name") or sentence)[: engine.NAME_MAX],
        "event": str(raw.get("event") or event or "created"),
        "conditions": list(raw.get("conditions") or []),
        "actions": list(raw.get("actions") or []),
    }
    problems = await _problems(sm, caller, rule)
    found = Composed(rule, answer.explanation, list(answer.unsure), answer.confidence, problems)
    if problems:
        return found
    try:
        started = await replay.start_rule(
            sm, caller, ticket_limit=REPLAY_TICKETS, draft=rule, include_resolved=include_resolved
        )
    except Conflict:
        return replace(found, replay_note=REPLAY_BUSY)
    return replace(found, replay_id=started["id"])


async def _problems(sm: Sessionmaker, caller: Caller, rule: dict[str, Any]) -> list[str]:
    """The normal rule checks, each failure as a line (nothing is raised or saved)."""
    try:
        parsed = rule_service.parse(rule["name"], rule["event"], rule["conditions"],
                                    rule["actions"])  # fmt: skip
    except Invalid as exc:
        return [exc.message]
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            await automation.check_saved(s, caller, parsed.conditions, parsed.actions)
    except Invalid as exc:
        return [exc.message]
    except Forbidden as exc:  # a rule that calls a webhook, from a non-Admin (rule 5)
        return [exc.message]
    return []
