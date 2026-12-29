"""A workspace's own email providers (email provider plan, phases 1 to 4).

- Admins add, change, test and delete providers; one may be the workspace default, and each
  support address may name its own (`set_address_provider`). Secrets are sealed with the
  server's secret key, bound to the workspace, the provider and the field; only their
  last 4 characters are ever shown. Every change is in the audit log (never a secret).
- The worker sends an email queued for a provider through that provider only
  (`ProviderSenders`); it never falls back to another sender.
- Email in: an SES receipt rule (S3 + SNS) posts to `/inbound/providers/{id}/sns`
  (`handle_sns`); SendGrid's Inbound Parse and a Mailgun Route post to
  `/inbound/providers/{id}/mime` (`handle_email_hook`, signed); an SMTP or Zoho mailbox is
  read over IMAP (`poll_mailboxes`). Every way, the email can only land in the provider's own
  workspace.
- Delivery events (SES through SNS; SendGrid's Event Webhook and Mailgun's webhooks at
  `/inbound/providers/{id}/events`, signed): recorded once each; a hard bounce goes to the
  same handling as a bounce email (the reply's ticket hears of it).
"""

import base64
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from cedesk.crypto import CannotOpen, Sealer
from cedesk.db import workspace_session
from cedesk.email_providers import sns, webhooks
from cedesk.email_providers.base import Opened, TestResult
from cedesk.email_providers.imap import Cursor, ImapProvider, MailboxFailed
from cedesk.email_providers.mailgun import MailgunProvider
from cedesk.email_providers.ses import SesProvider
from cedesk.email_providers.smtp import SmtpProvider
from cedesk.helpdesk.domain import bounces as bounce_rules
from cedesk.helpdesk.domain import email_providers as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.email_providers import ConfigError, ErrorCode, InboundMode, Kind
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import email as email_repo
from cedesk.helpdesk.repo import email_providers as repo
from cedesk.helpdesk.repo.email_providers import Row
from cedesk.helpdesk.service import audit, reply_bounces
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.email_in import receive
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.members import require
from cedesk.mail import Mailer, SendError
from cedesk.storage import ObjectStore

logger = logging.getLogger("cedesk.email_providers")

NOT_FOUND = "Email provider not found."


def _leaving_default(count: int) -> str:
    return (f"{count} support addresses send through this provider as the default. Make "
            "another provider the default, or confirm they go back to the server's own "
            "sender (move_to_server).")  # fmt: skip


TEST_WAIT = timedelta(seconds=10)
IMAP_LEASE_SECONDS = 300
IMAP_MAX_WAIT_SECONDS = 3600


@dataclass(frozen=True)
class Options:
    """What the server allows. `allow_private`: a developer's machine only (settings)."""

    allow_private: bool = False


# Secrets


def _bound(workspace_id: UUID, provider_id: UUID, what: str) -> str:
    return f"{workspace_id}:email_provider:{provider_id}:{what}"


def _seal(sealer: Sealer, ws: UUID, pid: UUID, what: str, value: str | None) -> bytes | None:
    return None if not value else sealer.seal(value, bound_to=_bound(ws, pid, what))


def opened(sealer: Sealer, row: Mapping[Any, Any]) -> Opened:
    """The row with its secrets opened (raises `CannotOpen` when the server's secret key
    changed since they were saved)."""
    ws, pid = UUID(str(row["workspace_id"])), UUID(str(row["id"]))
    kind = str(row["kind"])

    def open_(column: str, what: str) -> str | None:
        sealed = row[column]
        return (
            None if sealed is None else sealer.open(bytes(sealed), bound_to=_bound(ws, pid, what))
        )

    secret = open_("secret_sealed", "secret")
    inbound_secret = open_("inbound_secret_sealed", "inbound_secret")
    if kind == Kind.zoho and row["inbound_mode"] == InboundMode.imap:
        inbound_secret = secret  # Zoho: one password for SMTP and IMAP
    return Opened(
        id=pid, workspace_id=ws, kind=kind, config=dict(row["config"] or {}), secret=secret,
        inbound_config=dict(row["inbound_config"] or {}), inbound_secret=inbound_secret,
        capabilities=dict(row["capabilities"] or {}),
    )  # fmt: skip


def adapter(o: Opened, options: Options) -> SmtpProvider | SesProvider | MailgunProvider:
    if o.kind in (Kind.smtp, Kind.zoho, Kind.sendgrid, Kind.postmark):
        # Zoho and SendGrid hosts are fixed (or Zoho's own): never a private address.
        private = options.allow_private and o.kind == Kind.smtp
        return SmtpProvider(o, allow_private=private)
    if o.kind == Kind.ses:
        return SesProvider(o)
    if o.kind == Kind.mailgun:
        return MailgunProvider(o)
    raise SendError(ErrorCode.config_invalid.value, permanent=True, code=ErrorCode.config_invalid)


# What an Admin enters, checked


@dataclass(frozen=True)
class Checked:
    config: dict[str, Any]
    inbound_mode: InboundMode
    inbound_config: dict[str, Any]
    needs_secret: bool
    needs_inbound_secret: bool
    keeps_inbound_secret: bool  # may have one (Mailgun's signing key: events need it too)
    inbound_secret_label: str = "mailbox password"  # noqa: S105 (words for a message)


def _check(
    kind: Kind,
    config: Mapping[str, Any],
    inbound_mode: str,
    inbound_config: Mapping[str, Any],
    *,
    external_id: str,
    options: Options,
) -> Checked:
    try:
        mode = InboundMode(inbound_mode)
    except ValueError:
        raise Invalid("Email in is forward, imap, webhook or none.") from None
    if mode not in rules.INBOUND_MODES[kind]:
        raise Invalid(f"A {kind.value} provider can't take email in by {mode.value}.")
    imap = mode is InboundMode.imap
    try:
        if kind is Kind.smtp:
            checked = rules.smtp_config(config, dev=options.allow_private)
            inbound = rules.imap_config(inbound_config, dev=options.allow_private) \
                if imap else {}  # fmt: skip
        elif kind is Kind.ses:
            checked = rules.ses_config(config, external_id=external_id)
            inbound = rules.ses_inbound_config(inbound_config, checked.config["region"])
            if mode is InboundMode.webhook and not inbound["topic_arn"]:
                raise ConfigError("Enter the SNS topic your SES receipt rule notifies.")
        elif kind is Kind.zoho:
            checked = rules.zoho_config(config)
            inbound = rules.zoho_imap(checked.config) if imap else {}
            # The same password reads the mailbox: no second one.
            return Checked(checked.config, mode, inbound, True, False, False)
        elif kind is Kind.sendgrid:
            checked = rules.sendgrid_config(config)
            inbound = rules.sendgrid_inbound_config(inbound_config)
            for key, what in (("parse_key", "Inbound Parse"), ("events_key", "Event Webhook")):
                if inbound[key]:
                    try:
                        webhooks.ecdsa_key(inbound[key])
                    except ValueError:
                        raise ConfigError(f"The {what} key isn't a verification key: paste it "
                                          "exactly as SendGrid shows it.") from None  # fmt: skip
            if mode is InboundMode.webhook and not inbound["parse_key"]:
                raise ConfigError("Turn on signing for Inbound Parse (a security policy) and "
                                  "enter its verification key: CeDesk takes no unsigned "
                                  "email.")  # fmt: skip
        elif kind is Kind.mailgun:
            checked = rules.mailgun_config(config)
            webhook = mode is InboundMode.webhook
            return Checked(checked.config, mode, {}, True, webhook, True,
                           "HTTP webhook signing key")  # fmt: skip
        else:
            checked = rules.postmark_config(config)
            webhook = mode is InboundMode.webhook
            return Checked(checked.config, mode, {}, True, webhook, True,
                           "webhook password")  # fmt: skip
    except ConfigError as exc:
        raise Invalid(str(exc)) from exc
    return Checked(checked.config, mode, inbound, checked.needs_secret, imap, imap)


def _kind_secret(kind: Kind, secret: str | None, inbound_secret: str | None = None) -> None:
    try:
        if secret is not None and kind is Kind.sendgrid:
            rules.sendgrid_key(secret)
        if secret is not None and kind is Kind.postmark:
            rules.postmark_token(secret)
        if inbound_secret is not None and kind is Kind.postmark:
            rules.webhook_password(inbound_secret)
    except ConfigError as exc:
        raise Invalid(str(exc)) from exc


def _kind(raw: str) -> Kind:
    if raw not in rules.AVAILABLE:
        raise Invalid("Pick ses, smtp, zoho, sendgrid or mailgun.")
    return Kind(raw)


def _name(raw: str) -> str:
    value = raw.strip()
    if not 1 <= len(value) <= rules.NAME_MAX:
        raise Invalid(f"Give it a name of up to {rules.NAME_MAX} characters.")
    return value


def _secret(raw: str | None) -> str | None:
    if raw is None:
        return None
    if len(raw) > 4096 or any(c in raw for c in "\r\n\x00"):
        raise Invalid("The password or key is too long or has line breaks.")
    return raw


# Admins: the providers


async def list_providers(sm: Sessionmaker, caller: Caller) -> Sequence[Row]:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.list_providers(s)


async def get_provider(sm: Sessionmaker, caller: Caller, provider_id: UUID) -> Row:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get_provider(s, provider_id)
    if row is None:
        raise NotFound(NOT_FOUND)
    return row


async def create_provider(
    sm: Sessionmaker,
    caller: Caller,
    sealer: Sealer,
    options: Options,
    *,
    kind: str,
    name: str,
    config: Mapping[str, Any],
    secret: str | None,
    inbound_mode: str,
    inbound_config: Mapping[str, Any],
    inbound_secret: str | None,
    is_default: bool,
) -> Row:
    require(caller, Action.settings)
    k = _kind(kind)
    checked = _check(k, config, inbound_mode, inbound_config,
                     external_id=rules.new_external_id(), options=options)  # fmt: skip
    secret, inbound_secret = _secret(secret), _secret(inbound_secret)
    if checked.needs_secret and not secret:
        raise Invalid("Enter the password or secret key.")
    _kind_secret(k, secret, inbound_secret)
    if checked.needs_inbound_secret and not inbound_secret:
        raise Invalid(f"Enter the {checked.inbound_secret_label}.")
    if not checked.keeps_inbound_secret:
        inbound_secret = None
    ws, pid = caller.workspace_id, uuid.uuid4()
    async with workspace_session(sm, ws) as s:
        if await repo.count_providers(s) >= rules.MAX_PROVIDERS:
            raise Conflict(f"A workspace can have up to {rules.MAX_PROVIDERS} email providers.")
        await repo.insert_provider(
            s, ws, provider_id=pid, kind=k.value, name=_name(name), config=checked.config,
            secret_sealed=_seal(sealer, ws, pid, "secret",
                                secret if checked.needs_secret else None),
            secret_hint=rules.hint(secret) if secret and checked.needs_secret else None,
            inbound_mode=checked.inbound_mode.value, inbound_config=checked.inbound_config,
            inbound_secret_sealed=_seal(sealer, ws, pid, "inbound_secret", inbound_secret),
            inbound_secret_hint=rules.hint(inbound_secret) if inbound_secret else None,
            inbound_token_hash=None, created_by=caller.member_id,
        )  # fmt: skip
        if is_default:
            await repo.clear_default(s)
            await repo.make_default(s, pid)
        await audit.record(s, caller, Area.email, "provider_added", f"Email provider {name}",
                           target_id=pid,
                           detail={"kind": k.value, "default": is_default,
                                   "inbound": checked.inbound_mode.value})  # fmt: skip
        row = await repo.get_provider(s, pid)
    assert row is not None
    return row


async def update_provider(
    sm: Sessionmaker,
    caller: Caller,
    sealer: Sealer,
    options: Options,
    provider_id: UUID,
    *,
    name: str | None = None,
    config: Mapping[str, Any] | None = None,
    secret: str | None = None,
    inbound_mode: str | None = None,
    inbound_config: Mapping[str, Any] | None = None,
    inbound_secret: str | None = None,
    is_default: bool | None = None,
    enabled: bool | None = None,
    move_to_server: bool = False,
) -> Row:
    """Fields left out stay; a secret left out is kept. A change to how it connects puts
    it back to `unverified` until it is tested (or sends) again. Turning off or un-defaulting
    the default, while addresses depend on it, needs `move_to_server` (never silent)."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await repo.get_provider(s, provider_id, lock=True)
        if row is None:
            raise NotFound(NOT_FOUND)
        k = Kind(str(row["kind"]))
        values: dict[str, Any] = {}
        changed: list[str] = []
        if name is not None and _name(name) != row["name"]:
            values["name"] = _name(name)
            changed.append("name")
        connection = config is not None or inbound_mode is not None or inbound_config is not None
        if connection:
            old_config = dict(row["config"] or {})
            mode = inbound_mode or str(row["inbound_mode"])
            # Same way in: what was sent changes what was there; a new way: only what was sent.
            old_inbound = dict(row["inbound_config"] or {}) if mode == row["inbound_mode"] else {}
            merged = rules.zoho_changed(old_config, config or {}) if k is Kind.zoho \
                else {**old_config, **(config or {})}  # fmt: skip
            checked = _check(
                k, merged, mode,
                {**old_inbound, **(inbound_config or {})},
                external_id=str(old_config.get("external_id") or rules.new_external_id()),
                options=options,
            )  # fmt: skip
            values |= {"config": checked.config, "inbound_mode": checked.inbound_mode.value,
                       "inbound_config": checked.inbound_config}  # fmt: skip
            changed.append("connection")
            if not checked.needs_secret:
                values |= {"secret_sealed": None, "secret_hint": None}
            elif secret is None and row["secret_sealed"] is None:
                raise Invalid("Enter the password or secret key.")
            if not checked.keeps_inbound_secret:
                values |= {"inbound_secret_sealed": None, "inbound_secret_hint": None}
            elif (checked.needs_inbound_secret and inbound_secret is None
                  and row["inbound_secret_sealed"] is None):  # fmt: skip
                raise Invalid(f"Enter the {checked.inbound_secret_label}.")
            if checked.inbound_mode is not InboundMode.imap:
                values |= {"imap_uidvalidity": None, "imap_last_uid": None}
        if secret is not None:
            _kind_secret(k, secret)
            values |= {"secret_sealed": _seal(sealer, ws, provider_id, "secret", _secret(secret)),
                       "secret_hint": rules.hint(secret)}  # fmt: skip
            changed.append("secret")
        if inbound_secret is not None:
            _kind_secret(k, None, inbound_secret)
            values |= {
                "inbound_secret_sealed": _seal(sealer, ws, provider_id, "inbound_secret",
                                               _secret(inbound_secret)),
                "inbound_secret_hint": rules.hint(inbound_secret),
            }  # fmt: skip
            changed.append("inbound_secret")
        if "connection" in changed or "secret" in changed or "inbound_secret" in changed:
            values |= {"status": rules.Status.unverified.value, "status_code": None,
                       "status_detail": None}  # fmt: skip
        leaving = row["is_default"] and (enabled is False or is_default is False)
        moved = 0
        if leaving:
            moved = await repo.on_default(s)
            if moved and not move_to_server:
                raise Conflict(_leaving_default(moved))
        if enabled is not None and enabled != row["enabled"]:
            values["enabled"] = enabled
            changed.append("enabled")
            if not enabled and row["is_default"]:
                await repo.clear_default(s)  # a turned-off provider is nobody's default
        await repo.update_provider(s, provider_id, values)
        if is_default is True and not row["is_default"]:
            if enabled is False or (enabled is None and not row["enabled"]):
                raise Invalid("Turn the provider on before making it the default.")
            await repo.clear_default(s)
            await repo.make_default(s, provider_id)
            changed.append("default")
        elif is_default is False and row["is_default"]:
            await repo.clear_default(s)
            changed.append("default")
        if changed:
            detail: dict[str, Any] = {"changed": changed}
            if leaving and moved:
                detail["addresses_to_server_sender"] = moved
            await audit.record(s, caller, Area.email, "provider_changed",
                               f"Email provider {values.get('name', row['name'])}",
                               target_id=provider_id, detail=detail)  # fmt: skip
        found = await repo.get_provider(s, provider_id)
    assert found is not None
    return found


async def delete_provider(
    sm: Sessionmaker, caller: Caller, provider_id: UUID, *, move_to_server: bool = False
) -> None:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get_provider(s, provider_id, lock=True)
        if row is None:
            raise NotFound(NOT_FOUND)
        if int(row["address_count"]):
            raise Conflict("Support addresses send through this provider: move them first.")
        moved = await repo.on_default(s) if row["is_default"] else 0
        if moved and not move_to_server:
            raise Conflict(_leaving_default(moved))
        waiting = await repo.waiting_emails(s, provider_id)
        if waiting:
            raise Conflict(f"{waiting} emails are waiting to be sent through this provider: "
                           "let them send or fail first.")  # fmt: skip
        await repo.delete_provider(s, provider_id)
        await audit.record(s, caller, Area.email, "provider_deleted",
                           f"Email provider {row['name']}", target_id=provider_id,
                           detail={"kind": row["kind"],
                                   "addresses_to_server_sender": moved})  # fmt: skip


async def set_address_provider(
    sm: Sessionmaker, caller: Caller, address_id: UUID, provider_id: UUID | None
) -> None:
    """The provider a support address sends through; None: the workspace default (if any,
    else the server's own sender). Not for a Microsoft 365 address (it sends through
    Microsoft)."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        address = await email_repo.get_address(s, address_id)
        if address is None:
            raise NotFound("Email address not found.")
        if address["microsoft_status"] is not None:
            raise Conflict("This address sends through Microsoft 365: disconnect it first.")
        name = None
        if provider_id is not None:
            provider = await repo.get_provider(s, provider_id)
            if provider is None:
                raise NotFound(NOT_FOUND)
            if not provider["enabled"]:
                raise Invalid("Turn the provider on first.")
            name = str(provider["name"])
        await repo.set_address_provider(s, address_id, provider_id)
        await audit.record(s, caller, Area.email, "address_provider_set",
                           f"Email address {address['address']}", target_id=address_id,
                           detail={"provider": name})  # fmt: skip


@dataclass(frozen=True)
class Tested:
    ok: bool
    code: str | None
    row: Row


TestFn = Callable[[Opened, tuple[str, ...]], Awaitable[TestResult]]


async def _test(o: Opened, domains: tuple[str, ...], options: Options) -> TestResult:
    if o.kind == Kind.ses:
        return await SesProvider(o).test(domains)
    if o.kind == Kind.mailgun:
        return await MailgunProvider(o).test()
    private = options.allow_private and o.kind == Kind.smtp
    result = await SmtpProvider(o, allow_private=private).test()
    if result.ok and o.inbound_config and o.inbound_secret is not None:
        inbound = await ImapProvider(o, allow_private=private).test()
        if not inbound.ok:
            return TestResult(ok=False, code=inbound.code, capabilities={"imap": False})
        return TestResult(ok=True, capabilities={"imap": True})
    return result


async def test_provider(
    sm: Sessionmaker,
    caller: Caller,
    sealer: Sealer,
    options: Options,
    provider_id: UUID,
    *,
    tester: TestFn | None = None,
) -> Tested:
    """Connects and signs in (SMTP, IMAP), or reads the SES account (sandbox, quota,
    paused) and the sender domains' verification, or the Mailgun domain; sends nothing. The
    result becomes the provider's status. Zoho: support addresses other than the mailbox are
    listed, as they must be its aliases (Zoho refuses any other From)."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.get_provider(s, provider_id)
        if row is None:
            raise NotFound(NOT_FOUND)
        last = row["last_tested_at"]
        if last is not None and datetime.now(UTC) - last < TEST_WAIT:
            raise Conflict("It was tested a moment ago. Wait a few seconds.")
        senders = await repo.sender_addresses(s, provider_id, bool(row["is_default"]))
        domains = tuple(sorted({a.split("@", 1)[1] for a in senders}))
    try:
        o = opened(sealer, row)
    except CannotOpen:
        result = TestResult(ok=False, code=ErrorCode.cannot_open_secret)
    else:
        result = await (tester(o, domains) if tester else _test(o, domains, options))
    capabilities = dict(result.capabilities)
    if row["kind"] == Kind.zoho:
        mailbox = str((row["config"] or {}).get("mailbox") or "")
        capabilities["aliases_needed"] = [a for a in senders if a != mailbox][:20]
    code = None if result.ok else (result.code or ErrorCode.config_invalid).value
    status = rules.Status.active if result.ok else rules.Status.error
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.set_status(s, provider_id, status.value, code=code,
                              detail=None if code is None else rules.message(code), tested=True,
                              capabilities=capabilities)  # fmt: skip
        await audit.record(s, caller, Area.email, "provider_tested",
                           f"Email provider {row['name']}", target_id=provider_id,
                           detail={"ok": result.ok, "code": code})  # fmt: skip
        found = await repo.get_provider(s, provider_id)
    assert found is not None
    return Tested(result.ok, code, found)


# The worker: sending


Build = Callable[[Opened], Mailer]


PAUSE_SECONDS = 60
MAX_PAUSE_SECONDS = 3600
# "Too many" (per second) or "quota used up" (SES, per day): every email would be refused
# the same way, so the provider waits rather than trying each one.
PAUSES_PROVIDER = frozenset({ErrorCode.rate_limited, ErrorCode.quota_exceeded})


class ProviderSenders:
    """The senders for providers, kept while their row is unchanged (`updated_at`), so an
    SES role is assumed once per 15 minutes rather than per email. `build` is replaced in
    tests."""

    def __init__(self, sm: Sessionmaker, sealer: Sealer, options: Options,
                 build: Build | None = None) -> None:  # fmt: skip
        self._sm, self._sealer, self._options = sm, sealer, options
        self._build: Build = build or (lambda o: adapter(o, options))
        self._cache: dict[UUID, tuple[datetime, Mailer]] = {}
        # A provider that said "too many" waits until then: the rest of its emails are not
        # tried in the meantime (each would only be refused again).
        self._paused: dict[UUID, float] = {}
        self._paused_for: dict[UUID, ErrorCode] = {}
        self._clock = time.monotonic

    async def sender(self, workspace_id: UUID, provider_id: UUID | None) -> Mailer:
        """Raises `SendError` (with a code) when the provider can't be used now."""
        if provider_id is None:  # deleted while this email had already failed
            raise SendError("The email provider was deleted.", permanent=True,
                            code=ErrorCode.config_invalid)  # fmt: skip
        wait = self._paused.get(provider_id, 0.0) - self._clock()
        if wait > 0:
            code = self._paused_for.get(provider_id, ErrorCode.rate_limited)
            raise SendError(code.value, code=code, retry_after=int(wait) + 1)
        async with workspace_session(self._sm, workspace_id) as s:
            row = await repo.get_provider(s, provider_id)
        if row is None:
            raise SendError("The email provider was deleted.", permanent=True,
                            code=ErrorCode.config_invalid)  # fmt: skip
        if not row["enabled"]:
            raise SendError(ErrorCode.provider_disabled.value, code=ErrorCode.provider_disabled)
        cached = self._cache.get(provider_id)
        if cached is not None and cached[0] == row["updated_at"]:
            return cached[1]
        try:
            o = opened(self._sealer, row)
        except CannotOpen as exc:
            raise SendError(ErrorCode.cannot_open_secret.value, permanent=True,
                            code=ErrorCode.cannot_open_secret) from exc  # fmt: skip
        mailer = self._build(o)
        self._cache[provider_id] = (row["updated_at"], mailer)
        return mailer

    async def sent(self, workspace_id: UUID, provider_id: UUID) -> None:
        async with workspace_session(self._sm, workspace_id) as s:
            await repo.mark_sent_ok(s, provider_id)

    async def failed(
        self, workspace_id: UUID, provider_id: UUID | None, code: str | None,
        retry_after: int | None = None,
    ) -> None:  # fmt: skip
        """A send failed. "Too many" or "quota used up": the provider waits (its own time,
        else a minute; at most an hour). In a way only the Admin can fix: the provider
        shows it."""
        if provider_id is not None and code in PAUSES_PROVIDER:
            until = self._clock() + min(retry_after or PAUSE_SECONDS, MAX_PAUSE_SECONDS)
            if until > self._paused.get(provider_id, 0.0):
                self._paused[provider_id] = until
                self._paused_for[provider_id] = ErrorCode(code)
            return
        if provider_id is None or code is None or code not in rules.BREAKS_PROVIDER_ON_SEND:
            return
        async with workspace_session(self._sm, workspace_id) as s:
            await repo.set_status(s, provider_id, rules.Status.error.value, code=code,
                                  detail=rules.message(code))  # fmt: skip


# Email in and delivery events through Amazon SNS (no sign-in)


class Getter(Protocol):
    async def __call__(self, url: str) -> bytes: ...


class WebhookRefused(Exception):
    """Not a message for this provider (wrong topic, bad signature, unknown provider):
    the route answers 403 or 404 and keeps nothing. `password`: Postmark's wrong password,
    answered 401 (Postmark stops retrying on 403, and the email would be lost)."""

    def __init__(self, reason: str, *, unknown: bool = False, password: bool = False) -> None:
        super().__init__(reason)
        self.unknown, self.password = unknown, password


@dataclass
class SnsOutcome:
    kind: str  # subscribed, unsubscribed, email, events, ignored
    received: Any = None
    events: int = 0


@dataclass
class Inbound:
    """What the SNS route needs besides the database."""

    sealer: Sealer
    verifier: sns.Verifier
    get: Getter
    store: ObjectStore | None
    file_max_bytes: int
    max_email_bytes: int
    hash_key: bytes = b""  # keys the recipient hash of delivery events (the server's key)
    ses_factory: Callable[[Opened], SesProvider] = field(default=SesProvider)


async def handle_sns(
    sm: Sessionmaker, provider_id: UUID, body: bytes, inbound: Inbound
) -> SnsOutcome:
    message = sns.parse(body)
    async with sm() as s, s.begin():
        workspace_id = await repo.workspace_of(s, provider_id)
    if workspace_id is None:
        raise WebhookRefused("unknown provider", unknown=True)
    async with workspace_session(sm, workspace_id) as s:
        row = await repo.get_provider(s, provider_id)
    # Turned off stops sending only: email and events still come in (refusing them would
    # make SNS give up, and the email would be lost). Delete it to stop everything.
    if row is None or row["kind"] != Kind.ses:
        raise WebhookRefused("unknown provider", unknown=True)
    in_cfg = dict(row["inbound_config"] or {})
    email_topic = in_cfg.get("topic_arn") if row["inbound_mode"] == InboundMode.webhook else None
    events_topic = in_cfg.get("events_topic_arn")
    topics = {t for t in (email_topic, events_topic) if t}
    try:
        await inbound.verifier.verify(message, topics=topics)
    except sns.Rejected as exc:
        raise WebhookRefused(str(exc)) from exc
    kind = message["Type"]
    if kind == "SubscriptionConfirmation":
        await inbound.get(sns.subscribe_url(message))
        logger.info("sns topic confirmed", extra={"workspace_id": workspace_id,
                                                  "event": "email_provider"})  # fmt: skip
        return SnsOutcome("subscribed")
    if kind == "UnsubscribeConfirmation":
        return SnsOutcome("unsubscribed")
    try:
        inner = json.loads(str(message.get("Message") or ""))
    except ValueError:
        return SnsOutcome("ignored")
    if not isinstance(inner, dict):
        return SnsOutcome("ignored")
    if message["TopicArn"] == email_topic and inner.get("notificationType") == "Received":
        received = await _ses_email(sm, workspace_id, row, inner, inbound)
        return SnsOutcome("email", received=received)
    if message["TopicArn"] == events_topic:
        count = await _ses_events(sm, workspace_id, provider_id, str(message["MessageId"]),
                                  inner, inbound.hash_key)  # fmt: skip
        return SnsOutcome("events", events=count)
    return SnsOutcome("ignored")


async def _ses_email(
    sm: Sessionmaker, workspace_id: UUID, row: Row, note: Mapping[str, Any], inbound: Inbound
) -> Any:
    receipt = note.get("receipt") or {}
    if (receipt.get("virusVerdict") or {}).get("status") == "FAIL":
        logger.warning("email dropped: SES found a virus",
                       extra={"workspace_id": workspace_id, "event": "email_in"})  # fmt: skip
        return None
    action = receipt.get("action") or {}
    raw: bytes | None
    if action.get("type") == "S3":
        try:
            o = opened(inbound.sealer, row)
        except CannotOpen:
            raise WebhookRefused("cannot open secret") from None
        raw = await inbound.ses_factory(o).fetch(
            str(action.get("bucketName") or ""), str(action.get("objectKey") or ""),
            inbound.max_email_bytes,
        )  # fmt: skip
    elif action.get("type") == "SNS" and isinstance(note.get("content"), str):
        content = str(note["content"])
        raw = base64.b64decode(content) if action.get("encoding") == "BASE64" else content.encode()
    else:
        return None
    if raw is None:
        await _too_large(sm, workspace_id, row, None, inbound.max_email_bytes)
        return None
    recipients = [str(r) for r in receipt.get("recipients") or [] if isinstance(r, str)]
    result = await receive(sm, raw, recipients=recipients, store=inbound.store,
                           file_max_bytes=inbound.file_max_bytes,
                           only_workspace=workspace_id)  # fmt: skip
    async with workspace_session(sm, workspace_id) as s:
        await repo.mark_received(s, UUID(str(row["id"])))
    return result


_SES_KINDS = {"Delivery": "delivered", "Complaint": "complained", "Reject": "rejected",
              "DeliveryDelay": "delayed"}  # fmt: skip


def _when(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


NOT_DELIVERED = frozenset({"bounced", "rejected"})


@dataclass(frozen=True)
class Event:
    """One delivery event for one recipient, as the provider names it."""

    event_id: str  # the provider's, unique per provider (with its retries)
    kind: str  # hd_email_event.kind
    address: str
    occurred_at: datetime
    status: str = ""  # SMTP status, for a bounce
    reason: str = ""  # the receiving server's words, for a bounce (untrusted; kept short)


async def _record_events(
    sm: Sessionmaker, workspace_id: UUID, provider_id: UUID, email: Row | None,
    events: Sequence[Event], hash_key: bytes,
) -> int:  # fmt: skip
    """Records each event once. A hard bounce of a reply, or a reply the provider dropped
    or rejected (a suppressed address, say), goes to the bounce handling: the reply is
    marked and its ticket hears of it, as for a bounce email. Never left looking sent."""
    return await _record_groups(sm, workspace_id, provider_id, [(email, events[:50])],
                                hash_key)  # fmt: skip


async def _record_groups(
    sm: Sessionmaker, workspace_id: UUID, provider_id: UUID,
    groups: Sequence[tuple[Row | None, Sequence[Event]]], hash_key: bytes,
) -> int:  # fmt: skip
    """`_record_events` for several emails' events: recorded in one transaction, then each
    email's "not delivered" ones handed to the bounce handling."""
    added = 0
    reports: list[tuple[Row, list[Event]]] = []
    async with workspace_session(sm, workspace_id) as s:
        for email, events in groups:
            hard: list[Event] = []
            for e in events:
                if await repo.add_event(
                    s, workspace_id, provider_id=provider_id, provider_event_id=e.event_id,
                    email_out_id=None if email is None else email["id"], kind=e.kind,
                    recipient_hash=rules.recipient_hash(e.address, hash_key) if e.address
                    else None, occurred_at=e.occurred_at,
                ):  # fmt: skip
                    added += 1
                    if e.kind in NOT_DELIVERED and e.address:
                        hard.append(e)
            if hard and email is not None:
                reports.append((email, hard))
    for email, hard in reports:
        ids = [str(email["header_message_id"] or ""), *email["delivered_message_ids"]]
        report = bounce_rules.Report(
            kind=bounce_rules.Kind.hard, recipients=tuple(e.address.lower() for e in hard),
            message_ids=tuple(i for i in ids if i),
            details=tuple(bounce_rules.Detail(e.address.lower(), e.status,
                                              e.reason[: bounce_rules.REASON_MAX])
                          for e in hard),
        )  # fmt: skip
        await reply_bounces.handle(sm, workspace_id, report)
    return added


async def _ses_events(
    sm: Sessionmaker, workspace_id: UUID, provider_id: UUID, sns_id: str,
    note: Mapping[str, Any], hash_key: bytes,
) -> int:  # fmt: skip
    """One SES event (configuration set "eventType", or identity "notificationType")."""
    what = str(note.get("eventType") or note.get("notificationType") or "")
    mail = note.get("mail") or {}
    ses_id = str(mail.get("messageId") or "")
    found: list[tuple[str, str, str, str]] = []  # (address, kind, status, reason)
    if what == "Bounce":
        bounce = note.get("bounce") or {}
        permanent = bounce.get("bounceType") == "Permanent"
        for r in bounce.get("bouncedRecipients") or []:
            found.append((
                str(r.get("emailAddress") or ""), "bounced" if permanent else "soft_bounced",
                str(r.get("status") or ""), str(r.get("diagnosticCode") or ""),
            ))  # fmt: skip
        occurred = _when(bounce.get("timestamp"))
    elif what in _SES_KINDS:
        part = note.get(what[0].lower() + what[1:]) or {}
        listed = (part.get("complainedRecipients") or part.get("delayedRecipients")
                  or [{"emailAddress": a} for a in part.get("recipients") or []]
                  or [{"emailAddress": a} for a in mail.get("destination") or []])  # fmt: skip
        for r in listed:
            address = r.get("emailAddress") if isinstance(r, dict) else r
            found.append((str(address or ""), _SES_KINDS[what], "", ""))
        occurred = _when(part.get("timestamp") or mail.get("timestamp"))
    else:
        return 0
    async with workspace_session(sm, workspace_id) as s:
        email = await repo.email_for_provider_id(s, provider_id, ses_id) if ses_id else None
    events = [Event(f"{sns_id}:{i}", kind, address, occurred, status, reason)
              for i, (address, kind, status, reason) in enumerate(found)]  # fmt: skip
    return await _record_events(sm, workspace_id, provider_id, email, events, hash_key)


# SendGrid and Mailgun: email in and delivery events, signed (no sign-in)


async def hook_known(sm: Sessionmaker, provider_id: UUID) -> bool:
    """Whether a webhook names a provider at all (one global lookup): checked before its
    body is read, so a post to a made-up id costs nothing."""
    async with sm() as s, s.begin():
        return await repo.workspace_of(s, provider_id) is not None


async def _hook_provider(sm: Sessionmaker, provider_id: UUID) -> tuple[UUID, Row]:
    """The provider a webhook names, through the global directory: a SendGrid or Mailgun
    one, on or off (off stops sending only: refusing what comes in would make the provider
    give up after its retries, and the email would be lost). Anything else is "unknown"
    (404), with nothing kept."""
    async with sm() as s, s.begin():
        workspace_id = await repo.workspace_of(s, provider_id)
    if workspace_id is None:
        raise WebhookRefused("unknown provider", unknown=True)
    async with workspace_session(sm, workspace_id) as s:
        row = await repo.get_provider(s, provider_id)
    if row is None or row["kind"] not in (Kind.sendgrid, Kind.mailgun, Kind.postmark):
        raise WebhookRefused("unknown provider", unknown=True)
    return workspace_id, row


def _signing_key(inbound: "Inbound", row: Row) -> str:
    try:
        key = opened(inbound.sealer, row).inbound_secret
    except CannotOpen:
        raise WebhookRefused("cannot open secret") from None
    if not key:
        raise WebhookRefused("no signing key", unknown=True)
    return key


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _json(body: bytes) -> dict[str, Any]:
    try:
        return _dict(json.loads(body))
    except ValueError:
        return {}


def _postmark_password(inbound: "Inbound", row: Row, headers: Mapping[str, str]) -> None:
    try:
        webhooks.verify_basic(_signing_key(inbound, row), headers.get("authorization"))
    except webhooks.Rejected as exc:
        raise WebhookRefused(str(exc), password=True) from exc


def _text(value: bytes | None) -> str:
    return (value or b"").decode("utf-8", "replace")


async def handle_email_hook(
    sm: Sessionmaker, provider_id: UUID, body: bytes, content_type: str,
    headers: Mapping[str, str], inbound: "Inbound",
) -> str:  # fmt: skip
    """One email posted by SendGrid's Inbound Parse (raw mode: the `email` field) or a
    Mailgun Route (a URL ending in "mime": the `body-mime` field). Checked against the
    provider's signature before it is read; it can only land in the provider's workspace.
    `headers`: lower-case names. Returns the outcome (`email_in.Outcome`, or `too_large`)."""
    workspace_id, row = await _hook_provider(sm, provider_id)
    if row["inbound_mode"] != InboundMode.webhook:
        raise WebhookRefused("email in is not by webhook", unknown=True)
    fields: dict[str, bytes]
    if row["kind"] == Kind.sendgrid:
        key = str((row["inbound_config"] or {}).get("parse_key") or "")
        if not key:
            raise WebhookRefused("no key", unknown=True)
        try:
            webhooks.verify_sendgrid(key, headers.get(webhooks.SENDGRID_SIGNATURE),
                                     headers.get(webhooks.SENDGRID_TIMESTAMP), body)  # fmt: skip
        except webhooks.Rejected as exc:
            raise WebhookRefused(str(exc)) from exc
        fields = webhooks.form_fields(content_type, body)
        raw = fields.get("email")
        try:
            envelope = json.loads(_text(fields.get("envelope")) or "{}")
        except ValueError:
            envelope = {}
        to = envelope.get("to") if isinstance(envelope, dict) else None
        recipients = [str(a) for a in to or [] if isinstance(a, str)]
    elif row["kind"] == Kind.postmark:
        _postmark_password(inbound, row, headers)
        posted = _json(body)
        raw_text = posted.get("RawEmail")
        # JSON may carry a lone surrogate: replaced, never a 500 (Postmark would retry).
        raw = raw_text.encode("utf-8", "replace") if isinstance(raw_text, str) else None
        listed = posted.get("ToFull")
        recipients = [str(posted.get("OriginalRecipient") or "")]
        recipients += [str(_dict(r).get("Email") or "")
                       for r in (listed[:50] if isinstance(listed, list) else [])]  # fmt: skip
        recipients = [r for r in recipients if r]
    else:
        fields = webhooks.form_fields(content_type, body)
        try:
            webhooks.verify_mailgun(_signing_key(inbound, row), _text(fields.get("timestamp")),
                                    _text(fields.get("token")),
                                    _text(fields.get("signature")))  # fmt: skip
        except webhooks.Rejected as exc:
            raise WebhookRefused(str(exc)) from exc
        raw = fields.get("body-mime")
        recipients = [a.strip() for a in _text(fields.get("recipient")).split(",") if a.strip()]
    if not raw:
        # Signed, but not the raw email: set up the other way (SendGrid's raw box unticked,
        # or a Mailgun Route URL not ending in mime). Retrying can't fix it, so it is answered
        # and the Admin is told in the audit log (and the provider's status) what to change.
        await _not_raw(sm, workspace_id, row)
        return "not_raw"
    if len(raw) > inbound.max_email_bytes:
        # Answered with success, so the provider doesn't retry it for hours; the Admin sees
        # it in the audit log (the provider still has it: SendGrid and Mailgun keep a copy
        # only briefly, so ask the sender to send it smaller).
        await _too_large(sm, workspace_id, row, len(raw), inbound.max_email_bytes)
        return "too_large"
    result = await receive(sm, raw, recipients=recipients[:50], store=inbound.store,
                           file_max_bytes=inbound.file_max_bytes,
                           only_workspace=workspace_id)  # fmt: skip
    async with workspace_session(sm, workspace_id) as s:
        await repo.mark_received(s, provider_id)
    return result.outcome.value


async def _not_raw(sm: Sessionmaker, workspace_id: UUID, row: Row) -> None:
    logger.warning("email dropped: not the raw email", extra={"workspace_id": workspace_id,
                                                               "event": "email_in"})  # fmt: skip
    detail = rules.message(ErrorCode.inbound_not_raw)
    async with workspace_session(sm, workspace_id) as s:
        await repo.set_status(s, UUID(str(row["id"])), rules.Status.error.value,
                              code=ErrorCode.inbound_not_raw.value, detail=detail)  # fmt: skip
        await audit.record_server(s, workspace_id, Area.email, "provider_email_not_raw",
                                  f"Email provider {row['name']}",
                                  detail={"kind": row["kind"]})  # fmt: skip


async def _too_large(
    sm: Sessionmaker, workspace_id: UUID, row: Row, size: int | None, limit: int
) -> None:
    """An email too large to take: never silent. A line in the workspace's audit log (no
    address or subject: only sizes)."""
    logger.warning("email dropped: too large", extra={"workspace_id": workspace_id,
                                                       "event": "email_in"})  # fmt: skip
    async with workspace_session(sm, workspace_id) as s:
        await audit.record_server(s, workspace_id, Area.email, "provider_email_too_large",
                                  f"Email provider {row['name']}",
                                  detail={"bytes": size, "limit": limit})  # fmt: skip


def _epoch(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(float(value), UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(UTC)


async def handle_events_hook(
    sm: Sessionmaker, provider_id: UUID, body: bytes, headers: Mapping[str, str],
    inbound: "Inbound",
) -> int:  # fmt: skip
    """SendGrid's Event Webhook (a signed list of events) or one Mailgun webhook event.
    Returns how many were new."""
    workspace_id, row = await _hook_provider(sm, provider_id)
    if row["kind"] == Kind.sendgrid:
        key = str((row["inbound_config"] or {}).get("events_key") or "")
        if not key:
            raise WebhookRefused("no key", unknown=True)
        try:
            webhooks.verify_sendgrid(key, headers.get(webhooks.SENDGRID_SIGNATURE),
                                     headers.get(webhooks.SENDGRID_TIMESTAMP), body)  # fmt: skip
        except webhooks.Rejected as exc:
            raise WebhookRefused(str(exc)) from exc
        try:
            items = json.loads(body)
        except ValueError:
            return 0
        records = [
            i for i in (items[:500] if isinstance(items, list) else []) if isinstance(i, dict)
        ]
        return await _sendgrid_events(sm, workspace_id, provider_id, records, inbound.hash_key)
    if row["kind"] == Kind.postmark:
        _postmark_password(inbound, row, headers)
        return await _postmark_event(sm, workspace_id, provider_id, _json(body),
                                     inbound.hash_key)  # fmt: skip
    try:
        posted = json.loads(body)
    except ValueError:
        posted = None
    if not isinstance(posted, dict):
        raise WebhookRefused("not a Mailgun event")
    sig = _dict(posted.get("signature"))
    try:
        webhooks.verify_mailgun(_signing_key(inbound, row), str(sig.get("timestamp") or ""),
                                str(sig.get("token") or ""),
                                str(sig.get("signature") or ""))  # fmt: skip
    except webhooks.Rejected as exc:
        raise WebhookRefused(str(exc)) from exc
    data = posted.get("event-data")
    if not isinstance(data, dict):
        return 0
    return await _mailgun_event(sm, workspace_id, provider_id, data, inbound.hash_key)


async def _sendgrid_events(
    sm: Sessionmaker, workspace_id: UUID, provider_id: UUID,
    items: Sequence[Mapping[str, Any]], hash_key: bytes,
) -> int:  # fmt: skip
    """One posted batch (up to 500 events): each email is looked up once, and the events
    recorded in one transaction (`_record_groups`)."""
    groups: dict[UUID | None, tuple[Row | None, list[Event]]] = {}
    found: dict[str, Row | None] = {}
    async with workspace_session(sm, workspace_id) as s:
        for item in items:
            kind = rules.sendgrid_event_kind(str(item.get("event") or ""), item.get("type"))
            event_id = str(item.get("sg_event_id") or "")
            if kind is None or not event_id:
                continue
            # sg_message_id is "<X-Message-Id>.filter...": the first part is the id SendGrid
            # gave when it took the email; smtp-id is the Message-ID it carried (ours).
            sg_id = str(item.get("sg_message_id") or "").split(".filter", 1)[0]
            smtp_id = rules.bracketed(str(item.get("smtp-id") or ""))
            key = f"{sg_id}|{smtp_id}"
            if key not in found:
                email = await repo.email_for_provider_id(s, provider_id, sg_id) if sg_id \
                    else None  # fmt: skip
                if email is None and smtp_id:
                    email = await repo.email_for_message_ids(s, provider_id, [smtp_id])
                found[key] = email
            email = found[key]
            event = Event(event_id, kind, str(item.get("email") or ""),
                          _epoch(item.get("timestamp")), str(item.get("status") or ""),
                          str(item.get("reason") or ""))  # fmt: skip
            group = groups.setdefault(None if email is None else UUID(str(email["id"])),
                                      (email, []))  # fmt: skip
            group[1].append(event)
    return await _record_groups(sm, workspace_id, provider_id, list(groups.values()), hash_key)


async def _postmark_event(
    sm: Sessionmaker, workspace_id: UUID, provider_id: UUID, record: Mapping[str, Any],
    hash_key: bytes,
) -> int:  # fmt: skip
    found = rules.postmark_event(record)
    if found is None:
        return 0
    event_id, kind, recipient = found
    # Our Message-ID, which we sent as metadata; else Postmark's own MessageID.
    ours = rules.bracketed(str(_dict(record.get("Metadata")).get("cedesk-message-id") or ""))
    theirs = str(record.get("MessageID") or "")
    async with workspace_session(sm, workspace_id) as s:
        email = await repo.email_for_message_ids(s, provider_id, [ours]) if ours else None
        if email is None and theirs:
            email = await repo.email_for_provider_id(s, provider_id, theirs)
    when = record.get("DeliveredAt") or record.get("BouncedAt") or record.get("ReceivedAt")
    event = Event(event_id, kind, recipient, _when(when), "",
                  str(record.get("Description") or ""))  # fmt: skip
    return await _record_events(sm, workspace_id, provider_id, email, [event], hash_key)


async def _mailgun_event(
    sm: Sessionmaker, workspace_id: UUID, provider_id: UUID, data: Mapping[str, Any],
    hash_key: bytes,
) -> int:  # fmt: skip
    kind = rules.mailgun_event_kind(str(data.get("event") or ""), data.get("severity"))
    event_id = str(data.get("id") or "")
    if kind is None or not event_id:
        return 0
    occurred = _epoch(data.get("timestamp"))
    headers = _dict(_dict(data.get("message")).get("headers"))
    message_id = rules.bracketed(str(headers.get("message-id") or ""))
    async with workspace_session(sm, workspace_id) as s:
        email = None
        if message_id:
            email = await repo.email_for_provider_id(s, provider_id, message_id.strip("<>"))
            email = email or await repo.email_for_message_ids(s, provider_id, [message_id])
    delivery = _dict(data.get("delivery-status"))
    # Mailgun's event id is unique within a day: the day makes it unique for good.
    event = Event(f"{event_id}:{occurred.date().isoformat()}", kind,
                  str(data.get("recipient") or ""), occurred,
                  str(delivery.get("code") or ""), str(delivery.get("message") or ""))  # fmt: skip
    return await _record_events(sm, workspace_id, provider_id, email, [event], hash_key)


# The worker: reading IMAP mailboxes


Reader = Callable[[Opened], ImapProvider]


@dataclass
class PollResult:
    received: int = 0
    skipped: int = 0
    failed: int = 0


def _reader(options: Options) -> Reader:
    # A private mail server only for a Custom provider on a developer's machine.
    return lambda o: ImapProvider(o, allow_private=options.allow_private and o.kind == Kind.smtp)


async def poll_mailboxes(
    sm: Sessionmaker,
    sealer: Sealer,
    options: Options,
    *,
    every_seconds: int,
    max_bytes: int,
    store: ObjectStore | None = None,
    file_max_bytes: int = 0,
    reader: Reader | None = None,
) -> PollResult:
    """One pass: every workspace's IMAP providers that are due. A mailbox that fails waits
    longer each time (up to an hour); one that refuses the sign-in shows it."""
    read: Reader = reader or _reader(options)
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    result = PollResult()
    for workspace_id in workspace_ids:
        try:
            got = await poll_workspace(
                sm, sealer, options, workspace_id, every_seconds=every_seconds,
                max_bytes=max_bytes, store=store, file_max_bytes=file_max_bytes, reader=read,
            )  # fmt: skip
        except Exception:
            logger.exception("mailbox pass failed", extra={"workspace_id": workspace_id})
            continue
        result.received += got.received
        result.skipped += got.skipped
        result.failed += got.failed
    return result


async def poll_workspace(
    sm: Sessionmaker,
    sealer: Sealer,
    options: Options,
    workspace_id: UUID,
    *,
    every_seconds: int,
    max_bytes: int,
    store: ObjectStore | None = None,
    file_max_bytes: int = 0,
    reader: Reader | None = None,
) -> PollResult:
    """The workspace's mailboxes that are due (the worker's lane runs this, many workspaces
    at once, so a slow mail server only holds up its own)."""
    read: Reader = reader or _reader(options)
    result = PollResult()
    async with workspace_session(sm, workspace_id) as s:
        rows = await repo.claim_imap(s, IMAP_LEASE_SECONDS)
    for row in rows:
        await _poll_one(sm, sealer, read, row, every_seconds=every_seconds,
                        max_bytes=max_bytes, store=store, file_max_bytes=file_max_bytes,
                        result=result)  # fmt: skip
    return result


async def _poll_one(
    sm: Sessionmaker, sealer: Sealer, read: Reader, row: Row, *, every_seconds: int,
    max_bytes: int, store: ObjectStore | None, file_max_bytes: int, result: PollResult,
) -> None:  # fmt: skip
    workspace_id, provider_id = UUID(str(row["workspace_id"])), UUID(str(row["id"]))
    cursor = None
    if row["imap_uidvalidity"] is not None and row["imap_last_uid"] is not None:
        cursor = Cursor(int(row["imap_uidvalidity"]), int(row["imap_last_uid"]))
    code: ErrorCode | None = None
    validity = last_uid = None
    received = False
    try:
        fetched = await read(opened(sealer, row)).fetch(cursor, max_bytes)
    except CannotOpen:
        code = ErrorCode.cannot_open_secret
    except MailboxFailed as exc:
        code = exc.code
    else:
        validity, last_uid = fetched.cursor.uidvalidity, fetched.cursor.last_uid
        result.skipped += fetched.skipped
        done = cursor.last_uid if cursor and cursor.uidvalidity == validity else None
        for uid, raw in fetched.emails:
            try:
                await receive(sm, raw, store=store, file_max_bytes=file_max_bytes,
                              only_workspace=workspace_id)  # fmt: skip
            except Exception:
                logger.exception("email in failed", extra={"workspace_id": workspace_id,
                                                           "event": "email_in"})  # fmt: skip
                last_uid = done  # this one and the rest are read again next pass
                break
            done = uid
            received = True
            result.received += 1
    failed = code is not None
    wait = every_seconds
    if failed:
        result.failed += 1
        wait = min(every_seconds * 2 ** min(int(row["poll_failures"]) + 1, 10),
                   IMAP_MAX_WAIT_SECONDS)  # fmt: skip
    async with workspace_session(sm, workspace_id) as s:
        await repo.imap_done(s, provider_id, uidvalidity=validity, last_uid=last_uid,
                             next_seconds=wait, failed=failed, received=received)  # fmt: skip
        if code is not None and code in rules.BREAKS_PROVIDER:
            await repo.set_status(s, provider_id, rules.Status.error.value, code=code.value,
                                  detail=rules.message(code))  # fmt: skip
    if failed:
        logger.warning("mailbox not read", extra={"workspace_id": workspace_id,
                                                  "error": code.value if code else None,
                                                  "event": "email_in"})  # fmt: skip


EVENT_KEEP_DAYS = 90


async def prune_events_everywhere(sm: Sessionmaker, *, now: datetime | None = None) -> int:
    """The worker's sweep: delivery events are kept `EVENT_KEEP_DAYS` days (long enough to
    see a provider's pattern; each event's effect is already on its email and ticket)."""
    before = (now or datetime.now(UTC)) - timedelta(days=EVENT_KEEP_DAYS)
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for workspace_id in workspace_ids:
        async with workspace_session(sm, workspace_id) as s:
            gone += await repo.prune_events(s, before)
    return gone
