"""Connecting a help desk to import from with OAuth (authorization code): the rules, with no
database or network (remaining importers plan, HS-1 / HUB-1 / ZD-1).

The public way to connect Help Scout, HubSpot and Zoho Desk: the Admin is sent to the
vendor, approves CeDesk's own app there, and the vendor sends the browser back with a
one-time `code` that CeDesk exchanges itself for tokens. The Admin never copies an id, a
secret or a token. The older ways (an app id and secret, a private-app token, a Self Client's
refresh token) keep working as legacy (plan section 10).

What this file answers:

- which sources connect this way, with which vendor addresses and read-only scopes;
- the signed `state` that carries a connect attempt through the vendor and back. Nothing is
  stored: it is a signed, expiring message from CeDesk to itself, bound to the workspace,
  the Admin and the source (same construction as `domain/microsoft.py`, its own key);
- Zoho's data centres: the `location` Zoho sends back picks the accounts and Desk hosts
  from a fixed table. The `accounts-server` address in the same redirect, and the token
  answer's `api_domain`, are never used as a host: anyone can type the first, and the
  second names Zoho's general API (`www.zohoapis.<dc>`), not Desk.

Vendor facts (pages read 16 Dec 2026):
- Help Scout: authorize `https://secure.helpscout.net/authentication/authorizeClientApplication
  ?client_id=&state=` (no redirect_uri or scope parameter: the redirect URL is set in the
  app, Your Profile > My apps); token `POST https://api.helpscout.net/v2/oauth2/token`
  (`authorization_code` / `refresh_token`); developer.helpscout.com/mailbox-api/overview/
  authentication/.
- HubSpot: authorize `https://app.hubspot.com/oauth/authorize` (client_id, scope,
  optional_scope, redirect_uri, state); token `POST https://api.hubapi.com/oauth/2026-03/
  token` (the v1 token API is deprecated on 16 Feb 2027; developers.hubspot.com/docs/
  api-reference/legacy/authentication/oauth-tokens/v1/migration-guide).
- Zoho: authorize `{accounts}/oauth/v2/auth` (response_type=code, client_id, scope,
  redirect_uri, access_type=offline, prompt=consent); the redirect carries `code` and
  `location`; token `POST {accounts of that location}/oauth/v2/token`
  (zoho.com/accounts/protocol/oauth/web-apps/, multi-dc.html).

NEEDS_LIVE_VENDOR_VALIDATION: that Zoho returns `state` unchanged (standard OAuth; not stated
on the pages read); the Canada, Saudi Arabia, UK and China data centres (hosts taken from
Zoho's documented data-centre domains, not yet tried on a live account).
"""

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

SOURCES: tuple[str, ...] = ("helpscout", "hubspot", "zoho")
LIFETIME = timedelta(minutes=15)  # one browser round trip through the vendor's consent page
AUTH_KEY = "auth"  # in the stored credentials: "oauth" for this way of connecting
OAUTH = "oauth"

# Where the Admin is sent back to, `<app_url>/settings/imports?import_oauth=<result>`, and
# what `finish` answers.
RESULTS: tuple[str, ...] = (
    "finish",  # the vendor's answer is in the fragment: the app hands it to `finish`
    "connected",  # a new connection, or new tokens for the one being reconnected
    "denied",  # the Admin said no at the vendor, or the vendor sent an error
    "expired",  # the link is too old, not CeDesk's, or the Admin may no longer do this
    "wrong_member",  # finished by someone other than the member who started it
    "refused",  # the vendor refused the code, or CeDesk couldn't read the account with it
    "wrong_account",  # a reconnect reached another account than the connection's
    "account_taken",  # this workspace already holds data from another account of the source
    "pick_org",  # Zoho: the account has several organisations; start again naming one
    "unsupported_region",  # Zoho: a data centre CeDesk can't read Desk in yet
    "try_again",  # the vendor couldn't be reached
    "unavailable",  # OAuth for this source isn't set up on this server
)

# Zoho's `location` -> CeDesk's region name (the egress table's keys are `zoho.<region>`).
# us, eu, in, au and jp are used live; ca, sa, uk and cn were added from Zoho's documented
# data-centre domains and are not yet tried on a live account.
ZOHO_REGIONS: Mapping[str, str] = {
    "us": "us", "eu": "eu", "in": "in", "au": "au", "jp": "jp",
    "ca": "ca", "sa": "sa", "uk": "uk", "cn": "cn",
}  # fmt: skip
# A data centre Zoho names whose Desk host CeDesk doesn't know answers `unsupported_region`;
# none today, kept so a new one is refused clearly rather than guessed.
ZOHO_UNSUPPORTED: frozenset[str] = frozenset()
ZOHO_AUTHORIZE = "https://accounts.zoho.com/oauth/v2/auth"


@dataclass(frozen=True)
class Provider:
    source: str
    label: str
    authorize_url: str
    scopes: tuple[str, ...] = ()
    optional_scopes: tuple[str, ...] = ()
    scope_separator: str = " "
    sends_redirect_uri: bool = True  # Help Scout takes it from the app's own settings
    extra: Mapping[str, str] = field(default_factory=dict)
    # PKCE (RFC 7636, S256): the link carries a code_challenge and the code exchange its
    # code_verifier. HubSpot requires it for some apps ("PKCE is required for this
    # authorization request"); a server that doesn't ask for it ignores it.
    pkce: bool = False


PROVIDERS: Mapping[str, Provider] = {
    "helpscout": Provider(
        "helpscout",
        "Help Scout",
        "https://secure.helpscout.net/authentication/authorizeClientApplication",
        sends_redirect_uri=False,
    ),
    "hubspot": Provider(
        "hubspot",
        "HubSpot",
        "https://app.hubspot.com/oauth/authorize",
        # Read only, the least the importer needs (`hubspot.py`): tickets, their contacts,
        # owners, emails (account-level apps read email bodies with sales-email-read), files.
        scopes=(
            "crm.objects.tickets.read",
            "crm.objects.contacts.read",
            "crm.objects.owners.read",
            "sales-email-read",
            "files.read",
        ),
        # Each only widens what comes over; HubSpot drops one the portal can't grant, and
        # the importer already says what it couldn't read.
        optional_scopes=(
            "crm.objects.calls.read",
            "crm.objects.meetings.read",
            "conversations.read",
        ),
        pkce=True,
    ),
    "zoho": Provider(
        "zoho",
        "Zoho Desk",
        ZOHO_AUTHORIZE,
        scopes=(
            "Desk.tickets.READ",
            "Desk.contacts.READ",
            "Desk.basic.READ",
            "Desk.articles.READ",
            "Desk.search.READ",
        ),
        scope_separator=",",
        extra={"access_type": "offline", "prompt": "consent"},
    ),
}


class BadState(Exception):
    def __init__(self, message: str, *, expired: bool = False) -> None:
        super().__init__(message)
        self.expired = expired


@dataclass(frozen=True)
class State:
    source: str
    workspace_id: UUID
    member_id: UUID
    nonce: str
    expires_at: datetime
    connection_id: UUID | None = None  # reconnecting this connection (new tokens, same account)
    settings: Mapping[str, str] = field(default_factory=dict)  # Zoho: org_id, include_archived


START_SETTINGS: Mapping[str, tuple[str, ...]] = {"zoho": ("org_id", "include_archived")}
SETTING_MAX = 64


def start_settings(source: str, raw: Mapping[str, Any] | None) -> dict[str, str]:
    """The settings an Admin may give before going to the vendor (they ride in the state):
    only the source's own, short text. Anything else is dropped."""
    out: dict[str, str] = {}
    for key in START_SETTINGS.get(source, ()):
        value = (raw or {}).get(key)
        if isinstance(value, bool):
            value = "true" if value else ""
        text = str(value).strip() if value is not None else ""
        if text and len(text) <= SETTING_MAX and text.replace("-", "").replace("_", "").isalnum():
            out[key] = text
    return out


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(secret_key: str, body: str) -> str:
    key = hashlib.sha256(f"cedesk-import-oauth-state|{secret_key}".encode()).digest()
    return _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())


def new_nonce() -> str:
    return secrets.token_urlsafe(24)


def sign_state(
    secret_key: str,
    source: str,
    *,
    workspace_id: UUID,
    member_id: UUID,
    now: datetime,
    connection_id: UUID | None = None,
    settings: Mapping[str, str] | None = None,
    nonce: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "s": source,
        "w": str(workspace_id),
        "m": str(member_id),
        "n": nonce or new_nonce(),
        "x": int((now + LIFETIME).timestamp()),
    }
    if connection_id is not None:
        payload["c"] = str(connection_id)
    if settings:
        payload["p"] = dict(settings)
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_mac(secret_key, body)}"


def read_state(secret_key: str, token: str | None, source: str, *, now: datetime) -> State:
    """Checks the signature, the source and the expiry. Raises `BadState` otherwise."""
    if not token or token.count(".") != 1 or len(token) > 1500:
        raise BadState("The link is not valid.")
    body, given = token.split(".")
    if not hmac.compare_digest(_mac(secret_key, body), given):
        raise BadState("The link is not valid.")
    try:
        data = json.loads(_unb64(body))
        raw_settings = data.get("p") or {}
        if not isinstance(raw_settings, dict):
            raise TypeError
        state = State(
            source=str(data["s"]),
            workspace_id=UUID(data["w"]),
            member_id=UUID(data["m"]),
            nonce=str(data["n"]),
            expires_at=datetime.fromtimestamp(int(data["x"]), UTC),
            connection_id=UUID(data["c"]) if data.get("c") else None,
            settings={str(k): str(v) for k, v in raw_settings.items()},
        )
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise BadState("The link is not valid.") from None
    if state.source != source:
        raise BadState("The link is not valid.")
    if now >= state.expires_at:
        raise BadState("The link has expired.", expired=True)
    return state


def pkce_verifier(secret_key: str, nonce: str) -> str:
    """The PKCE code_verifier for one consent round trip: made from the state's nonce with the
    server's secret, so nothing is stored and only this server can make it again. 43
    URL-safe characters (RFC 7636 asks 43 to 128); it never leaves the server except in the
    code exchange."""
    key = hashlib.sha256(f"cedesk-import-oauth-pkce|{secret_key}".encode()).digest()
    return _b64(hmac.new(key, nonce.encode(), hashlib.sha256).digest())


def pkce_challenge(verifier: str) -> str:
    """S256: base64url(sha256(verifier)) without padding."""
    return _b64(hashlib.sha256(verifier.encode("ascii")).digest())


def authorize_url(
    provider: Provider,
    client_id: str,
    redirect_uri: str,
    state: str,
    *,
    code_challenge: str | None = None,
) -> str:
    query: dict[str, str] = {}
    if provider.source == "zoho":
        query["response_type"] = "code"
    query["client_id"] = client_id
    if provider.scopes:
        query["scope"] = provider.scope_separator.join(provider.scopes)
    if provider.optional_scopes:
        query["optional_scope"] = provider.scope_separator.join(provider.optional_scopes)
    if provider.sends_redirect_uri:
        query["redirect_uri"] = redirect_uri
    query.update(provider.extra)
    if provider.pkce:
        if not code_challenge:
            raise ValueError(f"{provider.label} needs a PKCE code_challenge.")
        query["code_challenge"] = code_challenge
        query["code_challenge_method"] = "S256"
    query["state"] = state
    return f"{provider.authorize_url}?{urlencode(query)}"


def zoho_region(location: str | None) -> str | None:
    """CeDesk's region for the `location` Zoho sent back, or None for one it can't read
    (unknown, or a data centre whose Desk host isn't known: see the module docstring)."""
    return ZOHO_REGIONS.get((location or "").strip().lower())


def zoho_unsupported(location: str | None) -> bool:
    return (location or "").strip().lower() in ZOHO_UNSUPPORTED


def stored(
    access_token: str, refresh_token: str | None, expires_in: object, *, now: float
) -> dict[str, str]:
    """The credentials kept (sealed) for an OAuth connection. `expires_at` is a wall-clock
    second, so another worker process can tell whether the access token is still good."""
    try:
        lifetime = max(0, int(float(str(expires_in))))
    except (TypeError, ValueError):
        lifetime = 0
    out = {AUTH_KEY: OAUTH, "access_token": access_token, "expires_at": str(int(now) + lifetime)}
    if refresh_token:
        out["refresh_token"] = refresh_token
    return out


def is_oauth(credentials: Mapping[str, Any]) -> bool:
    return str(credentials.get(AUTH_KEY) or "") == OAUTH
