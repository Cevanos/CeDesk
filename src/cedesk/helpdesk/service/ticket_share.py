"""Sharing a portal ticket with colleagues (whitespace item 21).

- The requester (the ticket's customer) invites a person by email, as `view` or `reply`.
  The person signs in with the usual emailed code; the grant row is the only way in.
- Refused: not the requester, a demo ticket, a merged ticket, an erased customer, the
  requester's own address, an address the portal does not allow, a full ticket (20).
- The invite email says only that a ticket was shared with this address and links to it:
  nothing the requester typed goes out. At most one per ticket and person per day.
- Whether the invitee already had a contact, or an address merged into one, the answer is
  the same, so the invite cannot be used to find customers.
- Revoking (the requester, the colleague for themselves, or an agent) takes effect on the
  colleague's next request. Audited by ids and role only.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import email_layout as layout
from cedesk.helpdesk.domain import portal as portal_rules
from cedesk.helpdesk.domain import ticket_share as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.seeds import DEMO_SOURCE
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import contacts as contacts_repo
from cedesk.helpdesk.repo import email as email_repo
from cedesk.helpdesk.repo import portal as portal_repo
from cedesk.helpdesk.repo import ticket_share as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import audit, scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.email_route import system_route
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound, TooManyAttempts
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.password_reset import Sender
from cedesk.helpdesk.service.portal import Customer

logger = logging.getLogger("cedesk.portal")

NOT_FOUND = "Ticket not found."
SHARE_NOT_FOUND = "That person doesn't have access."


@dataclass(frozen=True)
class Share:
    id: UUID
    email: str
    role: str
    created_at: datetime


def _share(row: Mapping[Any, Any]) -> Share:
    return Share(row["id"], str(row["email"]), str(row["role"]), row["created_at"])


def _now() -> datetime:
    return datetime.now(UTC)


async def invite(
    sm: Sessionmaker,
    customer: Customer,
    ticket_id: UUID,
    *,
    email: str,
    role: rules.Role,
    base_url: str,
    fallback: Sender | None,
) -> Share:
    """Shares the customer's own ticket. The hourly and daily limits count grants made, so a
    refused invite costs nothing."""
    async with workspace_session(sm, customer.workspace_id) as s:
        ticket = await repo.ticket(s, ticket_id, lock=True)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        if ticket["contact_id"] != customer.contact_id:
            if await repo.active_for_person(s, ticket_id, customer.contact_id) is not None:
                raise Forbidden(rules.ONLY_REQUESTER)
            raise NotFound(NOT_FOUND)
        if ticket["source"] == DEMO_SOURCE:
            raise Conflict("A demo ticket can't be shared.")
        if ticket["merged_into_id"] is not None:
            raise Conflict("This ticket was merged into another one, so it can't be shared.")
        if ticket["contact_erased_at"] is not None:
            raise Conflict("This ticket can't be shared.")
        address = portal_rules.normalise_email(email)
        if address is None:
            raise Invalid("That isn't an email address.")
        domains = await portal_repo.allowed_domains(s)
        if not portal_rules.domain_allowed(address, domains):
            raise Invalid(portal_rules.domains_message(domains))
        if address == customer.email:
            raise Invalid(rules.OWN_ADDRESS)
        now = _now()
        if await repo.workspace_invites_since(s, now - timedelta(days=1)) >= (
            rules.INVITES_PER_DAY_WORKSPACE
        ):
            raise TooManyAttempts("Too many tickets were shared today. Try again tomorrow.", 3600)
        if (
            await repo.invites_since(s, customer.contact_id, now - timedelta(hours=1))
            >= rules.INVITES_PER_HOUR
        ):
            raise TooManyAttempts("You've shared a lot of tickets. Try again in an hour.", 3600)
        contact_id = await ticket_repo.upsert_contact(
            s, customer.workspace_id, address, portal_rules.contact_name(address)
        )
        if contact_id == customer.contact_id:  # an address merged into the requester
            raise Invalid(rules.OWN_ADDRESS)
        person = await contacts_repo.get(s, contact_id)
        if person is None or person["erased_at"] is not None:
            raise Invalid("That address can't be invited.")
        held = await repo.active_for_person(s, ticket_id, contact_id)
        if held is None and await repo.active_count(s, ticket_id) >= rules.MAX_ACTIVE:
            raise Conflict(f"A ticket can be shared with at most {rules.MAX_ACTIVE} people.")
        share_id, is_new = await repo.grant(
            s,
            customer.workspace_id,
            ticket_id=ticket_id,
            contact_id=contact_id,
            role=role,
            invited_by=customer.contact_id,
        )
        ticket_label = label(int(ticket["number"]))
        if is_new or (held is not None and held["role"] != role):
            await audit.record_server(
                s,
                customer.workspace_id,
                Area.tickets,
                "ticket_shared" if is_new else "ticket_share_changed",
                ticket_label,
                detail={
                    "ticket_id": str(ticket_id),
                    "contact_id": str(contact_id),
                    "role": role,
                    "by_contact_id": str(customer.contact_id),
                },
                actor_name=rules.AUDIT_ACTOR,
            )
        if is_new:
            await _send_invite(
                s, customer, ticket_id, contact_id, address, ticket_label, base_url, fallback, now
            )
        found = await repo.one(s, ticket_id, share_id)
    assert found is not None
    return _share(found)


async def _send_invite(
    s: Any,
    customer: Customer,
    ticket_id: UUID,
    contact_id: UUID,
    address: str,
    ticket_label: str,
    base_url: str,
    fallback: Sender | None,
    now: datetime,
) -> None:
    """Queued in the same transaction. A missing sender only means no email: the grant
    stands and the colleague can still sign in and find the ticket."""
    sender = await system_route(s, fallback)
    workspace = await auth_repo.workspace_row(s)
    if sender is None or workspace is None or not workspace["slug"]:
        logger.warning(
            "ticket share email not sent: no support address and no CEDESK_MAIL_FROM_ADDRESS",
            extra={"workspace_id": customer.workspace_id},
        )
        return
    header_id = rules.notice_header_id(ticket_id, contact_id, now.date(), sender.address)
    if await portal_repo.notice_queued(s, header_id):
        return  # one per ticket and person per day
    text = rules.invite_email(
        str(workspace["name"]),
        ticket_label,
        portal_rules.ticket_link(base_url, str(workspace["slug"]), ticket_id),
    )
    await email_repo.enqueue(
        s,
        customer.workspace_id,
        ticket_id=ticket_id,
        message_id=None,
        from_address=sender.address,
        from_name=sender.name,
        reply_to=sender.reply_to,
        via=sender.via,
        to=[address],
        cc=[],
        subject=rules.invite_subject(ticket_label),
        body=text,
        body_html=layout.render_card(brand=str(workspace["name"]), tag=ticket_label, text=text),
        header_message_id=header_id,
        in_reply_to=None,
        references=[],
    )


async def people(sm: Sessionmaker, customer: Customer, ticket_id: UUID) -> Sequence[Share]:
    """The requester sees everyone the ticket is shared with; a colleague only themself."""
    async with workspace_session(sm, customer.workspace_id) as s:
        ticket = await repo.ticket(s, ticket_id)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        if ticket["contact_id"] == customer.contact_id:
            return [_share(r) for r in await repo.active_for_ticket(s, ticket_id)]
        own = await repo.active_for_person(s, ticket_id, customer.contact_id)
        if own is None:
            raise NotFound(NOT_FOUND)
        return [_share(own)]


async def leave_or_remove(
    sm: Sessionmaker, customer: Customer, ticket_id: UUID, share_id: UUID
) -> None:
    """The requester removes anyone; a colleague removes themself."""
    async with workspace_session(sm, customer.workspace_id) as s:
        ticket = await repo.ticket(s, ticket_id, lock=True)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        by_requester = ticket["contact_id"] == customer.contact_id
        found = await repo.one(s, ticket_id, share_id)
        if found is None:
            if (
                by_requester
                or await repo.active_for_person(s, ticket_id, customer.contact_id) is not None
            ):
                raise NotFound(SHARE_NOT_FOUND)
            raise NotFound(NOT_FOUND)
        if not by_requester and found["contact_id"] != customer.contact_id:
            if await repo.active_for_person(s, ticket_id, customer.contact_id) is None:
                raise NotFound(NOT_FOUND)
            raise Forbidden(rules.ONLY_REQUESTER)
        await repo.revoke(s, share_id, "requester" if by_requester else "collaborator")
        await _audit_revoke(
            s,
            customer.workspace_id,
            ticket,
            found,
            actor=rules.AUDIT_ACTOR,
            actor_contact_id=customer.contact_id,
            by="requester" if by_requester else "collaborator",
        )


async def _audit_revoke(
    s: Any,
    workspace_id: UUID,
    ticket: Mapping[Any, Any],
    share: Mapping[Any, Any],
    *,
    actor: str,
    actor_contact_id: UUID,
    by: str,
) -> None:
    await audit.record_server(
        s,
        workspace_id,
        Area.tickets,
        "ticket_share_revoked",
        label(int(ticket["number"])),
        detail={
            "ticket_id": str(ticket["id"]),
            "contact_id": str(share["contact_id"]),
            "role": str(share["role"]),
            "by": by,
            "by_contact_id": str(actor_contact_id),
        },
        actor_name=actor,
    )


# Agent side


async def for_agent(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Sequence[Share]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        if await repo.ticket(s, ticket_id) is None:
            raise NotFound(NOT_FOUND)
        return [_share(r) for r in await repo.active_for_ticket(s, ticket_id)]


async def agent_revoke(sm: Sessionmaker, caller: Caller, ticket_id: UUID, share_id: UUID) -> None:
    require(caller, Action.reply)  # changing who has access is more than reading
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        ticket = await repo.ticket(s, ticket_id, lock=True)
        if ticket is None:
            raise NotFound(NOT_FOUND)
        found = await repo.one(s, ticket_id, share_id)
        if found is None:
            raise NotFound(SHARE_NOT_FOUND)
        await repo.revoke(s, share_id, "agent")
        await audit.record(
            s,
            caller,
            Area.tickets,
            "ticket_share_revoked",
            label(int(ticket["number"])),
            target_id=ticket_id,
            detail={
                "ticket_id": str(ticket_id),
                "contact_id": str(found["contact_id"]),
                "role": str(found["role"]),
                "by": "agent",
            },
        )
