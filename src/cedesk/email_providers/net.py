"""Connections to a mail server an Admin named (SMTP, IMAP), pinned to an address checked
just before (the same rule as `cedesk.egress` for HTTP: plan section 10.5).

The host is looked up once, every address it resolves to must be public (not private,
loopback, link-local such as 169.254.169.254, ...), and the socket goes to that checked
address while TLS still uses the host name (SNI and the certificate check). A plain
`smtplib.SMTP(host)` would look the name up again, and a name whose answer changes in
between (DNS rebinding) could reach the server's own network.

`allow_private`: a developer's machine only (a local test server); settings refuse it
anywhere else.
"""

import asyncio
import imaplib
import ipaddress
import smtplib
import socket
import ssl
import threading
from collections.abc import Buffer, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from types import TracebackType

from cedesk import egress


class Refused(OSError):
    """The host isn't one CeDesk may connect to (or can't be found)."""


class Deadline:
    """The time a whole conversation with a mail server may take. A socket's own timeout is
    per read, so a server that sends one byte now and then is never "too slow" and could
    hold a thread for hours. At the deadline the connection is shut down, and whatever was
    waiting on it fails at once.

        with Deadline(75) as deadline:
            smtp = PinnedSMTP(..., deadline=deadline)
    """

    def __init__(self, seconds: float) -> None:
        self.hit = False
        self._sockets: list[socket.socket] = []
        self._lock = threading.Lock()
        self._timer = threading.Timer(seconds, self._cut)
        self._timer.daemon = True

    def watch(self, raw: socket.socket) -> socket.socket:
        """Given the socket before TLS (which takes it over): a second handle is kept."""
        with self._lock:
            if self.hit:
                raw.close()
                raise TimeoutError("The mail server took too long.")
            self._sockets.append(raw.dup())
        return raw

    def _cut(self) -> None:
        with self._lock:
            self.hit = True
            for kept in self._sockets:
                try:
                    kept.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already closed

    def __enter__(self) -> "Deadline":
        self._timer.start()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None,
        trace: TracebackType | None,
    ) -> None:  # fmt: skip
        self._timer.cancel()
        with self._lock:
            for kept in self._sockets:
                kept.close()
            self._sockets.clear()


# Threads of their own: a workspace's slow mail server never takes the ones that check
# passwords or store files.
_THREADS = ThreadPoolExecutor(max_workers=24, thread_name_prefix="cedesk-mail")


async def in_thread[T](work: Callable[[], T]) -> T:
    return await asyncio.get_running_loop().run_in_executor(_THREADS, work)


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _public(address: str) -> bool:
    """Public, and so is the IPv4 address a NAT64 one carries (64:ff9b::10.0.0.1 reaches a
    private network through a NAT64 gateway)."""
    if not egress.is_public(address):
        return False
    try:
        found = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(found, ipaddress.IPv6Address) and found in _NAT64:
        return egress.is_public(str(ipaddress.IPv4Address(int(found) & 0xFFFFFFFF)))
    return True


def checked_address(host: str, port: int, *, allow_private: bool) -> str:
    """The address to connect to (blocking: called inside the worker's thread)."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise Refused(f"The mail server {host!r} can't be found.") from exc
    addresses: Sequence[str] = sorted({str(item[4][0]) for item in found}, key=lambda a: ":" in a)
    if not addresses:
        raise Refused(f"The mail server {host!r} can't be found.")
    if not allow_private and not all(_public(a) for a in addresses):
        raise Refused(f"The mail server {host!r} isn't a public address.")
    return addresses[0].split("%", 1)[0]


class _KeepsReply(smtplib.SMTP):
    """Keeps the server's answer to the message (`250 Ok: queued as <id>`), which
    `send_message` drops: some services name the message there (SendGrid)."""

    last_reply: bytes = b""

    def data(self, msg: Buffer | str) -> tuple[int, bytes]:
        code, reply = super().data(msg)
        self.last_reply = reply
        return code, reply


class PinnedSMTP(_KeepsReply):
    """SMTP (plain, then STARTTLS) to the checked address; STARTTLS checks the host name,
    which `connect` keeps in `_host`."""

    def __init__(
        self, host: str, port: int, *, timeout: float, allow_private: bool, deadline: Deadline
    ) -> None:
        self._deadline = deadline
        self._pinned = checked_address(host, port, allow_private=allow_private)
        super().__init__(host, port, timeout=timeout)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw = socket.create_connection((self._pinned, port), timeout, self.source_address)
        return self._deadline.watch(raw)


class PinnedSMTPSSL(smtplib.SMTP_SSL, _KeepsReply):
    """SMTP over TLS from the first byte (465), to the checked address, SNI = host."""

    def __init__(
        self, host: str, port: int, *, timeout: float, allow_private: bool,
        context: ssl.SSLContext, deadline: Deadline,
    ) -> None:  # fmt: skip
        self._deadline = deadline
        self._pinned = checked_address(host, port, allow_private=allow_private)
        super().__init__(host, port, timeout=timeout, context=context)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw = socket.create_connection((self._pinned, port), timeout, self.source_address)
        self._deadline.watch(raw)
        return self.context.wrap_socket(raw, server_hostname=host)


class PinnedIMAP4SSL(imaplib.IMAP4_SSL):
    """IMAP over TLS (993) to the checked address, SNI and certificate = host."""

    def __init__(
        self, host: str, port: int, *, timeout: float, allow_private: bool,
        context: ssl.SSLContext, deadline: Deadline,
    ) -> None:  # fmt: skip
        self._deadline = deadline
        self._pinned = checked_address(host, port, allow_private=allow_private)
        super().__init__(host, port, ssl_context=context, timeout=timeout)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        raw = socket.create_connection((self._pinned, self.port), timeout)
        self._deadline.watch(raw)
        context: ssl.SSLContext = self.ssl_context
        return context.wrap_socket(raw, server_hostname=self.host)


class PinnedIMAP4(imaplib.IMAP4):
    """Plain IMAP: a developer's test server only (settings refuse `none` elsewhere)."""

    def __init__(
        self, host: str, port: int, *, timeout: float, allow_private: bool, deadline: Deadline
    ) -> None:
        self._deadline = deadline
        self._pinned = checked_address(host, port, allow_private=allow_private)
        super().__init__(host, port, timeout=timeout)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        return self._deadline.watch(socket.create_connection((self._pinned, self.port), timeout))
