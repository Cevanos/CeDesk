"""Email in (md C8, 7.4): an email sent to a support address becomes a ticket, or a
customer message on the ticket it answers.

1. Read it; drop automatic emails (out-of-office, bounces, mailing lists) and emails sent
   from one of our own support addresses, so two systems never answer each other forever.
   A bounce or spam report about a campaign email is recorded first (`campaigns`).
2. Find the workspace from the first To/CC (or delivery) address that is a support address.
3. Seen before (same Message-ID)? Nothing happens. An answer in a side conversation (md
   X5, by its reply headers) is saved there and goes no further.
4. Find the ticket: In-Reply-To / References match a message on it; else a '[T-1001]'
   label in the subject, only when the sender is that ticket's customer. A merged ticket
   passes it on to the ticket it was merged into. No live ticket: an archived one (md O3)
   is looked for the same way. Still none, and it is a reply ("Re:" or reply headers): an
   answer to an email the old help desk sent before the switch goes to that customer's
   imported ticket with the same subject (prefixes and tags left out), the most recently
   active one, with a system line saying how it was linked.
5. Found: `customer_reply` (reopen, thank-you, reply rules). Else a new ticket (channel
   email, rules, auto-assignment) with the address it was sent to recorded. An answer to
   an archived ticket (read only) is a new ticket too, tagged `archived-follow-up`, with
   the line "Follows archived ticket T-1234".
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import bounces as bounce_rules
from cedesk.helpdesk.domain import email_verify as verify
from cedesk.helpdesk.domain import inbound as rules
from cedesk.helpdesk.domain.archive import FOLLOW_UP_TAG
from cedesk.helpdesk.domain.email import normalise_address
from cedesk.helpdesk.domain.imports import LABELS as SOURCE_LABELS
from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.domain.tickets import Channel, label
from cedesk.helpdesk.repo import archive as archive_repo
from cedesk.helpdesk.repo import email as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import campaigns, reply_bounces, side_conversations
from cedesk.helpdesk.service.attachments import IncomingFiles
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.customer_replies import customer_reply
from cedesk.helpdesk.service.email import verify_forwarding
from cedesk.helpdesk.service.errors import Conflict
from cedesk.helpdesk.service.tickets import NewTicket, create_from_channel
from cedesk.storage import ObjectStore

logger = logging.getLogger("cedesk.email_in")

MAX_MERGE_HOPS = 5


class Outcome(StrEnum):
    created = "created"  # a new ticket
    added = "added"  # on an open or pending ticket
    rules_ran = "rules_ran"
    reopened = "reopened"
    thanked = "thanked"  # a thank-you on a resolved ticket; it stays resolved
    duplicate = "duplicate"  # this email was already received
    automatic = "automatic"  # an auto-reply, bounce or list email: ignored
    bounce = "bounce"  # a bounce or spam report about a campaign email or a reply: no ticket
    from_us = "from_us"  # sent from one of our support addresses: ignored
    no_workspace = "no_workspace"  # not sent to any support address
    verification = "verification"  # a forwarding check (md C10): never a ticket
    side_reply = "side_reply"  # an answer in a side conversation (md X5): not the customer's
    unreadable = "unreadable"


@dataclass(frozen=True)
class Received:
    outcome: Outcome
    ticket_id: UUID | None = None
    workspace_id: UUID | None = None


@dataclass(frozen=True)
class _Found:
    ticket_id: UUID | None = None  # a live ticket it answers
    follows: int | None = None  # else: the number of the archived ticket it answers
    imported_from: str | None = None  # found by subject on a ticket imported from this source


async def _find_ticket(sm: Sessionmaker, workspace_id: UUID, email: rules.Inbound) -> _Found:
    """A live ticket first, by the reply headers then by '[T-1001]'. Else an archived one
    (md O3), the same way: an archived ticket is read only, so the answer becomes a new
    ticket that says which one it follows."""
    async with workspace_session(sm, workspace_id) as s:
        ids = email.thread_ids()
        number = rules.ticket_number(email.subject)
        ticket_id = await repo.ticket_for_email_ids(s, workspace_id, ids)
        archived = None
        if ticket_id is None:
            archived = await archive_repo.for_email_ids(s, ids)
        if ticket_id is None and archived is None and number is not None:
            ticket_id = await repo.ticket_for_contact_number(s, number, email.from_address)
            if ticket_id is None:
                archived = await archive_repo.for_contact_number(s, number, email.from_address)
        if archived is not None:
            return _Found(follows=int(archived["number"]))
        imported_from = None
        if ticket_id is None and number is None:
            found = await _imported_ticket(s, email)
            if found is not None:
                ticket_id, imported_from = found
        for _ in range(MAX_MERGE_HOPS):
            if ticket_id is None:
                break
            target = await repo.merged_into(s, ticket_id)
            if target is None:
                break
            ticket_id = target
        return _Found(ticket_id, imported_from=imported_from)


async def _imported_ticket(s: Any, email: rules.Inbound) -> tuple[UUID, str] | None:
    """The sender's imported ticket this reply answers, by subject (see step 4): only for a
    reply, never for a new email, and only among the sender's own tickets."""
    if not rules.is_reply(email):
        return None
    rows = await repo.imported_tickets_of(s, email.from_address, IMPORT_SOURCES)
    found = rules.match_subject(
        email.subject,
        [str(row["subject"] or "") for row in rows],
        [str(row["source_id"] or "") for row in rows],
    )
    if found is None:
        return None
    return UUID(str(rows[found]["id"])), str(rows[found]["source"])


def _only(found: Any, workspace_id: UUID | None) -> Any:
    """`found` (workspace, address), unless it is another workspace than the one allowed."""
    if found is None or workspace_id is None or found[0] == workspace_id:
        return found
    return None


async def receive(
    sm: Sessionmaker,
    raw: bytes,
    *,
    recipients: Sequence[str] = (),
    store: ObjectStore | None = None,
    file_max_bytes: int = 0,
    connected_mailbox: tuple[UUID, str] | None = None,
    only_workspace: UUID | None = None,
) -> Received:
    """Handles one email. `recipients`: the delivery addresses the mail service reports
    (envelope To), tried after the To and CC headers; a forwarded email often needs it.
    The email's files are kept in `store`, each up to `file_max_bytes` (the API and the
    worker always pass one). `only_workspace`: the email came through one workspace's own
    email provider (its mailbox or its webhook), so it may only land in that workspace: an
    email there addressed to another workspace's support address is dropped."""
    try:
        email = rules.parse(raw)
    except rules.InboundError as exc:
        logger.warning("email dropped", extra={"error": str(exc), "event": "email_in"})
        return Received(Outcome.unreadable)
    extra = [a for a in (normalise_address(r) for r in recipients) if a is not None]
    addresses = [*email.to, *email.cc, *extra]

    # Our own forwarding check coming back (before the "from us" and auto-reply checks:
    # it is from the address itself, and a forwarder may mark it automatic).
    code = verify.code_in(email.subject)
    if code is not None and connected_mailbox is None:
        async with sm() as s, s.begin():
            found = _only(await repo.workspace_for_addresses(s, addresses), only_workspace)
        if found is None:
            return Received(Outcome.no_workspace)
        await verify_forwarding(sm, found[0], code)
        return Received(Outcome.verification, workspace_id=found[0])
    # A bounce or spam report about a campaign email (plan 6.4): the address goes on the
    # suppression list and no ticket is made. Any other report stays an automatic email.
    report = bounce_rules.read(raw)
    if report is not None:
        async with sm() as s, s.begin():
            found = connected_mailbox or _only(
                await repo.workspace_for_addresses(s, addresses), only_workspace
            )
        if found is not None and await campaigns.handle_report(sm, found[0], report):
            return Received(Outcome.bounce, workspace_id=found[0])
        # A ticket reply that bounced (batch 3, item 13): the ticket says so, and is back
        # in front of the team.
        if found is not None and await reply_bounces.handle(sm, found[0], report):
            return Received(Outcome.bounce, workspace_id=found[0])
    if email.auto:
        return Received(Outcome.automatic)

    async with sm() as s, s.begin():
        if await repo.is_support_address(s, email.from_address):
            return Received(Outcome.from_us)
        found = connected_mailbox or _only(
            await repo.workspace_for_addresses(s, addresses), only_workspace
        )
    if found is None:
        return Received(Outcome.no_workspace)
    workspace_id, written_to = found

    async with workspace_session(sm, workspace_id) as s:
        if await repo.email_seen(s, workspace_id, email.message_id):
            return Received(Outcome.duplicate, workspace_id=workspace_id)

    # An answer in a side conversation (md X5) goes there, before any ticket is looked for:
    # it must never land on the customer's thread.
    side_ticket = await side_conversations.receive_reply(
        sm, workspace_id, thread_ids=email.thread_ids(), message_id=email.message_id,
        from_address=email.from_address, from_name=email.from_name, text=email.text,
    )  # fmt: skip
    if side_ticket is not None:
        return Received(Outcome.side_reply, side_ticket, workspace_id)

    stored = email.stored()
    if written_to not in email.to:
        stored["to"] = [written_to, *email.to][:20]  # so From picks it for our reply
    files = IncomingFiles(store, email.files, file_max_bytes) if store is not None else None
    thread = await _find_ticket(sm, workspace_id, email)
    if thread.ticket_id is not None:
        result = await customer_reply(
            sm, workspace_id, thread.ticket_id, email.text,
            email=stored, channel_message_id=email.message_id,
            author_name=email.from_name, files=files,
        )  # fmt: skip
        if thread.imported_from is not None and result.outcome.value != "duplicate":
            name = SOURCE_LABELS.get(thread.imported_from, thread.imported_from)
            async with workspace_session(sm, workspace_id) as s:
                await ticket_repo.insert_message(
                    s, workspace_id=workspace_id, ticket_id=thread.ticket_id, kind="system",
                    body=f"Reply to an email sent from {name} before the switch: linked by "
                    "the sender and the subject.",
                    author_member_id=None, author_name=None,
                )  # fmt: skip
        return Received(Outcome(result.outcome.value), thread.ticket_id, workspace_id)

    new = NewTicket(
        subject=email.subject or "(no subject)",
        contact_email=email.from_address,
        contact_name=email.from_name,
        description=email.text,
        channel=Channel.email,
        source="email",
        source_id=email.message_id[:200],
        to_address=written_to,
        first_email=stored,
        first_channel_message_id=email.message_id[:200],
        follows=label(thread.follows) if thread.follows is not None else None,
        tags=(FOLLOW_UP_TAG,) if thread.follows is not None else (),
    )
    try:
        view = await create_from_channel(sm, workspace_id, new, files=files)
    except Conflict:  # the same email, delivered twice at the same moment
        return Received(Outcome.duplicate, workspace_id=workspace_id)
    return Received(Outcome.created, view.ticket["id"], workspace_id)


class Mailbox(Protocol):
    """Where the worker reads new emails from (IMAP)."""

    async def fetch(self) -> list[tuple[str, bytes]]: ...  # (id, raw email), unread only

    async def done(self, ids: Sequence[str]) -> None: ...  # mark read


async def poll(
    sm: Sessionmaker, mailbox: Mailbox, store: ObjectStore | None = None, file_max_bytes: int = 0
) -> list[Received]:
    """Reads the mailbox's unread emails. Each one handled (or ignored on purpose) is
    marked read; one that hit an error stays unread and is tried on the next pass."""
    handled: list[str] = []
    results: list[Received] = []
    for mail_id, raw in await mailbox.fetch():
        try:
            results.append(await receive(sm, raw, store=store, file_max_bytes=file_max_bytes))
        except Exception:
            logger.exception("email in failed", extra={"event": "email_in"})
            continue
        handled.append(mail_id)
    if handled:
        await mailbox.done(handled)
    return results
