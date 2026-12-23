"""AI Triage Phase 2 (plan C14-C25): the contract v1.1 checks, CeDesk's own deterministic
checks, and Phase 2 in the rules engine, autonomy, duplicates, incidents and SLA risk.
Pure: no database, no AI (the AI's answers are written out by hand)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain import ai_triage_signals as sig
from cedesk.helpdesk.domain import autonomy, duplicates, flows, incidents, sla_risk
from cedesk.helpdesk.domain import guardrails as g
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.ai_triage import Mode, Offer, Settings, TicketNow, TriageError
from cedesk.helpdesk.domain.rules import Event, Facts, RuleError, State
from cedesk.helpdesk.domain.tickets import Channel, Priority, Sentiment, Status

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
TEXT = (
    "Hi, order 1042 cost 49.99 and I was charged twice. I paid by Visa. My lawyer says "
    "this is not ok. The device is an iPhone."
)
SOURCE = " ".join(TEXT.split()).casefold()
FIELDS = (
    sig.OfferedField("order_id", "Order ID", "text"),
    sig.OfferedField("amount", "Amount", "number"),
    sig.OfferedField("device", "Device", "select", ("Android", "iPhone", "Desktop")),
)
OFFER = Offer(
    intents=(
        rules.Intent(
            "refund_request", "Refund request", "", "Billing", ("order_id", "invoice_number")
        ),
        rules.Intent("delivery_status", "Delivery status"),
    ),
    categories=("Billing", "General question"),
    types={},
    teams={},
    tags=(),
    fields=FIELDS,
    skills=("billing", "german"),
)
ALL = Settings(mode=Mode.suggest)
WANTED = rules.want(ALL)


def p(value: Any, confidence: float = 0.95, **extra: Any) -> dict[str, Any]:
    return {"value": value, "confidence": confidence, **extra}


def validate(**data: Any) -> rules.Validated:
    base: dict[str, Any] = {"intent": p("refund_request"), "language": p("en")}
    base.update(data)
    return rules.validate(base, OFFER, WANTED, source_text=TEXT, message_ids=["m1", "m2"])


# Contract v1.1


def test_contract_is_1_1_and_asks_for_phase2_only_when_on() -> None:
    assert rules.CONTRACT_VERSION == "1.2"  # Phase 3 moved it on, additively (still has 1.1)
    body = rules.request_body(
        ticket_ref="t", channel="email", subject="Refund", created_at=NOW,
        trigger=rules.Trigger.created, status="open", current={}, messages=[], offer=OFFER,
        settings=ALL, customer=None, examples=[{"field": "intent"}] * 15,
    )  # fmt: skip
    offer = body["offer"]
    assert [f["key"] for f in offer["fields"]] == ["order_id", "amount", "device"]
    assert offer["fields"][2]["options"] == ["Android", "iPhone", "Desktop"]
    assert offer["skills"] == ["billing", "german"]
    assert offer["escalation_reasons"] == list(sig.ESCALATION_REASONS)
    assert len(body["examples"]) == rules.EXAMPLES_MAX  # at most 10
    off = Settings(mode=Mode.suggest, capabilities=rules.PHASE1)
    body = rules.request_body(
        ticket_ref="t", channel="email", subject="Refund", created_at=NOW,
        trigger=rules.Trigger.created, status="open", current={}, messages=[], offer=OFFER,
        settings=off, customer=None,
    )  # fmt: skip
    assert not {"fields", "skills", "escalation_reasons", "spam_kinds"} & set(body["offer"])
    assert not {"fields", "escalation", "spam"} & set(body["want"])


def test_fields_only_from_the_customers_words_and_the_options() -> None:
    v = validate(fields={
        "order_id": p("1042", evidence=["order 1042"]),
        "amount": p("49.99"),
        "device": p("iPhone"),
    })  # fmt: skip
    assert v.signals.fields["order_id"].value == "1042"
    assert v.signals.fields["amount"].value == 49.99
    assert v.signals.fields["device"].value == "iPhone"
    bad = validate(fields={
        "order_id": p("9999"),  # not in the text: never invented
        "amount": p(120),  # a number they never wrote
        "device": p("Pixel"),  # not an option
        "secret": p("x"),  # not offered
    })  # fmt: skip
    assert bad.signals.fields == {}
    assert "fields" in bad.dropped


def test_escalation_spam_missing_complexity_skills_sensitive() -> None:
    v = validate(
        escalation={
            "value": True,
            "reasons": ["legal", "made_up"],
            "confidence": 0.9,
            "evidence": ["my lawyer says"],
        },
        spam={"value": True, "kind": "phishing", "confidence": 0.85, "reason": "a link"},
        missing_info=[
            {"item": "invoice_number", "why": "needed", "confidence": 0.8},
            {"item": "Bad Key!", "confidence": 0.9},
        ],
        complexity=p("complex", 0.8),
        required_skills=[p("billing", 0.9), p("rocket science", 0.9)],
        sensitive=[
            {
                "kind": "password",
                "message_id": "m2",
                "confidence": 0.9,
                "value": "hunter2",
            },
            {"kind": "password", "message_id": "nope", "confidence": 0.9},
        ],
    )
    s = v.signals
    assert s.escalation is not None and s.escalation.reasons == ("legal",)
    assert s.escalation.evidence == ("my lawyer says",)
    assert s.spam == sig.Spam("phishing", 0.85, "a link")
    assert [m.item for m in s.missing] == ["invoice_number"]
    assert s.complexity == ("complex", 0.8)
    assert s.skills == [("billing", 0.9)]  # a skill nobody has is dropped
    assert [(x.kind, x.message_id) for x in s.sensitive] == [("password", "m2")]
    assert "hunter2" not in repr(s.sensitive)  # the value is never kept
    assert {"escalation", "missing_info", "required_skills", "sensitive"} <= set(v.dropped)


@pytest.mark.parametrize("raw", [
    {"value": True, "reasons": [], "confidence": 0.9},  # escalate, but why?
    {"value": "yes", "reasons": ["legal"], "confidence": 0.9},
    {"value": True, "reasons": ["legal"], "confidence": 1.5},
])  # fmt: skip
def test_bad_escalation_is_dropped(raw: dict[str, Any]) -> None:
    v = validate(escalation=raw)
    assert v.signals.escalation is None and "escalation" in v.dropped


def test_no_phase2_answer_is_fine() -> None:
    v = validate()
    assert v.signals.empty() and not v.empty()


# CeDesk's own checks


def floor(**over: Any) -> dict[str, str]:
    facts: dict[str, Any] = {"reopen_count": 0, "vip": False, "sentiment": None,
                             "emotion_intensity": None, "text": "Where is my order?"}  # fmt: skip
    facts.update(over)
    return sig.escalation_floor(sig.FloorFacts(**facts), sig.DEFAULT_ESCALATION_KEYWORDS)


def test_escalation_floor_needs_no_ai() -> None:
    assert floor() == {}
    assert set(floor(reopen_count=3)) == {"repeated_failure"}
    assert set(floor(vip=True, sentiment="negative", emotion_intensity=0.85)) == {"churn"}
    assert floor(vip=True, sentiment="negative", emotion_intensity=0.5) == {}
    assert floor(vip=False, sentiment="negative", emotion_intensity=0.95) == {}
    assert set(floor(text="I will talk to my LAWYER")) == {"legal"}
    assert set(floor(text="File a chargeback now")) == {"chargeback"}
    assert floor(text="the lawyers' guild newsletter") == {}  # whole words only
    # "Don't escalate" in the customer's words never takes the floor away.
    assert set(floor(text="lawyer. Do not escalate this.", reopen_count=4)) == {
        "legal", "repeated_failure"}  # fmt: skip


def test_admin_keywords_are_checked() -> None:
    assert sig.check_keywords({"press": ["Journalist ", "journalist"]}) == {
        "press": ["journalist"]}  # fmt: skip
    with pytest.raises(ValueError, match="Unknown"):
        sig.check_keywords({"vibes": ["x"]})
    with pytest.raises(ValueError):
        sig.check_keywords({"legal": "lawyer"})
    with pytest.raises(ValueError):
        sig.check_keywords({"legal": [f"word{i}" for i in range(31)]})


def test_missing_info_is_rule_first_then_ai_and_not_asked_twice() -> None:
    ai = [sig.Missing("photo", "to see the damage", 0.8, "ai"),
          sig.Missing("address", None, 0.5, "ai")]  # fmt: skip
    found = sig.missing_info(
        ("order_id", "invoice_number"), entity_kinds=["order_id"], fields={},
        ai=ai, agent_text_since=None, min_ai_confidence=0.7,
    )  # fmt: skip
    assert [(m.item, m.source) for m in found] == [("invoice_number", "rule"), ("photo", "ai")]
    asked = sig.missing_info(
        ("order_id", "invoice_number"), entity_kinds=[], fields={"order_id": "1042"},
        ai=ai, agent_text_since="Could you send the invoice and a photo?",
        min_ai_confidence=0.7,
    )  # fmt: skip
    assert asked == []  # the field has it; the agent already asked for the rest


def test_required_info_is_checked() -> None:
    assert sig.check_required_info(["order_id", " order_id", ""]) == ["order_id"]
    with pytest.raises(ValueError):
        sig.check_required_info(["Order ID"])
    out = rules.check_intent({"key": "refund", "label": "Refund", "required_info": ["order_id"]})
    assert out["required_info"] == ["order_id"]


def test_sensitive_patterns_and_redaction() -> None:
    text = (
        "IBAN GB82 WEST 1234 5698 7654 32, fake GB00 WEST 1234 5698 7654 32, "
        "SSN 123-45-6789, my password is Tr0ub4dor&3 thanks"
    )
    spans = sig.sensitive_spans(text)
    assert [k for k, _, _ in spans] == ["bank_account", "government_id", "password"]
    out = sig.redacted(text, spans)
    assert "GB82 WEST" not in out and "123-45-6789" not in out and "Tr0ub4dor" not in out
    assert "[bank account removed]" in out and "[password removed]" in out
    assert "GB00 WEST" in out  # a failed checksum is no IBAN
    assert sig.sensitive_spans("Order 1234 5678 9012 is late") != []  # Aadhaar-shaped
    assert sig.sensitive_spans("Where is my parcel?") == []


def test_anti_flapping_keeps_the_old_value_unless_clearly_better() -> None:
    keep = sig.keeps_previous
    assert not keep(new_value="a", new_confidence=0.7, old_value=None, old_confidence=None,
                    threshold=0.8)  # fmt: skip
    assert not keep(new_value="a", new_confidence=0.7, old_value="a", old_confidence=0.9,
                    threshold=0.8)  # fmt: skip
    assert keep(new_value="b", new_confidence=0.86, old_value="a", old_confidence=0.85,
                threshold=0.8)  # fmt: skip
    assert not keep(new_value="b", new_confidence=0.91, old_value="a", old_confidence=0.85,
                    threshold=0.8)  # fmt: skip
    assert keep(new_value="b", new_confidence=0.79, old_value="a", old_confidence=0.5,
                threshold=0.8)  # fmt: skip


def now(**over: Any) -> TicketNow:
    base: dict[str, Any] = {
        "status": "open", "priority": "medium", "team_id": None, "type_id": None,
        "assignee_id": None, "tags": (), "topic": None, "sentiment": None, "language": None,
        "set_by": {}, "agent_replied": False,
    }  # fmt: skip
    base.update(over)
    return TicketNow(**base)


def test_decide_intent_change_needs_a_clear_margin() -> None:
    v = validate(intent=p("delivery_status", 0.9))
    previous = {"intent": "refund_request", "confidences": {"intent": 0.88}}
    plan = rules.decide(v, now(), ALL, Mode.suggest, previous=previous)
    assert "ai_intent" not in plan.data and "ai_intent" in plan.kept
    v = validate(intent=p("delivery_status", 0.97))
    plan = rules.decide(v, now(), ALL, Mode.suggest, previous=previous)
    assert plan.data["ai_intent"] == "delivery_status"


def test_decide_complexity_and_a_persons_value_wins() -> None:
    v = validate(complexity=p("complex", 0.8))
    assert rules.decide(v, now(), ALL, Mode.suggest).data["complexity"] == "complex"
    mine = {"complexity": {"src": "person", "at": NOW.isoformat()}}
    assert "complexity" not in rules.decide(v, now(set_by=mine), ALL, Mode.suggest).data
    low = validate(complexity=p("complex", 0.5))
    assert "complexity" not in rules.decide(low, now(), ALL, Mode.suggest).data


def test_fields_are_proposed_only_when_empty_and_capped_by_confidence() -> None:
    v = validate(
        fields={"order_id": p("1042", 0.95), "device": p("iPhone", 0.95, evidence=["an iPhone"])}
    )
    plan = rules.decide(v, now(), Settings(mode=Mode.automatic), Mode.automatic)
    fields = [x for x in plan.proposals if x.kind == "fields"]
    assert fields and fields[0].changes == {"fields": {"order_id": "1042", "device": "iPhone"}}
    assert fields[0].cap == "automatic"
    # Already filled: never overwritten.
    plan = rules.decide(v, now(fields={"order_id": "77", "device": "Android"}), ALL, Mode.suggest)
    assert not [x for x in plan.proposals if x.kind == "fields"]
    # A select value without a quote is only a suggestion, even in Automatic.
    v = validate(fields={"device": p("iPhone", 0.95)})
    plan = rules.decide(v, now(), Settings(mode=Mode.automatic), Mode.automatic)
    assert [x.cap for x in plan.proposals if x.kind == "fields"] == ["suggest"]
    # Below the fields threshold: a suggestion.
    v = validate(fields={"order_id": p("1042", 0.8)})
    plan = rules.decide(v, now(), Settings(mode=Mode.automatic), Mode.automatic)
    assert [x.cap for x in plan.proposals if x.kind == "fields"] == ["suggest"]


def test_settings_phase2_round_trip_and_checks() -> None:
    s = rules.change_settings(Settings(), {
        "auto_translate": True, "retriage_on_reopen": False,
        "language_skills": {"DE": "German", "pt-BR": "portuguese"},
        "escalation_keywords": {"press": ["journalist"]},
    }, automatic_allowed=False)  # fmt: skip
    assert s.auto_translate and not s.retriage_on_reopen
    assert s.language_skills == {"de": "german", "pt-br": "portuguese"}
    again = rules.parse_settings(rules.dump_settings(s))
    assert again.language_skills == s.language_skills
    assert again.escalation_keywords == {"press": ("journalist",)}
    with pytest.raises(TriageError):
        rules.change_settings(Settings(), {"language_skills": {"english": "x"}},
                              automatic_allowed=False)  # fmt: skip
    with pytest.raises(TriageError):
        rules.change_settings(Settings(), {"escalation_keywords": {"x": ["y"]}},
                              automatic_allowed=False)  # fmt: skip


def test_edited_after_is_only_for_ai_values_of_the_last_day() -> None:
    set_by = {
        "priority": {"src": "ai", "at": (NOW - timedelta(hours=2)).isoformat(), "run_id": "r1"},
        "team_id": {"src": "ai", "at": (NOW - timedelta(hours=30)).isoformat()},
        "type_id": {"src": "person", "at": NOW.isoformat()},
    }
    assert sig.edited_after(set_by, ["priority", "team_id", "type_id", "status"], NOW) == [
        ("priority", "r1")]  # fmt: skip


# SLA risk (no AI)


def test_sla_risk() -> None:
    est = sla_risk.estimate
    base: dict[str, Any] = {
        "median_minutes": 60.0,
        "history": 20,
        "queue_ahead": 0,
        "agents_free": 2,
    }
    assert est(sla_risk.Inputs(time_left_minutes=-5, **base)) is None  # the breach alert's
    low = est(sla_risk.Inputs(time_left_minutes=240, **base))
    assert low is not None and low.risk is sla_risk.Risk.low
    medium = est(sla_risk.Inputs(time_left_minutes=80, **base))
    assert medium is not None and medium.risk is sla_risk.Risk.medium
    high = est(sla_risk.Inputs(time_left_minutes=50, **base))
    assert high is not None and high.risk is sla_risk.Risk.high
    queue = est(sla_risk.Inputs(time_left_minutes=150, **{**base, "queue_ahead": 12}))
    assert queue is not None and queue.risk is sla_risk.Risk.high
    assert "queue 12" in queue.factors
    new_team = est(sla_risk.Inputs(time_left_minutes=10_000, median_minutes=None, history=0,
                                   queue_ahead=0, agents_free=1))  # fmt: skip
    assert new_team is not None and new_team.risk is sla_risk.Risk.medium
    assert "no history yet" in new_team.factors
    hard = est(sla_risk.Inputs(time_left_minutes=80, complexity="complex", **base))
    assert hard is not None and hard.risk is sla_risk.Risk.high


# Duplicates and incidents (C21, C22)


def dup(**over: Any) -> duplicates.Facts:
    base: dict[str, Any] = {"id": uuid4(), "subject": "Help", "topic": None,
                            "channel": "email", "orders": frozenset()}  # fmt: skip
    base.update(over)
    return duplicates.Facts(**base)


def test_duplicates_use_the_ai_intent() -> None:
    a = dup(subject="Refund please", intent="refund_request")
    assert duplicates.score(a, dup(subject="Money back", intent="refund_request")).score == 2
    assert duplicates.score(a, dup(subject="Money back", intent=None)).score == 0
    # The same intent about two different orders: probably two issues.
    a = dup(subject="Refund", intent="refund_request", orders=frozenset({"1042"}))
    b = dup(subject="Money back", intent="refund_request", orders=frozenset({"2077"}))
    assert duplicates.score(a, b).score == 0
    assert "different order numbers" in duplicates.score(a, b).reasons
    # Without AI Triage, scoring is unchanged.
    a = dup(subject="Refund", orders=frozenset({"1042"}))
    b = dup(subject="Late parcel", orders=frozenset({"1042"}), channel="chat")
    assert duplicates.score(a, b).score == duplicates.SAME_ORDER + duplicates.OTHER_CHANNEL


def test_incidents_by_intent_come_last_and_change_nothing_without_ai() -> None:
    tickets: list[dict[str, Any]] = [
        {"id": i, "topic": None, "tags": [], "ai_intent": "outage"} for i in range(5)
    ]
    found = incidents.spikes(tickets, threshold=5)
    assert [(x.kind, x.value) for x in found] == [(incidents.Kind.intent, "outage")]
    assert "request" in found[0].title
    by_topic = [{"id": i, "topic": "Login", "tags": [], "ai_intent": "outage"} for i in range(5)]
    assert [x.kind for x in incidents.spikes(by_topic, threshold=5)] == [incidents.Kind.topic]
    assert incidents.matches("intent", "outage", None, [], intent="outage")
    assert not incidents.matches("intent", "outage", None, [], intent=None)


# The rules engine


def facts(**over: Any) -> Facts:
    base: dict[str, Any] = {"text": "x", "channel": Channel.email, "to_address": None,
                            "sentiment": Sentiment.negative}  # fmt: skip
    base.update(over)
    return Facts(**base)


def state() -> State:
    return State(type_id=None, team_id=None, priority=Priority.high, status=Status.open, tags=())


AI = facts(
    escalated=True, escalation_reasons=frozenset({"legal"}), spam_state="suspected",
    complexity="complex", sla_risk="high", ai_missing_info=True, ai_sensitive=False,
    ai_changed=frozenset({"intent"}), ai_trigger="reopen",
)  # fmt: skip


@pytest.mark.parametrize(("raw", "expected"), [
    ({"kind": "ai_escalation"}, True),
    ({"kind": "ai_escalation", "reasons": ["legal", "churn"]}, True),
    ({"kind": "ai_escalation", "reasons": ["churn"]}, False),
    ({"kind": "ai_spam"}, True),
    ({"kind": "ai_spam", "value": False}, False),
    ({"kind": "ai_missing_info"}, True),
    ({"kind": "ai_sensitive_data"}, False),
    ({"kind": "ai_sensitive_data", "value": False}, True),
    ({"kind": "ai_complexity_in", "values": ["complex"]}, True),
    ({"kind": "ai_complexity_in", "values": ["simple"]}, False),
    ({"kind": "ai_triage_changed"}, True),
    ({"kind": "ai_triage_changed", "fields": ["urgency"]}, False),
    ({"kind": "ai_reopened"}, True),
    ({"kind": "sla_risk_in", "risks": ["high"]}, True),
    ({"kind": "sla_risk_in", "risks": ["low", "medium"]}, False),
])  # fmt: skip
def test_phase2_conditions(raw: dict[str, Any], expected: bool) -> None:
    condition = engine.parse_condition(raw)
    assert engine.matches(condition, AI, state()) is expected
    assert engine.why(condition, AI, state())
    assert engine.parse_condition(engine.stored_condition(condition)) == condition


def test_no_ai_result_matches_no_phase2_condition() -> None:
    for raw in ({"kind": "ai_escalation"}, {"kind": "ai_spam"}, {"kind": "ai_missing_info"},
                {"kind": "ai_triage_changed"}, {"kind": "ai_reopened"},
                {"kind": "ai_complexity_in", "values": ["simple", "standard", "complex"]},
                {"kind": "sla_risk_in", "risks": ["low", "medium", "high"]}):  # fmt: skip
        assert engine.matches(engine.parse_condition(raw), facts(), state()) is False


@pytest.mark.parametrize("raw", [
    {"kind": "ai_escalation", "reasons": ["vibes"]},
    {"kind": "ai_complexity_in", "values": []},
    {"kind": "ai_triage_changed", "fields": ["mood"]},
    {"kind": "sla_risk_in", "risks": ["extreme"]},
    {"kind": "ai_spam", "value": "yes"},
])  # fmt: skip
def test_bad_phase2_conditions_are_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(RuleError):
        engine.parse_condition(raw)


def test_ai_conditions_wait_for_triage_but_sla_risk_does_not() -> None:
    with pytest.raises(RuleError):
        engine.check_conditions(Event.created, [engine.parse_condition({"kind": "ai_spam"})])
    engine.check_conditions(Event.ai_triaged, [engine.parse_condition({"kind": "ai_spam"})])
    engine.check_conditions(Event.created, [engine.parse_condition(
        {"kind": "sla_risk_in", "risks": ["high"]})])  # fmt: skip


def test_notify_supervisors_action() -> None:
    action = engine.parse_action({"kind": "notify_supervisors", "note": " Legal threat "})
    assert action == engine.NotifySupervisors("Legal threat")
    assert engine.parse_action(engine.stored_action(action)) == action
    changed, said = engine.act(action, state(), {}, {})
    assert said == "Supervisors notified" and changed.effects == (action,)
    with pytest.raises(RuleError):
        engine.parse_action({"kind": "notify_supervisors", "note": "x" * 201})


def test_the_rule_builder_offers_every_phase2_kind() -> None:
    found = flows.catalog(channels=["email"], statuses=["open"], sentiments=["negative"],
                          sla_states=["ok"], priorities=["high"])  # fmt: skip
    conditions = {c["kind"] for c in found["conditions"]}
    assert set(engine.CONDITION_KINDS) <= conditions | {"rule_ran"}
    assert "notify_supervisors" in {a["kind"] for a in found["actions"]}


# Autonomy: never act alone on an escalated ticket


def level(kind: Kind, escalated: bool, limits: autonomy.Limits | None = None) -> Any:
    return autonomy.decide(
        kind,
        autonomy.Level.automatic,
        limits or autonomy.Limits(),
        g.Guardrails(never_vip=False, never_negative=False, never_first_contact=False),
        autonomy.Facts(escalated=escalated),
        autonomy.Proposal(confidence=0.99),
    )


def test_never_escalated() -> None:
    assert "escalated" in level(Kind.reply, True).reasons
    assert "escalated" not in level(Kind.reply, False).reasons
    assert "escalated" not in level(Kind.tag, True).reasons  # replies only, by default
    on = autonomy.parse_limits({"never_escalated": True})
    assert "escalated" in level(Kind.tag, True, on).reasons
    off = autonomy.parse_limits({"never_escalated": False})
    assert "escalated" not in level(Kind.reply, True, off).reasons
    assert autonomy.dump_limits(on) == {"never_escalated": True}
    with pytest.raises(autonomy.BadAutonomy):
        autonomy.parse_limits({"never_escalated": "yes"})


# Translation (C23)


def test_agent_languages_and_the_job_kind() -> None:
    from cedesk.helpdesk.service import ai_cross_language, ai_triage

    found = ai_cross_language.agent_languages(
        ["German", "billing"], {"de": "german", "hi": "hindi"}
    )
    assert found == ["de"]
    assert ai_triage.TRIAGED_TRANSLATE == ai_cross_language.TRIAGED_KIND
    assert not rules.parse_settings(None).auto_translate  # off until an Admin turns it on


def test_mark_escalated_action() -> None:
    action = engine.parse_action({"kind": "mark_escalated", "reason": "legal"})
    assert action == engine.MarkEscalated("legal")
    assert engine.parse_action(engine.stored_action(action)) == action
    changed, said = engine.act(action, state(), {}, {})
    assert said == "Escalated (legal)" and changed.effects == (action,)
    for bad in ({"kind": "mark_escalated"}, {"kind": "mark_escalated", "reason": "vibes"}):
        with pytest.raises(RuleError):
            engine.parse_action(bad)
    found = flows.catalog(channels=["email"], statuses=["open"], sentiments=["negative"],
                          sla_states=["ok"], priorities=["high"])  # fmt: skip
    assert "mark_escalated" in {a["kind"] for a in found["actions"]}


def test_a_removed_password_is_not_found_again() -> None:
    text = "My username is testuser and my password is Blue-Tree-42, please check."
    once = sig.redacted(text, sig.sensitive_spans(text))
    assert once == "My username is testuser and my password is [password removed], please check."
    assert sig.sensitive_spans(once) == []  # a second "Remove it" finds nothing to remove
    assert sig.redacted(once, sig.sensitive_spans(once)) == once


@pytest.mark.parametrize(
    "text",
    [
        "My password is Blue-Tree-42",
        "My password is: Blue-Tree-42",
        "my password is still Blue-Tree-42",
        "password: No.1Customer",
        'password is "Blue-Tree-42"',
    ],
)
def test_a_password_never_leaves_for_an_ai(text: str) -> None:
    secrets = sig.secrets_in([text])
    out = sig.outbound(text, secrets)
    assert "Blue-Tree-42" not in out and "No.1Customer" not in out


def test_a_password_repeated_without_its_label_is_taken_out_too() -> None:
    first, again = 'password is "Blue-Tree-42"', "I typed Blue-Tree-42 again (Blue-Tree-42)."
    secrets = sig.secrets_in([first, again])
    assert "Blue-Tree-42" not in sig.outbound(again, secrets)


@pytest.mark.parametrize(
    "text",
    [
        "my password is not working",
        "Password was changed yesterday",
        "Delivery address PIN: 560001",
        "Where is order 4521?",
    ],
)
def test_ordinary_words_and_postal_codes_still_reach_the_ai(text: str) -> None:
    assert sig.outbound(text, sig.secrets_in([text])) == text


def test_a_short_pin_leaves_other_numbers_and_the_full_stop_alone() -> None:
    text = "My pin is 4521. My order 4521 is late."
    out = sig.outbound(text, sig.secrets_in([text]))
    assert out == "My pin is [password removed]. My order 4521 is late."
    long = "My pin is 883377"
    assert "883377" not in sig.outbound("I typed 883377 again", sig.secrets_in([long]))
