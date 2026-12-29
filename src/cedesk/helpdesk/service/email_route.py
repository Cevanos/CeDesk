"""Which way an email goes (Microsoft 365 plan, section 5): one place that picks the sender.

Every service that queues an email used to copy "the default support address, else the
server's own sender". They all call this instead, so a support address connected to Microsoft
365 behaves the same everywhere:

- a normal address: unchanged. From it, sent by SMTP.
- a Microsoft address and a conversation email (a ticket reply, a side conversation, the test
  email): From it, sent through Microsoft.
- a Microsoft address and a system email (sign-in code, reset link, alert, survey, report,
  notice, transcript text): sent by SMTP from the server's own sender, shown with the support
  address's name, and a customer's answer goes to the support address (Reply-To).

- an account email (a password link, a security alert): never through a workspace's own
  provider, where an Admin of that provider could read it (`security_route`).
- an address with an email provider (its own, or the workspace's default; email provider
  plan): From it, sent through that provider, conversation and system emails alike. Never
  another sender: when the provider fails, the email fails visibly.

With no Microsoft connection and no provider every route equals what the old code did.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import email as rules
from cedesk.helpdesk.repo import email as repo

logger = logging.getLogger("cedesk.email")


class FallbackSender(Protocol):
    """The server's own sender (`CEDESK_MAIL_FROM_ADDRESS`), if set."""

    @property
    def address(self) -> str: ...

    @property
    def name(self) -> str: ...


@dataclass(frozen=True)
class Route:
    address: str
    name: str
    reply_to: str | None = None
    via: str = "smtp"
    provider_id: UUID | None = None  # with via "provider"


def address_of(row: Mapping[Any, Any]) -> rules.Address:
    """A support address row as the domain type. Any connection row, whatever its status
    (connected, needs reconnecting, error), means a Microsoft address: its mail must never
    silently fall back to SMTP, so a broken connection fails visibly instead."""
    return rules.Address(
        address=str(row["address"]),
        name=str(row["name"]),
        signature=str(row["signature"]),
        is_default=bool(row["is_default"]),
        microsoft=row.get("microsoft_status") is not None,
        provider=None
        if row.get("effective_provider_id") is None
        else UUID(str(row["effective_provider_id"])),
    )


def route_for(
    address: rules.Address | None, *, conversation: bool, fallback: FallbackSender | None
) -> Route | None:
    """`address`: the support address the email is about (None: there is none yet, so the
    server's own sender is used). `conversation`: True for ticket replies, side
    conversations and the test email. None: no way to send it."""
    if address is None:
        return None if fallback is None else Route(fallback.address, fallback.name)
    if not address.microsoft:
        if address.provider is not None:
            return Route(address.address, address.name, via="provider",
                         provider_id=address.provider)  # fmt: skip
        return Route(address.address, address.name)
    if conversation:
        return Route(address.address, address.name, via="microsoft")
    if fallback is None:
        logger.warning(
            "system email not sent: a Microsoft address needs CEDESK_MAIL_FROM_ADDRESS",
            extra={"event": "email_route"},
        )
        return None
    return Route(fallback.address, address.name, reply_to=address.address)


def default_address(rows: Sequence[Mapping[Any, Any]]) -> rules.Address | None:
    row = next((r for r in rows if r["is_default"]), None)
    return None if row is None else address_of(row)


async def system_route(s: AsyncSession, fallback: FallbackSender | None) -> Route | None:
    """The route for an email the system sends for the workspace (not part of a ticket
    conversation): from the default support address, else the server's own sender."""
    default = default_address(await repo.list_addresses(s))
    return route_for(default, conversation=False, fallback=fallback)


async def security_route(s: AsyncSession, fallback: FallbackSender | None) -> Route | None:
    """The route for an email about somebody's account (a password link, a security alert).
    The people who run the workspace's email provider can read what goes through it, and
    could take the account over: such an email always goes by the server's own sender."""
    route = await system_route(s, fallback)
    if route is None or route.via != "provider":
        return route
    if fallback is not None:
        return Route(fallback.address, route.name, reply_to=None)
    return Route(route.address, route.name)
