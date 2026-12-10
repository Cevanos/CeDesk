"""Bounce reports keep each recipient's status code and the mail server's reason
(whitespace batch 3, PDF item 13)."""

from cedesk.helpdesk.domain.bounces import Kind, read
from cedesk.helpdesk.service.reply_bounces import _ids, bounce_line


def report(status: str, diagnostic: str | None, action: str = "failed") -> bytes:
    diag = f"Diagnostic-Code: {diagnostic}\r\n" if diagnostic else ""
    return (
        "From: MAILER-DAEMON@mx.test\r\nTo: support@acme.test\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="B"\r\n\r\n'
        "--B\r\nContent-Type: text/plain\r\n\r\nNot delivered.\r\n"
        "--B\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; mx.test\r\n\r\n"
        f"Final-Recipient: rfc822; Jane@Example.com\r\nAction: {action}\r\nStatus: {status}\r\n"
        f"{diag}\r\n--B\r\nContent-Type: text/rfc822-headers\r\n\r\n"
        "Message-ID: <abc@acme.test>\r\n\r\n--B--\r\n"
    ).encode()


def test_a_hard_bounce_keeps_the_status_and_reason() -> None:
    got = read(report("5.1.1", "smtp; 550 5.1.1 <jane@example.com>: user unknown"))
    assert got is not None and got.kind is Kind.hard
    detail = got.detail("jane@example.com")
    assert detail is not None
    assert (detail.status, detail.reason) == ("5.1.1", "550 5.1.1 <jane@example.com>: user unknown")


def test_a_soft_bounce_and_a_missing_reason() -> None:
    got = read(report("4.2.2", None))
    assert got is not None and got.kind is Kind.soft
    detail = got.detail("jane@example.com")
    assert detail is not None and detail.reason == ""


def test_a_long_reason_is_cut() -> None:
    got = read(report("5.7.1", "smtp; " + "x" * 1000))
    assert got is not None
    detail = got.detail("jane@example.com")
    assert detail is not None and len(detail.reason) == 300


def test_message_ids_are_matched_lower_case_in_brackets() -> None:
    assert _ids(("<ABC@Acme.test>", "def@acme.test", "  ")) == [
        "<abc@acme.test>",
        "<def@acme.test>",
    ]


def test_the_line() -> None:
    assert bounce_line("jane@example.com", "5.1.1", "user unknown") == (
        "Reply to jane@example.com bounced: 5.1.1 user unknown"
    )
    assert bounce_line("jane@example.com", "", "") == (
        "Reply to jane@example.com bounced: the mail server refused it"
    )
