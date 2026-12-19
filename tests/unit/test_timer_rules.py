"""Time-passed rules, the parts with no database: the timer, `last_reply_by`, `rule_ran`,
when a timer is due (`>=`), "why didn't it run?", and which safeguards only hold a run
for now."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from cedesk.helpdesk.domain import automation as guard
from cedesk.helpdesk.domain import flows
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.rules import Anchor, ReplyBy, RuleError, TimerState
from cedesk.helpdesk.domain.tickets import Channel, Priority, Status

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
OPEN = [{"kind": "status_in", "statuses": ["open", "pending"]}]
EMAIL = [{"kind": "send_email", "body": "Any news, {{customer.first_name}}?"}]
THREE = {"since": "our_reply", "minutes": 3, "unit": "minutes"}


def parse(timer: Any = THREE, conditions: list[Any] | None = None, event: str = "time_passed",
          rule_id: UUID | None = None) -> engine.Rule:  # fmt: skip
    return engine.parse_rule(
        rule_id or uuid4(), "Reminder", event, conditions or OPEN, EMAIL, timer
    )


def facts(**extra: Any) -> engine.Facts:
    return engine.Facts(text="", channel=Channel.email, to_address=None, sentiment=None,
                        now=NOW, **extra)  # fmt: skip


STATE = engine.State(type_id=None, team_id=None, priority=Priority.medium, status=Status.open,
                     tags=())  # fmt: skip


# The timer


def test_a_timer_reads_and_is_stored_in_one_shape() -> None:
    rule = parse({"since": "our_reply", "minutes": 1440, "unit": "hours"})
    assert rule.event is engine.Event.time_passed
    assert rule.timer == engine.Timer(Anchor.our_reply, 1440, engine.TimeUnit.hours)
    assert rule.timer.amount == 24
    assert engine.stored_timer(rule.timer) == {"since": "our_reply", "minutes": 1440,
                                               "unit": "hours"}  # fmt: skip
    assert engine.timer_text(rule.timer) == "24 hours after our last reply"
    one = engine.parse_timer({"since": "created", "minutes": 1440, "unit": "days"})
    assert engine.timer_text(one) == "1 day since the ticket was created"
    assert engine.parse_timer({"since": "customer_message", "minutes": 5}).unit.value == "minutes"


@pytest.mark.parametrize(
    "timer",
    [
        None,
        "3 minutes",
        {"since": "status_changed", "minutes": 3},
        {"since": "our_reply", "minutes": 0},
        {"since": "our_reply", "minutes": 525_601},
        {"since": "our_reply", "minutes": 3.5},
        {"since": "our_reply", "minutes": True},
        {"since": "our_reply", "minutes": 90, "unit": "hours"},  # not whole hours
        {"since": "our_reply", "minutes": 60, "unit": "weeks"},
    ],
)
def test_a_time_passed_rule_needs_a_sensible_timer(timer: Any) -> None:
    with pytest.raises(RuleError):
        parse(timer)


def test_only_a_time_passed_rule_has_a_timer() -> None:
    with pytest.raises(RuleError, match="Only a time_passed rule"):
        parse(THREE, event="customer_replied")
    assert parse(None, event="customer_replied").timer is None


def test_due_is_on_or_after_the_time() -> None:
    timer = engine.parse_timer(THREE)
    at = NOW - timedelta(minutes=3)
    assert engine.due_at(at, timer) == NOW  # exactly 3 minutes: due (>=)
    check = engine.check_timer(timer, anchor_at=at, customer_waiting=False,
                               active_since=at, now=NOW, resolved=False, merged=False,
                               imported=False, ran=None)  # fmt: skip
    assert check.state is TimerState.due
    early = engine.check_timer(timer, anchor_at=at, customer_waiting=False, active_since=at,
                               now=NOW - timedelta(seconds=1), resolved=False, merged=False,
                               imported=False, ran=None)  # fmt: skip
    assert early.state is TimerState.not_due and "Not due yet" in early.reason


def test_why_a_timer_did_not_run() -> None:
    timer = engine.parse_timer(THREE)
    at = NOW - timedelta(minutes=10)

    def check(**over: Any) -> engine.TimerCheck:
        given: dict[str, Any] = dict(anchor_at=at, customer_waiting=False, active_since=at,
                                     now=NOW, resolved=False, merged=False, imported=False,
                                     ran=None)  # fmt: skip
        return engine.check_timer(timer, **(given | over))

    assert check(resolved=True).state is TimerState.ineligible
    assert check(merged=True).state is TimerState.ineligible
    assert check(imported=True).state is TimerState.ineligible
    gone = check(anchor_at=None, customer_waiting=True)
    assert (gone.state, gone.reason) == (TimerState.no_moment,
                                         "The customer wrote after our last reply.")  # fmt: skip
    assert "no reply from us" in check(anchor_at=None).reason
    late = check(active_since=at + timedelta(minutes=1))
    assert late.state is TimerState.before_active and "on or after" in late.reason
    assert check(active_since=None).reason == "The rule is switched off."
    ran = check(ran="done")
    assert ran.state is TimerState.ran and ran.reason.startswith("Already ran for this moment")
    assert "cancelled" in check(ran="cancelled").reason
    other = engine.check_timer(engine.parse_timer({"since": "customer_message", "minutes": 3}),
                               anchor_at=None, customer_waiting=False, active_since=at,
                               now=NOW, resolved=False, merged=False, imported=False,
                               ran=None)  # fmt: skip
    assert other.reason == "No customer message is waiting for an answer."


def test_the_timeline_line_names_the_timer() -> None:
    rule = parse()
    assert engine.timer_line(rule, ["Email to the customer"]) == (
        "Rule applied: Reminder (3 minutes after our last reply) → Email to the customer"
    )


# last_reply_by


def test_last_reply_by_human_or_ai() -> None:
    rule = parse(conditions=[{"kind": "last_reply_by", "by": ["ai"]}])
    [cond] = rule.conditions
    assert engine.stored_condition(cond) == {"kind": "last_reply_by", "by": ["ai"]}
    assert engine.matches(cond, facts(last_reply_by=ReplyBy.ai), STATE)
    assert not engine.matches(cond, facts(last_reply_by=ReplyBy.human), STATE)
    assert not engine.matches(cond, facts(), STATE)  # no reply from us yet
    assert engine.why(cond, facts(last_reply_by=ReplyBy.ai), STATE) == (
        "our last reply was by the AI"
    )
    assert engine.why(cond, facts(), STATE) == "there is no reply from us yet"
    both = engine.parse_condition({"kind": "last_reply_by", "by": ["human", "ai"]})
    assert engine.matches(both, facts(last_reply_by=ReplyBy.human), STATE)
    with pytest.raises(RuleError):
        engine.parse_condition({"kind": "last_reply_by", "by": ["bot"]})
    # Any event may ask it.
    assert parse(None, [{"kind": "last_reply_by", "by": ["human"]}], "customer_replied")


# rule_ran


def test_rule_ran_true_false_and_negated() -> None:
    first = uuid4()
    rule = parse(conditions=[{"kind": "rule_ran", "rule_id": str(first)}])
    [cond] = rule.conditions
    assert engine.stored_condition(cond) == {"kind": "rule_ran", "rule_id": str(first),
                                             "negate": False}  # fmt: skip
    assert engine.matches(cond, facts(rules_ran=frozenset({first})), STATE)
    assert not engine.matches(cond, facts(), STATE)
    assert engine.why(cond, facts(), STATE) == "that rule has not run for this moment"
    negated = engine.parse_condition({"kind": "rule_ran", "rule_id": str(first), "negate": True})
    assert engine.matches(negated, facts(), STATE)
    assert not engine.matches(negated, facts(rules_ran=frozenset({first})), STATE)
    assert engine.rules_named(rule.conditions) == frozenset({first})


def test_rule_ran_is_only_for_time_passed_rules() -> None:
    cond = [{"kind": "rule_ran", "rule_id": str(uuid4())}]
    for event in ("created", "customer_replied", "sla_breached", "snooze_ended"):
        with pytest.raises(RuleError, match="only for time_passed"):
            parse(None, cond, event)
    with pytest.raises(RuleError):
        engine.parse_condition({"kind": "rule_ran", "rule_id": "nope"})


def test_rule_ran_must_name_another_timer_rule_from_the_same_moment() -> None:
    mine, same, other, plain = uuid4(), uuid4(), uuid4(), uuid4()

    def problems(named: UUID) -> list[str]:
        rule = parse(conditions=[{"kind": "rule_ran", "rule_id": str(named)}], rule_id=mine)
        timers = {mine: Anchor.our_reply, same: Anchor.our_reply,
                  other: Anchor.customer_message, plain: None}  # fmt: skip
        return engine.rule_ran_problems(rule, timers)

    assert problems(same) == []
    assert problems(mine) == ["rule_ran can't name the rule itself."]
    assert problems(uuid4()) == ["The rule its rule_ran condition names was deleted."]
    assert problems(plain) == ["The rule its rule_ran condition names is not a time_passed rule."]
    assert problems(other) == [
        "The rule its rule_ran condition names counts from a different moment."
    ]
    # And `problems` reports them for the rules page.
    rule = parse(conditions=[{"kind": "rule_ran", "rule_id": str(other)}], rule_id=mine)
    known = engine.Known(timers={other: Anchor.created})
    assert engine.problems(rule, {}, {}, known) == [
        "The rule its rule_ran condition names counts from a different moment."
    ]


# Flows and safeguards


def test_time_passed_is_not_a_flow_trigger() -> None:
    graph = {"nodes": [{"id": "start", "type": "trigger", "event": "time_passed"},
                       {"id": "a", "type": "action", "action": {"kind": "add_tag", "tag": "x"}}],
             "edges": [{"from": "start", "to": "a"}]}  # fmt: skip
    with pytest.raises(flows.FlowError, match="event is one of"):
        flows.parse_graph(graph)
    assert engine.Event.time_passed not in flows.TRIGGERS


def test_limits_hold_a_run_for_now_and_loop_protection_stops_it() -> None:
    zero = guard.Counts(0, 0, 0)
    assert guard.verdict(at_depth=1, counts=zero, per_hour=10, per_day=10) is None
    loop = guard.verdict(at_depth=guard.MAX_DEPTH + 1, counts=zero, per_hour=10, per_day=10)
    assert loop is not None and loop.retry is False
    for counts in (guard.Counts(guard.TICKET_CAP, 0, 0), guard.Counts(0, 10, 0),
                   guard.Counts(0, 0, 10)):  # fmt: skip
        held = guard.verdict(at_depth=1, counts=counts, per_hour=10, per_day=10)
        assert held is not None and held.retry is True
        assert guard.blocked_reason(at_depth=1, counts=counts, per_hour=10, per_day=10) == (
            held.reason
        )
