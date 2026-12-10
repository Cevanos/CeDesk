"""Mailgun (kind `mailgun`): sends our own MIME through its API (`POST
/v3/{domain}/messages.mime`), so threading headers and files are unchanged, and tests the
key by reading the sending domain. The API host is fixed per region (never typed).

Mailgun's answers are reduced to a code; its own text (which may repeat an address) is never
kept. What the id it returns looks like, and whether recipients see our Message-ID, is
unverified until the provider contract test: the id is kept both ways (`SendReceipt`).
"""

import time
from collections.abc import Mapping
from typing import Any

import httpx

from cedesk.email_providers.base import Opened, TestResult
from cedesk.helpdesk.domain.email_providers import (
    MAILGUN_API,
    MAX_EMAIL_BYTES,
    ErrorCode,
    Kind,
    MailgunRegion,
    bracketed,
    mailgun_sandbox,
)
from cedesk.mail import OutgoingEmail, SendError, SendReceipt, build

TIMEOUT_SECONDS = 30
MAX_WAIT_SECONDS = 3600


def _err(code: ErrorCode, *, permanent: bool, retry_after: int | None = None) -> SendError:
    return SendError(code.value, permanent=permanent, code=code, retry_after=retry_after)


def _wait(headers: Mapping[str, str], now: float) -> int | None:
    """Seconds to wait from `Retry-After`, or `X-RateLimit-Reset` (a time; Mailgun's unit is
    unverified, so milliseconds and seconds are both read), at most an hour."""
    raw = headers.get("retry-after") or headers.get("x-ratelimit-reset")
    try:
        value = float(str(raw))
    except ValueError:
        return None
    if value > 1e12:  # a time in milliseconds
        value = value / 1000 - now
    elif value > 1e9:  # a time in seconds
        value -= now
    return max(1, min(int(value), MAX_WAIT_SECONDS))


def mailgun_error(status: int, body: str, headers: Mapping[str, str], now: float) -> SendError:
    """What a refused send means. `body` is only searched, never kept."""
    text = body.lower()
    if status in (401, 403):
        return _err(ErrorCode.auth_failed, permanent=True)
    if status == 404:
        return _err(ErrorCode.config_invalid, permanent=True)  # no such domain here
    if status == 413:
        return _err(ErrorCode.too_large, permanent=True)
    if status == 429:
        return _err(ErrorCode.rate_limited, permanent=False, retry_after=_wait(headers, now))
    if status >= 500:
        return _err(ErrorCode.provider_unavailable, permanent=False)
    if "sandbox" in text or "authorized recipient" in text:
        return _err(ErrorCode.sandbox, permanent=True)
    if "domain" in text and any(w in text for w in ("not verified", "unverified", "verify")):
        return _err(ErrorCode.sender_not_verified, permanent=True)
    if "disabled" in text or "suspended" in text:
        return _err(ErrorCode.account_paused, permanent=True)
    if "recipient" in text or "'to'" in text:
        return _err(ErrorCode.recipient_rejected, permanent=True)
    return SendError("The provider couldn't send it.", permanent=True)


class MailgunProvider:
    def __init__(
        self, opened: Opened, *, transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:  # fmt: skip
        config: Mapping[str, Any] = opened.config
        self.domain = str(config["domain"])
        self.base = MAILGUN_API[MailgunRegion(str(config.get("region") or "us"))]
        self.key = opened.secret or ""
        self.transport, self.timeout = transport, timeout
        self.max_bytes = MAX_EMAIL_BYTES[Kind.mailgun] or 0

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, auth=("api", self.key),
                                 timeout=self.timeout, transport=self.transport,
                                 follow_redirects=False)  # fmt: skip

    async def send(self, email: OutgoingEmail) -> SendReceipt | None:
        msg = build(email)
        raw = msg.as_bytes()
        if len(raw) > self.max_bytes:
            raise _err(ErrorCode.too_large, permanent=True)
        recipients = [*email.to, *email.cc]
        try:
            async with self._client() as client:
                response = await client.post(
                    f"/v3/{self.domain}/messages.mime",
                    data={"to": recipients},
                    files={"message": ("message.mime", raw, "message/rfc822")},
                )  # fmt: skip
        except httpx.TimeoutException as exc:
            raise _err(ErrorCode.timeout, permanent=False) from exc
        except httpx.HTTPError as exc:
            raise _err(ErrorCode.provider_unavailable, permanent=False) from exc
        if response.status_code != 200:
            raise mailgun_error(response.status_code, response.text[:2000],
                                response.headers, time.time())  # fmt: skip
        try:
            given = str(response.json().get("id") or "")
        except ValueError:
            given = ""
        found = bracketed(given)
        ours = bracketed(str(msg["Message-ID"] or ""))
        if not found:
            return None
        return SendReceipt(provider_message_id=found.strip("<>"),
                           delivered_message_ids=() if found == ours else (found,))  # fmt: skip

    async def test(self) -> TestResult:
        """Reads the sending domain: the key works, and the domain is verified (DNS) and not
        disabled. A domain sending key may not read it (403): then only sending shows it."""
        sandbox = mailgun_sandbox(self.domain)
        try:
            async with self._client() as client:
                response = await client.get(f"/v3/domains/{self.domain}")
        except httpx.TimeoutException:
            return TestResult(ok=False, code=ErrorCode.timeout)
        except httpx.HTTPError:
            return TestResult(ok=False, code=ErrorCode.provider_unavailable)
        if response.status_code == 401:
            return TestResult(ok=False, code=ErrorCode.auth_failed)
        if response.status_code == 403:
            return TestResult(ok=True, capabilities={"domain_checked": False, "sandbox": sandbox})
        if response.status_code == 404:
            return TestResult(ok=False, code=ErrorCode.config_invalid)
        if response.status_code != 200:
            return TestResult(ok=False, code=ErrorCode.provider_unavailable)
        try:
            domain = response.json().get("domain") or {}
        except ValueError:
            domain = {}
        state = str(domain.get("state") or "")
        capabilities = {"domain_checked": True, "domain_state": state[:20], "sandbox": sandbox}
        if domain.get("is_disabled"):
            return TestResult(ok=False, code=ErrorCode.account_paused, capabilities=capabilities)
        if state != "active":
            return TestResult(ok=False, code=ErrorCode.sender_not_verified,
                              capabilities=capabilities)  # fmt: skip
        return TestResult(ok=True, capabilities=capabilities)
