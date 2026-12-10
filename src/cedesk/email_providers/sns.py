"""Amazon SNS messages (SES email in and delivery events), checked before anything is
believed (docs.aws.amazon.com/sns/latest/dg/sns-verify-signature-of-message.html).

- The signing certificate must come from `https://sns.<region>.amazonaws.com/...pem`, the
  region being the topic's own; any other URL is refused before it is fetched.
- The signature is RSA PKCS#1 v1.5 over the documented fields in order: SHA1 for
  SignatureVersion 1, SHA256 for 2.
- The topic must be the one the Admin entered for this provider, and the message no older
  than an hour (a replayed one is refused; a repeat within the hour is dropped later by
  its Message-ID or event id).
"""

import base64
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

MAX_AGE = timedelta(hours=1)
CERT_CACHE_SECONDS = 24 * 3600
_CERT_URL = re.compile(r"^https://sns\.([a-z0-9-]+)\.amazonaws\.com(\.cn)?/[A-Za-z0-9_./-]+\.pem$")
_SUBSCRIBE_URL = re.compile(r"^https://sns\.([a-z0-9-]+)\.amazonaws\.com(\.cn)?/\?")
_NOTIFICATION = ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type")
_SUBSCRIPTION = ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn",
                 "Type")  # fmt: skip
TYPES = frozenset({"Notification", "SubscriptionConfirmation", "UnsubscribeConfirmation"})

Fetch = Callable[[str], Awaitable[bytes]]


class Rejected(Exception):
    """Not a genuine SNS message for this provider; the reason is for the log only."""


def parse(body: bytes) -> dict[str, Any]:
    try:
        message = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise Rejected("not JSON") from exc
    if not isinstance(message, dict) or message.get("Type") not in TYPES:
        raise Rejected("not an SNS message")
    return message


def _region(topic_arn: str) -> str:
    parts = topic_arn.split(":")
    if len(parts) < 6 or parts[2] != "sns":
        raise Rejected("bad topic")
    return parts[3]


def string_to_sign(message: Mapping[str, Any]) -> bytes:
    keys = _NOTIFICATION if message.get("Type") == "Notification" else _SUBSCRIPTION
    out = []
    for key in keys:
        if key in message and message[key] is not None:
            out.append(f"{key}\n{message[key]}\n")
    return "".join(out).encode()


class Verifier:
    """Checks messages; keeps fetched certificates for a day (they rotate rarely)."""

    def __init__(self, fetch: Fetch, *, now: Callable[[], datetime] | None = None) -> None:
        self._fetch = fetch
        self._now = now or (lambda: datetime.now(UTC))
        self._certs: dict[str, tuple[float, rsa.RSAPublicKey]] = {}

    async def _key(self, url: str) -> rsa.RSAPublicKey:
        cached = self._certs.get(url)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            cert = x509.load_pem_x509_certificate(await self._fetch(url))
        except ValueError as exc:
            raise Rejected("bad certificate") from exc
        key = cert.public_key()
        if not isinstance(key, rsa.RSAPublicKey):
            raise Rejected("not an RSA certificate")
        self._certs[url] = (time.monotonic() + CERT_CACHE_SECONDS, key)
        return key

    async def verify(self, message: Mapping[str, Any], *, topics: set[str]) -> None:
        """Raises `Rejected` unless the message is genuine, recent and from one of
        `topics` (the provider's configured topic ARNs)."""
        topic = str(message.get("TopicArn") or "")
        if not topic or topic not in topics:
            raise Rejected("unknown topic")
        region = _region(topic)
        url = str(message.get("SigningCertURL") or "")
        match = _CERT_URL.match(url)
        if not match or match.group(1) != region:
            raise Rejected("certificate URL not from SNS in the topic's region")
        version = str(message.get("SignatureVersion") or "")
        algorithm: hashes.HashAlgorithm
        if version == "1":
            algorithm = hashes.SHA1()  # noqa: S303 (SNS's own scheme, version 1)
        elif version == "2":
            algorithm = hashes.SHA256()
        else:
            raise Rejected("unknown signature version")
        try:
            stamp = datetime.fromisoformat(str(message.get("Timestamp")).replace("Z", "+00:00"))
        except ValueError as exc:
            raise Rejected("bad timestamp") from exc
        if abs(self._now() - stamp) > MAX_AGE:
            raise Rejected("too old")
        try:
            signature = base64.b64decode(str(message.get("Signature") or ""), validate=True)
        except ValueError as exc:
            raise Rejected("bad signature") from exc
        key = await self._key(url)
        try:
            key.verify(signature, string_to_sign(message), padding.PKCS1v15(), algorithm)
        except InvalidSignature as exc:
            raise Rejected("signature does not match") from exc


def subscribe_url(message: Mapping[str, Any]) -> str:
    """The confirmation link of a SubscriptionConfirmation, only when it is SNS's own in
    the topic's region."""
    url = str(message.get("SubscribeURL") or "")
    match = _SUBSCRIBE_URL.match(url)
    if not match or match.group(1) != _region(str(message.get("TopicArn") or "")):
        raise Rejected("subscribe URL not from SNS")
    return url
