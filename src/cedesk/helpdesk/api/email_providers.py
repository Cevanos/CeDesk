"""A workspace's own email providers (email provider plan): Amazon SES, Zoho Mail, SendGrid,
Mailgun, or any SMTP server (Gmail or Google Workspace with an app password, cPanel,
Fastmail, ...), optionally read over IMAP. Admin only; secrets are write-only (only their
last 4 characters come back).

The `/inbound/providers/{id}/...` routes are called by the provider, with no CeDesk sign-in:
`sns` (Amazon SNS: its signature and the topics the Admin entered), `mime` (SendGrid Inbound
Parse or a Mailgun Route) and `events` (SendGrid's Event Webhook or Mailgun's webhooks),
each checked against the provider's signature before anything in it is read.

All of it answers 404 unless the server turned email providers on
(`CEDESK_EMAIL_PROVIDERS_ENABLED`)."""

import hashlib
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, StringConstraints

from cedesk import egress
from cedesk.crypto import Sealer
from cedesk.email_providers import sns
from cedesk.helpdesk.api.deps import (
    CallerDep,
    SealerDep,
    SessionmakerDep,
    SettingsDep,
    get_sealer,
    require_settings,
)
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain import email_providers as rules
from cedesk.helpdesk.service import email_providers as service
from cedesk.helpdesk.service.errors import (
    Forbidden,
    NotFound,
    NotSignedIn,
    TooLarge,
    TooManyAttempts,
)
from cedesk.settings import Settings

SNS_MAX_BYTES = 256 * 1024  # SNS messages are at most 256 KB
EVENTS_MAX_BYTES = 5 * 1024 * 1024  # a batch of SendGrid events, or one Mailgun event


def _on(settings: SettingsDep) -> None:
    if not settings.email_providers_enabled:
        raise NotFound("Not found.")


router = APIRouter(tags=["email"], dependencies=[Depends(_on), Depends(require_settings)])
hooks = APIRouter(tags=["email"], dependencies=[Depends(_on)])


def _options(settings: Settings) -> service.Options:
    return service.Options(allow_private=settings.email_provider_allow_private_hosts)


Kind = Literal["smtp", "ses", "zoho", "sendgrid", "mailgun", "postmark"]
InboundMode = Literal["forward", "imap", "webhook", "none"]
Secret = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class ProviderIn(Body):
    kind: Kind = Field(
        description="ses: Amazon SES (its API). zoho: Zoho Mail. sendgrid: SendGrid (its SMTP "
        "relay). mailgun: Mailgun (its API). postmark: Postmark (its SMTP, our Message-ID "
        "kept). smtp: any other SMTP server."
    )
    name: Name = Field(description="For Admins, e.g. 'Amazon SES Mumbai'.")
    config: dict[str, Any] = Field(
        description="smtp: host, port (465, 587 or 2525), security (ssl or starttls), "
        "username. ses: region, auth (role or keys), role_arn (role) or access_key_id "
        "(keys), configuration_set (optional: SES sends delivery events through it). zoho: "
        "mailbox, account (personal or organization), data_centre (com, eu, in, ...), host "
        "(optional: Zoho's SMTP name from its settings), port (465 or 587). sendgrid: port "
        "(587, 465 or 2525). mailgun: domain, region (us or eu). postmark: message_stream "
        "(outbound), port (587 or 2525)."
    )
    secret: Secret | None = Field(
        default=None,
        description="smtp: the password (an app password for Gmail). ses with keys: the secret "
        "access key. zoho: the mailbox's password (an app-specific one with two-factor "
        "sign-in). sendgrid: an API key with Mail Send access. mailgun: an API key (or the "
        "domain's sending key). postmark: the Server API token. Never returned.",
    )
    inbound_mode: InboundMode = Field(
        default="forward",
        description="How email to the addresses reaches CeDesk. forward: the address "
        "forwards to CeDesk (as before). imap (smtp, zoho): CeDesk reads the mailbox. webhook: "
        "the provider posts it (ses: a receipt rule stores it in S3 and notifies an SNS topic; "
        "sendgrid: Inbound Parse, raw and signed; mailgun: a Route forwarding to the `mime` "
        "address; postmark: its inbound webhook, with raw email content). none: send only.",
    )
    inbound_config: dict[str, Any] = Field(
        default_factory=dict,
        description="imap (smtp): host, port (993), username, folder (INBOX); zoho needs none. "
        "ses: topic_arn (the receipt rule's SNS topic) and events_topic_arn (the "
        "configuration set's, optional). sendgrid: parse_key (the Inbound Parse security "
        "policy's public key; needed for webhook) and events_key (the Event Webhook's "
        "verification key, optional).",
    )
    inbound_secret: Secret | None = Field(
        default=None,
        description="imap (smtp): the mailbox password. mailgun: the HTTP webhook signing key "
        "(needed for webhook, and for delivery events). postmark: a password you choose (at "
        "least 16 characters) for its webhook addresses (https://postmark:PASSWORD@...). "
        "Never returned.",
    )
    is_default: bool = Field(
        default=False,
        description="Every support address without its own provider sends through it.",
    )


class ProviderPatch(Body):
    name: Name | None = None
    config: dict[str, Any] | None = Field(
        default=None, description="Only the keys sent change. The kind never changes."
    )
    secret: Secret | None = Field(default=None, description="Left out: kept.")
    inbound_mode: InboundMode | None = None
    inbound_config: dict[str, Any] | None = None
    inbound_secret: Secret | None = Field(default=None, description="Left out: kept.")
    is_default: bool | None = None
    enabled: bool | None = Field(
        default=None,
        description="false: emails for it wait (and then fail); none goes another way.",
    )
    move_to_server: bool = Field(
        default=False,
        description="Needed to turn off (or un-default) the default provider while addresses "
        "send through it: they go back to the server's own sender. Without it: 409.",
    )


class ProviderOut(BaseModel):
    id: UUID
    kind: Kind
    name: str
    is_default: bool
    enabled: bool
    config: dict[str, Any] = Field(description="What was entered, without secrets.")
    secret_hint: str | None = Field(description="The secret's last 4 characters, if saved.")
    inbound_mode: InboundMode
    inbound_config: dict[str, Any]
    inbound_secret_hint: str | None
    status: Literal["unverified", "active", "error"] = Field(
        description="unverified: not tested since it last changed. error: see status_message."
    )
    status_code: str | None
    status_message: str | None = Field(description="What to do, in plain words.")
    capabilities: dict[str, Any] = Field(
        description="What the last test learned: an SES account's sandbox, quota and each "
        "sender domain's verification and DKIM; for SMTP, whether IMAP signed in."
    )
    webhook_url: str | None = Field(
        description="Where the provider posts email in. ses: subscribe the SNS topics to it. "
        "sendgrid: the Inbound Parse URL. mailgun: the Route's forward() URL (it ends in mime). "
        "postmark: the inbound webhook URL, with the password added (https://postmark:PASSWORD"
        "@host/...)."
    )
    events_url: str | None = Field(
        description="sendgrid, mailgun and postmark: where the provider posts delivery events "
        "(postmark: with the password added, as for webhook_url)."
    )
    address_count: int = Field(description="Support addresses that chose it.")
    last_tested_at: datetime | None
    last_sent_at: datetime | None
    last_received_at: datetime | None
    created_at: datetime
    updated_at: datetime


def _out(row: Any, settings: Settings) -> ProviderOut:
    base = f"{settings.api_url.rstrip('/')}/api/v1/inbound/providers/{row['id']}"
    webhook = events = None
    if row["kind"] == "ses":
        webhook = f"{base}/sns"
    elif row["kind"] in ("sendgrid", "mailgun", "postmark"):
        webhook, events = f"{base}/mime", f"{base}/events"
    return ProviderOut(
        id=row["id"], kind=row["kind"], name=row["name"], is_default=row["is_default"],
        enabled=row["enabled"], config=dict(row["config"] or {}),
        secret_hint=row["secret_hint"], inbound_mode=row["inbound_mode"],
        inbound_config=dict(row["inbound_config"] or {}),
        inbound_secret_hint=row["inbound_secret_hint"], status=row["status"],
        status_code=row["status_code"], status_message=row["status_detail"],
        capabilities=dict(row["capabilities"] or {}),
        webhook_url=webhook if settings.api_url else None,
        events_url=events if settings.api_url else None,
        address_count=int(row["address_count"]), last_tested_at=row["last_tested_at"],
        last_sent_at=row["last_sent_at"], last_received_at=row["last_received_at"],
        created_at=row["created_at"], updated_at=row["updated_at"],
    )  # fmt: skip


class CatalogKindOut(BaseModel):
    kind: Kind
    label: str
    inbound_modes: list[InboundMode]
    smtp_ports: list[int] | None = None
    regions: list[str] | None = None
    receiving_regions: list[str] | None = None
    data_centres: list[str] | None = None
    note: str


class TestOut(BaseModel):
    ok: bool
    code: str | None
    message: str | None
    provider: ProviderOut


class AddressProviderIn(Body):
    provider_id: UUID | None = Field(
        description="null: the workspace's default provider (else the server's own sender)."
    )


def _modes(kind: rules.Kind) -> list[Any]:
    return sorted(m.value for m in rules.INBOUND_MODES[kind])


@router.get(
    "/email-providers/catalog",
    response_model=list[CatalogKindOut],
    summary="The kinds of email provider this server offers (Admin)",
)
async def catalog() -> list[CatalogKindOut]:
    return [
        CatalogKindOut(
            kind="ses", label="Amazon SES",
            inbound_modes=_modes(rules.Kind.ses),
            regions=sorted(rules.SES_REGIONS),
            receiving_regions=sorted(rules.SES_RECEIVING_REGIONS),
            note="Verify each sender domain in SES first. Prefer an IAM role (CeDesk gives "
            "the external id) over access keys. A new SES account is in the sandbox: it can "
            "only send to verified addresses until AWS gives production access.",
        ),
        CatalogKindOut(
            kind="smtp", label="Other SMTP server",
            inbound_modes=_modes(rules.Kind.smtp),
            smtp_ports=sorted(rules.SMTP_PORTS),
            note="Gmail and Google Workspace: smtp.gmail.com, port 465 or 587, an app password "
            "(needs 2-Step Verification). Microsoft 365 doesn't take passwords: use "
            "\"Connect Microsoft 365\" on the address instead.",
        ),
        CatalogKindOut(
            kind="zoho", label="Zoho Mail",
            inbound_modes=_modes(rules.Kind.zoho), smtp_ports=[465, 587],
            data_centres=list(rules.ZOHO_DATA_CENTRES),
            note="Personal or free accounts use smtp.zoho.*, paid organization accounts "
            "smtppro.zoho.*; another data centre: type the name from Zoho > Settings > Mail "
            "Accounts. With two-factor sign-in, use an app-specific password. Reading the "
            "mailbox needs IMAP turned on (not on Zoho's free plan). " + rules.ZOHO_FROM
            + " Zoho Mail isn't for bulk email: campaigns can't use it.",
        ),
        CatalogKindOut(
            kind="sendgrid", label="SendGrid",
            inbound_modes=_modes(rules.Kind.sendgrid), smtp_ports=[465, 587, 2525],
            note="An API key with Mail Send access. Authenticate your domain in SendGrid "
            "first. Email in: Inbound Parse on a subdomain's MX, with \"POST the raw, full "
            "MIME message\" and a signing security policy. Delivery events: the signed Event "
            "Webhook. Turn off click and open tracking: it rewrites the email.",
        ),
        CatalogKindOut(
            kind="mailgun", label="Mailgun",
            inbound_modes=_modes(rules.Kind.mailgun), regions=["us", "eu"],
            note="An API key, or the domain's sending key. Verify the domain's DNS in Mailgun "
            "first (a sandbox domain only sends to authorized recipients). Email in: a Route "
            "that forwards to the provider's `mime` address. Email in and delivery events "
            "are checked with the HTTP webhook signing key. Turn off click and open tracking.",
        ),
        CatalogKindOut(
            kind="postmark", label="Postmark",
            inbound_modes=_modes(rules.Kind.postmark), smtp_ports=[587, 2525],
            note="The Server API token (not the account token), and the message stream "
            "(outbound). CeDesk keeps its own Message-ID. At most 10 MB per email; some file "
            "types are refused. A new account sends only to its own domain until Postmark "
            "approves it. Email in (Pro or Platform plan): the inbound webhook with \"Include "
            "raw email content\" on. Postmark doesn't sign webhooks: choose a password and "
            "put it in both addresses (https://postmark:PASSWORD@...).",
        ),
    ]  # fmt: skip


@router.get("/email-providers", response_model=list[ProviderOut],
            summary="The workspace's email providers, the default first (Admin)")  # fmt: skip
async def list_providers(
    caller: CallerDep, sm: SessionmakerDep, settings: SettingsDep
) -> list[ProviderOut]:
    return [_out(r, settings) for r in await service.list_providers(sm, caller)]


@router.post(
    "/email-providers",
    response_model=ProviderOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add an email provider (Admin)",
    description="Checks what was entered, connects to nothing. Test it next. 409: 10 already.",
)
async def create_provider(
    body: ProviderIn, caller: CallerDep, sm: SessionmakerDep, settings: SettingsDep,
    sealer: SealerDep,
) -> ProviderOut:  # fmt: skip
    row = await service.create_provider(
        sm, caller, sealer, _options(settings), kind=body.kind, name=body.name,
        config=body.config, secret=body.secret, inbound_mode=body.inbound_mode,
        inbound_config=body.inbound_config, inbound_secret=body.inbound_secret,
        is_default=body.is_default,
    )  # fmt: skip
    return _out(row, settings)


@router.get("/email-providers/{provider_id}", response_model=ProviderOut,
            summary="One email provider (Admin)")  # fmt: skip
async def get_provider(
    provider_id: UUID, caller: CallerDep, sm: SessionmakerDep, settings: SettingsDep
) -> ProviderOut:
    return _out(await service.get_provider(sm, caller, provider_id), settings)


@router.patch(
    "/email-providers/{provider_id}",
    response_model=ProviderOut,
    summary="Change an email provider (Admin)",
    description="A change to how it connects (or a new secret) makes it `unverified` again.",
)
async def change_provider(
    provider_id: UUID, body: ProviderPatch, caller: CallerDep, sm: SessionmakerDep,
    settings: SettingsDep, sealer: SealerDep,
) -> ProviderOut:  # fmt: skip
    row = await service.update_provider(
        sm, caller, sealer, _options(settings), provider_id, name=body.name,
        config=body.config, secret=body.secret, inbound_mode=body.inbound_mode,
        inbound_config=body.inbound_config, inbound_secret=body.inbound_secret,
        is_default=body.is_default, enabled=body.enabled, move_to_server=body.move_to_server,
    )  # fmt: skip
    return _out(row, settings)


@router.delete(
    "/email-providers/{provider_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an email provider (Admin)",
    description="409 while support addresses chose it or emails wait to go through it, and "
    "for the default while addresses send through it unless `move_to_server=true`.",
)
async def delete_provider(
    provider_id: UUID, caller: CallerDep, sm: SessionmakerDep, move_to_server: bool = False
) -> None:
    await service.delete_provider(sm, caller, provider_id, move_to_server=move_to_server)


@router.post(
    "/email-providers/{provider_id}/test",
    response_model=TestOut,
    summary="Test an email provider's connection (Admin)",
    description="SMTP: connects, starts TLS and signs in (and IMAP, if set). SES: reads the "
    "account (sandbox, quota, paused) and each sender domain's verification and DKIM. Sends "
    "nothing: to send a real email, use the support address's test email.",
)
async def test_provider(
    provider_id: UUID, caller: CallerDep, sm: SessionmakerDep, settings: SettingsDep,
    sealer: SealerDep,
) -> TestOut:  # fmt: skip
    found = await service.test_provider(sm, caller, sealer, _options(settings), provider_id)
    return TestOut(ok=found.ok, code=found.code,
                   message=None if found.code is None else rules.message(found.code),
                   provider=_out(found.row, settings))  # fmt: skip


@router.put(
    "/email-addresses/{address_id}/provider",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Choose the email provider a support address sends through (Admin)",
    description="409: the address is connected to Microsoft 365.",
)
async def set_address_provider(
    address_id: UUID, body: AddressProviderIn, caller: CallerDep, sm: SessionmakerDep
) -> None:
    await service.set_address_provider(sm, caller, address_id, body.provider_id)


# Amazon SNS (no sign-in)


async def _get(url: str) -> bytes:
    """A GET to SNS itself (its certificate, a subscription link): https, public only."""
    async with httpx.AsyncClient(transport=egress.PinnedTransport(), timeout=10) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.content[:65536]


def get_inbound(request: Request) -> service.Inbound:
    """Kept on the app (certificates are cached); tests put their own there."""
    found: service.Inbound | None = getattr(request.app.state, "email_provider_inbound", None)
    if found is None:
        settings: Settings = request.app.state.settings
        sealer: Sealer = get_sealer(request)
        found = service.Inbound(
            sealer=sealer, verifier=sns.Verifier(_get), get=_get,
            store=request.app.state.store, file_max_bytes=settings.attachment_max_bytes,
            max_email_bytes=settings.inbound_email_max_bytes,
            # Its own key, derived from the server's (never the secret key itself).
            hash_key=hashlib.sha256(
                b"cedesk:email_event_recipient:" + settings.secret_key.get_secret_value().encode()
            ).digest(),
        )  # fmt: skip
        request.app.state.email_provider_inbound = found
    return found


HOOK_REFUSALS = 30  # refused webhooks per address (and provider) in the window
HOOK_REFUSAL_WINDOW = 600


def _keys(request: Request, provider_id: UUID) -> tuple[str, str]:
    ip = request.client.host if request.client else "unknown"
    return ip, f"{ip}:{provider_id}"


async def _guard(request: Request, sm: SessionmakerDep, provider_id: UUID) -> None:
    """Before the body is read: too many refused posts from this address (429, which the
    providers retry), or no such provider (404)."""
    limiter = request.app.state.hook_refusals
    for key in _keys(request, provider_id):
        wait = limiter.waiting(key)
        if wait is not None:
            raise TooManyAttempts(f"Too many refused requests. Try again in {wait} seconds.",
                                  wait)  # fmt: skip
    if not await service.hook_known(sm, provider_id):
        limiter.hit(_keys(request, provider_id)[0])
        raise NotFound("Not found.")


def _count_refusal(request: Request, provider_id: UUID, exc: service.WebhookRefused) -> None:
    ip, pair = _keys(request, provider_id)
    request.app.state.hook_refusals.hit(ip if exc.unknown else pair)


async def _body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise TooLarge("Too large.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise TooLarge("Too large.")
    return bytes(body)


def _refused(exc: service.WebhookRefused) -> Exception:
    if exc.unknown:
        return NotFound("Not found.")
    if exc.password:
        return NotSignedIn("Wrong webhook password.")
    return Forbidden("Not signed by the provider with the key set on this provider.")


class SnsOut(BaseModel):
    outcome: str


@hooks.post(
    "/inbound/providers/{provider_id}/sns",
    response_model=SnsOut,
    summary="Amazon SNS delivers an SES email or delivery event (signed by SNS)",
    description="403: not signed by SNS, or not from a topic set on this provider. 404: no "
    "such provider. A provider that is turned off still receives (off stops sending only).",
)
async def sns_message(
    provider_id: UUID, request: Request, sm: SessionmakerDep,
    inbound: Annotated[service.Inbound, Depends(get_inbound)],
) -> SnsOut:  # fmt: skip
    await _guard(request, sm, provider_id)
    body = await _body(request, SNS_MAX_BYTES)
    try:
        found = await service.handle_sns(sm, provider_id, body, inbound)
    except sns.Rejected as exc:
        _count_refusal(request, provider_id, service.WebhookRefused("not SNS"))
        raise Forbidden("Not a message from Amazon SNS for this provider.") from exc
    except service.WebhookRefused as exc:
        _count_refusal(request, provider_id, exc)
        if exc.unknown:
            raise NotFound("Not found.") from exc
        raise Forbidden("Not a message from Amazon SNS for this provider.") from exc
    return SnsOut(outcome=found.kind)


class HookOut(BaseModel):
    outcome: str = Field(description="What became of the email (created, added, duplicate, "
                         "...), or `events` for delivery events.")  # fmt: skip
    events: int = Field(default=0, description="Delivery events that were new.")


@hooks.post(
    "/inbound/providers/{provider_id}/mime",
    response_model=HookOut,
    summary="SendGrid Inbound Parse, a Mailgun Route or Postmark delivers one email",
    description='The raw email: SendGrid\'s `email` field ("POST the raw, full MIME message", '
    "signed by its security policy), or Mailgun's `body-mime` (a Route URL ending in mime, "
    "signed with the webhook signing key). Answers 200 for every email it handled or chose "
    "to drop (`too_large`: larger than the server takes, noted in the audit log), so the "
    "provider doesn't retry it. 403: not signed with this provider's key. 404: no such "
    "provider, or email in isn't by webhook. 401 (Postmark): wrong password. A provider that "
    "is turned off still receives (off stops sending only).",
)
async def provider_email(
    provider_id: UUID, request: Request, sm: SessionmakerDep, settings: SettingsDep,
    inbound: Annotated[service.Inbound, Depends(get_inbound)],
) -> HookOut:  # fmt: skip
    await _guard(request, sm, provider_id)
    # Mailgun's form is urlencoded: an email can take up to 3 times its size there.
    body = await _body(request, settings.inbound_email_max_bytes * 3 + 1024 * 1024)
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        found = await service.handle_email_hook(
            sm, provider_id, body, request.headers.get("content-type", ""), headers, inbound
        )
    except service.WebhookRefused as exc:
        _count_refusal(request, provider_id, exc)
        raise _refused(exc) from exc
    return HookOut(outcome=found)


@hooks.post(
    "/inbound/providers/{provider_id}/events",
    response_model=HookOut,
    summary="SendGrid, Mailgun or Postmark delivers delivery events",
    description="Each event is recorded once (its id), so a retry changes nothing. A hard "
    "bounce of a reply, or one the provider dropped, is noted on its ticket. 403: not signed "
    "with this provider's key. 401 (Postmark): wrong password. 404: no such provider, or no "
    "key for events set.",
)
async def provider_events(
    provider_id: UUID, request: Request, sm: SessionmakerDep,
    inbound: Annotated[service.Inbound, Depends(get_inbound)],
) -> HookOut:  # fmt: skip
    await _guard(request, sm, provider_id)
    body = await _body(request, EVENTS_MAX_BYTES)
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        added = await service.handle_events_hook(sm, provider_id, body, headers, inbound)
    except service.WebhookRefused as exc:
        _count_refusal(request, provider_id, exc)
        raise _refused(exc) from exc
    return HookOut(outcome="events", events=added)
