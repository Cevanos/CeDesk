"""Checks that a webhook really comes from the provider, before anything in it is used.

- SendGrid (Inbound Parse security policy and the Event Webhook): an ECDSA signature
  (base64, ASN.1) over the timestamp header followed by the raw request body, SHA-256, with
  the public key SendGrid shows (base64 DER). twilio.com/docs/sendgrid/for-developers/
  tracking-events/getting-started-event-webhook-security-features and parsing-email/
  securing-your-parse-webhooks.
- Mailgun (Routes and webhooks): hex HMAC-SHA256 of timestamp + token, keyed with the
  account's HTTP webhook signing key (documentation.mailgun.com, securing-webhooks).

How old a signed request may be: long enough for the provider's own retries (SendGrid
retries for up to 3 days, Mailgun for 8 hours), since a replay changes nothing: an email is
received once (its Message-ID), an event recorded once (its id).
"""

import base64
import binascii
import email
import email.message
import email.policy
import hashlib
import hmac
import urllib.parse
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key

SENDGRID_MAX_AGE = timedelta(days=3, hours=1)
MAILGUN_MAX_AGE = timedelta(hours=9)
FUTURE = timedelta(minutes=5)

SENDGRID_SIGNATURE = "x-twilio-email-event-webhook-signature"
SENDGRID_TIMESTAMP = "x-twilio-email-event-webhook-timestamp"


class Rejected(Exception):
    """Not signed by the provider with the key set on this provider (or too old)."""


def ecdsa_key(text: str) -> ec.EllipticCurvePublicKey:
    """SendGrid's verification key (base64 DER); ValueError when it isn't one."""
    try:
        key = load_der_public_key(base64.b64decode(text, validate=True))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("not a public key") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise ValueError("not an elliptic-curve key")
    return key


def _fresh(seconds: str, max_age: timedelta, now: datetime) -> None:
    try:
        at = datetime.fromtimestamp(int(seconds.strip()), UTC)
    except (ValueError, OverflowError, OSError):
        raise Rejected("bad timestamp") from None
    if at > now + FUTURE or now - at > max_age:
        raise Rejected("too old")


def verify_sendgrid(
    key_text: str, signature: str | None, timestamp: str | None, body: bytes,
    *, now: datetime | None = None,
) -> None:  # fmt: skip
    if not signature or not timestamp:
        raise Rejected("not signed")
    _fresh(timestamp, SENDGRID_MAX_AGE, now or datetime.now(UTC))
    try:
        key = ecdsa_key(key_text)
        der = base64.b64decode(signature.strip(), validate=True)
        key.verify(der, timestamp.encode() + body, ec.ECDSA(hashes.SHA256()))
    except (ValueError, binascii.Error, InvalidSignature):
        raise Rejected("bad signature") from None


def verify_mailgun(
    signing_key: str, timestamp: str | None, token: str | None, signature: str | None,
    *, now: datetime | None = None,
) -> None:  # fmt: skip
    if not timestamp or not token or not signature:
        raise Rejected("not signed")
    _fresh(timestamp, MAILGUN_MAX_AGE, now or datetime.now(UTC))
    wanted = hmac.new(signing_key.encode(), (timestamp + token).encode(), hashlib.sha256)
    if not hmac.compare_digest(wanted.hexdigest(), signature.strip().lower()):
        raise Rejected("bad signature")


def form_fields(content_type: str, body: bytes, *, max_fields: int = 200) -> dict[str, bytes]:
    """A provider's form post as bytes per field (a raw email may not be UTF-8), parsed
    with the standard library: multipart/form-data (SendGrid) or urlencoded (Mailgun). A
    field named twice keeps its first value; uploaded files are left out."""
    kind = content_type.split(";", 1)[0].strip().lower()
    out: dict[str, bytes] = {}
    if kind == "application/x-www-form-urlencoded":
        for key, value in urllib.parse.parse_qsl(body, keep_blank_values=True)[:max_fields]:
            out.setdefault(key.decode("utf-8", "replace"), value)
        return out
    if kind != "multipart/form-data":
        return out
    head = (
        b"Content-Type: "
        + content_type.encode("latin-1", "replace")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
    )
    message = email.message_from_bytes(head + body, policy=email.policy.compat32)
    if not message.is_multipart():
        return out
    parts = message.get_payload()
    for part in parts[:max_fields] if isinstance(parts, list) else []:
        if not isinstance(part, email.message.Message) or part.get_filename():
            continue
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or name in out:
            continue
        payload = part.get_payload(decode=True)
        out[name] = payload if isinstance(payload, bytes) else b""
    return out


def verify_basic(password: str, authorization: str | None) -> None:
    """Postmark doesn't sign its webhooks: their URL carries a password (Basic auth) that
    only CeDesk and the Admin know. Any username; the password must match."""
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() != "basic" or not value:
        raise Rejected("no password")
    try:
        decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise Rejected("bad password") from None
    given = decoded.partition(":")[2]
    if not hmac.compare_digest(given.encode(), password.encode()):
        raise Rejected("bad password")
