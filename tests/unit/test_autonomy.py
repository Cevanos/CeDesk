"""AI autonomy rules (AI-native plan Feature 4). Every combination is tried: nothing ever
gets a level above the stored one or the kind's cap, and a failed limit means a person."""

from decimal import Decimal
from itertools import product
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import autonomy as a
from cedesk.helpdesk.domain import guardrails as g
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.autonomy import Facts, Level, Limits, Proposal

TEAM = uuid4()


def test_never_above_the_stored_level_or_the_cap() -> None:
    facts = [Facts(), Facts(vip=True), Facts(sentiment="negative"), Facts(first_contact=True),
             Facts(reopen_count=5), Facts(team_id=TEAM, hour=3)]  # fmt: skip
    limits = [Limits(), Limits(min_confidence=0.0), Limits(teams=(TEAM,)), Limits(hours=(9, 17)),
              Limits(never_vip=False, never_first_contact=False)]  # fmt: skip
    proposals = [Proposal(0.0), Proposal(0.95), Proposal(0.95, Decimal(10), "USD")]
    for kind, stored, lim, fact, prop in product(Kind, Level, limits, facts, proposals):
        found = a.decide(kind, stored, lim, g.DEFAULT, fact, prop)
        assert found.level <= stored and found.level <= a.MAX_LEVEL[kind]
        if found.level is Level.automatic:
            assert found.reasons == []


def test_refund_and_merge_stop_at_ask_first() -> None:
    for kind in (Kind.refund, Kind.merge):
        with pytest.raises(a.BadAutonomy):
            a.check_level(kind, Level.automatic)
        assert a.decide(kind, Level.automatic, Limits(), g.DEFAULT, Facts(),
                        Proposal(1.0)).level is Level.ask_first  # fmt: skip
    a.check_level(Kind.reply, Level.automatic)


@pytest.mark.parametrize(
    ("facts", "limits", "proposal", "reason"),
    [
        (Facts(vip=True), Limits(), Proposal(0.9), "vip"),
        (Facts(sentiment="negative"), Limits(), Proposal(0.9), "negative"),
        (Facts(first_contact=True), Limits(), Proposal(0.9), "first_contact"),
        (Facts(reopen_count=3), Limits(), Proposal(0.9), "reopened"),
        (Facts(), Limits(), Proposal(0.7), "low_confidence"),
        (Facts(), Limits(), Proposal(0.9, Decimal(5), "USD"), "amount"),
        (Facts(), Limits(teams=(TEAM,)), Proposal(0.9), "team"),
        (Facts(hour=20), Limits(hours=(9, 17)), Proposal(0.9), "hours"),
    ],
)
def test_each_limit_lowers_automatic_to_ask_first(
    facts: Facts, limits: Limits, proposal: Proposal, reason: str
) -> None:
    found = a.decide(Kind.tag, Level.automatic, limits, g.DEFAULT, facts, proposal)
    assert found.level is Level.ask_first and reason in found.reasons


def test_limits_can_relax_the_guardrails_and_hours_wrap() -> None:
    relaxed = Limits(never_vip=False)
    assert a.decide(Kind.tag, Level.automatic, relaxed, g.DEFAULT, Facts(vip=True),
                    Proposal(0.9)).level is Level.automatic  # fmt: skip
    night = Limits(hours=(22, 6))
    assert a.decide(Kind.tag, Level.automatic, night, g.DEFAULT, Facts(hour=23),
                    Proposal(0.9)).level is Level.automatic  # fmt: skip
    assert a.decide(Kind.tag, Level.automatic, night, g.DEFAULT, Facts(hour=12),
                    Proposal(0.9)).level is Level.ask_first  # fmt: skip
    money = Limits(max_amount=Decimal(20), currency="USD")
    assert a.decide(Kind.tag, Level.automatic, money, g.DEFAULT, Facts(),
                    Proposal(0.9, Decimal(15), "USD")).level is Level.automatic  # fmt: skip


def test_limits_are_checked_and_round_trip() -> None:
    found = a.parse_limits({"min_confidence": 0.9, "teams": [str(TEAM)], "hours": [9, 17],
                            "max_amount": "25", "currency": "EUR", "never_vip": False})  # fmt: skip
    assert a.parse_limits(a.dump_limits(found)) == found
    assert a.dump_limits(Limits()) == {}
    for bad in ({"nope": 1}, {"min_confidence": 2}, {"hours": [9, 9]}, {"hours": [9]},
                {"teams": ["x"]}, {"max_amount": "5"}, {"never_vip": "no"}):  # fmt: skip
        with pytest.raises(a.BadAutonomy):
            a.parse_limits(bad)
    with pytest.raises(a.BadAutonomy):
        Level.of("sometimes")


def test_draft_outcome() -> None:
    draft = "Hi Priya, your parcel ships on Tuesday. Sorry for the wait!"
    assert a.outcome(draft, draft) == "used"
    assert a.outcome(draft, draft.replace("  ", " ") + " ") == "used"
    assert a.outcome(draft, draft.replace("Tuesday", "Wednesday")) == "edited"
    assert a.outcome(draft, "Totally different words.") == "edited"
