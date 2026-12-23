"""AI Triage Phase 1 in the rules engine: the `ai_triaged` event and the new conditions."""

from typing import Any
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import flows
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.rules import Event, Facts, RuleError, State
from cedesk.helpdesk.domain.tickets import Channel, Priority, Sentiment, Status

TEAM, TYPE = uuid4(), uuid4()


def facts(**over: Any) -> Facts:
    base: dict[str, Any] = {"text": "charged twice", "channel": Channel.email,
                            "to_address": None, "sentiment": Sentiment.negative}  # fmt: skip
    base.update(over)
    return Facts(**base)


def state(**over: Any) -> State:
    base: dict[str, Any] = {"type_id": TYPE, "team_id": TEAM, "priority": Priority.high,
                            "status": Status.open, "tags": ("refund", "vip")}  # fmt: skip
    base.update(over)
    return State(**base)


AI = facts(
    ai_intent="refund_request",
    ai_urgency="high",
    emotion="frustrated",
    emotion_intensity=0.8,
    ai_confidences={"intent": 0.92, "urgency": 0.7},
    ai_no_reply_needed=False,
    topic="Billing",
    topic_by_ai=True,
    language="en-IN",
)


@pytest.mark.parametrize(("raw", "expected"), [
    ({"kind": "ai_intent_in", "intents": ["refund_request"]}, True),
    ({"kind": "ai_intent_in", "intents": ["refund_request"], "min_confidence": 0.95}, False),
    ({"kind": "ai_intent_in", "intents": ["delivery_status"], "negate": True}, True),
    ({"kind": "ai_category_in", "topics": ["Billing"]}, True),
    ({"kind": "ai_urgency_in", "urgencies": ["high", "urgent"]}, True),
    ({"kind": "ai_urgency_in", "urgencies": ["high"], "min_confidence": 0.8}, False),
    ({"kind": "ai_emotion_in", "emotions": ["frustrated"], "min_intensity": 0.5}, True),
    ({"kind": "ai_emotion_in", "emotions": ["frustrated"], "min_intensity": 0.9}, False),
    ({"kind": "ai_confidence", "field": "intent", "op": "more_than", "value": 0.9}, True),
    ({"kind": "ai_confidence", "field": "team", "op": "less_than", "value": 0.9}, False),
    ({"kind": "ai_no_reply_needed", "value": False}, True),
    ({"kind": "topic_in", "topics": ["Billing"]}, True),
    ({"kind": "language_in", "languages": ["en"]}, True),  # en matches en-IN
    ({"kind": "language_in", "languages": ["es"], "negate": True}, True),
    ({"kind": "priority_in", "priorities": ["urgent"]}, False),
    ({"kind": "type_in", "type_ids": [str(TYPE)]}, True),
    ({"kind": "team_in", "team_ids": [str(uuid4())]}, False),
    ({"kind": "tag_in", "tags": ["refund", "missing"]}, True),
    ({"kind": "tag_in", "tags": ["refund", "missing"], "all": True}, False),
])  # fmt: skip
def test_conditions(raw: dict[str, Any], expected: bool) -> None:
    condition = engine.parse_condition(raw)
    assert engine.matches(condition, AI, state()) is expected
    assert engine.why(condition, AI, state())  # always explained
    again = engine.parse_condition(engine.stored_condition(condition))
    assert again == condition  # stored and read back the same


def test_no_ai_result_matches_no_ai_condition() -> None:
    for raw in ({"kind": "ai_intent_in", "intents": ["refund_request"], "negate": True},
                {"kind": "ai_category_in", "topics": ["Billing"], "negate": True},
                {"kind": "ai_no_reply_needed", "value": False}):  # fmt: skip
        assert engine.matches(engine.parse_condition(raw), facts(), state()) is False


def test_keyword_topic_is_not_an_ai_category() -> None:
    keyword = facts(topic="Billing", topic_by_ai=False)
    ai_cat = engine.parse_condition({"kind": "ai_category_in", "topics": ["Billing"]})
    topic = engine.parse_condition({"kind": "topic_in", "topics": ["Billing"]})
    assert not engine.matches(ai_cat, keyword, state())
    assert engine.matches(topic, keyword, state())


@pytest.mark.parametrize("raw", [
    {"kind": "ai_intent_in", "intents": []},
    {"kind": "ai_intent_in", "intents": ["x"], "min_confidence": 2},
    {"kind": "ai_confidence", "field": "mood", "op": "more_than", "value": 0.5},
    {"kind": "ai_confidence", "field": "intent", "op": "about", "value": 0.5},
    {"kind": "ai_urgency_in", "urgencies": ["panic"]},
    {"kind": "language_in", "languages": ["english"]},
    {"kind": "type_in", "type_ids": ["nope"]},
    {"kind": "ai_no_reply_needed", "value": "no"},
])  # fmt: skip
def test_bad_conditions_are_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(RuleError):
        engine.parse_condition(raw)


def test_ai_conditions_are_not_for_new_tickets() -> None:
    ai = [engine.parse_condition({"kind": "ai_intent_in", "intents": ["refund_request"]})]
    with pytest.raises(RuleError):
        engine.check_conditions(Event.created, ai)
    engine.check_conditions(Event.ai_triaged, ai)
    engine.check_conditions(Event.customer_replied, ai)
    # The ticket conditions work on every event.
    engine.check_conditions(Event.created, [engine.parse_condition(
        {"kind": "priority_in", "priorities": ["high"]})])  # fmt: skip


def test_ai_triaged_is_a_rule_event_but_not_a_flow_trigger() -> None:
    assert Event("ai_triaged") is Event.ai_triaged
    assert Event.ai_triaged not in flows.TRIGGERS
    assert "ai_triaged" in engine.EVENTS_TEXT
    kinds = {c["kind"] for c in flows.catalog(
        channels=["email"], statuses=["open"], sentiments=["negative"], sla_states=["ok"],
        priorities=["high"])["conditions"]}  # fmt: skip
    assert {"ai_intent_in", "topic_in", "tag_in", "ai_no_reply_needed"} <= kinds
    assert set(engine.CONDITION_KINDS) <= kinds | {"rule_ran"}
