"""Zoho Mail, SendGrid and Mailgun without a network (email provider plan, phases 3 and 4):
what an Admin may enter, the webhook signatures (real ECDSA keys and HMAC), the form reader,
the SMTP sender's reply and size checks, and Mailgun's API through httpx's MockTransport.

These prove CeDesk's side only. Whether Zoho, SendGrid or Mailgun accept our email, keep our
Message-ID, and name it in their events as assumed here is the provider contract test's job
(run by hand with real accounts)."""

import base64
import hashlib
import hmac
import smtplib
import time
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from cedesk.email_providers import imap, smtp, webhooks
from cedesk.email_providers.base import Opened
from cedesk.email_providers.mailgun import MailgunProvider, mailgun_error
from cedesk.helpdesk.domain import email_providers as rules
from cedesk.helpdesk.domain.email_providers import ConfigError, ErrorCode
from cedesk.mail import MailFile, OutgoingEmail, SendError

EMAIL = OutgoingEmail(from_address="support@acme.test", from_name="Acme", to=["priya@example.com"],
                      cc=["ravi@example.com"], subject="Your order", text="Hello",
                      message_id="<abc-123@acme.test>")  # fmt: skip
SG_KEY = "SG." + "a" * 22 + "." + "b" * 43


def opened(kind: str, config: dict[str, Any], secret: str = "key-123") -> Opened:  # noqa: S107
    return Opened(uuid4(), uuid4(), kind, config, secret)


# What an Admin enters


def test_zoho_settings_pick_zohos_servers() -> None:
    paid = rules.zoho_config({"mailbox": "Support@Acme.test", "account": "organization",
                              "data_centre": "eu"})  # fmt: skip
    assert paid.config == {"mailbox": "support@acme.test", "account": "organization",
                           "data_centre": "eu", "custom_host": None,
                           "host": "smtppro.zoho.eu", "port": 465,
                           "security": "ssl", "username": "support@acme.test"}  # fmt: skip
    assert paid.needs_secret
    assert rules.zoho_imap(paid.config)["host"] == "imappro.zoho.eu"
    free = rules.zoho_config({"mailbox": "me@acme.test", "account": "personal", "port": 587})
    assert (free.config["host"], free.config["security"]) == ("smtp.zoho.com", "starttls")
    assert rules.zoho_imap(free.config) == {"host": "imap.zoho.com", "port": 993,
                                            "security": "ssl", "username": "me@acme.test",
                                            "folder": "INBOX"}  # fmt: skip
    # A data centre not listed: the name from Zoho's settings, which must be Zoho's.
    typed = rules.zoho_config({"mailbox": "me@acme.test", "host": "smtppro.zohocloud.ca"})
    assert rules.zoho_imap(typed.config)["host"] == "imappro.zohocloud.ca"
    for bad, says in [
        ({"mailbox": "not-an-address"}, "mailbox address"),
        ({"mailbox": "me@acme.test", "host": "smtp.evil.test"}, "Zoho's SMTP"),
        ({"mailbox": "me@acme.test", "host": "imap.zoho.com"}, "Zoho's SMTP"),
        ({"mailbox": "me@acme.test", "data_centre": "mars"}, "data centre"),
        ({"mailbox": "me@acme.test", "port": 2525}, "port"),
        ({"mailbox": "me@acme.test", "account": "team"}, "personal or organization"),
    ]:
        with pytest.raises(ConfigError, match=says):
            rules.zoho_config(bad)


def test_sendgrid_settings() -> None:
    found = rules.sendgrid_config({})
    assert found.config == {"host": "smtp.sendgrid.net", "port": 587, "security": "starttls",
                            "username": "apikey"}  # fmt: skip
    rules.sendgrid_key(SG_KEY)
    with pytest.raises(ConfigError, match="starts with SG"):
        rules.sendgrid_key("not-a-key")
    assert rules.public_key("", "x") is None
    pem = "-----BEGIN PUBLIC KEY-----\n" + "A" * 124 + "\n-----END PUBLIC KEY-----"
    assert rules.public_key(pem, "x") == "A" * 124
    with pytest.raises(ConfigError, match="exactly as SendGrid"):
        rules.public_key("short", "x")


def test_mailgun_settings() -> None:
    found = rules.mailgun_config({"domain": "MG.Acme.test.", "region": "eu"})
    assert found.config == {"domain": "mg.acme.test", "region": "eu"}
    assert rules.mailgun_sandbox("sandbox123.mailgun.org")
    assert not rules.mailgun_sandbox("mg.acme.test")
    for bad, says in [({"domain": "https://x"}, "sending domain"),
                      ({"domain": "mg.acme.test", "region": "au"}, "us or eu")]:  # fmt: skip
        with pytest.raises(ConfigError, match=says):
            rules.mailgun_config(bad)


def test_event_kinds() -> None:
    assert rules.sendgrid_event_kind("bounce", "bounce") == "bounced"
    assert rules.sendgrid_event_kind("bounce", "blocked") == "soft_bounced"
    assert rules.sendgrid_event_kind("dropped", None) == "rejected"
    assert rules.sendgrid_event_kind("spamreport", None) == "complained"
    assert rules.sendgrid_event_kind("open", None) is None  # engagement: not recorded
    assert rules.mailgun_event_kind("failed", "permanent") == "bounced"
    assert rules.mailgun_event_kind("failed", "temporary") == "soft_bounced"
    assert rules.mailgun_event_kind("accepted", None) is None
    assert rules.bracketed(" ABC@mg.Test ") == "<abc@mg.test>"
    assert rules.bracketed("<x@y>") == "<x@y>" and rules.bracketed("") == ""


# Signatures


@pytest.fixture
def ec_key() -> tuple[ec.EllipticCurvePrivateKey, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    der = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return key, base64.b64encode(der).decode()


def sendgrid_sign(key: ec.EllipticCurvePrivateKey, body: bytes, at: int) -> tuple[str, str]:
    stamp = str(at)
    signature = key.sign(stamp.encode() + body, ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(signature).decode(), stamp


def test_a_genuine_sendgrid_signature_is_believed_anything_else_refused(
    ec_key: tuple[ec.EllipticCurvePrivateKey, str],
) -> None:
    key, public = ec_key
    body, now = b'[{"event":"delivered"}]', int(time.time())
    signature, stamp = sendgrid_sign(key, body, now)
    webhooks.verify_sendgrid(public, signature, stamp, body)
    other = ec.generate_private_key(ec.SECP256R1())
    old = datetime.now(UTC) + timedelta(days=4)
    for args in [
        (public, signature, stamp, body + b" "),  # the body changed
        (public, signature, str(now + 1), body),  # the timestamp changed
        (public, sendgrid_sign(other, body, now)[0], stamp, body),  # another key signed it
        (public, None, stamp, body),
        (public, signature, None, body),
        (public, "not base64!", stamp, body),
        ("bm90IGEga2V5", signature, stamp, body),  # not a key
    ]:
        with pytest.raises(webhooks.Rejected):
            webhooks.verify_sendgrid(*args)
    with pytest.raises(webhooks.Rejected, match="too old"):
        webhooks.verify_sendgrid(public, signature, stamp, body, now=old)


def mailgun_sign(key: str, at: int | None = None) -> dict[str, str]:
    stamp, token = str(at or int(time.time())), uuid4().hex
    digest = hmac.new(key.encode(), (stamp + token).encode(), hashlib.sha256).hexdigest()
    return {"timestamp": stamp, "token": token, "signature": digest}


def test_a_genuine_mailgun_signature_is_believed_anything_else_refused() -> None:
    signed = mailgun_sign("signing-key-1")
    webhooks.verify_mailgun("signing-key-1", signed["timestamp"], signed["token"],
                            signed["signature"])  # fmt: skip
    old = mailgun_sign("signing-key-1", int(time.time()) - 10 * 3600)
    wrong = [("other-key", signed), ("signing-key-1", {**signed, "token": "x"}),
             ("signing-key-1", old), ("signing-key-1", {**signed, "signature": ""})]  # fmt: skip
    for key, sig in wrong:
        with pytest.raises(webhooks.Rejected):
            webhooks.verify_mailgun(key, sig["timestamp"], sig["token"], sig["signature"])


def test_the_form_reader_keeps_the_raw_email_byte_for_byte() -> None:
    raw = (b"From: a@x.test\r\nSubject: caf\xe9\r\nContent-Type: multipart/mixed; "
           b'boundary="in"\r\n\r\n--in\r\n\r\nol\xe9\r\n--in--\r\n')  # fmt: skip
    body = (b'--out\r\nContent-Disposition: form-data; name="email"\r\n\r\n' + raw
            + b'\r\n--out\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
            b"zzz\r\n--out--\r\n")  # fmt: skip
    assert webhooks.form_fields("multipart/form-data; boundary=out", body) == {"email": raw}
    posted = b"body-mime=" + urllib.parse.quote_from_bytes(raw).encode() + b"&recipient=a%40b.c"
    found = webhooks.form_fields("application/x-www-form-urlencoded", posted)
    assert found == {"body-mime": raw, "recipient": b"a@b.c"}
    assert webhooks.form_fields("application/json", b"{}") == {}


# SMTP: SendGrid's reply, sizes, a refused sender


class FakeSmtp:
    def __init__(self, reply: bytes = b"", fail: Exception | None = None) -> None:
        self.last_reply, self.fail = reply, fail

    def __enter__(self) -> "FakeSmtp":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def send_message(self, msg: Any) -> dict[str, Any]:
        if self.fail is not None:
            raise self.fail
        return {}


def sender(kind: str, fake: FakeSmtp, monkeypatch: pytest.MonkeyPatch) -> smtp.SmtpProvider:
    config = {"host": "smtp.sendgrid.net", "port": 587, "security": "starttls",
              "username": "apikey"}  # fmt: skip
    found = smtp.SmtpProvider(opened(kind, config, SG_KEY))
    monkeypatch.setattr(found, "_connect", lambda deadline: fake)
    return found


async def test_sendgrid_names_the_email_in_its_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSmtp(b"Ok: queued as 14c5d75ce93.dfd.64b469")
    receipt = await sender("sendgrid", fake, monkeypatch).send(EMAIL)
    assert receipt is not None and receipt.provider_message_id == "14c5d75ce93.dfd.64b469"
    assert receipt.delivered_message_ids == ()  # our Message-ID stays (to be pinned for real)
    assert await sender("smtp", fake, monkeypatch).send(EMAIL) is None
    assert await sender("sendgrid", FakeSmtp(b"OK"), monkeypatch).send(EMAIL) is None


async def test_an_email_over_the_kinds_limit_fails_before_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    big = OutgoingEmail(**{**EMAIL.__dict__,
                           "attachments": [MailFile("a.bin", "application/octet-stream",
                                                    b"x" * 23_000_000)]})  # fmt: skip
    with pytest.raises(SendError) as caught:
        await sender("sendgrid", FakeSmtp(fail=AssertionError("not sent")), monkeypatch).send(big)
    assert caught.value.code == "too_large" and caught.value.permanent


@pytest.mark.parametrize(
    ("fail", "code", "permanent"),
    [
        (smtplib.SMTPSenderRefused(553, b"Relaying disallowed", "x@acme.test"),
         "sender_not_verified", True),
        (smtplib.SMTPSenderRefused(451, b"try later", "x@acme.test"), "rate_limited", False),
        (smtplib.SMTPDataError(552, b"too big"), "too_large", True),
    ],
)  # fmt: skip
async def test_smtp_refusals_get_a_code(
    fail: Exception, code: str, permanent: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SendError) as caught:
        await sender("zoho", FakeSmtp(fail=fail), monkeypatch).send(EMAIL)
    assert (caught.value.code, caught.value.permanent) == (code, permanent)


def test_imap_turned_off_is_told_apart_from_a_wrong_password() -> None:
    assert imap._login_failed("b'[ALERT] IMAP access is disabled for this account'") \
        == ErrorCode.imap_disabled  # fmt: skip
    assert imap._login_failed("b'[AUTHENTICATIONFAILED] Invalid credentials'") \
        == ErrorCode.auth_failed  # fmt: skip


# Mailgun's API


def mailgun(
    handler: Callable[[httpx.Request], httpx.Response], region: str = "us"
) -> MailgunProvider:
    o = opened("mailgun", {"domain": "mg.acme.test", "region": region}, "key-abc")
    return MailgunProvider(o, transport=httpx.MockTransport(handler))


async def test_mailgun_gets_our_mime_unchanged_and_its_id_is_kept() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "<abc-123@acme.test>", "message": "Queued."})

    receipt = await mailgun(handler, "eu").send(EMAIL)
    [request] = seen
    assert str(request.url) == "https://api.eu.mailgun.net/v3/mg.acme.test/messages.mime"
    assert request.headers["authorization"] == "Basic " + base64.b64encode(b"api:key-abc").decode()
    body = request.content
    assert b'name="to"\r\n\r\npriya@example.com' in body
    assert b'name="to"\r\n\r\nravi@example.com' in body
    assert b"Message-ID: <abc-123@acme.test>" in body and b"Subject: Your order" in body
    # Our Message-ID kept: nothing else to remember.
    assert receipt is not None and receipt.provider_message_id == "abc-123@acme.test"
    assert receipt.delivered_message_ids == ()
    # Its own id: kept too, so the answer and its events still find the email.
    other = await mailgun(lambda r: httpx.Response(200, json={"id": "<2026.1@mg.acme.test>"})
                          ).send(EMAIL)  # fmt: skip
    assert other is not None and other.delivered_message_ids == ("<2026.1@mg.acme.test>",)


@pytest.mark.parametrize(
    ("status", "body", "code", "permanent"),
    [
        (401, "Forbidden", "auth_failed", True),
        (404, "Domain not found", "config_invalid", True),
        (400, "Sandbox subdomains are for test purposes only. Please add your own domain or "
              "add the address to authorized recipients", "sandbox", True),
        (400, "Domain mg.acme.test is not verified", "sender_not_verified", True),
        (400, "'to' parameter is not a valid address", "recipient_rejected", True),
        (413, "", "too_large", True),
        (429, "", "rate_limited", False),
        (502, "", "provider_unavailable", False),
    ],
)  # fmt: skip
async def test_mailgun_errors_get_a_code(
    status: int, body: str, code: str, permanent: bool
) -> None:
    with pytest.raises(SendError) as caught:
        await mailgun(lambda r: httpx.Response(status, text=body)).send(EMAIL)
    assert (caught.value.code, caught.value.permanent) == (code, permanent)
    assert body[:10] not in str(caught.value) or not body  # never the provider's words


def test_mailgun_asks_to_wait() -> None:
    now = 1_800_000_000.0
    for headers, wait in [({"retry-after": "30"}, 30),
                          ({"x-ratelimit-reset": str(int((now + 90) * 1000))}, 90),
                          ({"x-ratelimit-reset": str(int(now + 20))}, 20),
                          ({"retry-after": "99999"}, 3600), ({}, None)]:  # fmt: skip
        assert mailgun_error(429, "", headers, now).retry_after == wait


async def test_mailgun_network_trouble_is_tried_again() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(SendError) as caught:
        await mailgun(boom).send(EMAIL)
    assert caught.value.code == "provider_unavailable" and not caught.value.permanent


@pytest.mark.parametrize(
    ("status", "answer", "ok", "code"),
    [
        (200, {"domain": {"state": "active", "is_disabled": False}}, True, None),
        (200, {"domain": {"state": "unverified"}}, False, "sender_not_verified"),
        (200, {"domain": {"state": "active", "is_disabled": True}}, False, "account_paused"),
        (401, {}, False, "auth_failed"),
        (403, {}, True, None),  # a domain sending key can't read the domain: sending shows it
        (404, {}, False, "config_invalid"),
    ],
)  # fmt: skip
async def test_the_mailgun_test_reads_the_domain(
    status: int, answer: dict[str, Any], ok: bool, code: str | None
) -> None:
    result = await mailgun(lambda r: httpx.Response(status, json=answer)).test()
    assert (result.ok, None if result.code is None else result.code.value) == (ok, code)


# Postmark (phase 5)

PM_TOKEN = "1a2b3c4d-1a2b-1a2b-1a2b-1a2b3c4d5e6f"


def test_postmark_settings() -> None:
    found = rules.postmark_config({"message_stream": "replies"})
    assert found.config == {"host": "smtp.postmarkapp.com", "port": 587,
                            "security": "starttls", "message_stream": "replies"}  # fmt: skip
    assert rules.postmark_config({}).config["message_stream"] == "outbound"
    rules.postmark_token(PM_TOKEN)
    rules.webhook_password("a-long-random-pw-123")
    for call, says in [
        (lambda: rules.postmark_token("account-token"), "Server API token"),
        (lambda: rules.webhook_password("short"), "at least 16"),
        (lambda: rules.webhook_password("has:a:colon-in-it-x"), "no colon"),
        (lambda: rules.postmark_config({"message_stream": "Bad Stream"}), "stream"),
        (lambda: rules.postmark_config({"port": 465}), "port"),
    ]:
        with pytest.raises(ConfigError, match=says):
            call()
    assert rules.postmark_blocked("setup.EXE") and not rules.postmark_blocked("invoice.pdf")
    assert not rules.postmark_blocked("README")


def test_postmark_events() -> None:
    assert rules.postmark_event(
        {"RecordType": "Bounce", "ID": 42, "Type": "HardBounce", "Email": "p@x.test"}
    ) == ("bounce:42", "bounced", "p@x.test")
    assert rules.postmark_event({"RecordType": "Bounce", "ID": 43, "Type": "SoftBounce",
                                 "Email": "p@x.test"})[1] == "soft_bounced"  # type: ignore[index]  # fmt: skip
    assert rules.postmark_event({"RecordType": "Bounce", "ID": 44, "Type": "SoftBounce",
                                 "Inactive": True, "Email": "p"})[1] == "bounced"  # type: ignore[index]  # fmt: skip
    assert rules.postmark_event({"RecordType": "SpamComplaint", "ID": 5, "Email": "p"}) \
        == ("spamcomplaint:5", "complained", "p")  # fmt: skip
    assert rules.postmark_event({"RecordType": "Delivery", "MessageID": "m1",
                                 "Recipient": "P@x.test"}) \
        == ("delivery:m1:p@x.test", "delivered", "P@x.test")  # fmt: skip
    assert rules.postmark_event({"RecordType": "Open"}) is None


def test_postmarks_password_is_checked() -> None:
    def basic(user: str, password: str) -> str:
        return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    webhooks.verify_basic("a-long-random-pw-123", basic("postmark", "a-long-random-pw-123"))
    webhooks.verify_basic("a-long-random-pw-123", basic("anyone", "a-long-random-pw-123"))
    for header in [None, "", "Bearer x", basic("postmark", "wrong"), "Basic !!!"]:
        with pytest.raises(webhooks.Rejected):
            webhooks.verify_basic("a-long-random-pw-123", header)


def postmark_sender(fake: FakeSmtp, monkeypatch: pytest.MonkeyPatch) -> smtp.SmtpProvider:
    config = {"host": "smtp.postmarkapp.com", "port": 587, "security": "starttls",
              "message_stream": "replies"}  # fmt: skip
    found = smtp.SmtpProvider(opened("postmark", config, PM_TOKEN))
    monkeypatch.setattr(found, "_connect", lambda deadline: fake)
    return found


async def test_postmark_keeps_our_message_id_and_names_its_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = postmark_sender(FakeSmtp(b"OK"), monkeypatch)
    assert found.username == found.password == PM_TOKEN  # the token signs in
    msg = found._prepare(EMAIL)
    assert msg["X-PM-KeepID"] == "true" and msg["X-PM-Message-Stream"] == "replies"
    assert msg["X-PM-Metadata-cedesk-message-id"] == "<abc-123@acme.test>"
    assert msg["Message-ID"] == "<abc-123@acme.test>"
    # Not for other kinds.
    other = sender("sendgrid", FakeSmtp(), monkeypatch)._prepare(EMAIL)
    assert other["X-PM-KeepID"] is None


async def test_postmark_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = OutgoingEmail(
        **{**EMAIL.__dict__, "attachments": [MailFile("tool.exe", "application/x", b"x")]}
    )
    with pytest.raises(SendError) as caught:
        await postmark_sender(FakeSmtp(fail=AssertionError("not sent")), monkeypatch).send(blocked)
    assert caught.value.code == "attachment_blocked" and caught.value.permanent
    for fail, code in [
        (smtplib.SMTPDataError(550, b"Account is pending approval"), "sandbox"),
        (smtplib.SMTPDataError(550, b"The recipient is marked inactive"), "suppressed"),
        (smtplib.SMTPDataError(554, b"Something else"), None),
    ]:
        with pytest.raises(SendError) as caught:
            await postmark_sender(FakeSmtp(fail=fail), monkeypatch).send(EMAIL)
        assert caught.value.code == code and caught.value.permanent
