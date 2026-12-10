"""Connecting a support address to Microsoft 365: the rules, with no database or network.

What this file answers:

- which domains are personal mailboxes (Outlook.com, Gmail, ...) that can't be connected;
- whether a domain name is safe to put in a Microsoft address (it goes into a URL);
- the signed `state` that carries a connect attempt through Microsoft and back. Nothing is
  stored: the state is a signed, expiring message from us to ourselves;
- reading the identity token Microsoft returns, and the tenant id out of a discovery answer.

The callback never trusts what comes back in the browser's address (`tenant`, `admin_consent`):
anyone can type those. It trusts only the identity token, which CeDesk fetches itself from
Microsoft's token endpoint with a one-time code.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

# Personal mailboxes: no company tenant behind them, so they can't be connected.
FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
        "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com", "icloud.com", "me.com",
        "aol.com", "proton.me", "protonmail.com", "gmx.com", "mail.com", "zoho.com",
        "rediffmail.com",
    }
)  # fmt: skip

# The consent link may be passed to a Microsoft admin in another company, who may take a day.
CONSENT_LIFETIME = timedelta(hours=24)
# The sign-in that follows is one browser round trip.
SIGN_IN_LIFETIME = timedelta(minutes=15)

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TENANT = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

Kind = Literal["consent", "sign_in"]


def domain_of(address: str) -> str:
    return address.rsplit("@", 1)[-1].lower()


def valid_domain(domain: str) -> bool:
    """A real-looking host name: letters, digits and dashes in dot-separated labels, at least
    two labels, a TLD of letters. It goes into a URL, so nothing else gets through."""
    if not 4 <= len(domain) <= 253 or domain != domain.lower():
        return False
    labels = domain.split(".")
    return (
        len(labels) >= 2
        and all(_LABEL.match(label) for label in labels)
        and labels[-1].isalpha()
        and len(labels[-1]) >= 2
    )


def is_free_mail(domain: str) -> bool:
    return domain.lower() in FREE_MAIL_DOMAINS


def valid_tenant(tenant_id: str) -> bool:
    return bool(_TENANT.match(tenant_id))


def tenant_from_issuer(issuer: Any) -> str | None:
    """`https://login.microsoftonline.com/<tenant guid>/v2.0` -> the tenant id, else None."""
    if not isinstance(issuer, str):
        return None
    match = re.match(r"^https://login\.microsoftonline\.com/([0-9a-f-]{36})/v2\.0/?$", issuer)
    return match.group(1) if match and valid_tenant(match.group(1)) else None


# The signed state


class BadState(Exception):
    """The state is forged, damaged, the wrong kind or out of date."""

    def __init__(self, message: str, *, expired: bool = False) -> None:
        super().__init__(message)
        self.expired = expired


@dataclass(frozen=True)
class State:
    kind: Kind
    workspace_id: UUID
    address_id: UUID
    member_id: UUID
    nonce: str
    expires_at: datetime


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(secret_key: str, body: str) -> str:
    key = hashlib.sha256(f"cedesk-microsoft-state|{secret_key}".encode()).digest()
    return _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())


def new_nonce() -> str:
    return secrets.token_urlsafe(24)


def sign_state(
    secret_key: str,
    kind: Kind,
    *,
    workspace_id: UUID,
    address_id: UUID,
    member_id: UUID,
    now: datetime,
    nonce: str | None = None,
) -> tuple[str, str]:
    """(the state to put in a link, its nonce). Expires after the lifetime of its kind."""
    lifetime = CONSENT_LIFETIME if kind == "consent" else SIGN_IN_LIFETIME
    nonce = nonce or new_nonce()
    payload = {
        "k": kind,
        "w": str(workspace_id),
        "a": str(address_id),
        "m": str(member_id),
        "n": nonce,
        "x": int((now + lifetime).timestamp()),
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_mac(secret_key, body)}", nonce


def read_state(secret_key: str, token: str | None, kind: Kind, *, now: datetime) -> State:
    """Checks the signature, the kind and the expiry. Raises `BadState` otherwise."""
    if not token or token.count(".") != 1 or len(token) > 1000:
        raise BadState("The link is not valid.")
    body, given = token.split(".")
    if not hmac.compare_digest(_mac(secret_key, body), given):
        raise BadState("The link is not valid.")
    try:
        data = json.loads(_unb64(body))
        state = State(
            kind=data["k"],
            workspace_id=UUID(data["w"]),
            address_id=UUID(data["a"]),
            member_id=UUID(data["m"]),
            nonce=str(data["n"]),
            expires_at=datetime.fromtimestamp(int(data["x"]), UTC),
        )
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise BadState("The link is not valid.") from None
    if state.kind != kind:
        raise BadState("The link is not valid.")
    if now >= state.expires_at:
        raise BadState("The link has expired.", expired=True)
    return state


# The identity token


@dataclass(frozen=True)
class IdClaims:
    tenant_id: str
    audience: str
    nonce: str
    object_id: str | None = None
    directory_roles: tuple[str, ...] = ()

    def is_mail_admin(self) -> bool:
        return any(role in _MAIL_ADMIN_ROLES for role in self.directory_roles)


_MAIL_ADMIN_ROLES = frozenset(
    {
        "62e90394-69f5-4237-9190-012177145e10",  # Global Administrator
        "29232cdf-9323-42fd-ade2-1d097af3e4de",  # Exchange Administrator
    }
)


def read_id_token(token: Any) -> IdClaims | None:
    """The claims we use from an identity token. The token comes straight from Microsoft's
    token endpoint over TLS in answer to our own request, so its signature is not checked
    again here; None when it is not shaped like one."""
    if not isinstance(token, str) or token.count(".") != 2:
        return None
    try:
        claims = json.loads(_unb64(token.split(".")[1]))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(claims, dict):
        return None
    tid, aud, nonce = claims.get("tid"), claims.get("aud"), claims.get("nonce")
    if not (isinstance(tid, str) and isinstance(aud, str) and isinstance(nonce, str)):
        return None
    if not valid_tenant(tid):
        return None
    oid, wids = claims.get("oid"), claims.get("wids")
    return IdClaims(
        tenant_id=tid,
        audience=aud,
        nonce=nonce,
        object_id=oid if isinstance(oid, str) and valid_tenant(oid) else None,
        directory_roles=(
            tuple(role for role in wids if isinstance(role, str)) if isinstance(wids, list) else ()
        ),
    )
