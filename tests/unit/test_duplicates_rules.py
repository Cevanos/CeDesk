"""One customer, one issue (differentiator plan #1): duplicate scoring and the unmerge
rules, without a database."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from cedesk.helpdesk.domain import duplicates as rules
from cedesk.helpdesk.domain.triage import BILLING, GENERAL, REFUND

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def facts(
    subject: str,
    *,
    topic: str | None = REFUND,
    channel: str = "email",
    orders: frozenset[str] = frozenset(),
    id: UUID | None = None,
) -> rules.Facts:
    return rules.Facts(id or uuid4(), subject, topic, channel, orders)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        # The values pg_trgm's similarity() gives for the same strings.
        ("refund for order 8392", "where is my refund order 8392", 0.5294117647058824),
        ("Torn T-shirt", "torn t-shirt again", 0.6666666666666666),
        ("payment failed", "login broken", 0.0),
        ("", "anything", 0.0),
    ],
)
def test_similarity_matches_pg_trgm(a: str, b: str, expected: float) -> None:
    assert rules.similarity(a, b) == pytest.approx(expected)


def test_reply_prefixes_and_accents_do_not_count() -> None:
    assert rules.normalise_subject("RE: Fwd:  Café  refund") == "cafe refund"
    assert rules.similarity("Re: Refund please", "refund please") == 1.0


def test_order_numbers_from_text_and_the_order_field() -> None:
    found = rules.order_numbers(
        ["Re: Order #A-1234 refund", "order status please", "see #help and order no. 77881"],
        {"order_id": "#8392"},
    )
    assert found == {"A-1234", "77881", "8392"}
    # Words after "order" or "#" with no digit are no order number.
    assert rules.order_numbers(["order status", "#urgent"], None) == frozenset()
    assert rules.order_numbers([None], {"order_id": 8392}) == {"8392"}


def test_score_adds_up_and_names_its_reasons() -> None:
    ticket = facts("Refund for order 8392", orders=frozenset({"8392"}))
    other = facts("Where is my refund? Order 8392", channel="chat", orders=frozenset({"8392"}))
    match = rules.score(ticket, other)
    assert match.score == 3 + 2 + 2 + 1
    assert match.reasons == (
        "same order #8392",
        f"same topic: {REFUND}",
        "similar subject",
        "also wrote by chat",
    )


def test_a_topic_alone_is_not_enough() -> None:
    ticket = facts("Refund for my shoes")
    other = facts("Something else entirely")
    assert rules.score(ticket, other).score == 2
    assert rules.suggest(ticket, [other]) == []


def test_the_general_topic_never_counts() -> None:
    ticket = facts("Hello", topic=GENERAL, channel="email")
    other = facts("A question", topic=GENERAL, channel="chat")
    assert rules.score(ticket, other).score == 1


def test_suggest_keeps_three_or_more_best_first_at_most_five() -> None:
    ticket = facts("Refund for order 8392", orders=frozenset({"8392"}))
    weak = facts("Other thing", topic=BILLING)  # 0
    topic_and_channel = facts("Other thing", channel="chat")  # 2 + 1
    strong = facts("refund for order 8392", orders=frozenset({"8392"}))  # 3 + 2 + 2
    many = [facts("Other thing", channel="chat") for _ in range(6)]
    found = rules.suggest(ticket, [weak, topic_and_channel, strong, *many])
    assert [m.id for m in found][:2] == [strong.id, topic_and_channel.id]
    assert len(found) == rules.SUGGEST_MAX
    assert all(m.score >= rules.SUGGEST_AT for m in found)
    # The ticket itself is never its own duplicate.
    assert rules.suggest(ticket, [ticket]) == []


def test_pair_is_one_order_and_never_the_same_ticket() -> None:
    a, b = uuid4(), uuid4()
    assert rules.pair(a, b) == rules.pair(b, a)
    with pytest.raises(ValueError, match="not a duplicate of itself"):
        rules.pair(a, a)


def test_window_is_one_to_thirty_days() -> None:
    assert rules.check_window(7) == 7
    for bad in (0, 31):
        with pytest.raises(ValueError, match="between 1 and 30"):
            rules.check_window(bad)


def test_unmerge_rules() -> None:
    ok = {"now": NOW, "erased": False, "target_merged": False}
    rules.check_unmerge(merged_at=NOW - timedelta(days=29), **ok)  # type: ignore[arg-type]
    cases = [
        ({"merged_at": None}, "before undo existed"),
        ({"merged_at": NOW - timedelta(days=31)}, "30 days"),
        ({"merged_at": NOW, "erased": True}, "erased"),
        ({"merged_at": NOW, "target_merged": True}, "Undo that merge first"),
    ]
    for change, message in cases:
        with pytest.raises(rules.CannotUnmerge, match=message):
            rules.check_unmerge(**(ok | change))  # type: ignore[arg-type]
