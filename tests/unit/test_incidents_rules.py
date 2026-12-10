"""Incidents (differentiator plan #6): spike detection and state changes, no database."""

import pytest

from cedesk.helpdesk.domain import incidents as rules
from cedesk.helpdesk.domain.triage import BILLING, DELIVERY, GENERAL


def t(n: int, topic: str | None = None, tags: tuple[str, ...] = ()) -> dict[str, object]:
    return {"id": f"00000000-0000-0000-0000-{n:012d}", "topic": topic, "tags": list(tags)}


def test_a_group_that_reaches_the_threshold_is_a_spike() -> None:
    tickets = [t(n, BILLING) for n in range(10)] + [t(20 + n, DELIVERY) for n in range(9)]
    [group] = rules.spikes(tickets, threshold=10)
    assert group.kind is rules.Kind.topic and group.value == BILLING
    assert len(group.ticket_ids) == 10
    assert group.title == f"10 tickets about topic “{BILLING}”"


def test_tags_count_too_and_the_general_topic_never_does() -> None:
    tickets = [t(n, GENERAL, ("payment-failed", "payment-failed")) for n in range(4)]
    [group] = rules.spikes(tickets, threshold=4)
    assert (group.kind, group.value, len(group.ticket_ids)) == (rules.Kind.tag, "payment-failed", 4)


def test_a_covered_group_is_not_suggested_again() -> None:
    tickets = [t(n, BILLING, ("Checkout",)) for n in range(5)]
    found = rules.spikes(tickets, threshold=5, covered=[("topic", BILLING), ("tag", "checkout")])
    assert found == []


def test_biggest_group_first() -> None:
    tickets = [t(n, BILLING) for n in range(5)] + [t(10 + n, DELIVERY) for n in range(7)]
    assert [g.value for g in rules.spikes(tickets, threshold=5)] == [DELIVERY, BILLING]


def test_matches_a_new_ticket() -> None:
    assert rules.matches("topic", BILLING, BILLING, [])
    assert not rules.matches("topic", BILLING, DELIVERY, ["billing"])
    assert rules.matches("tag", "Checkout", None, ["checkout"])
    assert not rules.matches(None, None, BILLING, [])


def test_settings_bounds() -> None:
    assert rules.check_settings(10, 60) == (10, 60)
    with pytest.raises(rules.IncidentError, match="between 3 and 1000"):
        rules.check_settings(2, 60)
    with pytest.raises(rules.IncidentError, match="10 to 1440"):
        rules.check_settings(10, 5)


def test_state_moves() -> None:
    rules.check_move("suggested", "open")
    rules.check_move("open", "dismissed")
    rules.check_move("resolved", "open")
    with pytest.raises(rules.IncidentError, match="resolve action"):
        rules.check_move("open", "resolved")
    with pytest.raises(rules.IncidentError, match="can't become"):
        rules.check_move("suggested", "nonsense")
    rules.check_takes_tickets("open")
    with pytest.raises(rules.IncidentError, match="Reopen it"):
        rules.check_takes_tickets("dismissed")


def test_titles_and_updates_are_checked() -> None:
    assert rules.clean_title("  Checkout   down ") == "Checkout down"
    with pytest.raises(rules.IncidentError):
        rules.clean_title(" ")
    with pytest.raises(rules.IncidentError):
        rules.clean_update("")
    assert rules.label(12) == "INC-12"


def test_the_same_tickets_never_make_two_incidents() -> None:
    tickets = [t(n, BILLING, ("payment-failed",)) for n in range(10)]
    found = rules.spikes(tickets, threshold=10)
    assert [(g.kind, g.value) for g in found] == [(rules.Kind.topic, BILLING)]
