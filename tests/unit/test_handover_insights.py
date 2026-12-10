"""Every handover teaches Cevanos (AI-native plan Feature W1): the pure rules."""

from uuid import uuid4

from cedesk.helpdesk.domain import handover_insights as rules


def h(
    reason: str | None, topic: str | None, subject: str = "Help", name: str | None = None
) -> rules.Handover:
    return rules.Handover(uuid4(), reason, topic, subject, name)


def test_grouped_by_reason_and_topic_most_first_five_examples() -> None:
    items = [h("low_confidence", "Refund status") for _ in range(7)]
    items += [h("Low_Confidence", " refund  STATUS "), h(None, None), h("customer_asked", None)]
    found = rules.groups(items)
    assert [(g.reason, g.topic, g.count) for g in found] == [
        ("low_confidence", "refund status", 8), ("customer_asked", "other", 1),
        ("unknown", "other", 1)]  # fmt: skip
    assert [g.key for g in found] == ["g1", "g2", "g3"]
    assert len(found[0].ticket_ids) == 5 and found[0].ticket_ids[0] == items[0].ticket_id


def test_examples_lose_names_emails_phones_and_cards() -> None:
    text = rules.redact("Meera Shah (meera@example.org, +91 98765 43210) card 4111 1111 1111 1111",
                        "Meera Shah")  # fmt: skip
    assert "Meera" not in text and "Shah" not in text and "meera@" not in text
    assert "98765" not in text and "4111" not in text and "[name]" in text


def test_suggestions_only_for_known_groups() -> None:
    found = rules.groups([h("a", "b")])
    raw = [{"group": "g1", "suggestion": "  Add  the article "}, {"group": "g1", "suggestion": "x"},
           {"group": "g2", "suggestion": "made up"}, {"group": "g1"}, "junk"]  # fmt: skip
    assert rules.suggestions(raw, found) == {
        "g1": {"text": "Add the article", "kind": "knowledge", "article_title": None}}  # fmt: skip
    assert rules.suggestions([{"group": "g1", "suggestion": " "}], found) == {}
