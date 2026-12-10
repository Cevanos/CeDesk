"""Connect a support address to Microsoft 365 (plan section 5, step B).

The flow, with the proof that the person really controls that company's mailbox:

1. `connect` (an Admin in CeDesk) checks the address and returns the Microsoft admin-consent
   link. Its `state` is signed and good for 24 hours, so it can be passed to the company's
   Microsoft admin.
2. `consent`: Microsoft sends the admin back. Nothing is saved. The browser's address
   (`tenant`, `admin_consent`) is not proof of anything, so the admin is sent on to a
   Microsoft sign-in.
3. `callback`: CeDesk swaps the sign-in's one-time code for an identity token and reads the
   company (`tid`) from it. The company must own the address's domain, and the signed-in
   account must own the mailbox or be a Global or Exchange Administrator. The initiating
   CeDesk member must still be allowed to change settings when the connection is saved.
"""

import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import microsoft as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import audit as audit_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import email as email_repo
from cedesk.helpdesk.repo import email_microsoft as repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service.auth import Sessionmaker, member_access
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.members import require
from cedesk.microsoft_client import LOGIN, SIGN_IN_SCOPE, MicrosoftApi, MicrosoftError
from cedesk.settings import MailBackend, Settings

logger = logging.getLogger("cedesk.microsoft")

GRAPH_SCOPE = "https://graph.microsoft.com/.default"
DISCONNECTED = "Microsoft 365 was disconnected."
FREE_MAIL = "Personal mailboxes can't be connected. Use a company Microsoft 365 address."
NOT_MICROSOFT = "That address's domain isn't on Microsoft 365."
TENANT_TAKEN = "That Microsoft 365 company is already connected to another workspace."
CAMPAIGNS = (
    "Pause or finish the campaigns that send from this address first: they can't be sent "
    "from a Microsoft 365 address."
)


@dataclass(frozen=True)
class Availability:
    available: bool
    reason: str | None


def availability(settings: Settings) -> Availability:
    """Whether Connect Microsoft 365 can be offered, and if not, why (shown to the Admin)."""
    if not settings.microsoft_client_id or not settings.microsoft_client_secret:
        return Availability(False, "Microsoft 365 isn't set up on this server.")
    if not settings.api_url.strip():
        return Availability(False, "This server needs its public API address (CEDESK_API_URL).")
    if settings.mail_backend is not MailBackend.smtp or not settings.mail_from_address:
        return Availability(
            False,
            "This server needs outgoing email (SMTP and a sender address) for sign-in codes "
            "and account emails first.",
        )
    return Availability(True, None)


def status(caller: Caller, settings: Settings) -> Availability:
    """For the Settings page: can Connect Microsoft 365 be offered, and if not, why."""
    require(caller, Action.settings)
    return availability(settings)


def _api(settings: Settings) -> str:
    return settings.api_url.strip().rstrip("/") + "/api/v1/microsoft"


def _back(settings: Settings, result: str, address_id: UUID | None = None) -> str:
    query = {"microsoft": result}
    if address_id is not None:
        query["address"] = str(address_id)
    return settings.app_url.rstrip("/") + "/settings/email?" + urlencode(query)


def _secret(settings: Settings) -> str:
    return settings.secret_key.get_secret_value()


async def connect(
    sm: Sessionmaker,
    caller: Caller,
    address_id: UUID,
    *,
    settings: Settings,
    microsoft: MicrosoftApi | None,
    now: datetime | None = None,
) -> str:
    """Checks the address and returns the Microsoft admin-consent link."""
    require(caller, Action.settings)
    found = availability(settings)
    if not found.available or microsoft is None:
        raise Conflict(found.reason or "Microsoft 365 isn't set up on this server.")
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await email_repo.get_address(s, address_id)
        if row is None:
            raise NotFound("Email address not found.")
        if row["microsoft_status"] is not None:
            raise Conflict("Already connected.")
        if row["provider_id"] is not None:
            raise Conflict("This address chose an email provider: set it back to the default "
                           "first.")  # fmt: skip
        address = str(row["address"])
        if await repo.campaigns_using_address(s, address_id):
            raise Conflict(CAMPAIGNS)
    domain = rules.domain_of(address)
    if rules.is_free_mail(domain):
        raise Invalid(FREE_MAIL)
    if not rules.valid_domain(domain):
        raise Invalid("That address's domain isn't valid.")
    try:
        tenant = await microsoft.tenant_for_domain(domain)
    except MicrosoftError as exc:
        raise Conflict("Microsoft can't be reached right now. Try again in a minute.") from exc
    if tenant is None:
        raise Invalid(NOT_MICROSOFT)
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.other_workspace_has_tenant(s, caller.workspace_id, tenant):
            raise Conflict(TENANT_TAKEN)
    state, _ = rules.sign_state(
        _secret(settings),
        "consent",
        workspace_id=caller.workspace_id,
        address_id=address_id,
        member_id=caller.member_id,
        now=now or datetime.now(UTC),
    )
    query = urlencode(
        {
            "client_id": settings.microsoft_client_id,
            "scope": GRAPH_SCOPE,
            "redirect_uri": _api(settings) + "/consent",
            "state": state,
        }
    )
    return f"{LOGIN}/{tenant}/v2.0/adminconsent?{query}"


def consent(
    settings: Settings,
    *,
    state: str | None,
    error: str | None,
    admin_consent: str | None,
    now: datetime | None = None,
) -> str:
    """Microsoft sent the admin back from the approval screen. Saves nothing: sends the
    admin on to Microsoft's sign-in, whose answer is the proof (see the module doc)."""
    when = now or datetime.now(UTC)
    try:
        found = rules.read_state(_secret(settings), state, "consent", now=when)
    except rules.BadState:
        return _back(settings, "expired")
    if not availability(settings).available:
        return _back(settings, "unavailable", found.address_id)
    if error or (admin_consent or "").lower() != "true":
        return _back(settings, "denied", found.address_id)
    token, nonce = rules.sign_state(
        _secret(settings),
        "sign_in",
        workspace_id=found.workspace_id,
        address_id=found.address_id,
        member_id=found.member_id,
        now=when,
    )
    query = urlencode(
        {
            "client_id": settings.microsoft_client_id,
            "response_type": "code",
            "response_mode": "query",
            "redirect_uri": _api(settings) + "/callback",
            "scope": SIGN_IN_SCOPE,
            "state": token,
            "nonce": nonce,
        }
    )
    return f"{LOGIN}/organizations/oauth2/v2.0/authorize?{query}"


def _failed(settings: Settings, exc: MicrosoftError, address_id: UUID) -> str:
    if exc.kind == "server_config":
        logger.error("microsoft app registration is wrong", extra={"event": "microsoft"})
        return _back(settings, "unavailable", address_id)
    if exc.kind == "access":
        return _back(settings, "no_access", address_id)
    return _back(settings, "try_again", address_id)


async def callback(
    sm: Sessionmaker,
    settings: Settings,
    microsoft: MicrosoftApi | None,
    *,
    state: str | None,
    code: str | None,
    error: str | None,
    now: datetime | None = None,
) -> str:
    """The admin signed in at Microsoft. Proves the company, proves the mailbox, saves the
    connection. Returns where to send the browser; saves nothing on any refusal."""
    when = now or datetime.now(UTC)
    try:
        found = rules.read_state(_secret(settings), state, "sign_in", now=when)
    except rules.BadState:
        return _back(settings, "expired")
    address_id = found.address_id
    if microsoft is None or not availability(settings).available:
        return _back(settings, "unavailable", address_id)
    if error or not code:
        return _back(settings, "denied", address_id)
    try:
        claims = await microsoft.exchange_code(code, _api(settings) + "/callback")
    except MicrosoftError as exc:
        return (
            _failed(settings, exc, address_id)
            if exc.kind != "permanent"
            else _back(settings, "denied", address_id)
        )
    if claims.audience != settings.microsoft_client_id or not hmac.compare_digest(
        claims.nonce.encode(), found.nonce.encode()
    ):
        return _back(settings, "denied", address_id)

    async with workspace_session(sm, found.workspace_id) as s:
        row = await email_repo.get_address(s, address_id)
        if row is None:
            return _back(settings, "expired")
        if row["microsoft_status"] is not None:
            return _back(settings, "connected", address_id)  # a repeated visit: nothing to do
        mailbox = str(row["address"])
        if await repo.campaigns_using_address(s, address_id):
            return _back(settings, "campaigns", address_id)
    domain = rules.domain_of(mailbox)
    try:
        domain_tenant = await microsoft.tenant_for_domain(domain)
    except MicrosoftError as exc:
        return _failed(settings, exc, address_id)
    # The sign-in must come from the company that owns the address's domain.
    if domain_tenant is None or domain_tenant != claims.tenant_id:
        return _back(settings, "wrong_tenant", address_id)
    is_admin = claims.is_mail_admin()
    if claims.object_id is None and not is_admin:
        return _back(settings, "no_access", address_id)
    async with workspace_session(sm, found.workspace_id) as s:
        if await repo.other_workspace_has_tenant(s, found.workspace_id, claims.tenant_id):
            return _back(settings, "tenant_taken", address_id)
    try:
        await microsoft.check_mailbox(
            claims.tenant_id, mailbox, owner_id=None if is_admin else claims.object_id
        )
        delta = await microsoft.start_delta(claims.tenant_id, mailbox, when)
    except MicrosoftError as exc:
        return _failed(settings, exc, address_id)

    try:
        async with workspace_session(sm, found.workspace_id) as s:
            member = await auth_repo.lock_member_for_login(s, found.member_id)
            if (
                member is None
                or not member["is_active"]
                or not member_access(member).can(Action.settings)
            ):
                return _back(settings, "expired", address_id)
            await repo.insert(
                s,
                found.workspace_id,
                address_id=address_id,
                tenant_id=claims.tenant_id,
                mailbox=mailbox,
                delta_link=delta,
                connected_by=found.member_id,
            )
            name = await audit_repo.member_name(s, found.member_id)
            await audit.record_server(
                s,
                found.workspace_id,
                Area.email,
                "microsoft_connected",
                f"Microsoft 365 for {mailbox}",
                actor_name=name or "A member",
            )
    except IntegrityError:
        # The address got its connection a moment ago (a double click), or another
        # workspace connected this company in the meantime.
        async with workspace_session(sm, found.workspace_id) as s:
            if await repo.get(s, address_id) is not None:
                return _back(settings, "connected", address_id)
        return _back(settings, "tenant_taken", address_id)
    return _back(settings, "connected", address_id)


async def disconnect(sm: Sessionmaker, caller: Caller, address_id: UUID) -> None:
    """Removes the connection. Emails for it still waiting to go through Microsoft fail (so an
    Admin can send them again after reconnecting). Access in Microsoft stays approved until
    the company's admin removes the app there."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await email_repo.get_address(s, address_id)
        if row is None:
            raise NotFound("Email address not found.")
        if row["microsoft_status"] is None:
            raise NotFound("This address isn't connected to Microsoft 365.")
        mailbox = str(row["address"])
        await repo.delete(s, address_id)
        failed = await repo.fail_pending_sends(s, mailbox, DISCONNECTED)
        for email in failed:
            if email["ticket_id"] is not None:
                to = ", ".join(email["to_addresses"])
                await ticket_repo.insert_message(
                    s,
                    workspace_id=caller.workspace_id,
                    ticket_id=email["ticket_id"],
                    kind="system",
                    body=f"Email to {to} could not be sent: {DISCONNECTED}"[:500],
                    author_member_id=None,
                    author_name=None,
                )
        await audit.record(
            s,
            caller,
            Area.email,
            "microsoft_disconnected",
            f"Microsoft 365 for {mailbox}",
            target_id=address_id,
            detail={"emails_failed": len(failed)},
        )
