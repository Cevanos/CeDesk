"""Email providers (email provider plan): a workspace's own mail service. No database, no
network.

What an Admin may enter for each kind, checked here before anything is stored or any
connection is made; which errors a provider can report, in plain words; the SES regions.

Kinds available now: `smtp` (any SMTP server, optionally read by IMAP: Gmail or Google
Workspace with an app password, cPanel, Fastmail, ...), `ses` (Amazon SES through its
API), `zoho` (Zoho Mail: SMTP + IMAP, with Zoho's hosts and rules), `sendgrid` (its SMTP
relay; email in by Inbound Parse, events by the Event Webhook, both signed) and `mailgun`
(its API with our MIME; email in by a Route, events by webhooks, both signed) and
`postmark` (its SMTP with our Message-ID kept; email in and events by webhooks behind a
password CeDesk checks).
"""

import hashlib
import hmac
import ipaddress
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Kind(StrEnum):
    smtp = "smtp"
    ses = "ses"
    zoho = "zoho"
    sendgrid = "sendgrid"
    mailgun = "mailgun"
    postmark = "postmark"


AVAILABLE = frozenset(k.value for k in Kind)
MAX_PROVIDERS = 10
NAME_MAX = 80


class InboundMode(StrEnum):
    forward = "forward"  # the address forwards to CeDesk (today's way); nothing to read
    imap = "imap"  # the worker reads a mailbox (smtp kind)
    webhook = "webhook"  # the provider posts each email (ses: SNS + S3; sendgrid; mailgun)
    none = "none"  # send only


INBOUND_MODES: Mapping[Kind, frozenset[InboundMode]] = {
    Kind.smtp: frozenset({InboundMode.forward, InboundMode.imap, InboundMode.none}),
    Kind.ses: frozenset({InboundMode.forward, InboundMode.webhook, InboundMode.none}),
    Kind.zoho: frozenset({InboundMode.forward, InboundMode.imap, InboundMode.none}),
    Kind.sendgrid: frozenset({InboundMode.forward, InboundMode.webhook, InboundMode.none}),
    Kind.mailgun: frozenset({InboundMode.forward, InboundMode.webhook, InboundMode.none}),
    Kind.postmark: frozenset({InboundMode.forward, InboundMode.webhook, InboundMode.none}),
}  # fmt: skip

# The largest email each kind takes (its documented limit, after encoding), checked before
# sending so a too-large email fails at once with a reason. None: the server decides.
MAX_EMAIL_BYTES: Mapping[Kind, int | None] = {
    Kind.smtp: None, Kind.ses: 40_000_000, Kind.zoho: None,
    Kind.sendgrid: 30_000_000, Kind.mailgun: 25_000_000, Kind.postmark: 10_000_000,
}  # fmt: skip


class Status(StrEnum):
    unverified = "unverified"  # saved, not tested since its credentials last changed
    active = "active"  # the last test or send worked
    error = "error"  # the last test or send failed in a way only the Admin can fix


class ErrorCode(StrEnum):
    auth_failed = "auth_failed"
    sender_not_verified = "sender_not_verified"
    recipient_rejected = "recipient_rejected"
    suppressed = "suppressed"
    too_large = "too_large"
    attachment_blocked = "attachment_blocked"
    rate_limited = "rate_limited"
    quota_exceeded = "quota_exceeded"
    account_paused = "account_paused"
    sandbox = "sandbox"
    provider_unavailable = "provider_unavailable"
    timeout = "timeout"
    config_invalid = "config_invalid"
    provider_disabled = "provider_disabled"
    providers_off = "providers_off"
    cannot_open_secret = "cannot_open_secret"  # noqa: S105 (a code, not a secret)
    imap_disabled = "imap_disabled"
    inbound_not_raw = "inbound_not_raw"


# Plain words for each code, for the Admin (status, failed list, ticket line). Never the
# provider's own text: it may repeat an address or a subject.
MESSAGES: Mapping[ErrorCode, str] = {
    ErrorCode.auth_failed: "The provider refused the sign-in: check the username, password "
    "or key (and that it may send email).",
    ErrorCode.sender_not_verified: "The provider hasn't verified this sender address or its "
    "domain yet.",
    ErrorCode.recipient_rejected: "The provider refused the recipient address.",
    ErrorCode.suppressed: "The provider won't send to this address: it bounced or complained "
    "before.",
    ErrorCode.too_large: "The email is larger than this provider accepts.",
    ErrorCode.attachment_blocked: "The provider doesn't accept one of the attached file types.",
    ErrorCode.rate_limited: "The provider asked to slow down; it will be tried again.",
    ErrorCode.quota_exceeded: "The provider's sending quota is used up for now; it will be "
    "tried again.",
    ErrorCode.account_paused: "The provider has paused sending for this account.",
    ErrorCode.sandbox: "The provider account is in its sandbox: it can only send to verified "
    "addresses. Ask the provider for production access.",
    ErrorCode.provider_unavailable: "The provider couldn't be reached or had an error; it "
    "will be tried again.",
    ErrorCode.timeout: "The provider didn't answer in time; it will be tried again.",
    ErrorCode.config_invalid: "The provider's settings are incomplete or wrong.",
    ErrorCode.provider_disabled: "The email provider for this address is turned off.",
    ErrorCode.providers_off: "Email providers are turned off on this server: send it again "
    "once they are back on.",
    ErrorCode.cannot_open_secret: "The provider's password or key can't be read (the server's "
    "secret key changed): enter it again.",
    ErrorCode.inbound_not_raw: "The provider posted an email without its raw content, so it "
    "couldn't be read: tick \"POST the raw, full MIME message\" in SendGrid's Inbound "
    'Parse, end the Mailgun Route\'s URL in mime, or turn on "Include raw email content" '
    "for Postmark's inbound webhook. Ask the sender to send it again.",
    ErrorCode.imap_disabled: "The mailbox doesn't allow IMAP: turn IMAP access on in the "
    "mailbox's settings (Zoho: Settings > Mail Accounts > IMAP; not on Zoho's free plan).",
}

# A failed send with one of these means the provider needs the Admin: its status turns to
# `error` (the others are about one email, or pass by themselves).
# (Not `sandbox`: in the SES sandbox, emails to verified recipients still go.)
BREAKS_PROVIDER = frozenset({
    ErrorCode.auth_failed, ErrorCode.sender_not_verified, ErrorCode.account_paused,
    ErrorCode.config_invalid, ErrorCode.cannot_open_secret, ErrorCode.imap_disabled,
})  # fmt: skip
# A send refused for its From address is about that address, not the whole provider (a Zoho
# address that isn't an alias yet; an SES domain not verified): the email fails with the
# code, and the provider's status is left as it is. Its test still reports it.
BREAKS_PROVIDER_ON_SEND = BREAKS_PROVIDER - {ErrorCode.sender_not_verified}


def message(code: str | None) -> str:
    try:
        return MESSAGES[ErrorCode(code or "")]
    except ValueError:
        return "The provider couldn't send it."


class ConfigError(ValueError):
    """What an Admin entered can't be used; the message says what to change."""


# Ports (RFC 8314: implicit TLS first). 25 only on a developer's machine: most clouds block
# it and it is the port for server-to-server mail, not for submitting it.
SMTP_PORTS = frozenset({465, 587, 2525})
IMAP_PORTS = frozenset({993})
DEV_PORTS = frozenset({25, 143, 1025, 1143, 3025, 3143})


class Security(StrEnum):
    ssl = "ssl"  # implicit TLS (465, 993)
    starttls = "starttls"  # 587, 2525
    none = "none"  # a local test server only


_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
# Microsoft turns password SMTP off (Dec 2026) and IMAP needs OAuth: Connect Microsoft 365.
_MICROSOFT = re.compile(r"(^|\.)(office365\.com|outlook\.com|hotmail\.com|live\.com)$")
MICROSOFT_HOST = (
    "Microsoft 365 and Outlook.com don't accept passwords for SMTP or IMAP: use "
    '"Connect Microsoft 365" on the support address instead.'
)


def host(raw: object, *, dev: bool) -> str:
    """A mail server's name as typed: a DNS name, never an IP address or a URL. On a
    developer's machine `localhost` and private IP addresses are let through (a test
    server); everywhere else the address it resolves to is checked again before connecting
    (`email_providers.net`)."""
    value = str(raw or "").strip().lower().rstrip(".")
    if dev and (value == "localhost" or _is_ip(value)):
        return value
    if not _HOST.match(value):
        raise ConfigError("Enter the mail server's name, e.g. smtp.example.com.")
    if _MICROSOFT.search(value):
        raise ConfigError(MICROSOFT_HOST)
    return value


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _port(raw: object, allowed: frozenset[int], *, dev: bool) -> int:
    try:
        value = int(str(raw))
    except ValueError:
        raise ConfigError("The port is a number, e.g. 587.") from None
    if value in allowed or (dev and value in DEV_PORTS):
        return value
    shown = ", ".join(str(p) for p in sorted(allowed))
    raise ConfigError(f"Use port {shown}.")


def _security(raw: object, port: int, *, dev: bool) -> Security:
    try:
        value = Security(str(raw or ("ssl" if port in (465, 993) else "starttls")))
    except ValueError:
        raise ConfigError("Security is ssl, starttls or none.") from None
    if value is Security.none and not dev:
        raise ConfigError("Email must be encrypted: choose ssl or starttls.")
    return value


def _text(raw: object, what: str, *, max_len: int = 254, required: bool = True) -> str:
    value = str(raw or "").strip()
    if required and not value:
        raise ConfigError(f"Enter the {what}.")
    if len(value) > max_len or any(c in value for c in "\r\n\x00"):
        raise ConfigError(f"The {what} is too long or has line breaks.")
    return value


@dataclass(frozen=True)
class Checked:
    """What is stored: `config` (shown to Admins), and whether a secret is needed."""

    config: dict[str, Any]
    needs_secret: bool


def smtp_config(raw: Mapping[str, Any], *, dev: bool) -> Checked:
    port = _port(raw.get("port", 587), SMTP_PORTS, dev=dev)
    username = _text(raw.get("username"), "username", required=False)
    config = {
        "host": host(raw.get("host"), dev=dev),
        "port": port,
        "security": _security(raw.get("security"), port, dev=dev).value,
        "username": username,
    }
    return Checked(config, needs_secret=bool(username))


def imap_config(raw: Mapping[str, Any], *, dev: bool) -> dict[str, Any]:
    port = _port(raw.get("port", 993), IMAP_PORTS, dev=dev)
    security = _security(raw.get("security"), port, dev=dev)
    if security is Security.starttls:
        raise ConfigError("IMAP uses ssl (port 993).")
    folder = _text(raw.get("folder") or "INBOX", "folder", max_len=100)
    if '"' in folder or "\\" in folder:
        raise ConfigError("A folder name can't have quotes or backslashes.")
    return {
        "host": host(raw.get("host"), dev=dev),
        "port": port,
        "security": security.value,
        "username": _text(raw.get("username"), "mailbox username"),
        "folder": folder,
    }


# Amazon SES: where it sends, and where it also receives (receipt rules), from the AWS
# endpoint list (docs.aws.amazon.com/general/latest/gr/ses.html), checked 3 Dec 2026.
SES_REGIONS = frozenset({
    "us-east-1", "us-east-2", "us-west-1", "us-west-2", "af-south-1", "ap-south-1",
    "ap-south-2", "ap-northeast-1", "ap-northeast-2", "ap-northeast-3", "ap-southeast-1",
    "ap-southeast-2", "ap-southeast-3", "ap-southeast-5", "ca-central-1", "ca-west-1",
    "eu-central-1", "eu-central-2", "eu-west-1", "eu-west-2", "eu-west-3", "eu-north-1",
    "eu-south-1", "il-central-1", "me-south-1", "me-central-1", "sa-east-1",
})  # fmt: skip
SES_RECEIVING_REGIONS = frozenset({
    "us-east-1", "us-east-2", "us-west-1", "us-west-2", "af-south-1", "ap-southeast-3",
    "ap-south-1", "ap-northeast-3", "ap-northeast-2", "ap-southeast-1", "ap-southeast-2",
    "ap-northeast-1", "ca-central-1", "eu-central-1", "eu-west-1", "eu-west-2", "eu-south-1",
    "eu-west-3", "eu-north-1", "il-central-1", "me-south-1", "sa-east-1",
})  # fmt: skip


class SesAuth(StrEnum):
    role = "role"  # CeDesk assumes the customer's IAM role with an external id (AWS's advice)
    keys = "keys"  # an IAM user's access key id + secret


_ROLE_ARN = re.compile(r"^arn:aws(-[a-z]+)*:iam::\d{12}:role/[\w+=,.@/-]{1,512}$")
_KEY_ID = re.compile(r"^(AKIA|ASIA)[A-Z0-9]{12,124}$")
_TOPIC_ARN = re.compile(r"^arn:aws(-[a-z]+)*:sns:[a-z0-9-]+:\d{12}:[\w-]{1,256}$")
_CONFIG_SET = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def new_external_id() -> str:
    """For a role: AWS's confused-deputy guard. Unique per provider, not a secret."""
    return "cedesk-" + secrets.token_hex(16)


def ses_config(raw: Mapping[str, Any], *, external_id: str) -> Checked:
    region = _text(raw.get("region"), "AWS region", max_len=30)
    if region not in SES_REGIONS:
        raise ConfigError("Pick an AWS region where Amazon SES sends email.")
    try:
        auth = SesAuth(str(raw.get("auth") or "role"))
    except ValueError:
        raise ConfigError("Authentication is role or keys.") from None
    config: dict[str, Any] = {"region": region, "auth": auth.value}
    if auth is SesAuth.role:
        arn = _text(raw.get("role_arn"), "IAM role ARN", max_len=600)
        if not _ROLE_ARN.match(arn):
            raise ConfigError("The role ARN looks like arn:aws:iam::123456789012:role/Name.")
        config |= {"role_arn": arn, "external_id": external_id}
    else:
        key_id = _text(raw.get("access_key_id"), "access key id", max_len=128)
        if not _KEY_ID.match(key_id):
            raise ConfigError("The access key id starts with AKIA.")
        config["access_key_id"] = key_id
    config_set = str(raw.get("configuration_set") or "").strip()
    if config_set and not _CONFIG_SET.match(config_set):
        raise ConfigError("A configuration set name is letters, digits, - and _.")
    config["configuration_set"] = config_set or None
    return Checked(config, needs_secret=auth is SesAuth.keys)


def ses_inbound_config(raw: Mapping[str, Any], region: str) -> dict[str, Any]:
    """Email in and delivery events through Amazon SNS: the topics CeDesk accepts."""
    out: dict[str, Any] = {}
    for key, what in (("topic_arn", "inbound"), ("events_topic_arn", "events")):
        value = str(raw.get(key) or "").strip()
        if value and not _TOPIC_ARN.match(value):
            raise ConfigError(f"The {what} SNS topic ARN looks like "
                              "arn:aws:sns:us-east-1:123456789012:name.")  # fmt: skip
        out[key] = value or None
    inbound = out["topic_arn"]
    if inbound and inbound.split(":")[3] != region:
        raise ConfigError("The inbound SNS topic must be in the provider's region.")
    if inbound and region not in SES_RECEIVING_REGIONS:
        raise ConfigError("Amazon SES doesn't receive email in this region: forward the "
                          "address to CeDesk instead.")  # fmt: skip
    return out


def ses_delivered_ids(message_id: str, region: str) -> list[str]:
    """The Message-ID header recipients see for an email SES accepted: SES replaces ours
    with its own id (docs.aws.amazon.com/ses/latest/dg/header-fields.html). The domain part
    differs by region, so both known forms are kept (unverified which one each region
    uses: the provider contract test pins it)."""
    mid = message_id.strip().lower()  # lower-case, as bounces are matched (reply_bounces)
    return [f"<{mid}@email.amazonses.com>", f"<{mid}@{region}.amazonses.com>"]


# Zoho Mail (zoho.com/mail/help/zoho-smtp.html, imap-access.html, checked 3 Dec 2026):
# smtp.zoho.com / imap.zoho.com for personal and free organization accounts, smtppro / imappro
# for paid organization accounts; 465 SSL or 587 TLS; IMAP 993. The data centre changes the
# domain (zoho.eu, zoho.in, ...): Zoho lists the exact names in each account's settings,
# not on a public page, so the host can be typed (only a Zoho name is accepted).


class ZohoAccount(StrEnum):
    personal = "personal"  # personal, or an organization on the free plan
    organization = "organization"  # a paid organization plan


ZOHO_DATA_CENTRES = ("com", "eu", "in", "com.au", "jp", "com.cn", "sa", "uk")
_ZOHO_HOST = re.compile(r"^(smtp|smtppro)\.(zoho|zohocloud)\.[a-z]{2,3}(\.[a-z]{2,3})?$")
ZOHO_FROM = (
    "Zoho sends only from the mailbox's own address or one of its aliases: add every other "
    "support address that uses this provider as an alias in Zoho."
)


def zoho_config(raw: Mapping[str, Any]) -> Checked:
    """Zoho as a preset of SMTP: the mailbox signs in (with an app-specific password when it
    uses two-factor sign-in). Stored with the SMTP fields the SMTP sender reads."""
    mailbox = _text(raw.get("mailbox"), "Zoho mailbox address").lower()
    if not _MAILBOX.match(mailbox):
        raise ConfigError("Enter the Zoho mailbox address, e.g. support@example.com.")
    try:
        account = ZohoAccount(str(raw.get("account") or "organization"))
    except ValueError:
        raise ConfigError("The account is personal or organization.") from None
    centre = str(raw.get("data_centre") or "com").strip().lower()
    if centre not in ZOHO_DATA_CENTRES:
        raise ConfigError("Pick Zoho's data centre, or type the server name from Zoho > "
                          "Settings > Mail Accounts.")  # fmt: skip
    prefix = "smtppro" if account is ZohoAccount.organization else "smtp"
    typed = str(raw.get("host") or "").strip().lower().rstrip(".")
    smtp_host = typed or f"{prefix}.zoho.{centre}"
    if not _ZOHO_HOST.match(smtp_host):
        raise ConfigError("Use Zoho's SMTP server name, e.g. smtppro.zoho.eu.")
    port = _port(raw.get("port", 465), frozenset({465, 587}), dev=False)
    return Checked({
        "mailbox": mailbox, "account": account.value, "data_centre": centre,
        "custom_host": typed or None, "host": smtp_host, "port": port,
        "security": (Security.ssl if port == 465 else Security.starttls).value,
        "username": mailbox,
    }, needs_secret=True)  # fmt: skip


def zoho_changed(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """What a change is checked against: the stored settings with the change, where the
    server name is the one the Admin typed (if any), never the one CeDesk picked, so a new
    data centre or account type picks its own server."""
    merged = {**old, **new}
    if "host" not in new:
        merged["host"] = old.get("custom_host") or ""
    return merged


def zoho_imap(config: Mapping[str, Any]) -> dict[str, Any]:
    """Zoho's IMAP server for the same account (the same password signs in)."""
    host_ = str(config["host"]).replace("smtp", "imap", 1)
    return {"host": host_, "port": 993, "security": Security.ssl.value,
            "username": config["mailbox"], "folder": "INBOX"}  # fmt: skip


_MAILBOX = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")


# SendGrid: its SMTP relay (smtp.sendgrid.net, user `apikey`, the API key as the password),
# which sends our MIME unchanged. Email in: Inbound Parse, "POST the raw, full MIME message"
# (the `email` field), with a security policy (ECDSA). Events: the signed Event Webhook.

SENDGRID_HOST = "smtp.sendgrid.net"
_SENDGRID_KEY = re.compile(r"^SG\.[A-Za-z0-9_-]{10,100}\.[A-Za-z0-9_-]{10,100}$")
_PUBLIC_KEY = re.compile(r"^[A-Za-z0-9+/]{80,400}={0,2}$")


def sendgrid_config(raw: Mapping[str, Any]) -> Checked:
    port = _port(raw.get("port", 587), frozenset({465, 587, 2525}), dev=False)
    return Checked({
        "host": SENDGRID_HOST, "port": port,
        "security": (Security.ssl if port == 465 else Security.starttls).value,
        "username": "apikey",
    }, needs_secret=True)  # fmt: skip


def sendgrid_key(secret: str) -> None:
    if not _SENDGRID_KEY.match(secret):
        raise ConfigError("A SendGrid API key starts with SG. (create one with Mail Send "
                          "access in SendGrid > Settings > API Keys).")  # fmt: skip


def public_key(raw: object, what: str) -> str | None:
    """A provider's verification key as SendGrid shows it (base64), or None. Its curve is
    checked where it is used (`email_providers.webhooks`)."""
    text = str(raw or "").strip()
    text = text.removeprefix("-----BEGIN PUBLIC KEY-----").removesuffix("-----END PUBLIC KEY-----")
    value = "".join(text.split())
    if not value:
        return None
    if not _PUBLIC_KEY.match(value):
        raise ConfigError(f"Paste the {what} exactly as SendGrid shows it.")
    return value


def sendgrid_inbound_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "parse_key": public_key(raw.get("parse_key"), "Inbound Parse security policy key"),
        "events_key": public_key(raw.get("events_key"), "Event Webhook verification key"),
    }


# Mailgun: its API with our raw MIME (POST /v3/{domain}/messages.mime), per region. Email in:
# a Route whose forward() URL ends in "mime" (the `body-mime` field). Events: webhooks. Both
# are signed with the account's HTTP webhook signing key (HMAC-SHA256 of timestamp + token).


class MailgunRegion(StrEnum):
    us = "us"
    eu = "eu"


MAILGUN_API = {MailgunRegion.us: "https://api.mailgun.net",
               MailgunRegion.eu: "https://api.eu.mailgun.net"}  # fmt: skip
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def mailgun_config(raw: Mapping[str, Any]) -> Checked:
    domain = str(raw.get("domain") or "").strip().lower().rstrip(".")
    if not _DOMAIN.match(domain):
        raise ConfigError("Enter the sending domain as it is in Mailgun, e.g. mg.example.com.")
    try:
        region = MailgunRegion(str(raw.get("region") or "us"))
    except ValueError:
        raise ConfigError("The Mailgun region is us or eu.") from None
    return Checked({"domain": domain, "region": region.value}, needs_secret=True)


def mailgun_sandbox(domain: str) -> bool:
    """Mailgun's sandbox domain sends only to authorized recipients."""
    return domain.startswith("sandbox") and domain.endswith(".mailgun.org")


# Delivery events, in the kinds CeDesk records (hd_email_event).


def sendgrid_event_kind(event: str, bounce_type: str | None) -> str | None:
    if event == "bounce":
        # "blocked": the receiving server refused it this time; not a dead address.
        return "soft_bounced" if bounce_type == "blocked" else "bounced"
    return {"delivered": "delivered", "deferred": "delayed", "dropped": "rejected",
            "spamreport": "complained"}.get(event)  # fmt: skip


def mailgun_event_kind(event: str, severity: str | None) -> str | None:
    if event == "failed":
        return "bounced" if severity == "permanent" else "soft_bounced"
    return {"delivered": "delivered", "complained": "complained",
            "rejected": "rejected"}.get(event)  # fmt: skip


# Postmark (postmarkapp.com/developer, checked 3 Dec 2026): SMTP at smtp.postmarkapp.com with
# the server token as both username and password; `X-PM-Message-Stream` picks the stream and
# `X-PM-KeepID: true` keeps our Message-ID (else Postmark replaces it). At most 10 MB in all.
# Email in and events: webhooks, which Postmark doesn't sign: the URL carries a password
# (Basic auth) that CeDesk checks.

POSTMARK_HOST = "smtp.postmarkapp.com"
_STREAM = re.compile(r"^[a-z0-9-]{1,64}$")
_TOKEN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
WEBHOOK_PASSWORD_MIN = 16
# File types Postmark refuses (its "forbidden file types"; checked before sending).
POSTMARK_BLOCKED = frozenset({
    "vbs", "exe", "bin", "bat", "chm", "com", "cpl", "crt", "hlp", "hta", "inf", "ins",
    "isp", "jse", "lnk", "mdb", "pcd", "pif", "reg", "scr", "sct", "shs", "vbe", "vba",
    "wsf", "wsh", "wsl", "msc", "msi", "msp", "mst",
})  # fmt: skip
# Metadata header Postmark returns in its events: our Message-ID, to find the email.
POSTMARK_METADATA = "X-PM-Metadata-cedesk-message-id"


def postmark_config(raw: Mapping[str, Any]) -> Checked:
    port = _port(raw.get("port", 587), frozenset({587, 2525}), dev=False)
    stream = str(raw.get("message_stream") or "outbound").strip()
    if not _STREAM.match(stream):
        raise ConfigError("The message stream id is lower-case letters, digits and -, "
                          "e.g. outbound.")  # fmt: skip
    return Checked({"host": POSTMARK_HOST, "port": port, "security": Security.starttls.value,
                    "message_stream": stream}, needs_secret=True)  # fmt: skip


def postmark_token(secret: str) -> None:
    if not _TOKEN.match(secret.strip()):
        raise ConfigError("Use the Server API token (Postmark > Servers > API Tokens), not the "
                          "account token.")  # fmt: skip


def webhook_password(secret: str) -> None:
    if len(secret) < WEBHOOK_PASSWORD_MIN or not secret.isascii() or ":" in secret \
            or not secret.isprintable():  # fmt: skip
        raise ConfigError(f"Use a random password of at least {WEBHOOK_PASSWORD_MIN} "
                          "characters (no colon): it goes in the webhook addresses.")  # fmt: skip


def postmark_blocked(filename: str) -> bool:
    return filename.rsplit(".", 1)[-1].lower() in POSTMARK_BLOCKED if "." in filename else False


def postmark_event(record: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """(event id, kind, recipient) of one Postmark webhook, or None when not recorded. The
    id is built from what the event always has, so a repeat is recognised."""
    what = str(record.get("RecordType") or "")
    if what == "Delivery":
        recipient = str(record.get("Recipient") or "")
        return f"delivery:{record.get('MessageID')}:{recipient.lower()}", "delivered", recipient
    if what in ("Bounce", "SpamComplaint"):
        recipient = str(record.get("Email") or "")
        event_id = f"{what.lower()}:{record.get('ID')}"
        if what == "SpamComplaint":
            return event_id, "complained", recipient
        hard = record.get("Type") == "HardBounce" or record.get("Inactive") is True
        return event_id, "bounced" if hard else "soft_bounced", recipient
    return None


def bracketed(message_id: str) -> str:
    """A Message-ID as headers carry it, lower-case: `<id@host>` (Mailgun's events give it
    without the brackets)."""
    value = message_id.strip().lower()
    if not value:
        return ""
    return value if value.startswith("<") else f"<{value}>"


def hint(secret: str) -> str:
    """What is shown of a secret: its last 4 characters."""
    return secret[-4:] if len(secret) >= 12 else ""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def recipient_hash(address: str, key: bytes) -> str:
    """Keyed (HMAC-SHA256), so a list of known addresses can't be matched against it
    without the server's secret key."""
    return hmac.new(key, address.strip().lower().encode(), hashlib.sha256).hexdigest()
