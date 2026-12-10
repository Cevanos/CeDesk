"""Help-center gaps (AI-native plan Feature 9): the pure rules."""

from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import help_gaps as rules


def test_queries_and_reasons_are_cleaned() -> None:
    assert rules.clean_query("  Change   Delivery ADDRESS ") == "change delivery address"
    assert rules.clean_query("   ") is None and rules.clean_query(None) is None
    assert len(rules.clean_query("x" * 500) or "") == 200
    assert rules.clean_reason("  too   vague ", helpful=False) == "too vague"
    assert rules.clean_reason(" ", helpful=True) is None
    with pytest.raises(ValueError):
        rules.clean_reason("great", helpful=True)


def test_subjects_lose_cards_emails_and_phones() -> None:
    sent = rules.subject("Card 4111 1111 1111 1111, mail ravi@example.org, call +91 98765 43210")
    assert "4111" not in sent and "ravi@" not in sent and "98765" not in sent
    assert "[email]" in sent and "[phone]" in sent
    assert rules.subject("Order 1042 late") == "Order 1042 late"  # an order number stays


def test_gaps_keep_only_offered_examples_and_at_least_three() -> None:
    t = [uuid4() for _ in range(4)]
    searches = {"change address": 5}
    raw = [
        {"title": "Change address", "ticket_ids": [str(t[0]), str(t[0]), str(t[1]), "nope"],
         "searches": ["Change  Address", "unknown"], "confidence": 0.8,
         "draft": {"title": "How to change it", "body": "Steps"}},
        {"title": "Two only", "ticket_ids": [str(t[1]), str(t[2])]},
        {"title": "refund POLICY", "ticket_ids": [str(x) for x in t]},  # an article already
        {"title": "Tracking", "ticket_ids": [str(x) for x in t[:3]], "confidence": 7},
        {"title": "Tracking", "ticket_ids": [str(x) for x in t]},  # same title twice
        "junk", {"ticket_ids": [str(x) for x in t]},
    ]  # fmt: skip
    found = rules.check_gaps(raw, t, searches, ["Refund policy"])
    assert [g.title for g in found] == ["Change address", "Tracking"]  # most asked first
    first = found[0]
    assert first.ticket_ids == (t[0], t[1]) and first.searches == ("change address",)
    assert first.question_count == 7 and first.confidence == 0.8
    assert (first.draft_title, first.draft_body) == ("How to change it", "Steps")
    assert found[1].confidence is None and found[1].draft_title is None


def test_which_articles_get_an_edit() -> None:
    assert rules.needs_edit(helpful=2, not_helpful=5)
    assert not rules.needs_edit(helpful=6, not_helpful=5)
    assert not rules.needs_edit(helpful=0, not_helpful=4)
    assert rules.check_edit({"title": " T ", "body": "B", "reason": "r"}) == rules.Edit(
        "T", "B", "r"
    )
    with pytest.raises(ValueError):
        rules.check_edit({"title": "T", "body": " "})
