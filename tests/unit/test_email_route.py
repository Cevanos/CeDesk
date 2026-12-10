"""Which way an email goes (Microsoft 365 plan, section 5), without a database: a normal
address keeps behaving as before, a Microsoft address sends conversations through Microsoft
and system emails from the server's own sender with the support address as Reply-To."""

from dataclasses import dataclass
from typing import Any

import pytest

from cedesk.helpdesk.domain import email as rules
from cedesk.helpdesk.service.email_route import (
    Route,
    address_of,
    default_address,
    route_for,
)
from cedesk.mail import OutgoingEmail, build


@dataclass(frozen=True)
class Fallback:
    address: str = "noreply@cedesk.test"
    name: str = "CeDesk"


NORMAL = rules.Address("support@acme.in", "Acme Support", "", is_default=True)
MICROSOFT = rules.Address("info@acme.in", "Acme Info", "", is_default=True, microsoft=True)


def row(status: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "address": "info@acme.in",
        "name": "Acme Info",
        "signature": "",
        "is_default": True,
        "microsoft_status": status,
        **extra,
    }


@pytest.mark.parametrize("conversation", [True, False])
def test_a_normal_address_is_unchanged(conversation: bool) -> None:
    assert route_for(NORMAL, conversation=conversation, fallback=Fallback()) == Route(
        "support@acme.in", "Acme Support", None, "smtp"
    )


def test_no_address_uses_the_servers_own_sender() -> None:
    assert route_for(None, conversation=False, fallback=Fallback()) == Route(
        "noreply@cedesk.test", "CeDesk", None, "smtp"
    )


def test_no_address_and_no_fallback_is_no_route() -> None:
    assert route_for(None, conversation=False, fallback=None) is None


def test_a_microsoft_conversation_goes_through_microsoft_from_the_address() -> None:
    assert route_for(MICROSOFT, conversation=True, fallback=None) == Route(
        "info@acme.in", "Acme Info", None, "microsoft"
    )


def test_a_microsoft_system_email_is_smtp_from_the_server_with_reply_to() -> None:
    assert route_for(MICROSOFT, conversation=False, fallback=Fallback()) == Route(
        "noreply@cedesk.test", "Acme Info", "info@acme.in", "smtp"
    )


def test_a_microsoft_system_email_without_a_server_sender_is_not_sent() -> None:
    assert route_for(MICROSOFT, conversation=False, fallback=None) is None


@pytest.mark.parametrize(
    ("status", "microsoft"),
    [(None, False), ("connected", True), ("needs_reconnect", True), ("error", True)],
)
def test_which_connection_statuses_make_an_address_microsoft(
    status: str | None, microsoft: bool
) -> None:
    assert address_of(row(status)).microsoft is microsoft


def test_a_row_without_the_status_column_is_a_normal_address() -> None:
    plain = row(None)
    del plain["microsoft_status"]
    assert address_of(plain).microsoft is False


def test_default_address_picks_the_default_row() -> None:
    other = row(None, address="b@acme.in", is_default=False)
    assert default_address([other, row("connected")]) == MICROSOFT.__class__(
        "info@acme.in", "Acme Info", "", True, True
    )
    assert default_address([other]) is None


def test_the_domain_address_defaults_to_not_microsoft() -> None:
    assert rules.Address("a@b.co", "A", "", True).microsoft is False


def _email(**extra: Any) -> OutgoingEmail:
    return OutgoingEmail(
        from_address="noreply@cedesk.test", from_name="Acme Info", to=["c@x.co"],
        subject="Hi", text="Hello", **extra,
    )  # fmt: skip


def test_reply_to_is_a_header_only_when_set() -> None:
    assert build(_email())["Reply-To"] is None
    assert build(_email(reply_to="info@acme.in"))["Reply-To"] == "info@acme.in"


def test_an_outgoing_email_goes_by_smtp_unless_told_otherwise() -> None:
    assert _email().via == "smtp"
    assert _email(via="microsoft").via == "microsoft"
