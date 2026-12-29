"""Reading a workspace's own mailbox over IMAP (kind `smtp` with inbound `imap`).

Unlike the server-wide mailbox (`cedesk.mail.ImapMailbox`, which reads UNSEEN and marks
emails read), this one leaves the customer's mailbox as it is: it remembers where it got
to by UID (RFC 9051: a UID is only valid with the folder's UIDVALIDITY), fetches with
BODY.PEEK (no \\Seen flag), and starts at the mail that arrives after it was connected,
never the mailbox's history.

- First pass (no cursor): only learns UIDVALIDITY and UIDNEXT; nothing is read.
- UIDVALIDITY changed (the folder was rebuilt): starts again from the current UIDNEXT;
  an email already on a ticket is dropped by its Message-ID anyway.
- An email over `max_bytes` is skipped (counted) and never fetched.
"""

import imaplib
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cedesk.email_providers.base import Opened, TestResult
from cedesk.email_providers.net import Deadline, PinnedIMAP4, PinnedIMAP4SSL, Refused, in_thread
from cedesk.helpdesk.domain.email_providers import ErrorCode, Security

TIMEOUT_SECONDS = 30  # one answer of the server
TOTAL_TIMEOUTS = 2.5  # one pass in all, as many times the timeout
BATCH = 50
_SIZE = re.compile(rb"UID (\d+) RFC822\.SIZE (\d+)|RFC822\.SIZE (\d+) UID (\d+)")


class MailboxFailed(Exception):
    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass(frozen=True)
class Cursor:
    uidvalidity: int
    last_uid: int


@dataclass
class Fetched:
    cursor: Cursor
    emails: list[tuple[int, bytes]] = field(default_factory=list)  # (uid, raw)
    skipped: int = 0  # too large


class ImapProvider:
    def __init__(
        self,
        opened: Opened,
        *,
        allow_private: bool = False,
        timeout: float = TIMEOUT_SECONDS,
        batch: int = BATCH,
    ) -> None:
        config: Mapping[str, Any] = opened.inbound_config
        self.host = str(config["host"])
        self.port = int(config["port"])
        self.security = Security(str(config["security"]))
        self.username = str(config["username"])
        self.folder = str(config.get("folder") or "INBOX")
        self.password = opened.inbound_secret or ""
        self.allow_private = allow_private
        self.timeout = timeout
        self.batch = batch

    def _deadline(self) -> Deadline:
        return Deadline(self.timeout * TOTAL_TIMEOUTS)

    def _open(self, deadline: Deadline) -> imaplib.IMAP4:
        try:
            box: imaplib.IMAP4
            if self.security is Security.ssl:
                box = PinnedIMAP4SSL(self.host, self.port, timeout=self.timeout,
                                     allow_private=self.allow_private,
                                     context=ssl.create_default_context(),
                                     deadline=deadline)  # fmt: skip
            else:
                box = PinnedIMAP4(self.host, self.port, timeout=self.timeout,
                                  allow_private=self.allow_private, deadline=deadline)  # fmt: skip
        except Refused as exc:
            raise MailboxFailed(ErrorCode.config_invalid) from exc
        except TimeoutError as exc:
            raise MailboxFailed(ErrorCode.timeout) from exc
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailboxFailed(_late(deadline)) from exc
        try:
            box.login(self.username, self.password)
            status, _ = box.select(f'"{self.folder}"', readonly=True)
        except imaplib.IMAP4.error as exc:
            _close(box)
            # Cut off, or the connection broke: not a wrong password.
            broke = deadline.hit or isinstance(exc, imaplib.IMAP4.abort)
            code = _late(deadline) if broke else _login_failed(str(exc))
            raise MailboxFailed(code) from exc
        except OSError as exc:
            _close(box)
            raise MailboxFailed(_late(deadline)) from exc
        if status != "OK":
            _close(box)
            raise MailboxFailed(ErrorCode.config_invalid)
        return box

    @staticmethod
    def _number(box: imaplib.IMAP4, name: str) -> int | None:
        _, data = box.response(name)
        if data and data[0]:
            try:
                return int(data[0])
            except (TypeError, ValueError):
                return None
        return None

    def _fetch(self, cursor: Cursor | None, max_bytes: int) -> Fetched:
        with self._deadline() as deadline:
            return self._read(cursor, max_bytes, deadline)

    def _read(self, cursor: Cursor | None, max_bytes: int, deadline: Deadline) -> Fetched:
        box = self._open(deadline)
        out: Fetched | None = None
        try:
            validity = self._number(box, "UIDVALIDITY") or 0
            uid_next = self._number(box, "UIDNEXT")
            if cursor is None or cursor.uidvalidity != validity:
                start = (uid_next or 1) - 1
                return Fetched(Cursor(validity, max(start, 0)))
            out = Fetched(cursor)
            status, data = box.uid("SEARCH", f"UID {cursor.last_uid + 1}:*")
            if status != "OK" or not data or not data[0]:
                return out
            # `n:*` always matches the newest message, even below n: keep only new ones.
            uids = sorted(u for u in (int(x) for x in data[0].split()) if u > cursor.last_uid)
            for uid in uids[: self.batch]:
                size = self._size(box, uid)
                if size is not None and size > max_bytes:
                    out.skipped += 1
                else:
                    status, parts = box.uid("FETCH", str(uid), "(BODY.PEEK[])")
                    raw = (
                        next(
                            (
                                p[1]
                                for p in parts
                                if isinstance(p, tuple) and isinstance(p[1], bytes)
                            ),
                            None,
                        )
                        if status == "OK"
                        else None
                    )
                    if raw is None:
                        break  # not readable now: tried again from here next pass
                    out.emails.append((uid, raw))
                out.cursor = Cursor(validity, uid)
            return out
        except (OSError, imaplib.IMAP4.error) as exc:
            if out is not None and out.cursor != cursor:
                return out  # what was read counts; the next pass goes on from there
            raise MailboxFailed(_late(deadline)) from exc
        finally:
            _close(box)

    @staticmethod
    def _size(box: imaplib.IMAP4, uid: int) -> int | None:
        status, parts = box.uid("FETCH", str(uid), "(RFC822.SIZE)")
        if status != "OK":
            return None
        for part in parts:
            line = part[0] if isinstance(part, tuple) else part
            if isinstance(line, bytes):
                match = _SIZE.search(line)
                if match:
                    return int(match.group(2) or match.group(3))
        return None

    async def fetch(self, cursor: Cursor | None, max_bytes: int) -> Fetched:
        return await in_thread(lambda: self._fetch(cursor, max_bytes))

    def _test(self) -> TestResult:
        try:
            with self._deadline() as deadline:
                _close(self._open(deadline))
        except MailboxFailed as exc:
            return TestResult(ok=False, code=exc.code)
        return TestResult(ok=True)

    async def test(self) -> TestResult:
        """Connects, signs in and opens the folder; reads nothing."""
        return await in_thread(self._test)


def _late(deadline: Deadline) -> ErrorCode:
    return ErrorCode.timeout if deadline.hit else ErrorCode.provider_unavailable


def _login_failed(text: str) -> ErrorCode:
    """IMAP turned off for the mailbox (Zoho: per user, and never on its free plan) is
    told apart from a wrong password when the server's answer says so."""
    lowered = text.lower()
    if "imap" in lowered and any(w in lowered for w in ("disabled", "not enabled", "enable")):
        return ErrorCode.imap_disabled
    return ErrorCode.auth_failed


def _close(box: imaplib.IMAP4) -> None:
    try:
        box.logout()
    except (OSError, imaplib.IMAP4.error):
        pass
