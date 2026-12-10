"""Bounced ticket replies (whitespace batch 3, PDF item 13).

A reply's envelope sender is its support address, so when the customer's mail server
can't deliver it, the bounce (a delivery status report) comes back in like any email.
Campaign bounces were handled; a ticket reply's bounce was dropped, so nobody knew the
customer never got the answer. Now `handle`, for a hard bounce (5.x.x):

- finds the reply by its Message-ID, which must be one we sent from that workspace, AND
  the bounced address must be one the reply went to (To or CC): an address alone, or a
  made-up Message-ID, is never enough;
- marks that email `bounced` with the status and the server's reason (once: a second copy
  of the bounce changes nothing), and adds a line on the ticket;
- when the customer's own address (To) bounced: an open ticket stays open; a pending or
  resolved one opens again (counted as a reopen when it was resolved), so it is back in
  front of the team; the assignee is told (`reply_bounced`). A CC address bouncing only
  gets the line and the notification.
- A merged ticket's bounce goes to the ticket it was merged into.

The reopen is written directly (as a customer reply reopening a resolved ticket is), not
through `change_ticket`, because no person made it. It does what that path does for a
status change: the lines, SLA, the `ticket.updated` event (webhooks see it), the
assignee's notification and the followers'. On purpose, no automation rules run: there is
no rule event for a bounce, and the `customer_replied` rules don't apply (the customer
didn't write), the same as when a customer's email reopens a resolved ticket.

Soft bounces and delays (4.x.x) are left alone: the mail server keeps trying.

`resend` lets an agent send that reply again, to the same or a corrected address: a copy
of the email as it was sent, with a new Message-ID. It never changes the customer's
saved email address (the customer page does that).
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import bounces as bounce_rules
from cedesk.helpdesk.domain import email as email_rules
from cedesk.helpdesk.domain import events
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.email import normalise_address
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import Status, label
from cedesk.helpdesk.repo import email as email_repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import outbox
from cedesk.helpdesk.repo import reply_bounces as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import audit, followers, sla
from cedesk.helpdesk.service import scope as scope_rules
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.tickets import status_note

KIND = "reply_bounced"
RESENDABLE = frozenset({"bounced", "failed"})
REOPENED = "Opened again: the customer didn't get the reply"
NOT_RESENDABLE = "Only a reply that bounced or couldn't be sent can be sent again."


def _ids(message_ids: tuple[str, ...]) -> list[str]:
    """Message-IDs as matched: lower-cased, in angle brackets."""
    out = []
    for raw in message_ids:
        value = raw.strip().lower()
        if value:
            out.append(value if value.startswith("<") else f"<{value.strip('<>')}>")
    return out


def bounce_line(address: str, status: str, reason: str) -> str:
    why = " ".join(p for p in (status, reason) if p) or "the mail server refused it"
    return f"Reply to {address} bounced: {why}"[:1000]


async def _line(s: AsyncSession, workspace_id: UUID, ticket_id: UUID, body: str) -> None:
    await ticket_repo.insert_message(
        s, workspace_id=workspace_id, ticket_id=ticket_id, kind="system", body=body,
        author_member_id=None, author_name=None,
    )  # fmt: skip


async def _emit(
    s: AsyncSession, workspace_id: UUID, ticket_id: UUID, event: events.Event, extra: Any
) -> None:
    detail = await ticket_repo.ticket_detail(s, ticket_id)
    assert detail is not None
    await outbox.add(s, workspace_id, event.value, ticket_id, events.payload(event, detail, extra))


async def handle(sm: Sessionmaker, workspace_id: UUID, report: bounce_rules.Report) -> bool:
    """True when the report was about one of this workspace's ticket replies (then no
    ticket is made from it); False to let it fall through as an automatic email."""
    if report.kind is not bounce_rules.Kind.hard:
        return False
    ids = _ids(report.message_ids)
    if not ids:
        return False
    async with workspace_session(sm, workspace_id) as s:
        reply = await repo.reply_for_bounce(s, ids)
        if reply is None:
            return False
        to = [a.lower() for a in reply["to_addresses"]]
        cc = [a.lower() for a in reply["cc_addresses"]]
        bounced = [a for a in report.recipients if a in to] or [
            a for a in report.recipients if a in cc
        ]
        if not bounced:
            return False  # about an address this reply never went to
        address = bounced[0]
        detail = report.detail(address)
        status = detail.status if detail else ""
        reason = detail.reason if detail else ""
        if not await repo.mark_bounced(
            s, reply["id"], address=address, status=status, reason=reason
        ):
            return True  # the same bounce again
        ticket_id = reply["ticket_id"]
        before = await ticket_repo.lock_ticket(s, ticket_id)
        if before is not None and before["merged_into_id"] is not None:
            ticket_id = before["merged_into_id"]
            before = await ticket_repo.lock_ticket(s, ticket_id)
        if before is None:
            return True
        await _line(s, workspace_id, ticket_id, bounce_line(address, status, reason))
        after: dict[str, Any] | None = None
        if address in to and before["status"] in (Status.pending.value, Status.resolved.value):
            resolved = before["status"] == Status.resolved.value
            after = {
                k: before[k]
                for k in ("subject", "priority", "type_id", "team_id", "assignee_id", "tags")
            } | {
                "status": Status.open.value,
                "reopen_count": before["reopen_count"] + (1 if resolved else 0),
                "fields": dict(before["fields"]),
            }
            await ticket_repo.update_ticket(s, ticket_id, after)
            await _line(s, workspace_id, ticket_id, REOPENED)
            await sla.refresh(s, ticket_ids=[ticket_id])
            for event, extra in events.after_change(before, after, None):
                await _emit(s, workspace_id, ticket_id, event, extra)
        assignee = (after or before)["assignee_id"]
        if assignee is not None:
            await message_repo.notify(
                s, workspace_id=workspace_id, member_ids=[assignee], ticket_id=ticket_id,
                kind=KIND,
                body=f"Your reply on {label(int(before['number']))} didn't reach {address}: "
                f"{before['subject']}"[:500],
            )  # fmt: skip
        if after is not None:  # followers hear of status changes, as on an edit (1.5)
            await followers.tell(
                s, workspace_id, ticket_id,
                status_note(int(before["number"]), after["status"], "a bounced reply",
                            str(before["subject"])),
                exclude=[assignee],
            )  # fmt: skip
    return True


async def resend(
    sm: Sessionmaker, caller: Caller, ticket_id: UUID, message_id: UUID, to: str | None
) -> list[str]:
    """Sends a bounced (or failed) reply again. Returns the addresses it goes to.

    - Bounced: only to the address that bounced, or `to` in its place. Everyone else on
      the reply (To or CC) already has it.
    - Failed (never sent): to everyone it was for, with `to` in place of the first To
      address when given.

    The reply's stored headers point at the new copy only when nobody got the original
    (so the customer's answer to the original still threads back)."""
    require(caller, Action.reply)
    corrected = None
    if to is not None:
        corrected = normalise_address(to)
        if corrected is None:
            raise Invalid("That isn't an email address.")
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope_rules.check(s, caller, ticket_id, edit=True)
        row = await repo.latest_for_message(s, message_id)
        if row is None or row["ticket_id"] != ticket_id:
            raise NotFound("Reply not found.")
        if row["status"] not in RESENDABLE:
            raise Conflict(NOT_RESENDABLE)
        original_to, original_cc = list(row["to_addresses"]), list(row["cc_addresses"])
        if row["status"] == "bounced" and row["bounced_address"]:
            send_to, send_cc = [corrected or str(row["bounced_address"])], []
            nobody_got_it = len(original_to) + len(original_cc) == 1
            changed = corrected is not None and corrected != str(row["bounced_address"])
        else:  # failed: nobody got it
            first = corrected or original_to[0]
            send_to = list(dict.fromkeys([first, *original_to[1:]]))[:20]
            send_cc = [a for a in original_cc if a.lower() not in {t.lower() for t in send_to}]
            nobody_got_it = True
            changed = corrected is not None and corrected != original_to[0]
        header_id = email_rules.new_message_id(str(row["from_address"]))
        await email_repo.enqueue(
            s, caller.workspace_id, ticket_id=ticket_id, message_id=message_id,
            to=send_to, cc=send_cc, header_message_id=header_id, **repo.copy_values(row),
        )  # fmt: skip
        if nobody_got_it:
            await repo.point_message_at(s, message_id, header_id, send_to)
        recipients = [*send_to, *send_cc]
        me = await ticket_repo.member_brief(s, caller.member_id)
        who = caller.acting(str(me["name"]) if me else "someone")
        await _line(
            s, caller.workspace_id, ticket_id,
            f"Reply sent again to {', '.join(recipients)} by {who}"[:1000],
        )  # fmt: skip
        await audit.record(
            s, caller, Area.tickets, "reply_resent", "Sent a reply again",
            detail={"ticket_id": str(ticket_id), "message_id": str(message_id),
                    "recipients": len(recipients), "changed_address": changed},
        )  # fmt: skip
    return recipients
