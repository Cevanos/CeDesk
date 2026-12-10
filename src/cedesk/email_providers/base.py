"""What every email provider adapter works with (email provider plan, section 5.3).

`Opened`: a provider row with its secrets opened, built by the service just before use and
never stored or logged. `TestResult`: what "Test connection" found. Sending uses the
`cedesk.mail.Mailer` protocol (`send` returns an optional `SendReceipt`), so the worker
treats a provider like the server's own sender.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain.email_providers import ErrorCode


@dataclass(frozen=True)
class Opened:
    id: UUID
    workspace_id: UUID
    kind: str
    config: Mapping[str, Any]
    secret: str | None = field(default=None, repr=False)
    inbound_config: Mapping[str, Any] = field(default_factory=dict)
    inbound_secret: str | None = field(default=None, repr=False)
    # What the last test learned (an SES account's sandbox), for reading errors right.
    capabilities: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TestResult:
    """`capabilities`: what the test learned (an SES account's sandbox, quota, DKIM), shown
    to the Admin. `ok` False comes with a `code`."""

    __test__ = False  # not a pytest test class

    ok: bool
    code: ErrorCode | None = None
    capabilities: Mapping[str, Any] = field(default_factory=dict)
