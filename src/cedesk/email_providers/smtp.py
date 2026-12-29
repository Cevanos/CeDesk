"""A workspace's own SMTP server (kind `smtp`), and the services sent to by SMTP with their
own settings (`zoho`, `sendgrid`, `postmark`): sending, and the sign-in test.

The email is the same MIME the server's own sender sends (`cedesk.mail.build`), so
threading headers and files are unchanged. The connection is pinned (`net`); errors mean
what they mean for the server's own sender (`cedesk.mail.smtp_error`), with a code.
"""

import re
import smtplib
import ssl
from collections.abc import Mapping
from email.message import EmailMessage
from typing import Any

from cedesk.email_providers.base import Opened, TestResult
from cedesk.email_providers.net import Deadline, PinnedSMTP, PinnedSMTPSSL, Refused, in_thread
from cedesk.helpdesk.domain.email_providers import (
    MAX_EMAIL_BYTES,
    POSTMARK_METADATA,
    ErrorCode,
    Kind,
    Security,
    postmark_blocked,
)
from cedesk.mail import OutgoingEmail, SendError, SendReceipt, build, smtp_error

TIMEOUT_SECONDS = 30  # one answer of the server
# One email in all: this many times the timeout, plus its size at a slow line's speed.
TOTAL_TIMEOUTS = 2.5
BYTES_PER_SECOND = 200_000
TOTAL_MAX_SECONDS = 180.0
# SendGrid's answer to the message: "250 Ok: queued as <X-Message-Id>" (unverified: the
# provider contract test pins it). Its events name the message by that id.
_QUEUED_AS = re.compile(rb"queued as ([A-Za-z0-9_.-]{6,100})")


def _too_large() -> SendError:
    return SendError(ErrorCode.too_large.value, permanent=True, code=ErrorCode.too_large)


class SmtpProvider:
    def __init__(
        self, opened: Opened, *, allow_private: bool = False, timeout: float = TIMEOUT_SECONDS
    ) -> None:
        config: Mapping[str, Any] = opened.config
        self.host = str(config["host"])
        self.port = int(config["port"])
        self.security = Security(str(config["security"]))
        self.username = str(config.get("username") or "")
        self.password = opened.secret or ""
        self.allow_private = allow_private
        self.timeout = timeout
        self.kind = Kind(opened.kind)
        self.max_bytes = MAX_EMAIL_BYTES.get(self.kind)
        self.stream = str(config.get("message_stream") or "")
        if self.kind is Kind.postmark:  # the server token is the username and the password
            self.username = self.password

    def _deadline(self, size: int = 0) -> Deadline:
        seconds = self.timeout * TOTAL_TIMEOUTS + size / BYTES_PER_SECOND
        return Deadline(min(seconds, TOTAL_MAX_SECONDS))

    def _connect(self, deadline: Deadline) -> smtplib.SMTP:
        context = ssl.create_default_context()
        smtp: smtplib.SMTP
        if self.security is Security.ssl:
            smtp = PinnedSMTPSSL(self.host, self.port, timeout=self.timeout,
                                 allow_private=self.allow_private, context=context,
                                 deadline=deadline)  # fmt: skip
        else:
            smtp = PinnedSMTP(self.host, self.port, timeout=self.timeout,
                              allow_private=self.allow_private, deadline=deadline)  # fmt: skip
            if self.security is Security.starttls:
                smtp.starttls(context=context)
        if self.username:
            smtp.login(self.username, self.password)
        return smtp

    def _prepare(self, email: OutgoingEmail) -> EmailMessage:
        msg = build(email)
        if self.kind is Kind.postmark:
            if any(postmark_blocked(f.name) for f in email.attachments):
                raise SendError(ErrorCode.attachment_blocked.value, permanent=True,
                                code=ErrorCode.attachment_blocked)  # fmt: skip
            msg["X-PM-Message-Stream"] = self.stream or "outbound"
            msg["X-PM-KeepID"] = "true"  # else Postmark replaces our Message-ID
            if email.message_id:
                msg[POSTMARK_METADATA] = email.message_id
        return msg

    def _send(self, msg: EmailMessage) -> SendReceipt | None:
        size = len(msg.as_bytes())
        if self.max_bytes is not None and size > self.max_bytes:
            raise _too_large()
        with self._deadline(size) as deadline:
            try:
                return self._talk(msg, deadline)
            except SendError as exc:
                if deadline.hit and not exc.permanent:
                    raise SendError("The mail server took too long.", code="timeout") from exc
                raise

    def _talk(self, msg: EmailMessage, deadline: Deadline) -> SendReceipt | None:
        try:
            with self._connect(deadline) as smtp:
                smtp.send_message(msg)
                reply = getattr(smtp, "last_reply", b"")
        except Refused as exc:
            raise SendError(str(exc), permanent=True, code=ErrorCode.config_invalid) from exc
        except smtplib.SMTPSenderRefused as exc:
            # Zoho (and most servers) refuse a From the account may not use: "553 Relaying
            # disallowed". The provider needs the Admin (an alias, or another address).
            if exc.smtp_code not in (550, 553):
                raise smtp_error(exc) from exc
            raise SendError(ErrorCode.sender_not_verified.value, permanent=True,
                            code=ErrorCode.sender_not_verified) from exc  # fmt: skip
        except smtplib.SMTPDataError as exc:
            if exc.smtp_code == 552:  # message size exceeds the limit
                raise _too_large() from exc
            raise self._refused(exc) from exc
        except smtplib.SMTPRecipientsRefused as exc:
            raise self._refused(exc) from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise smtp_error(exc) from exc
        if self.kind is Kind.sendgrid:
            found = _QUEUED_AS.search(reply)
            if found:
                return SendReceipt(provider_message_id=found.group(1).decode())
        return None

    def _refused(self, exc: smtplib.SMTPException) -> SendError:
        """A refusal some services explain in words (only searched, never kept): Postmark's
        account still waiting for approval, or an address it deactivated after a bounce."""
        text = str(exc).lower()
        if self.kind is Kind.postmark and ("pending approval" in text or "not yet approved"
                                           in text):  # fmt: skip
            return SendError(ErrorCode.sandbox.value, permanent=True, code=ErrorCode.sandbox)
        if "inactive" in text or "suppress" in text:
            return SendError(ErrorCode.suppressed.value, permanent=True, code=ErrorCode.suppressed)
        return smtp_error(exc)

    async def send(self, email: OutgoingEmail) -> SendReceipt | None:
        return await in_thread(lambda: self._send(self._prepare(email)))

    def _test(self) -> TestResult:
        try:
            with self._deadline() as deadline, self._connect(deadline) as smtp:
                smtp.noop()
        except Refused:
            return TestResult(ok=False, code=ErrorCode.config_invalid)
        except (OSError, smtplib.SMTPException) as exc:
            error = smtp_error(exc)
            return TestResult(ok=False, code=ErrorCode(error.code or "provider_unavailable"))
        return TestResult(ok=True)

    async def test(self) -> TestResult:
        """Connects, starts TLS and signs in; sends nothing."""
        return await in_thread(self._test)
