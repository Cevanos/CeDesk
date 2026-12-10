"""Test autonomy before switching it on (Feature W2): the rules, without a database."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import autonomy as a
from cedesk.helpdesk.domain import guardrails as g
from cedesk.helpdesk.domain import simulation as rules
from cedesk.helpdesk.domain.ai_log import Kind


def action(**kw: object) -> rules.Stored:
    values: dict[str, object] = {
        "id": uuid4(), "kind": "tag", "state": "done", "autonomy": "suggest",
        "confidence": 0.9, "proposed": None, "outcome": None,
        "created_at": datetime(2026, 11, 20, 3, tzinfo=UTC), "ticket_id": uuid4(),
        "number": 7, "facts": a.Facts(),
    }  # fmt: skip
    values.update(kw)
    return rules.Stored(**values)  # type: ignore[arg-type]


def test_settings_are_checked() -> None:
    found = rules.parse_proposed({"tag": {"level": "automatic", "limits": {"min_confidence": 1}}})
    assert found[Kind.tag].level is a.Level.automatic
    assert rules.dump(found) == {"tag": {"level": "automatic", "limits": {"min_confidence": 1.0}}}
    assert rules.load(rules.dump(found)) == found
    for bad in ({}, {"refund": {"level": "automatic"}}, {"tag": {"level": "x"}},
                {"tag": {"limits": {}}}, {"nope": {"level": "off"}},
                {"tag": {"level": "suggest", "limits": {"color": 1}}}):  # fmt: skip
        with pytest.raises(rules.BadSimulation):
            rules.parse_proposed(bad)
    for days in (0, 31, True):
        with pytest.raises(rules.BadSimulation):
            rules.check_days(days)  # type: ignore[arg-type]
    assert rules.check_days(30) == 30


def test_one_action_through_the_proposed_level() -> None:
    settings = {Kind.tag: rules.KindSetting(a.Level.automatic,
                                            a.Limits(hours=(8, 18)))}  # fmt: skip
    tally = rules.Tally.of({}, [])
    rails = g.Guardrails()
    rules.try_one(action(), settings, rails, tally)  # proposed at 03:00 UTC: outside hours
    rules.try_one(action(created_at=datetime(2026, 11, 20, 9, tzinfo=UTC), outcome="edited"),
                  settings, rails, tally)  # fmt: skip
    rules.try_one(action(kind="note"), settings, rails, tally)  # not tested: Suggest
    rules.try_one(action(facts=None), settings, rails, tally)
    rules.try_one(action(kind="gone_kind"), settings, rails, tally)
    c = tally.counters
    assert (c["checked"], c["would_ask"], c["would_execute"], c["would_suggest"],
            c["skipped"], c["later_edited"]) == (5, 1, 1, 1, 2, 1)  # fmt: skip
    assert [s["lowered"] for s in tally.samples] == [["hours"], []]
    assert tally.samples[1]["later"] == "edited"


def test_a_refund_never_runs_by_itself() -> None:
    settings = {Kind.refund: rules.KindSetting(a.Level.ask_first, a.Limits())}
    tally = rules.Tally.of({}, [])
    rules.try_one(action(kind="refund", proposed={"amount": "10", "currency": "EUR"}),
                  settings, g.Guardrails(), tally)  # fmt: skip
    assert tally.counters["would_ask"] == 1 and tally.counters["would_execute"] == 0
