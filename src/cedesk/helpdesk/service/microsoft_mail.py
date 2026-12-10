"""Poll connected inboxes and deliver Microsoft-routed outbox rows."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import email_microsoft as repo
from cedesk.helpdesk.repo import security as security_repo
from cedesk.helpdesk.service import audit, email_in
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.mail import OutgoingEmail, SendError
from cedesk.microsoft_client import HttpMicrosoft, MessageTooLarge, MicrosoftError, delta_url
from cedesk.settings import Settings
from cedesk.storage import ObjectStore

logger = logging.getLogger("cedesk.microsoft")


async def _stop(sm: Sessionmaker, workspace: UUID, row: repo.Row, status: str, detail: str) -> None:
    async with workspace_session(sm, workspace) as s:
        if await repo.stop_connection(s, row["id"], status, detail):
            await audit.record_server(s, workspace, Area.email, f"microsoft_{status}", detail)
            await security_repo.queue_alert(s, workspace, detail, None)


async def _lost_access(sm: Sessionmaker, workspace: UUID, row: repo.Row) -> None:
    await _stop(
        sm,
        workspace,
        row,
        "needs_reconnect",
        "Microsoft 365 mailbox access was lost. Reconnect it in Email settings.",
    )


class MicrosoftMailer:
    def __init__(self, sm: Sessionmaker, client: HttpMicrosoft) -> None:
        self.sm = sm
        self.client = client

    async def send(self, workspace: UUID, email: OutgoingEmail) -> str | None:
        async with workspace_session(self.sm, workspace) as s:
            row = await repo.for_mailbox(s, email.from_address)
        if row is None or row["status"] != "connected":
            raise SendError("Microsoft 365 is not connected for this address.")
        try:
            async with asyncio.timeout(90):
                return await self.client.send_mime(row["tenant_id"], row["mailbox"], email)
        except TimeoutError:
            raise SendError("Microsoft 365 delivery timed out.") from None
        except MicrosoftError as exc:
            if exc.kind == "access":
                await _lost_access(self.sm, workspace, row)
            raise SendError(
                str(exc), permanent=exc.kind == "permanent", retry_after=exc.retry_after
            ) from None


async def _skipped_too_large(sm: Sessionmaker, workspace: UUID) -> None:
    """The email is not imported, so say so: a log line and an alert to the Admins. Nothing
    about the email itself (sender, subject, id) is written."""
    logger.warning("Microsoft mail over the size limit skipped", extra={"event": "microsoft"})
    async with workspace_session(sm, workspace) as s:
        await security_repo.queue_alert(
            s,
            workspace,
            "A Microsoft 365 email was larger than the size limit and was not imported. "
            "Ask the sender to resend it smaller.",
            None,
        )


async def _poll_page(
    sm: Sessionmaker,
    client: HttpMicrosoft,
    workspace: UUID,
    row: repo.Row,
    store: ObjectStore,
    settings: Settings,
) -> None:
    tenant, mailbox = row["tenant_id"], row["mailbox"]
    link = row["delta_link"] or delta_url(mailbox, row["connected_since"])
    try:
        page = await client.delta(tenant, link)
    except MicrosoftError as exc:
        if exc.kind != "cursor":
            raise
        since = max(datetime.now(UTC) - timedelta(days=1), row["connected_since"])
        page = await client.delta(tenant, delta_url(mailbox, since))
    received = False
    for message_id in dict.fromkeys(page.ids):
        try:
            raw = await client.raw_message(
                tenant, mailbox, message_id, settings.inbound_email_max_bytes
            )
        except MessageTooLarge:
            await _skipped_too_large(sm, workspace)
            continue
        if raw is None:
            continue
        async with workspace_session(sm, workspace) as s:
            current = await repo.get(s, row["address_id"])
        if (
            current is None
            or current["id"] != row["id"]
            or current["status"] != "connected"
            or current["claimed_until"] != row["claimed_until"]
        ):
            return
        result = await email_in.receive(
            sm,
            raw,
            connected_mailbox=(workspace, mailbox),
            store=store,
            file_max_bytes=settings.attachment_max_bytes,
        )
        received |= result.ticket_id is not None
    async with workspace_session(sm, workspace) as s:
        interval = 0 if page.more else settings.microsoft_poll_seconds
        await repo.finish_poll(s, row, page.link, interval, received=received)


async def _back_off(sm: Sessionmaker, workspace: UUID, row: repo.Row, retry_after: int = 0) -> None:
    failures = int(row["poll_failures"]) + 1
    if failures >= 20:
        await _stop(
            sm,
            workspace,
            row,
            "error",
            "Microsoft 365 mailbox polling repeatedly failed. Reconnect it in Email settings.",
        )
        return
    wait = max(retry_after, min(30 * 2**failures, 900))
    async with workspace_session(sm, workspace) as s:
        await repo.poll_failed(
            s, row, retry_at=datetime.now(UTC) + timedelta(seconds=wait), failures=failures
        )


POLL_BUDGET_SECONDS = 20


async def _poll_workspace(
    sm: Sessionmaker,
    client: HttpMicrosoft,
    workspace: UUID,
    store: ObjectStore,
    settings: Settings,
) -> None:
    try:
        async with workspace_session(sm, workspace) as s:
            row = await repo.claim_poll(s)
        if row is None:
            return
        try:
            # Finish the current page before advancing its cursor. The existing
            # inbound Message-ID check handles a replay after a partial failure.
            async with asyncio.timeout(120):
                await _poll_page(sm, client, workspace, row, store, settings)
        except MicrosoftError as exc:
            if exc.kind == "access":
                await _lost_access(sm, workspace, row)
            else:
                await _back_off(sm, workspace, row, exc.retry_after or 0)
        except TimeoutError:
            await _back_off(sm, workspace, row)
        except Exception:
            # One email that can't be handled must not keep the page (and the mailbox)
            # in a silent retry loop: count it, so it backs off and finally raises the alert.
            logger.exception("Microsoft mailbox poll failed", extra={"event": "microsoft"})
            await _back_off(sm, workspace, row)
    except Exception:
        logger.exception("Microsoft mailbox poll failed", extra={"event": "microsoft"})


async def poll_microsoft(
    sm: Sessionmaker,
    client: HttpMicrosoft,
    store: ObjectStore,
    settings: Settings,
    *,
    start: int = 0,
    budget: float = POLL_BUDGET_SECONDS,
) -> int:
    """One pass over the workspaces, from position `start`, for about `budget` seconds. Returns
    where the next pass should start: the workspace after the last one reached. Without that, a
    busy workspace at the front of the list would use every pass and the ones behind it would
    never be read. At least one workspace is handled per pass, so the start always moves on."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    try:
        async with sm() as s, s.begin():
            # Sorted: the directory has no order of its own, and `start` is a position in the list.
            workspaces = sorted(await auth_repo.all_workspace_ids(s))
    except Exception:
        logger.exception("Microsoft workspace lookup failed")
        return start
    if not workspaces:
        return 0
    first = start % len(workspaces)
    for done, workspace in enumerate(workspaces[first:] + workspaces[:first], 1):
        await _poll_workspace(sm, client, workspace, store, settings)
        if loop.time() >= deadline:
            return (first + done) % len(workspaces)
    return first
