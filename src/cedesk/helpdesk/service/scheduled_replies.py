"""Schedule agent replies and send them when their time comes.

No message exists until a send succeeds. The worker locks one scheduled row for its whole
send transaction, so edits, cancellation and send-now cannot race it. Each row gets its
own transaction; one bad reply therefore never rolls back another reply that was sent.
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import scheduled_replies as rules
from cedesk.helpdesk.domain.attachments import BLOCKED, EMAIL_TOTAL_MAX, PER_MESSAGE_MAX
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.placeholders import render
from cedesk.helpdesk.domain.seeds import DEMO_SOURCE
from cedesk.helpdesk.domain.tickets import Status as TicketStatus
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.repo import attachments as attachment_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import scheduled_replies as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.repo.scheduled_replies import Row
from cedesk.helpdesk.service import idempotency, scope
from cedesk.helpdesk.service import messages as message_service
from cedesk.helpdesk.service.auth import Sessionmaker, caller_for_member
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.messages import BODY_MAX, MessageKind

logger = logging.getLogger("cedesk.scheduled_replies")

CHANGED = "This scheduled reply changed or was already sent or cancelled."
MERGED = "The ticket was merged."
CUSTOMER_REPLIED = "The customer replied."
RESOLVED = "The ticket was resolved."
NOT_ACCEPTED = "The ticket is not accepted."
AUTHOR_UNAVAILABLE = "The author can no longer send replies."
NO_ACCESS = "The author can no longer edit this ticket."
SEND_FAILED = "The reply could not be sent."
WEB_FORM_SOURCE = "web_form"


def _invalid(exc: rules.RuleError) -> Invalid:
    return Invalid(str(exc))


def _now() -> datetime:
    return datetime.now(UTC)


def _manage(caller: Caller, row: Mapping[Any, Any]) -> None:
    if not rules.may_manage(caller, row["author_id"]):
        raise Forbidden("Only the author or an Admin can change this scheduled reply.")


async def _expected(
    s: AsyncSession,
    ticket_id: UUID,
    scheduled_id: UUID,
    statuses: Sequence[rules.ReplyStatus],
) -> Row:
    row = await repo.lock_expected(
        s, ticket_id, scheduled_id, [status.value for status in statuses]
    )
    if row is not None:
        return row
    existing = await repo.get(s, scheduled_id)
    if existing is None or existing["ticket_id"] != ticket_id:
        raise NotFound("Scheduled reply not found.")
    raise Conflict(CHANGED)


async def _ticket_then_expected(
    s: AsyncSession,
    ticket_id: UUID,
    scheduled_id: UUID,
    statuses: Sequence[rules.ReplyStatus],
) -> tuple[Row, Row]:
    ticket = await ticket_repo.lock_ticket(s, ticket_id)
    if ticket is None:
        raise NotFound("Ticket not found.")
    row = await _expected(s, ticket_id, scheduled_id, statuses)
    return ticket, row


def _refuse_merged(ticket: Mapping[Any, Any]) -> None:
    if ticket["merged_into_id"] is not None:
        raise Conflict("This ticket was merged. Schedule the reply on the ticket it went into.")


def _checked_body(
    caller: Caller,
    body: str,
    attachment_ids: Sequence[UUID],
    detail: Mapping[Any, Any],
    who: str,
    *,
    check_right: bool,
) -> str:
    if check_right:
        checked, _ = message_service.check_input(
            caller, MessageKind.reply, body, (), attachment_ids
        )
    else:
        checked = body.strip()
        if not checked and not attachment_ids:
            raise Invalid("Write something or add a file first.")
    try:
        rules.check_placeholders(checked)
    except rules.RuleError as exc:
        raise _invalid(exc) from exc
    rendered = render(
        checked,
        customer_name=str(detail["contact_name"]),
        agent_name=who,
        fields=detail["fields"],
    )
    if len(rendered) > BODY_MAX:
        raise Invalid(f"The rendered reply can be at most {BODY_MAX} characters.")
    return checked


async def _check_attachments(
    s: AsyncSession,
    caller: Caller,
    detail: Mapping[Any, Any],
    attachment_ids: Sequence[UUID],
    *,
    except_id: UUID | None = None,
    uploader_id: UUID | None = None,
) -> list[UUID]:
    ids = list(dict.fromkeys(attachment_ids))
    if len(ids) > PER_MESSAGE_MAX:
        raise Invalid(f"Send at most {PER_MESSAGE_MAX} files with one message.")
    if not ids:
        return ids
    rows = {row["id"]: row for row in await attachment_repo.lock_many(s, ids)}
    for attachment_id in ids:
        row = rows.get(attachment_id)
        if row is None or row["ticket_id"] != detail["id"]:
            raise Invalid("A file isn't on this ticket. Upload it to this ticket first.")
        if row["uploaded_by"] != (uploader_id or caller.member_id):
            raise Invalid("You can only send files you uploaded.")
        if row["message_id"] is not None:
            raise Invalid(f"{row['name']} was already sent. Upload it again to send it again.")
        if row["scan_status"] in BLOCKED:
            raise Invalid(f"{row['name']} is blocked (virus scan or erased) and can't be sent.")
    emailed = (detail["channel"] == "email" or detail["source"] == WEB_FORM_SOURCE) and detail[
        "source"
    ] != DEMO_SOURCE
    if emailed and sum(int(row["size"]) for row in rows.values()) > EMAIL_TOTAL_MAX:
        mb = EMAIL_TOTAL_MAX // (1024 * 1024)
        raise Invalid(f"Files on an emailed reply can be at most {mb} MB together.")
    if await repo.attachment_in_use(s, ids, except_id=except_id):
        raise Conflict("A file is already reserved by another active scheduled reply.")
    return ids


async def create(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    body: str,
    send_at: datetime,
    hold_if_replied: bool,
    attachment_ids: Sequence[UUID],
    idem: Idempotency | None = None,
    now: datetime | None = None,
) -> Row:
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        made = await idempotency.begin(s, caller, idem)
        if made is not None:
            earlier = await repo.get(s, made)
            if earlier is None:
                raise NotFound("Scheduled reply not found.")
            return earlier
        ticket = await ticket_repo.lock_ticket(s, ticket_id)
        if ticket is None:
            raise NotFound("Ticket not found.")
        _refuse_merged(ticket)
        try:
            rules.check_send_at(send_at, now or _now())
        except rules.RuleError as exc:
            raise _invalid(exc) from exc
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        if detail is None:
            raise NotFound("Ticket not found.")
        me = await ticket_repo.member_brief(s, caller.member_id)
        who = str(me["name"]) if me else "someone"
        checked = _checked_body(caller, body, attachment_ids, detail, who, check_right=True)
        ticket_count, author_count = await repo.lock_create_limits(s, caller.member_id, ticket_id)
        try:
            rules.check_counts(ticket_count, author_count)
        except rules.RuleError as exc:
            raise _invalid(exc) from exc
        files = await _check_attachments(s, caller, detail, attachment_ids)
        row = await repo.insert(
            s,
            caller.workspace_id,
            ticket_id,
            caller.member_id,
            body=checked,
            attachment_ids=files,
            send_at=send_at,
            hold_if_replied=hold_if_replied,
            resolved=detail["status"] == TicketStatus.resolved.value,
        )
        await idempotency.remember(s, caller, idem, row["id"])
        return row


async def list_for_ticket(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Sequence[Row]:
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        if await ticket_repo.ticket_detail(s, ticket_id) is None:
            raise NotFound("Ticket not found.")
        return await repo.list_active(s, ticket_id)


async def edit(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    scheduled_id: UUID,
    *,
    body: str | None,
    send_at: datetime | None,
    hold_if_replied: bool | None,
    now: datetime | None = None,
) -> Row:
    if body is None and send_at is None and hold_if_replied is None:
        raise Invalid("Change at least one scheduled reply field.")
    async with workspace_session(sm, caller.workspace_id) as s:
        ticket, row = await _ticket_then_expected(s, ticket_id, scheduled_id, list(rules.ACTIVE))
        _manage(caller, row)
        _refuse_merged(ticket)
        if row["status"] == rules.ReplyStatus.returned.value and send_at is None:
            raise Invalid("Choose a new `send_at` to reschedule a returned reply.")
        next_send = send_at or row["send_at"]
        if send_at is not None:
            try:
                rules.check_send_at(next_send, now or _now())
            except rules.RuleError as exc:
                raise _invalid(exc) from exc
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        if detail is None:
            raise NotFound("Ticket not found.")
        me = await ticket_repo.member_brief(s, row["author_id"])
        who = str(me["name"]) if me else "someone"
        next_body = _checked_body(
            caller,
            body if body is not None else str(row["body"]),
            row["attachment_ids"],
            detail,
            who,
            check_right=False,
        )
        await _check_attachments(
            s,
            caller,
            detail,
            row["attachment_ids"],
            except_id=scheduled_id,
            uploader_id=row["author_id"],
        )
        changed = await repo.edit(
            s,
            scheduled_id,
            str(row["status"]),
            body=next_body,
            send_at=next_send,
            hold_if_replied=(
                hold_if_replied if hold_if_replied is not None else bool(row["hold_if_replied"])
            ),
            resolved=detail["status"] == TicketStatus.resolved.value,
            status=rules.ReplyStatus.scheduled.value,
        )
        if changed is None:
            raise Conflict(CHANGED)
        return changed


async def cancel(sm: Sessionmaker, caller: Caller, ticket_id: UUID, scheduled_id: UUID) -> None:
    async with workspace_session(sm, caller.workspace_id) as s:
        _, row = await _ticket_then_expected(s, ticket_id, scheduled_id, list(rules.ACTIVE))
        _manage(caller, row)
        if (
            await repo.set_status(
                s,
                scheduled_id,
                str(row["status"]),
                rules.ReplyStatus.cancelled.value,
                "Cancelled by a member.",
            )
            is None
        ):
            raise Conflict(CHANGED)


async def cancel_for_merge(s: AsyncSession, ticket_id: UUID) -> None:
    """Cancels every active reply on a source ticket while its merge transaction holds it."""
    await repo.cancel_for_merge(s, ticket_id, MERGED)


async def _notify(
    s: AsyncSession,
    workspace_id: UUID,
    member_id: UUID | None,
    ticket_id: UUID,
    kind: str,
    body: str,
) -> None:
    if member_id is None:
        return
    await message_repo.notify(
        s,
        workspace_id=workspace_id,
        member_ids=[member_id],
        ticket_id=ticket_id,
        kind=kind,
        body=body[:500],
    )


async def _finish(s: AsyncSession, row: Row, status: rules.ReplyStatus, reason: str | None) -> Row:
    changed = await repo.set_status(s, row["id"], str(row["status"]), status.value, reason)
    if changed is None:
        raise Conflict(CHANGED)
    return changed


async def _hold(
    s: AsyncSession,
    workspace_id: UUID,
    row: Row,
    status: rules.ReplyStatus,
    reason: str,
    kind: str,
    note: str,
) -> Row:
    """Move the reply to `status` and tell its author why."""
    changed = await _finish(s, row, status, reason)
    await _notify(s, workspace_id, row["author_id"], row["ticket_id"], kind, note)
    return changed


async def _process_locked(s: AsyncSession, workspace_id: UUID, row: Row) -> Row:
    detail = await ticket_repo.ticket_detail(s, row["ticket_id"])
    if detail is None:
        return await _finish(s, row, rules.ReplyStatus.cancelled, "The ticket no longer exists.")
    ticket_name = label(int(detail["number"]))
    if detail["merged_into_id"] is not None:
        return await _finish(s, row, rules.ReplyStatus.cancelled, MERGED)
    if row["hold_if_replied"] and await repo.customer_replied_after(
        s, row["ticket_id"], row["armed_at"]
    ):
        return await _hold(
            s,
            workspace_id,
            row,
            rules.ReplyStatus.returned,
            CUSTOMER_REPLIED,
            "customer_reply",
            f"Your scheduled reply to {ticket_name} was held because the customer replied",
        )
    if detail["status"] == TicketStatus.resolved.value and not row["resolved_when_scheduled"]:
        return await _hold(
            s,
            workspace_id,
            row,
            rules.ReplyStatus.returned,
            RESOLVED,
            "scheduled_reply",
            f"Your scheduled reply to {ticket_name} was held because the ticket was resolved",
        )
    member = (
        await ticket_repo.member_brief(s, row["author_id"])
        if row["author_id"] is not None
        else None
    )
    if member is None or not member["is_active"]:
        return await _hold(
            s,
            workspace_id,
            row,
            rules.ReplyStatus.failed,
            AUTHOR_UNAVAILABLE,
            "scheduled_reply",
            f"Your scheduled reply to {ticket_name} failed because its author is unavailable",
        )
    caller = caller_for_member(workspace_id, member)
    access = caller.access
    reason = None
    if not caller.can(Action.reply):
        reason = AUTHOR_UNAVAILABLE
    elif not access.edits(detail["team_id"]):
        reason = NO_ACCESS
    elif not detail["accepted"]:
        reason = NOT_ACCEPTED
    if reason is not None:
        return await _hold(
            s,
            workspace_id,
            row,
            rules.ReplyStatus.failed,
            reason,
            "scheduled_reply",
            f"Your scheduled reply to {ticket_name} could not be sent: {reason}",
        )
    try:
        async with s.begin_nested():
            await message_service.add_message(
                s,
                caller,
                detail,
                kind=MessageKind.reply,
                body=str(row["body"]),
                who=str(member["name"]),
                mentions=(),
                attachment_ids=row["attachment_ids"],
            )
    except Invalid as exc:
        reason = exc.message[:500]
        return await _hold(
            s,
            workspace_id,
            row,
            rules.ReplyStatus.failed,
            reason,
            "scheduled_reply",
            f"Your scheduled reply to {ticket_name} could not be sent: {reason}",
        )
    return await _finish(s, row, rules.ReplyStatus.sent, None)


async def send_now(sm: Sessionmaker, caller: Caller, ticket_id: UUID, scheduled_id: UUID) -> Row:
    async with workspace_session(sm, caller.workspace_id) as s:
        _, row = await _ticket_then_expected(
            s, ticket_id, scheduled_id, [rules.ReplyStatus.scheduled]
        )
        _manage(caller, row)
        return await _process_locked(s, caller.workspace_id, row)


async def _fail_candidate(
    sm: Sessionmaker, workspace_id: UUID, candidate: Row, now: datetime
) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        ticket = await ticket_repo.lock_ticket(s, candidate["ticket_id"])
        row = await repo.lock_due(s, candidate["ticket_id"], candidate["id"], now)
        if row is None:
            return False
        if ticket is None:
            await _finish(s, row, rules.ReplyStatus.cancelled, "The ticket no longer exists.")
            return True
        failed = await _finish(s, row, rules.ReplyStatus.failed, SEND_FAILED)
        try:
            async with s.begin_nested():
                await _notify(
                    s,
                    workspace_id,
                    failed["author_id"],
                    failed["ticket_id"],
                    "scheduled_reply",
                    f"Your scheduled reply to {label(int(ticket['number']))} could not be sent",
                )
        except Exception:
            logger.exception(
                "notifying a scheduled-reply author failed",
                extra={"workspace_id": workspace_id, "scheduled_reply_id": row["id"]},
            )
        return True


async def _run_workspace(sm: Sessionmaker, workspace_id: UUID, now: datetime) -> int:
    handled = 0
    attempted: set[UUID] = set()
    while True:
        async with workspace_session(sm, workspace_id) as s:
            candidate = await repo.next_due(s, now, tuple(attempted))
            if candidate is None:
                break
        attempted.add(candidate["id"])
        try:
            async with workspace_session(sm, workspace_id) as s:
                ticket = await ticket_repo.lock_ticket(s, candidate["ticket_id"])
                row = await repo.lock_due(s, candidate["ticket_id"], candidate["id"], now)
                if row is None:
                    continue
                if ticket is None:
                    await _finish(
                        s, row, rules.ReplyStatus.cancelled, "The ticket no longer exists."
                    )
                else:
                    await _process_locked(s, workspace_id, row)
            handled += 1
        except (OperationalError, InterfaceError, OSError):
            # The database or the connection, not this reply: it stays `scheduled` and the
            # next pass tries again. Stop this pass: the next row would meet the same.
            logger.exception(
                "database trouble while sending scheduled replies; will retry",
                extra={"workspace_id": workspace_id, "scheduled_reply_id": candidate["id"]},
            )
            break
        except Exception:
            logger.exception(
                "sending a scheduled reply failed",
                extra={"workspace_id": workspace_id, "scheduled_reply_id": candidate["id"]},
            )
            try:
                handled += int(await _fail_candidate(sm, workspace_id, candidate, now))
            except Exception:
                logger.exception(
                    "marking a scheduled reply failed",
                    extra={
                        "workspace_id": workspace_id,
                        "scheduled_reply_id": candidate["id"],
                    },
                )
    return handled


async def run_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Sends due replies in every workspace. Returns how many rows were handled."""
    now = now or _now()
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    handled = 0
    for workspace_id in workspace_ids:
        try:
            handled += await _run_workspace(sm, workspace_id, now)
        except Exception:
            logger.exception("scheduled reply pass failed", extra={"workspace_id": workspace_id})
    return handled


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Deletes terminal scheduled-reply records thirty days after their transition."""
    now = now or _now()
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    removed = 0
    for workspace_id in workspace_ids:
        try:
            async with workspace_session(sm, workspace_id) as s:
                removed += await repo.prune(s, now - rules.PRUNE_AFTER)
        except Exception:
            logger.exception(
                "pruning scheduled replies failed", extra={"workspace_id": workspace_id}
            )
    return removed
