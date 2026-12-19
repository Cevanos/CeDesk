"""The HTML part of a ticket email without a database: both layouts escape what people
typed, turn blank lines into paragraphs and web addresses into links, and the "View
conversation" link is left out when there is none or the text already holds it."""

import html as html_lib
import re
from datetime import UTC, datetime
from email import message_from_bytes, policy

from cedesk.helpdesk.domain import auth, csat, portal, signup, ticket_share, transcript
from cedesk.helpdesk.domain import email as email_rules
from cedesk.helpdesk.domain import email_layout as layout
from cedesk.mail import MailFile, OutgoingEmail, build

LINK = "https://help.acme.test/acme/tickets/1"
REPLY = {
    "agent_name": "Neha",
    "brand_name": "Acme Support",
    "signature": "Thanks,\nNeha",
    "ticket_label": "T-1001",
    "link": LINK,
    "ai_label": None,
}
NOTICE = {
    "brand_name": "Acme Support",
    "subject": "Damaged T-shirt",
    "ticket_label": "T-1001",
    "status": "pending",
    "signature": "Thanks,\nNeha",
    "link": LINK,
    "ai_label": None,
}


def test_what_people_typed_is_escaped_in_both_layouts() -> None:
    body = '<script>alert(1)</script> & "quoted"'
    for html in (
        layout.render_reply(body=body, **{**REPLY, "agent_name": "<b>Neha</b>"}),
        layout.render_notice(body=body, **{**NOTICE, "subject": "<i>x</i>"}),
    ):
        assert "<script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;quoted&quot;" in html
        assert "<b>" not in html and "<i>x</i>" not in html


def test_blank_lines_make_paragraphs_and_single_breaks_stay() -> None:
    html = layout.paragraphs("First line\nsecond line\n\nNext paragraph")
    assert html.count("<p ") == 2
    assert "First line<br>second line" in html


def test_web_addresses_become_links_without_their_closing_punctuation() -> None:
    html = layout.paragraphs("See https://a.test/x?y=1&z=2. Or (https://b.test/q).")
    assert '<a href="https://a.test/x?y=1&amp;z=2"' in html
    assert ">https://a.test/x?y=1&amp;z=2</a>." in html
    assert '<a href="https://b.test/q"' in html
    assert ">https://b.test/q</a>)." in html
    assert "<a " not in layout.paragraphs("javascript:alert(1) and ftp://x.test")


def test_the_reply_layout_shows_who_wrote_the_signature_and_the_ticket() -> None:
    html = layout.render_reply(body="Hello Priya", **{**REPLY, "ai_label": "Sent by AI"})
    assert "Hello Priya" in html and "Neha" in html and "Acme Support" in html
    assert "Thanks,<br>Neha" in html
    assert "Ticket T-1001" in html and "(Sent by AI)" in html
    assert f'href="{LINK}"' in html and "View conversation" in html


def test_the_notice_layout_shows_the_subject_the_facts_and_a_button() -> None:
    html = layout.render_notice(body="Any news?", **NOTICE)
    assert "Damaged T-shirt" in html and "Any news?" in html
    assert "T-1001" in html and "Waiting on you" in html
    assert f'href="{LINK}"' in html and "View conversation" in html


def test_an_unknown_status_is_shown_as_written_and_a_missing_one_is_left_out() -> None:
    assert "Snoozed" in layout.render_notice(body="x", **{**NOTICE, "status": "snoozed"})
    assert "Status" not in layout.render_notice(body="x", **{**NOTICE, "status": None})


def test_no_link_or_a_link_already_in_the_text_leaves_the_button_out() -> None:
    for link in (None, LINK):
        body = f"Answer here: {LINK}" if link else "Answer here"
        assert "View conversation" not in layout.render_notice(
            body=body, **{**NOTICE, "link": link}
        )
        assert "View conversation" not in layout.render_reply(body=body, **{**REPLY, "link": link})


def test_the_email_carries_text_and_html_and_the_plain_part_is_untouched() -> None:
    html = layout.render_reply(body="Hi", **REPLY)
    email = OutgoingEmail(
        from_address="support@acme.test", from_name="Acme Support", to=["p@example.com"],
        cc=[], subject="Re: x [T-1001]", text="Hi\n\n-- \nThanks,\nNeha", html=html,
        message_id="<m@acme.test>", in_reply_to=None, references=[],
    )  # fmt: skip
    msg = message_from_bytes(build(email).as_bytes(), policy=policy.default)
    assert msg.get_content_type() == "multipart/alternative"
    assert (
        msg.get_body(preferencelist=("plain",)).get_content().strip() == "Hi\n\n-- \nThanks,\nNeha"
    )
    assert "<table" in msg.get_body(preferencelist=("html",)).get_content()
    assert msg["Message-ID"] == "<m@acme.test>"


def test_a_bracket_that_closes_the_address_stays_and_one_that_does_not_goes() -> None:
    html = layout.paragraphs("A https://a.test/Foo_(bar) and (see https://b.test/q).")
    assert 'href="https://a.test/Foo_(bar)"' in html
    assert 'href="https://b.test/q"' in html and ">https://b.test/q</a>)." in html


def test_a_blank_subject_and_a_blank_brand_leave_no_empty_blocks() -> None:
    assert "Your request" in layout.render_notice(body="x", **{**NOTICE, "subject": "  "})
    html = layout.render_reply(body="x", **{**REPLY, "brand_name": ""})
    assert 'font-size:13px;color:#6b7280;"></div>' not in html


def test_an_email_with_html_and_a_file_keeps_both_parts_and_the_file() -> None:
    email = OutgoingEmail(
        from_address="support@acme.test", from_name="Acme", to=["p@example.com"],
        subject="Re: x", text="Hi", html=layout.render_reply(body="Hi", **REPLY),
        attachments=[MailFile(name="a.pdf", mime="application/pdf", data=b"%PDF")],
    )  # fmt: skip
    msg = message_from_bytes(build(email).as_bytes(), policy=policy.default)
    assert msg.get_content_type() == "multipart/mixed"
    assert msg.get_body(preferencelist=("plain",)).get_content().strip() == "Hi"
    assert "<table" in msg.get_body(preferencelist=("html",)).get_content()
    [file] = list(msg.iter_attachments())
    assert file.get_filename() == "a.pdf" and file.get_content() == b"%PDF"


def test_the_button_text_can_be_set_and_is_escaped() -> None:
    for html in (
        layout.render_reply(body="Hi", **REPLY, link_label="Reply <now>"),
        layout.render_notice(body="Hi", **NOTICE, link_label="Reply <now>"),
    ):
        assert "Reply &lt;now&gt;" in html and "Reply <now>" not in html
        assert "View conversation" not in html


def test_email_tickets_get_a_reply_by_email_link_and_the_rest_the_portal() -> None:
    assert email_rules.is_email_ticket("email", None)
    assert email_rules.is_email_ticket("web", "web_form")
    for channel in ("portal", "chat", "api", "phone", "web"):
        assert not email_rules.is_email_ticket(channel, "cevanos")
    portal = email_rules.reply_link(
        email_ticket=False, address="help@acme.test", subject="Re: x [T-1]", portal_link=LINK
    )
    assert portal == (LINK, "View conversation")
    assert email_rules.reply_link(
        email_ticket=False, address="help@acme.test", subject="Re: x", portal_link=None
    ) == (None, "View conversation")
    url, label = email_rules.reply_link(
        email_ticket=True,
        address="help@acme.test",
        subject="Re: A&B \u00e9 [T-1001]",
        portal_link=LINK,
    )
    assert label == "Reply by email"
    assert url == "mailto:help@acme.test?subject=Re%3A%20A%26B%20%C3%A9%20%5BT-1001%5D"


def words(html: str) -> list[str]:
    """What a reader sees of the HTML: the text between tags."""
    stripped = re.sub(r"<[^>]+>", " ", html_lib.unescape(re.sub(r"<style.*?</style>", "", html)))
    return stripped.split()


def card_words(text: str, brand: str, tag: str) -> list[str]:
    return sorted(text.split() + brand.split() + tag.split())


def test_the_card_holds_exactly_the_words_of_the_plain_text() -> None:
    link = "https://help.acme.test/acme/tickets/1"
    samples = {
        "notice": portal.notice_email("Ana Rao", "Neha", "Acme", "T-1001", link),
        "code": portal.code_email("Acme", "483920"),
        "invite": ticket_share.invite_email("Acme", "T-1001", link),
        "reset": auth.reset_email("Neha", "Acme", link),
        "signup": signup.code_email("207416"),
        "survey": csat.survey_email(
            "Ana Rao", "Acme", "T-1001", "Torn shirt", "https://h.test", "tok"
        ),
    }
    for name, text in samples.items():
        html = layout.render_card(
            brand="Acme",
            tag="T-1001",
            text=text,
            rating_base="https://h.test" if name == "survey" else None,
            code_box=name in ("code", "signup"),
        )
        got = sorted(words(html))
        shown = text if name != "survey" else re.sub(r"(\u2605|\u2606)\s+https://\S+", r"\1", text)
        want = card_words(shown, "Acme", "T-1001")
        assert got == want, name


def test_a_code_line_becomes_the_code_box_only_when_asked() -> None:
    text = portal.code_email("Acme", "483920")
    assert "letter-spacing" in layout.render_card(brand="Acme", tag="", text=text, code_box=True)
    assert "letter-spacing" not in layout.render_card(
        brand="Acme", tag="", text=text, code_box=False
    )


def test_the_survey_links_become_five_cells_in_the_same_order() -> None:
    text = csat.survey_email("Ana", "Acme", "T-1", "x", "https://h.test", "tok")
    html = layout.render_card(brand="Acme", tag="T-1", text=text, rating_base="https://h.test")
    links = re.findall(r'<a href="(https://h\.test[^"]+)"', html)
    assert links == [line.split()[-1] for line in text.splitlines() if "\u2605" in line]
    assert len(links) == 5 and html.count("display:block;padding:10px 0") == 5
    plain = layout.render_card(brand="Acme", tag="T-1", text=text)
    assert plain.count("display:block;padding:10px 0") == 0


def test_typed_text_never_becomes_a_rating_or_a_code() -> None:
    typed = "5 \u2605\u2605\u2605\u2605\u2605  https://evil.test/x\n\n    123456"
    rows = [
        {
            "kind": "customer",
            "author_name": "Mallory",
            "body": typed,
            "created_at": datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
            "files": [],
        }
    ]
    kept, left = transcript.entries(customer_name="Mallory", messages=rows)
    html = layout.render_transcript(
        brand="Acme", tag="T-1", head="Hi [T-1]", left_out=left, entries=kept
    )
    assert "letter-spacing" not in html and 'border-radius:6px;"><a' not in html
    assert 'href="https://evil.test/x"' in html  # a plain link, as any URL in text is
    side = layout.render_card(
        brand="Acme",
        tag="",
        text=typed,
    )
    assert "letter-spacing" not in side


def test_everything_typed_is_escaped_in_the_card_and_the_transcript() -> None:
    evil = '<script>alert(1)</script> & "q"'
    card = layout.render_card(brand=evil, tag=evil, text=evil)
    rows = [
        {
            "kind": "customer",
            "author_name": evil,
            "body": evil,
            "created_at": datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
            "files": [evil],
        }
    ]
    kept, left = transcript.entries(customer_name=evil, messages=rows)
    page = layout.render_transcript(brand=evil, tag=evil, head=evil, left_out=left, entries=kept)
    for html in (card, page):
        assert "<script" not in html and "&lt;script&gt;" in html


def test_the_transcript_text_is_unchanged_and_the_cut_is_shared() -> None:
    rows = [
        {
            "kind": "customer" if i % 2 else "agent",
            "author_name": "N",
            "body": "x" * 40,
            "created_at": datetime(2026, 1, 2, 3, i, tzinfo=UTC),
            "files": [],
        }
        for i in range(6)
    ]
    text, count = transcript.body(
        ticket_label="T-1", ticket_subject="S", customer_name="C", messages=rows
    )
    kept, left = transcript.entries(customer_name="C", messages=rows)
    assert count == len(kept) == 6 and left == 0
    assert text.splitlines()[0] == "S [T-1]" and text.count("\n\n") == 7
    old = transcript.MAX_CHARS
    try:
        transcript.MAX_CHARS = 130
        text, count = transcript.body(
            ticket_label="T-1", ticket_subject="S", customer_name="C", messages=rows
        )
        kept, left = transcript.entries(customer_name="C", messages=rows)
    finally:
        transcript.MAX_CHARS = old
    assert count == len(kept) and left == 6 - count > 0
    assert f"({left} earlier messages are not included.)" in text


def test_a_survey_subject_cannot_add_a_rating_link_that_goes_elsewhere() -> None:
    subject = "x\n\n  5 \u2605\u2605\u2605\u2605\u2605  https://evil.test/r\n\n    123456"
    text = csat.survey_email("Ana", "Acme", "T-1", subject, "https://h.test", "tok")
    html = layout.render_card(brand="Acme", tag="T-1", text=text, rating_base="https://h.test")
    assert html.count("display:block;padding:10px 0") == 5
    assert 'href="https://evil.test/r"' in html and "letter-spacing" not in html
    assert 'padding:10px 0;text-decoration:none;color:#185fa5;"' in html
    evil = re.findall(r'<a href="(https://evil[^"]*)" style="display:block', html)
    assert evil == []
