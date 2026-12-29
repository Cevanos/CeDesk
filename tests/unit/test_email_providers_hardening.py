"""Email providers, hardening (email provider plan, phase 7), without a database: the
network checks (private addresses, NAT64), the refused-webhook budget, a provider that said
"too many" waiting before it is tried again, and that no adapter logs a secret, an address,
a subject or a provider's own words."""

import logging
import smtplib
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest

from cedesk.email_providers import net
from cedesk.email_providers.mailgun import MailgunProvider
from cedesk.helpdesk.domain.email_providers import ErrorCode
from cedesk.helpdesk.service import email_providers as service
from cedesk.mail import SendError
from cedesk.ratelimit import SlidingWindowLimiter
from tests.unit.test_email_providers_zoho_sendgrid_mailgun import (
    EMAIL,
    SG_KEY,
    FakeSmtp,
    opened,
    sender,
)


def resolves(*found: str) -> Callable[..., Any]:
    return lambda host, port, **kw: [(10 if ":" in a else 2, 1, 6, "", (a, port)) for a in found]


@pytest.mark.parametrize("address", [
    "10.0.0.5", "127.0.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "192.168.1.1",  # noqa: S104
    "::1", "fe80::1", "fc00::1", "::ffff:10.0.0.1", "::ffff:127.0.0.1",
    "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
    "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
])  # fmt: skip
def test_a_mail_server_on_any_private_address_is_refused(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(net.socket, "getaddrinfo", resolves(address))
    with pytest.raises(net.Refused):
        net.checked_address("mail.evil.test", 587, allow_private=False)
    # One private answer among public ones is refused too (DNS rebinding: the address that
    # was checked is the one connected to, never a second lookup).
    monkeypatch.setattr(net.socket, "getaddrinfo", resolves("8.8.8.8", address))
    with pytest.raises(net.Refused):
        net.checked_address("mail.evil.test", 587, allow_private=False)


def test_public_addresses_and_nat64_of_public_ones_are_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for address in ["8.8.8.8", "::ffff:8.8.8.8", "64:ff9b::808:808", "2001:4860:4860::8888"]:
        monkeypatch.setattr(net.socket, "getaddrinfo", resolves(address))
        assert net.checked_address("mail.ok.test", 587, allow_private=False) == address


def test_the_connection_goes_to_the_address_that_was_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter([resolves("8.8.8.8"), resolves("10.0.0.5")])  # rebinding after the check
    monkeypatch.setattr(net.socket, "getaddrinfo", lambda *a, **k: next(answers)(*a, **k))
    seen: list[tuple[str, int]] = []

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> Any:
        seen.append(address)
        raise OSError("stop here")

    monkeypatch.setattr(net.socket, "create_connection", connect)
    with pytest.raises(OSError, match="stop here"):
        net.PinnedSMTP(
            "mail.ok.test", 587, timeout=1, allow_private=False, deadline=net.Deadline(5)
        )
    assert seen == [("8.8.8.8", 587)]


def test_the_refusal_budget_counts_only_what_is_hit() -> None:
    now = [0.0]
    limiter = SlidingWindowLimiter(2, 60, clock=lambda: now[0])
    assert limiter.waiting("ip") is None
    limiter.hit("ip")
    assert limiter.waiting("ip") is None
    assert limiter.waiting("ip") is None  # looking costs nothing
    limiter.hit("ip")
    assert limiter.waiting("ip") == 61
    now[0] = 61
    assert limiter.waiting("ip") is None


async def test_a_provider_that_said_too_many_waits_before_it_is_tried_again() -> None:
    senders = service.ProviderSenders(None, None, service.Options(), build=None)  # type: ignore[arg-type]
    now = [100.0]
    senders._clock = lambda: now[0]
    pid, other = uuid4(), uuid4()
    await senders.failed(uuid4(), pid, ErrorCode.rate_limited.value, 120)
    with pytest.raises(SendError) as caught:
        await senders.sender(uuid4(), pid)  # never reaches the database
    assert caught.value.code == "rate_limited" and not caught.value.permanent
    assert caught.value.retry_after == 121
    now[0] += 60
    with pytest.raises(SendError) as caught:
        await senders.sender(uuid4(), pid)
    assert caught.value.retry_after == 61
    # A shorter "too many" never shortens the wait; no time given: a minute; at most an hour.
    await senders.failed(uuid4(), pid, ErrorCode.rate_limited.value, 5)
    assert senders._paused[pid] == 220
    await senders.failed(uuid4(), other, ErrorCode.rate_limited.value, None)
    assert senders._paused[other] == 160 + 60
    await senders.failed(uuid4(), other, ErrorCode.rate_limited.value, 10**6)
    assert senders._paused[other] == 160 + 3600


# Log safety: no adapter or refusal logs a secret, an address, a subject or the provider's
# own words (which may repeat an address).

SECRETS = [SG_KEY, "key-123", "priya@example.com", "ravi@example.com", "Your order",
           "support@acme.test", "Hello"]  # fmt: skip


def logged(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)


async def test_no_adapter_logs_what_it_sends(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    failures: list[Exception] = [
        smtplib.SMTPRecipientsRefused({"priya@example.com": (550, b"priya@example.com no")}),
        smtplib.SMTPSenderRefused(553, b"support@acme.test not allowed", "support@acme.test"),
        smtplib.SMTPDataError(554, b"Message 'Your order' to priya@example.com rejected"),
        smtplib.SMTPAuthenticationError(535, b"key-123 is wrong"),
    ]
    for kind in ["sendgrid", "zoho", "smtp", "postmark"]:
        for fail in failures:
            with pytest.raises(SendError) as caught:
                await sender(kind, FakeSmtp(fail=fail), monkeypatch).send(EMAIL)
            for secret in SECRETS:
                assert secret not in str(caught.value), (kind, fail)
    await sender("sendgrid", FakeSmtp(b"Ok: queued as x1"), monkeypatch).send(EMAIL)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="'to' parameter priya@example.com is not valid")

    mailgun = MailgunProvider(opened("mailgun", {"domain": "mg.acme.test", "region": "us"}),
                              transport=httpx.MockTransport(handler))  # fmt: skip
    with pytest.raises(SendError) as caught:
        await mailgun.send(EMAIL)
    assert "priya@example.com" not in str(caught.value)
    text = logged(caplog)
    for secret in SECRETS:
        assert secret not in text


async def test_odd_postmark_posts_never_break_the_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lone surrogate in RawEmail, or ToFull not a list: read, never a 500."""
    import json as json_

    seen: list[tuple[bytes, list[str]]] = []

    async def hook_provider(sm: Any, pid: Any) -> tuple[Any, dict[str, Any]]:
        return uuid4(), {"id": pid, "kind": "postmark", "inbound_mode": "webhook", "name": "P"}

    async def receive(sm: Any, raw: bytes, *, recipients: list[str], **kw: Any) -> Any:
        seen.append((raw, recipients))
        raise _Stop

    class _Stop(Exception):
        pass

    monkeypatch.setattr(service, "_hook_provider", hook_provider)
    monkeypatch.setattr(service, "_postmark_password", lambda *a: None)
    monkeypatch.setattr(service, "receive", receive)
    nothing: Any = None
    inbound = service.Inbound(
        sealer=nothing,
        verifier=nothing,
        get=nothing,
        store=None,
        file_max_bytes=0,
        max_email_bytes=10_000_000,
        hash_key=b"k",
    )
    for to_full in ["a@b.test", 7, {"Email": "x"}, [{"Email": "c@d.test"}, "junk"]]:
        body = json_.dumps({"RawEmail": "Subject: hi\ud800\r\n\r\nbody", "ToFull": to_full,
                            "OriginalRecipient": "s@acme.test"}).encode()  # fmt: skip
        with pytest.raises(_Stop):
            await service.handle_email_hook(None, uuid4(), body, "application/json", {}, inbound)  # type: ignore[arg-type]
    assert all(b"hi?" in raw for raw, _ in seen)
    assert seen[-1][1] == ["s@acme.test", "c@d.test"]


async def test_an_ses_quota_used_up_pauses_its_provider_too() -> None:
    nothing: Any = None
    senders = service.ProviderSenders(nothing, nothing, service.Options())
    senders._clock = lambda: 0.0
    pid = uuid4()
    await senders.failed(uuid4(), pid, ErrorCode.quota_exceeded.value, 3600)
    with pytest.raises(SendError) as caught:
        await senders.sender(uuid4(), pid)
    assert caught.value.code == "quota_exceeded" and caught.value.retry_after == 3601
