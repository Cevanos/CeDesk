"""Rule checks' pure part (whitespace task 3): one entry per enabled rule, with the failed
conditions explained the way test mode explains them."""

from uuid import UUID

from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.rules import CheckOutcome, State
from cedesk.helpdesk.domain.tickets import Channel, Priority, Status

RULE = engine.parse_rule(
    UUID(int=5), "VIP refunds", "created",
    [{"kind": "text_contains_any", "words": ["refund"]}, {"kind": "contact_vip", "value": True}],
    [{"kind": "set_priority", "priority": "high"}],
)  # fmt: skip
FACTS = engine.Facts(text="Refund please", channel=Channel.email, to_address=None, sentiment=None)
STATE = State(type_id=None, team_id=None, priority=Priority.medium, status=Status.open, tags=())


def test_only_the_failed_conditions_are_listed_with_the_fact() -> None:
    entry = engine.check_entry(RULE, 2, CheckOutcome.no_match, facts=FACTS, state=STATE)
    assert entry == {
        "rule_id": str(UUID(int=5)), "name": "VIP refunds", "order": 2, "outcome": "no_match",
        "reason": None,
        "failed": [{"condition": "contact_vip", "why": "the customer is not VIP"}],
    }  # fmt: skip


def test_other_outcomes_carry_no_failed_conditions() -> None:
    for outcome in (CheckOutcome.ran, CheckOutcome.no_change):
        entry = engine.check_entry(RULE, 1, outcome)
        assert (entry["outcome"], entry["failed"], entry["reason"]) == (outcome.value, [], None)
    blocked = engine.check_entry(RULE, 1, CheckOutcome.blocked, reason="x" * 400)
    assert blocked["outcome"] == "blocked" and len(blocked["reason"]) == engine.REASON_MAX


def test_the_fact_is_capped() -> None:
    long_key = engine.parse_rule(
        UUID(int=6), "Plan", "created",
        [{"kind": "contact_field", "key": "plan", "op": "equals", "value": "gold"}],
        [{"kind": "set_priority", "priority": "high"}],
    )  # fmt: skip
    facts = engine.Facts(text="", channel=Channel.web, to_address=None, sentiment=None,
                         attributes={"plan": "p" * 500})  # fmt: skip
    entry = engine.check_entry(long_key, 1, CheckOutcome.no_match, facts=facts, state=STATE)
    assert len(entry["failed"][0]["why"]) == engine.WHY_MAX
