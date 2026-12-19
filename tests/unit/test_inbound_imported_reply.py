"""Matching a reply to an email the old help desk sent before the switch (no '[T-1001]'
label, no reply headers CeDesk knows): the subject without prefixes and tags."""

import pytest

from cedesk.helpdesk.domain import inbound as rules


@pytest.mark.parametrize(
    ("subject", "base"),
    [
        ("Where is my order", "where is my order"),
        ("Re: Where is my order", "where is my order"),
        ("RE: RE: Fwd: Where is my order", "where is my order"),
        ("AW: Wo ist meine Bestellung", "wo ist meine bestellung"),
        ("Re[2]: Where is my order", "where is my order"),
        ("Re: Where is my order (#1234)", "where is my order (#1234)"),  # tags stay
        ("Re:   Where   is my   ORDER ", "where is my order"),
        ("Re: Order [A-1] arrived broken", "order [a-1] arrived broken"),
        ("", ""),
        ("Return policy", "return policy"),  # "Re" inside a word is not a prefix
        ("Résumé question", "résumé question"),
    ],
)
def test_the_base_subject(subject: str, base: str) -> None:
    assert rules.base_subject(subject) == base


@pytest.mark.parametrize(
    "subject",
    [
        "[Acme] Re: Where is my order",  # Zendesk-style prefix
        "Re: [#1234] Where is my order",  # ticket tag in front
        "Re: Where is my order [#1234]",  # ticket tag at the end
        "[Acme] Re: Where is my order (#1234)",
        "Re: Ticket Received - Where is my order",
    ],
)
def test_what_a_help_desk_adds_is_also_tried_without(subject: str) -> None:
    assert rules.reply_subjects(subject)[-1] == "where is my order"


def test_the_closest_subject_is_tried_first() -> None:
    assert rules.reply_subjects("Re: Order (#1001)") == ["order (#1001)", "order"]
    assert rules.reply_subjects("Re: [Acme]") == ["[acme]"]
    assert rules.reply_subjects("") == []


def inbound(subject: str, in_reply_to: str | None = None) -> rules.Inbound:
    return rules.Inbound(message_id="<m@x>", from_address="a@example.com", from_name="A",
                         to=["support@acme.test"], cc=[], subject=subject, text="hi",
                         in_reply_to=in_reply_to)  # fmt: skip


@pytest.mark.parametrize(
    ("subject", "in_reply_to", "reply"),
    [
        ("Re: Where is my order", None, True),
        ("Where is my order", "<abc@zendesk.com>", True),
        ("Where is my order", None, False),  # a new question, never matched by subject
        ("Return policy", None, False),
    ],
)
def test_only_a_reply_is_matched(subject: str, in_reply_to: str | None, reply: bool) -> None:
    assert rules.is_reply(inbound(subject, in_reply_to)) is reply


def test_a_long_chain_of_prefixes_and_tags_is_bounded() -> None:
    assert rules.reply_subjects("Re: [x] " * 500 + "Hello")  # no hang, something to try


@pytest.mark.parametrize(
    ("reply", "subjects", "found"),
    [
        ("Re: Refund", ["[Billing] Refund"], 0),  # the reply dropped a stored tag
        ("Re: Refund [#88]", ["[Billing] Refund"], 0),
        ("Re: Order", ["Order (#1001)"], 0),
        ("Re: Order", ["Order (#2002)", "Order (#1001)"], None),  # which one is unknown
        ("Re: Order (#1001)", ["Order (#2002)"], None),  # another order
        ("Re: Order (#1001)", ["Order (#2002)", "Order (#1001)"], 1),
        ("Re: Order (#1001)", ["Order"], 0),
        ("Re: Refund", ["Refund", "Refund"], 0),  # the newest of equal subjects
        ("Re: Refund", ["[Sales] Refund", "[Billing] Refund"], 0),  # no number: the newest
        ("[Acme] Re[2]: Order", ["Order (#1001)"], 0),  # a reply count is no order number
        ("Re: Something else", ["[Billing] Refund"], None),
    ],
)
def test_the_imported_ticket_a_reply_answers(
    reply: str, subjects: list[str], found: int | None
) -> None:
    assert rules.match_subject(reply, subjects) == found


NUMBERED = "[Acme #2222] Re: Where is my order"


@pytest.mark.parametrize(
    ("reply", "subjects", "source_ids", "found"),
    [
        # A ticket with the reply's number beats one with no number, whichever is newer.
        (NUMBERED, ["Where is my order", "[#2222] Where is my order"], (), 1),
        (f"Re: {NUMBERED}", ["Where is my order", "[#2222] Where is my order"], (), 1),
        (NUMBERED, ["[Acme] Where is my order", "[Order 2222] Where is my order"], (), 1),
        # The old help desk's own ticket number, when the stored subject has none.
        (NUMBERED, ["Where is my order", "Where is my order"], ("9001", "2222"), 1),
        (NUMBERED, ["Where is my order", "[#9999] Where is my order"], ("2222", "9999"), 0),
        # A number in every email (a brand's) does not hide the order number.
        ("[Store 24] Re: Order [#2222]", ["[Store 24] Order [#9999]"], (), None),
        ("[Store 24] Re: Order [#2222]", ["Order", "Order [#2222]"], (), 1),
        ("Re: Order [#2222]", ["[Store 24] Order [#2222]"], (), 0),
        # Nothing carries the reply's number: the unnumbered one, as before.
        (NUMBERED, ["[#9999] Where is my order", "Where is my order"], (), 1),
        (NUMBERED, ["[#9999] Where is my order"], (), None),
        # A number that is also in the subject itself still counts as a tag's number.
        ("Re: Report 2024 [#2024]", ["Report 2024", "[#2024] Report 2024"], (), 1),
        # Reply counts in other languages are not order numbers.
        ("SV[2]: Order (#1001)", ["Order (#1001)"], (), 0),
        ("[Acme] SV[2]: Order", ["Order (#1001)"], (), 0),
        # The ticket number alone never matches another subject.
        (NUMBERED, ["Refund"], ("2222",), None),
    ],
)
def test_a_number_in_the_reply_decides(
    reply: str, subjects: list[str], source_ids: tuple[str, ...], found: int | None
) -> None:
    assert rules.match_subject(reply, subjects, source_ids) == found


@pytest.mark.parametrize(
    ("reply", "subjects", "source_ids", "found"),
    [
        # Only "#N" names a ticket: a brand's or an order's number that is some ticket's
        # own number is not that ticket.
        ("[Store 24] Re: Order [#2222]", ["Order [#2222]", "Order"], ("5000", "24"), 0),
        ("[Order 2222] Re: Where", ["[Order 2222] Where", "Where"], ("5000", "2222"), 0),
        # A subject that is all brackets still matches behind an added tag.
        ("[Acme] Re: (no subject)", ["(no subject)"], (), 0),
        ("[Acme] Re: [Billing]", ["[Billing]"], (), 0),
    ],
)
def test_what_must_not_count_as_evidence(
    reply: str, subjects: list[str], source_ids: tuple[str, ...], found: int
) -> None:
    assert rules.match_subject(reply, subjects, source_ids) == found
