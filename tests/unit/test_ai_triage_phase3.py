"""AI Triage Phase 3, the pure parts (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C26-C33):
contract v1.2 offer and checks, the "AI can resolve" limit and condition, agent
recommendation, suggested rules, similar-ticket answers and backfill estimates."""

import itertools
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from cedesk.helpdesk.domain import agent_recommend as rec
from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain import ai_triage_assist as assist
from cedesk.helpdesk.domain import autonomy, flows, rule_suggest
from cedesk.helpdesk.domain import guardrails as g
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain import similar_tickets as similar
from cedesk.helpdesk.domain import triage_backfill as backfill
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.ai_triage import Mode, Offer, Settings
from cedesk.helpdesk.domain.rules import Facts, State
from cedesk.helpdesk.domain.tickets import Channel, Priority, Sentiment, Status

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
M1, M2, M3 = (str(uuid4()) for _ in range(3))
A1, A2 = (str(uuid4()) for _ in range(2))
MACROS = assist.offered_macros([
    {"id": M1, "name": "Refund approved",
     "steps": [{"kind": "reply", "text": "Hi Priya, card 4111 1111 1111 1111 refunded"},
               {"kind": "add_tag", "tag": "refund"},
               {"kind": "set_status", "status": "resolved"}]},
    {"id": M2, "name": "Ask for order id", "steps": [{"kind": "reply", "text": "Order id?"}]},
    {"id": M3, "name": "Escalate", "steps": [{"kind": "set_team", "team_id": str(uuid4())}]},
])  # fmt: skip
ARTICLES = assist.offered_articles([
    {"id": A1, "title": "How refunds work", "body": "Refunds take 5 days.", "status": "published"},
    {"id": A2, "title": "Draft", "body": "Not yet", "status": "draft"},
])  # fmt: skip
OFFER = Offer(intents=(rules.Intent("refund_request", "Refund request"),), macros=MACROS,
              articles=ARTICLES)  # fmt: skip
ALL = Settings(mode=Mode.suggest)


def body(settings: Settings = ALL) -> dict[str, Any]:
    return rules.request_body(
        ticket_ref="t", channel="email", subject="Refund", created_at=NOW,
        trigger=rules.Trigger.created, status="open", current={}, messages=[], offer=OFFER,
        settings=settings, customer=None,
    )  # fmt: skip


# Contract v1.2: the offer


def test_contract_is_1_2_and_offers_macros_and_articles_only_when_asked() -> None:
    assert rules.CONTRACT_VERSION == "1.2"
    offer = body()["offer"]
    assert [m["id"] for m in offer["macros"]] == [M1, M2, M3]
    assert offer["next_action_kinds"] == list(assist.NEXT_ACTION_KINDS)
    assert [a["id"] for a in offer["articles"]] == [A1]  # a draft is never offered
    assert offer["resolvable_blockers"] == list(assist.RESOLVABLE_BLOCKERS)
    sent = body(Settings(mode=Mode.suggest, capabilities=rules.PHASE1 | rules.PHASE2))
    assert not {"macros", "articles", "next_action_kinds", "resolvable_blockers"} & set(
        sent["offer"]
    )  # a workspace without the Phase 3 capabilities sends what it always sent


def test_a_macro_is_offered_by_what_it_does_never_by_its_words() -> None:
    first = MACROS[0]
    assert first.description == "sends a reply · adds tag refund · sets status resolved"
    assert "Priya" not in str(body()["offer"]) and "4111" not in str(body()["offer"])
    assert assist.describe_macro("not a list") == "changes nothing"


# Contract v1.2: the checks


def validate(data: dict[str, Any]) -> rules.Validated:
    return rules.validate(data, OFFER, rules.want(ALL), source_text="refund please")


def test_next_action_names_only_an_offered_macro() -> None:
    v = validate({"next_action": {"kind": "apply_macro", "macro_id": M1.upper(),
                                  "steps": ["Check the order", " ", "Refund it", "a", "b"],
                                  "reason": "a refund", "confidence": 0.8}})  # fmt: skip
    action = v.assist.next_action
    assert action is not None and action.macro_id == M1  # matched without case
    assert action.steps == ("Check the order", "Refund it", "a")  # at most 3, blanks out
    v = validate({"next_action": {"kind": "apply_macro", "macro_id": str(uuid4()),
                                  "confidence": 0.9}})  # fmt: skip
    assert v.assist.next_action is None and "next_action" in v.dropped
    v = validate({"next_action": {"kind": "delete_ticket", "confidence": 0.9}})
    assert v.assist.next_action is None and "next_action" in v.dropped
    v = validate({"next_action": {"kind": "wait", "confidence": 2}})
    assert v.assist.next_action is None


def test_a_step_is_clipped_and_card_numbers_are_removed() -> None:
    long_step = "Refund card 4111 1111 1111 1111 " + "x" * 300
    v = validate({"next_action": {"kind": "reply", "confidence": 0.9, "steps": [long_step]}})
    assert v.assist.next_action is not None
    step = v.assist.next_action.steps[0]
    assert "4111 1111" not in step and len(step) <= assist.STEP_MAX


def test_macro_and_article_suggestions_only_from_the_offer() -> None:
    v = validate({
        "macro_suggestions": [{"value": M2, "confidence": 0.6}, {"value": M1, "confidence": 0.9},
                              {"value": M1, "confidence": 0.1},
                              {"value": str(uuid4()), "confidence": 0.99}],
        "article_suggestions": [{"value": A1, "confidence": 0.8},
                                {"value": A2, "confidence": 0.9}],
    })  # fmt: skip
    assert [p.value for p in v.assist.macros] == [M1, M2]  # best first, each once
    assert [p.value for p in v.assist.articles] == [A1]  # the draft was never offered
    assert {"macro_suggestions", "article_suggestions"} <= set(v.dropped)


@pytest.mark.parametrize(
    ("raw", "eligible"),
    [
        ({"value": True, "blockers": [], "confidence": 0.95}, True),
        ({"value": True, "blockers": [], "confidence": 0.89}, False),  # under 0.9
        ({"value": True, "blockers": ["needs_refund"], "confidence": 0.99}, False),
        ({"value": True, "blockers": ["made_up"], "confidence": 0.99}, False),  # -> other
        ({"value": False, "blockers": [], "confidence": 0.99}, False),
    ],
)
def test_ai_resolvable_is_eligible_only_when_sure_and_unblocked(
    raw: dict[str, Any], eligible: bool
) -> None:
    found, bad = assist.check_resolvable(raw)
    assert found is not None and not bad
    assert found.eligible(0.5) is eligible  # a lower workspace threshold changes nothing
    assert found.stored(0.5)["eligible"] is eligible
    if raw["blockers"] == ["made_up"]:
        assert found.blockers == ("other",)


def test_ai_resolvable_threshold_can_only_be_raised() -> None:
    found, _ = assist.check_resolvable({"value": True, "blockers": [], "confidence": 0.93})
    assert found is not None and found.eligible(0.9) and not found.eligible(0.95)


def test_a_broken_block_fails_alone_and_unasked_blocks_are_ignored() -> None:
    v = validate({"intent": {"value": "refund_request", "confidence": 0.9},
                  "ai_resolvable": "yes", "macro_suggestions": "M1"})  # fmt: skip
    assert v.values["intent"].value == "refund_request"
    assert v.assist.resolvable is None and v.assist.macros == []
    assert {"ai_resolvable", "macro_suggestions"} <= set(v.dropped)
    phase2 = rules.validate(
        {"next_action": {"kind": "wait", "confidence": 0.9}}, OFFER,
        rules.want(Settings(mode=Mode.suggest, capabilities=rules.PHASE1)), source_text="x",
    )  # fmt: skip
    assert phase2.assist.empty() and "next_action" not in phase2.dropped


def test_merge_macros_people_first_and_never_a_deleted_macro() -> None:
    names = {M1: "Refund approved", M2: "Ask for order id"}
    history = [{"id": M2, "uses": 7}, {"id": M3, "uses": 9}]  # M3 was deleted since
    picks = [{"value": M1, "confidence": 0.65}, {"value": M2, "confidence": 0.9},
             {"value": str(uuid4()), "confidence": 0.99}]  # fmt: skip
    found = assist.merge_macros(picks, history, names, floor=0.6)
    assert [(m["macro_id"], m["source"]) for m in found] == [(M2, "both"), (M1, "ai")]
    assert assist.merge_macros(picks, [], names, floor=0.7)[0]["macro_id"] == M2


# C29: the autonomy limit (stricter only) and the rule condition


def test_only_ai_resolvable_parses_and_round_trips() -> None:
    limits = autonomy.parse_limits({"only_ai_resolvable": True})
    assert limits.only_ai_resolvable is True
    assert autonomy.dump_limits(limits) == {"only_ai_resolvable": True}
    with pytest.raises(autonomy.BadAutonomy):
        autonomy.parse_limits({"only_ai_resolvable": "yes"})


def test_only_ai_resolvable_is_never_more_permissive() -> None:
    """Every combination: the limit never gives a higher level than without it, and it
    blocks Automatic on a reply exactly when the ticket is not eligible."""
    for kind, stored, vip, negative, escalated, resolvable, confidence, on in itertools.product(
        list(Kind), list(autonomy.Level), (False, True), (False, True), (False, True),
        (False, True), (0.5, 0.95), (None, False, True),
    ):  # fmt: skip
        facts = autonomy.Facts(vip=vip, sentiment="negative" if negative else "neutral",
                               escalated=escalated, ai_resolvable=resolvable)  # fmt: skip
        rails = g.Guardrails(never_vip=True, never_negative=True, never_first_contact=False)
        proposal = autonomy.Proposal(confidence=confidence)
        without = autonomy.decide(kind, stored, autonomy.Limits(), rails, facts, proposal)
        with_it = autonomy.decide(kind, stored, autonomy.Limits(only_ai_resolvable=on), rails,
                                  facts, proposal)  # fmt: skip
        assert with_it.level <= without.level
        blocked = on is True and kind is Kind.reply and not resolvable
        if blocked and without.level is autonomy.Level.automatic:
            assert with_it.level is autonomy.Level.ask_first
            assert "not_ai_resolvable" in with_it.reasons
        if not blocked:
            assert with_it.level == without.level


def state() -> State:
    return State(type_id=None, team_id=None, priority=Priority.high, status=Status.open, tags=())


def facts(**over: Any) -> Facts:
    return Facts(text="x", channel=Channel.email, to_address=None,
                 sentiment=Sentiment.neutral, **over)  # fmt: skip


def test_ai_resolvable_rule_condition() -> None:
    cond = engine.parse_condition({"kind": "ai_resolvable"})
    assert cond == engine.AiResolvable(True)
    assert engine.stored_condition(cond) == {"kind": "ai_resolvable", "value": True}
    assert engine.matches(cond, facts(ai_resolvable=True), state())
    assert not engine.matches(cond, facts(), state())
    no = engine.parse_condition({"kind": "ai_resolvable", "value": False})
    assert engine.matches(no, facts(), state())
    with pytest.raises(engine.RuleError):  # only "When AI Triage finishes"
        engine.check_conditions(engine.Event.created, [cond])
    engine.check_conditions(engine.Event.ai_triaged, [cond])
    found = flows.catalog(channels=["email"], statuses=["open"], sentiments=["negative"],
                          sla_states=["ok"], priorities=["high"])  # fmt: skip
    kinds = {c["kind"] for c in found["conditions"]}
    assert "ai_resolvable" in kinds


# C27: who could take this ticket


def candidate(name: str, **over: Any) -> rec.Candidate:
    return rec.Candidate(member_id=uuid4(), name=name, **over)


def test_ineligible_agents_are_never_suggested() -> None:
    people = [
        candidate("Gone", is_active=False, same_intent_resolved=50),
        candidate("Light", takes_tickets=False, same_intent_resolved=50),
        candidate("Other team", fits_team=False, same_intent_resolved=50),
        candidate("On leave", on_leave=True, same_intent_resolved=50),
        candidate("Neha", same_intent_resolved=1),
    ]
    found = rec.recommend(people, intent="refund_request")
    assert [r.name for r in found] == ["Neha"]
    assert rec.recommend(people[:4], intent="refund_request") == []


def test_history_skills_csat_and_room_rank_and_away_comes_after() -> None:
    people = [
        candidate("Busy expert", same_intent_resolved=10, skills=frozenset({"billing"}),
                  csat_avg=4.8, csat_count=20, open_now=9, max_open=10),
        candidate("Free novice", same_intent_resolved=0, open_now=0, max_open=10),
        candidate("Offline expert", same_intent_resolved=10, skills=frozenset({"Billing"}),
                  csat_avg=4.8, csat_count=20, open_now=0, max_open=10, status="offline"),
    ]  # fmt: skip
    found = rec.recommend(people, intent="refund_request", required_skills=["billing"])
    assert [r.name for r in found] == ["Busy expert", "Free novice", "Offline expert"]
    best = found[0]
    assert "resolved 10 refund_request tickets in 90 days" in best.reasons
    assert "has the skill billing" in best.reasons and 0 < best.score <= 1
    assert "lacks the skill billing" in found[1].reasons
    assert found[2].reasons[0] == "offline now"  # the one reason the list shows


# C32: suggested rules


def row(intent: str, field: str, value: str, n: int, total: int) -> dict[str, Any]:
    return {"intent": intent, "field": field, "value": value, "n": n, "total": total}


def test_rules_are_suggested_only_above_70_percent_of_20_tickets() -> None:
    team = str(uuid4())
    found = rule_suggest.pick([
        row("refund_request", "team", team, 15, 20),  # 75 %: yes
        row("refund_request", "priority", "high", 14, 20),  # 70 %: not more than 70
        row("delivery", "team", team, 19, 19),  # 19 tickets: too few
        row("login", "tag", "x", 30, 30),  # tags are not mined
        row("refund_request", "team", str(uuid4()), 3, 20),
    ])  # fmt: skip
    assert [(f.intent, f.field, f.value, f.share) for f in found] == [
        ("refund_request", "team", team, 0.75)
    ]


def test_a_suggested_rule_is_a_valid_ai_triaged_rule() -> None:
    team = str(uuid4())
    draft = rule_suggest.draft("refund_request", "team", team, "Billing")
    assert draft["name"] == "AI intent refund_request: team Billing"
    conditions = [engine.parse_condition(c) for c in draft["conditions"]]
    actions = [engine.parse_action(a) for a in draft["actions"]]
    engine.check_conditions(engine.Event(draft["event"]), conditions)
    assert actions == [engine.SetTeam(UUID(team))]
    prio = rule_suggest.draft("refund_request", "priority", "high")
    assert [engine.parse_action(a) for a in prio["actions"]] == [engine.SetPriority(Priority.high)]


# C26: similar tickets


def test_similar_answers_are_checked() -> None:
    own, a, b = uuid4(), uuid4(), uuid4()
    raw = {"data": {"similar": [
        {"ref": str(a), "score": 0.71}, {"ref": str(b), "score": 0.95},
        {"ref": str(own), "score": 0.99},  # never the ticket itself
        {"ref": "not-an-id", "score": 0.99}, {"ref": str(uuid4()), "score": 0.69},
        {"ref": str(a), "score": 0.9}, {"ref": str(uuid4()), "score": True},
        {"ref": str(uuid4()), "score": 1.5},
    ]}}  # fmt: skip
    assert similar.check_answer(raw, own) == [(b, 0.95), (a, 0.71)]
    assert similar.check_answer({"data": None}, own) == []
    assert similar.check_answer("broken", own) == []


def test_the_index_gets_a_redacted_summary_only() -> None:
    item = similar.index_item(uuid4(), "Card 4111 1111 1111 1111 was charged " + "x" * 400,
                              "refund_request", NOW)  # fmt: skip
    assert set(item) == {"ref", "summary", "intent", "resolved_at"}
    assert "4111 1111" not in item["summary"] and len(item["summary"]) <= similar.SUMMARY_MAX
    refs, after = similar.refs_page({"data": {"refs": [str(uuid4()), "bad"], "next": "abc"}})
    assert len(refs) == 1 and after == "abc"
    assert similar.refs_page({"data": {"refs": [], "next": None}}) == ([], None)
    values = similar.entity_values([{"value": "ORD-1042"}, {"value": "ord-1042"}, {"value": "x"}])
    assert values == ["ord-1042"]


# C33: backfill


def test_backfill_range_is_checked() -> None:
    ok = backfill.check({"start": "2026-01-01T00:00:00Z", "end": "2026-02-01T00:00:00Z"}, NOW)
    assert ok.include_imported is False and ok.start < ok.end
    for bad in (
        {"start": "2026-02-01T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
        {"start": "2026-01-01", "end": "2026-02-01"},  # no time zone
        {"start": "2025-01-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"},  # over 365 days
        {"start": "2026-12-01T00:00:00Z", "end": (NOW + timedelta(days=1)).isoformat()},
        {"start": "x", "end": "y"},
        {"start": "2026-01-01T00:00:00Z", "end": "2026-02-01T00:00:00Z", "include_imported": 1},
    ):
        with pytest.raises(backfill.BackfillError):
            backfill.check(bad, NOW)


def test_backfill_estimate_and_hourly_room() -> None:
    est = backfill.estimate(1000, Decimal("0.5"), 200).view()
    assert est == {"tickets": 1000, "engine": "cevanos", "credits": 500.0, "per_ticket": 0.5,
                   "tokens": None, "tokens_per_ticket": None, "days": None,
                   "basis_runs": 200, "hours": round(1000 / backfill.PER_HOUR, 1),
                   "is_estimate": True, "too_many": False}  # fmt: skip
    assert backfill.estimate(10, None, 0).view()["credits"] is None  # no live runs yet
    assert backfill.room(0) == backfill.PER_PASS
    assert backfill.room(backfill.PER_HOUR - 5) == 5
    assert backfill.room(backfill.PER_HOUR + 10) == 0
    assert backfill.PER_HOUR == 360  # 20 % of 5 jobs a workspace every 10 s


# Own AI key (own-key plan, Phase 3)


def test_backfill_estimate_on_an_own_key_is_in_tokens_and_days() -> None:
    est = backfill.own_key_estimate(1000, tokens=150_000, calls=100, daily_limit=500).view()
    assert est["engine"] == "own_key" and est["credits"] is None
    assert est["tokens_per_ticket"] == 1500 and est["tokens"] == 1_500_000
    assert est["days"] == 3  # 400 a day: 80 % of 500 leaves room for new tickets
    assert est["basis_runs"] == 100
    none_yet = backfill.own_key_estimate(10, tokens=0, calls=0, daily_limit=500).view()
    assert none_yet["tokens"] is None and none_yet["days"] == 1
    assert backfill.own_key_estimate(0, 10, 1, 500).view()["days"] == 0


def test_an_own_key_backfill_leaves_a_fifth_of_the_daily_limit() -> None:
    assert backfill.own_key_daily(500) == 400 and backfill.own_key_daily(1) == 1
    assert backfill.own_key_room(390, 5, 500) == 5  # 400 - today's calls - waiting jobs
    assert backfill.own_key_room(400, 0, 500) == 0 and backfill.own_key_room(450, 9, 500) == 0


def test_local_similar_match_words() -> None:
    words = similar.match_words("Refund for order 1042, please!", "Charged TWICE; wants refund")
    assert words == ["refund", "order", "1042", "charged", "twice", "wants"]
    assert similar.match_words(None, "") == []
    assert len(similar.match_words(" ".join(f"word{i}" for i in range(50)))) == similar.WORDS_MAX
    for word in similar.match_words("it's a (test) | & ! <x> 'quote' café_au_lait"):
        assert all(ch.isalnum() or ch == "_" for ch in word)  # safe as a search term
