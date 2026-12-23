"""AI Triage Phase 1, the pure parts: settings, the request, validation of what Cevanos
answers, the "no reply needed" floor (C13), precedence and what a run may do."""

from datetime import UTC, datetime
from typing import Any

import pytest

from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain.ai_triage import (
    Capability,
    Message,
    Mode,
    Offer,
    Settings,
    Source,
    TicketNow,
    TriageError,
    Trigger,
)
from cedesk.helpdesk.domain.tickets import Channel

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
TEAM, OTHER_TEAM, TYPE = (
    "11111111-1111-1111-1111-111111111111",
    "22222222-2222-2222-2222-222222222222",
    "33333333-3333-3333-3333-333333333333",
)
OFFER = Offer(
    intents=(
        rules.Intent("refund_request", "Refund request", "", "Billing"),
        rules.Intent("delivery_status", "Delivery status"),
    ),
    categories=("Billing", "Delivery", "General question"),
    types={TYPE: "Problem"},
    teams={TEAM: "Billing", OTHER_TEAM: "Logistics"},
    tags=("refund", "vip", "late-delivery"),
)
TEXT = "Hi, I was charged twice for order 1042 and I still have no refund. Please help!"
WANTED = rules.want(Settings(mode=Mode.suggest))


def p(value: Any, confidence: float = 0.95, **extra: Any) -> dict[str, Any]:
    return {"value": value, "confidence": confidence, **extra}


def answer(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "intent": p("refund_request", evidence=["charged twice"]),
        "category": p("Billing"),
        "urgency": p("high", reason="Money taken twice"),
        "sentiment": p("negative"),
        "emotion": p("frustrated", intensity=0.7),
        "language": p("en"),
        "type": p(TYPE),
        "team": p(TEAM),
        "tags": [p("refund")],
        "summary": p("Customer was charged twice for order 1042 and wants a refund."),
        "entities": [{"kind": "order_id", "value": "1042", "confidence": 0.99}],
        "no_reply_needed": p(False),
    }
    data.update(over)
    return data


def now(**over: Any) -> TicketNow:
    base: dict[str, Any] = {
        "status": "open", "priority": "medium", "team_id": None, "type_id": None,
        "assignee_id": None, "tags": (), "topic": None, "sentiment": None, "language": None,
        "set_by": {}, "agent_replied": False,
    }  # fmt: skip
    base.update(over)
    return TicketNow(**base)


# Settings


def test_defaults_are_off_and_safe() -> None:
    s = rules.parse_settings(None)
    assert s.mode is Mode.off
    assert Channel.phone not in s.channels  # phone is off by default
    assert not s.rules_in_suggest and not s.observe_visible_to_agents
    assert len(rules.PHASE1) == 13  # C1-C13
    assert len(rules.PHASE2) == 7  # C14-C17, C19, C24 (C18, C20-C23, C25 need no new field)
    assert len(rules.PHASE3) == 4  # C28-C31 (C26, C27, C32, C33 are CeDesk-side)
    assert set(Capability) == rules.PHASE1 | rules.PHASE2 | rules.PHASE3
    assert not s.similar_index and not s.agent_suggestions  # Phase 3: opt-in
    assert not s.auto_translate  # C23 spends credits: off until an Admin turns it on
    assert s.language_skills == {"hi": "hindi"}  # the Phase 1 map, now workspace data


def test_automatic_needs_the_server_flag() -> None:
    with pytest.raises(TriageError):
        rules.change_settings(Settings(), {"mode": "automatic"}, automatic_allowed=False)
    changed = rules.change_settings(Settings(), {"mode": "automatic"}, automatic_allowed=True)
    assert changed.mode is Mode.automatic
    # A stored Automatic acts as Suggest on a server without the flag.
    assert rules.effective_mode(Mode.automatic, False) is Mode.suggest
    assert rules.effective_mode(Mode.automatic, True) is Mode.automatic


@pytest.mark.parametrize("body", [
    {"mode": "loud"}, {"thresholds": {"intent": 1.5}}, {"thresholds": {"nope": 0.5}},
    {"retention_days": 0}, {"debounce_seconds": -1}, {"channels": ["pigeon"]},
    {"rules_in_suggest": "yes"},
])  # fmt: skip
def test_bad_settings_are_refused(body: dict[str, Any]) -> None:
    with pytest.raises(TriageError):
        rules.change_settings(Settings(), body, automatic_allowed=True)


def test_rules_never_run_in_observe() -> None:
    assert not Settings(mode=Mode.observe).runs_rules()
    assert not Settings(mode=Mode.suggest).runs_rules()  # D6: off by default in Suggest
    assert Settings(mode=Mode.suggest, rules_in_suggest=True).runs_rules()
    assert Settings(mode=Mode.automatic).runs_rules()


def test_intent_keys_are_checked() -> None:
    assert rules.check_intent({"key": "refund_request", "label": "Refund"})["key"] == (
        "refund_request"
    )
    for bad in ({"key": "Refund!", "label": "x"}, {"key": "r", "label": "x"}, {"key": "ok_key"}):
        with pytest.raises(TriageError):
            rules.check_intent(bad)


# The request


def body(messages: list[Message], **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "ticket_ref": "t1", "channel": "email", "subject": "Charged twice",
        "created_at": NOW, "trigger": Trigger.created, "status": "open",
        "current": {"priority": "medium"}, "messages": messages, "offer": OFFER,
        "settings": Settings(mode=Mode.suggest), "customer": None,
    }  # fmt: skip
    args.update(over)
    return rules.request_body(**args)


def test_request_removes_cards_and_bounds_messages() -> None:
    many = [Message(f"m{i}", "customer", NOW, f"message {i}") for i in range(30)]
    many.append(Message("m30", "customer", NOW, "my card 4111 1111 1111 1111 " + "x" * 9000))
    sent = body(many)
    assert len(sent["ticket"]["messages"]) <= rules.MESSAGES_MAX
    assert (
        sent["ticket"]["messages"][-1]["text"].count("4111") == 0
    )  # the newest kept, card removed
    assert all(len(m["text"]) <= rules.MESSAGE_CHARS for m in sent["ticket"]["messages"])
    wire = str(sent)
    assert "4111 1111" not in wire
    assert sent["contract_version"] == rules.CONTRACT_VERSION
    # Only the closed lists to answer from; no agent names or emails.
    assert {i["key"] for i in sent["offer"]["intents"]} == {"refund_request", "delivery_status"}
    assert "@" not in wire


def test_same_input_same_hash() -> None:
    m = [Message("m1", "customer", NOW, TEXT)]
    assert rules.input_hash(body(m)) == rules.input_hash(body(m))
    assert rules.input_hash(body(m)) != rules.input_hash(body([Message("m1", "customer", NOW,
                                                                         "other")]))  # fmt: skip


# Validation


def test_a_good_answer_is_kept() -> None:
    v = rules.validate(answer(), OFFER, WANTED, source_text=TEXT)
    assert v.dropped == []
    assert v.values["intent"].value == "refund_request"
    assert v.values["intent"].evidence == ("charged twice",)
    assert v.values["team"].value == TEAM
    assert v.emotion_intensity == 0.7
    assert [t.value for t in v.tags] == ["refund"]
    assert v.entities[0].value == "1042"


@pytest.mark.parametrize(("field", "bad"), [
    ("intent", p("made_up_intent")),
    ("category", p("Astrology")),
    ("urgency", p("apocalyptic")),
    ("team", p("44444444-4444-4444-4444-444444444444")),  # an id CeDesk never offered
    ("type", p("not-an-id")),
    ("language", p("english please")),
    ("intent", {"value": "refund_request", "confidence": 1.7}),
    ("intent", {"value": "refund_request", "confidence": True}),
    ("intent", "refund_request"),
])  # fmt: skip
def test_invented_or_malformed_values_are_dropped(field: str, bad: Any) -> None:
    v = rules.validate(answer(**{field: bad}), OFFER, WANTED, source_text=TEXT)
    assert field not in v.values
    assert field in v.dropped


def test_evidence_must_be_the_customers_words_and_entities_too() -> None:
    v = rules.validate(answer(
        intent=p("refund_request", evidence=["charged twice", "I want to sue you"]),
        entities=[{"kind": "order_id", "value": "9999", "confidence": 0.9},
                  {"kind": "order_id", "value": "1042", "confidence": 0.9},
                  {"kind": "rocket", "value": "1042", "confidence": 0.9}],
        tags=[p("refund"), p("invented-tag")],
    ), OFFER, WANTED, source_text=TEXT)  # fmt: skip
    assert v.values["intent"].evidence == ("charged twice",)
    assert [e.value for e in v.entities] == ["1042"]
    assert [t.value for t in v.tags] == ["refund"]
    assert {"entities", "tags"} <= set(v.dropped)


def test_not_a_dict_is_nothing() -> None:
    v = rules.validate(["junk"], OFFER, WANTED, source_text=TEXT)
    assert v.empty() and v.dropped == ["data"]


def test_fields_not_asked_for_are_ignored() -> None:
    v = rules.validate(answer(), OFFER, ["intent"], source_text=TEXT)
    assert set(v.values) == {"intent"}


# C13: "no reply needed" never hides a problem


@pytest.mark.parametrize("text", [
    "Thanks, but my refund is still missing",
    "Thank you! When will it arrive?",
    "ok thanks. not working though",
    "Gracias, pero todavía no llegó",
    "Thanks " + "a lot " * 60,
    "Thanks, it didn't work",
])  # fmt: skip
def test_problems_always_need_a_reply(text: str) -> None:
    assert rules.no_reply_check(text) is not None


@pytest.mark.parametrize("text", ["Thanks!", "Thank you so much 🙏", "Got it, cheers", "ok"])
def test_plain_thanks_may_need_no_reply(text: str) -> None:
    assert rules.no_reply_check(text) is None


# Precedence and what a run may do


def plan(mode: Mode = Mode.automatic, data: dict[str, Any] | None = None,
         **ticket: Any) -> rules.Plan:  # fmt: skip
    v = rules.validate(data or answer(), OFFER, WANTED, source_text=TEXT)
    return rules.decide(v, now(**ticket), Settings(mode=mode), mode)


def test_observe_and_off_do_nothing() -> None:
    for mode in (Mode.off, Mode.observe):
        found = plan(mode)
        assert found.data == {} and found.proposals == []


def test_automatic_proposes_each_action_at_most_automatic() -> None:
    found = plan(Mode.automatic)
    kinds = {x.kind: x for x in found.proposals}
    assert set(kinds) == {"priority", "type", "route", "tag"}
    assert kinds["priority"].cap == "automatic"
    assert found.data["ai_intent"] == "refund_request"
    assert found.data["topic"] == "Billing" and "topic" in found.data_marks


def test_suggest_never_carries_out_by_itself() -> None:
    assert {x.cap for x in plan(Mode.suggest).proposals} <= {"suggest", "ask_first"}


def test_priority_is_never_lowered_automatically() -> None:
    found = plan(Mode.automatic, answer(urgency=p("low")), priority="urgent")
    (prio,) = [x for x in found.proposals if x.kind == "priority"]
    assert prio.cap == "suggest"


def test_a_persons_values_win() -> None:
    by = rules.marks(["priority", "team_id", "topic", "ai_intent"], Source.person, NOW, by="m1")
    found = plan(Mode.automatic, set_by=by, priority="low", team_id=OTHER_TEAM)
    kinds = {x.kind for x in found.proposals}
    assert "priority" not in kinds and "route" not in kinds
    assert "topic" not in found.data and "ai_intent" not in found.data
    assert found.kept["priority"] == "set by a person"


def test_tags_a_person_removed_never_come_back() -> None:
    gone = {"tags_removed": ["refund"]}
    found = plan(Mode.automatic, set_by=gone)
    assert not [x for x in found.proposals if x.kind == "tag"]
    assert found.kept["tags"] == "removed by a person"


def test_a_person_chose_the_assignee_so_routing_is_only_suggested() -> None:
    by = rules.marks(["assignee_id"], Source.person, NOW, by="m1")
    (route,) = [x for x in plan(Mode.automatic, set_by=by).proposals if x.kind == "route"]
    assert route.cap == "suggest"


def test_an_existing_type_is_only_replaced_by_a_person() -> None:
    other = "55555555-5555-5555-5555-555555555555"
    (kind,) = [x for x in plan(Mode.automatic, type_id=other).proposals if x.kind == "type"]
    assert kind.cap == "suggest"


def test_low_confidence_is_a_suggestion_and_very_low_is_nothing() -> None:
    found = plan(Mode.automatic, answer(urgency=p("high", 0.6), team=p(TEAM, 0.3)))
    kinds = {x.kind: x for x in found.proposals}
    assert kinds["priority"].cap == "suggest"
    assert "route" not in kinds  # under SUGGEST_FLOOR
    assert "ai_urgency" not in found.data  # under the urgency threshold


def test_agent_replied_or_resolved() -> None:
    assert {x.cap for x in plan(Mode.automatic, agent_replied=True).proposals} == {"suggest"}
    resolved = plan(Mode.automatic, status="resolved")
    assert resolved.proposals == [] and resolved.data["ai_intent"] == "refund_request"


def test_rule_changes_are_left_alone() -> None:
    v = rules.validate(answer(), OFFER, WANTED, source_text=TEXT)
    found = rules.decide(v, now(), Settings(mode=Mode.automatic), Mode.automatic,
                         rule_changed=frozenset({"priority"}))  # fmt: skip
    assert "priority" not in {x.kind for x in found.proposals}
    assert found.kept["priority"] == "set by a rule"


def test_merged_tickets_get_nothing() -> None:
    found = plan(Mode.automatic, merged=True)
    assert found.data == {} and found.proposals == []


def test_change_and_stale_detection() -> None:
    assert rules.changed({"intent": "a", "urgency": None}, None) == ["intent"]
    assert rules.changed({"intent": "a"}, {"intent": "b"}) == ["intent"]
    assert rules.changed({"intent": "a"}, {"intent": "a"}) == []
    assert rules.is_stale("m1", "m2") and not rules.is_stale("m1", "m1")
    assert not rules.is_stale("m1", None)
