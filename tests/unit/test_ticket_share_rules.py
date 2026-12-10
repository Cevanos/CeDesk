"""Pure privacy-sensitive rules for portal ticket sharing."""

from datetime import date

from cedesk.helpdesk.domain.ticket_share import (
    AUDIT_ACTOR,
    MAX_ACTIVE,
    ROLES,
    invite_email,
    invite_subject,
    notice_header_id,
)


def test_notice_header_is_stable_scoped_and_uses_sender_domain() -> None:
    today = date(2026, 12, 3)
    same = notice_header_id("ticket", "person", today, "support@help.example")
    assert same == notice_header_id("ticket", "person", today, "support@help.example")
    assert same.endswith("@help.example>")
    assert same != notice_header_id("ticket", "person", date(2026, 12, 4), "support@help.example")
    assert same != notice_header_id("ticket", "someone-else", today, "support@help.example")


def test_invite_copy_contains_only_server_owned_values() -> None:
    label = "T-1042"
    workspace = "Acme Help"
    link = "https://help.example/acme/tickets/42"
    typed_subject = "Secret <script>"
    subject = invite_subject(label)
    body = invite_email(workspace, label, link)

    assert label in subject and label in body
    assert workspace in body and link in body
    assert typed_subject not in subject and typed_subject not in body


def test_public_constants_are_deliberately_small_and_non_identifying() -> None:
    assert MAX_ACTIVE == 20
    assert ROLES == ("view", "reply")
    assert "@" not in AUDIT_ACTOR
