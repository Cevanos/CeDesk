"""Connect Help Scout, HubSpot or Zoho Desk through the vendor's consent page (remaining
importers plan, shared OAuth foundation; rules in `domain/import_oauth.py`).

1. `start`: an Admin asks to connect (or to reconnect a connection whose access ended). CeDesk
   answers with the vendor's consent link, carrying a signed `state` (15 minutes; bound to the
   workspace, the Admin and the source). Nothing is stored. HubSpot's link also carries a
   PKCE code_challenge; its code_verifier is made again from the state's nonce and the
   server secret at `finish`, so it needs no storage either.
2. The Admin approves CeDesk's app at the vendor; the vendor sends the browser to `callback`
   with a one-time `code`. The callback carries no CeDesk sign-in, so it saves nothing: it
   sends the browser on to `<app_url>/settings/imports?import_oauth=finish&...#state=...&code=...`.
3. The app, signed in, posts that answer to `finish`. Only the member the state names, in
   its workspace, may finish it (a consent link forwarded to someone else lands on
   "wrong_member"). `finish` exchanges the code for tokens (with CeDesk's app id and secret,
   server settings), then hands them to the framework's own `connect` / `update_credentials`,
   so an OAuth connection is checked, account-bound (`api_accounts.py`), sealed, audited and
   kept exactly as a legacy one.

A code is good once; a repeated `finish` (a reload) fails the exchange and lands on "refused"
without changing anything. No token, code or secret is logged; the code rides in a redirect
only in the URL fragment, which no server receives.
"""

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx

from cedesk.db import workspace_session
from cedesk.egress import Guard, fixed_host
from cedesk.helpdesk.domain import import_oauth as rules
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.imports import RateLimited, SourceError
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, NotFound, ServiceError, Unavailable
from cedesk.helpdesk.service.imports import framework
from cedesk.helpdesk.service.imports.http import HUBSPOT_TOKEN_PATH, SourceHttp
from cedesk.helpdesk.service.imports.oauth_tokens import OAuthApp
from cedesk.helpdesk.service.members import require
from cedesk.settings import Settings

logger = logging.getLogger("cedesk.imports")

HELPSCOUT_TOKEN_PATH = "/v2/oauth2/token"  # noqa: S105 (a URL path)
ZOHO_TOKEN_PATH = "/oauth/v2/token"  # noqa: S105


@dataclass(frozen=True)
class Availability:
    source: str
    label: str
    available: bool
    reason: str | None


@dataclass(frozen=True)
class Transport:
    """How the token exchange reaches the vendor (tests replace it)."""

    transport: httpx.AsyncBaseTransport | None = None
    guard: Guard | None = None


def _app(settings: Settings, source: str) -> OAuthApp | None:
    return framework.oauth_apps(settings).get(source)


def availability(settings: Settings, source: str) -> Availability:
    provider = rules.PROVIDERS[source]
    if _app(settings, source) is None:
        reason = f"Connecting {provider.label} with its sign-in page isn't set up on this server."
        return Availability(source, provider.label, False, reason)
    if not settings.api_url.strip():
        return Availability(
            source, provider.label, False,
            "This server needs its public API address (CEDESK_API_URL).",
        )  # fmt: skip
    return Availability(source, provider.label, True, None)


def status(caller: Caller, settings: Settings) -> list[Availability]:
    """For the Imports page: which sources can be connected with their sign-in page."""
    require(caller, Action.settings)
    return [availability(settings, s) for s in rules.SOURCES]


def redirect_uri(settings: Settings, source: str) -> str:
    return settings.api_url.strip().rstrip("/") + f"/api/v1/imports/oauth/{source}/callback"


def back(
    settings: Settings, result: str, connection_id: UUID | None = None, source: str = ""
) -> str:
    query = {"import_oauth": result}
    if source:
        query["source"] = source
    if connection_id is not None:
        query["connection"] = str(connection_id)
    return settings.app_url.rstrip("/") + "/settings/imports?" + urlencode(query)


def _secret(settings: Settings) -> str:
    return settings.secret_key.get_secret_value()


async def start(
    sm: Sessionmaker,
    caller: Caller,
    source: str,
    *,
    settings: Settings,
    connection_id: UUID | None = None,
    options: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> str:
    """The vendor's consent link. `connection_id`: reconnect that connection (new tokens for
    the same account); it must be an open API connection of this source."""
    require(caller, Action.settings)
    if source not in rules.SOURCES:
        raise NotFound("This source isn't connected with a sign-in page.")
    found = availability(settings, source)
    app = _app(settings, source)
    if not found.available or app is None:
        raise Unavailable(found.reason or "Not set up on this server.")
    if connection_id is not None:
        async with workspace_session(sm, caller.workspace_id) as s:
            row = await repo.connection(s, connection_id)
        if row is None or row["source"] != source:
            raise NotFound("No such connection.")
        if row["state"] == "closed":
            raise Conflict("This connection was closed. Connect again.")
    provider = rules.PROVIDERS[source]
    nonce = rules.new_nonce()
    token = rules.sign_state(
        _secret(settings), source, workspace_id=caller.workspace_id,
        member_id=caller.member_id, now=now or datetime.now(UTC),
        connection_id=connection_id, settings=rules.start_settings(source, options),
        nonce=nonce,
    )  # fmt: skip
    challenge = (
        rules.pkce_challenge(rules.pkce_verifier(_secret(settings), nonce))
        if provider.pkce
        else None
    )
    return rules.authorize_url(
        provider, app.client_id, redirect_uri(settings, source), token, code_challenge=challenge
    )


async def _exchange(
    source: str,
    code: str,
    app: OAuthApp,
    settings: Settings,
    region: str | None,
    transport: Transport,
    code_verifier: str | None = None,
) -> Mapping[str, Any]:
    if source == "helpscout":
        host, path = fixed_host("helpscout", "api"), HELPSCOUT_TOKEN_PATH
    elif source == "hubspot":
        host, path = fixed_host("hubspot", "api"), HUBSPOT_TOKEN_PATH
    else:
        host, path = fixed_host("zoho", f"accounts-{region}"), ZOHO_TOKEN_PATH
    http = SourceHttp(
        host, headers={}, guard=transport.guard, transport=transport.transport,
        label=rules.PROVIDERS[source].label,
    )  # fmt: skip
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": app.client_id,
        "client_secret": app.client_secret,
    }
    if source != "helpscout":  # Help Scout takes the redirect URL from the app's settings
        form["redirect_uri"] = redirect_uri(settings, source)
    if code_verifier:
        form["code_verifier"] = code_verifier
    data = await http.exchange_token(path, form)
    if not isinstance(data, dict):
        raise SourceError("The sign-in answer couldn't be read.", permanent=True)
    if "error" in data and not data.get("access_token"):  # Zoho answers 200 with an error
        raise SourceError("The sign-in was refused.", permanent=True)
    return data


@dataclass(frozen=True)
class Finished:
    result: str  # one of `rules.RESULTS`
    connection_id: UUID | None = None


def callback(
    settings: Settings,
    source: str,
    *,
    state_token: str | None,
    code: str | None,
    error: str | None,
    location: str | None = None,
    now: datetime | None = None,
) -> str:
    """Where the vendor sends the browser back; saves nothing. The vendor's answer goes on to
    the app in the URL fragment (never sent to a server), and the app hands it to `finish`
    with its own sign-in: a consent link forwarded to someone else can't put their account
    in the sender's workspace."""
    if source not in rules.SOURCES:
        return back(settings, "expired")
    try:
        state = rules.read_state(
            _secret(settings), state_token, source, now=now or datetime.now(UTC)
        )
    except rules.BadState:
        return back(settings, "expired", source=source)
    conn = state.connection_id
    if error or not code or len(code) > 2048:
        return back(settings, "denied", conn, source)
    answer = {"state": state_token or "", "code": code}
    if location:
        answer["location"] = location
    return back(settings, "finish", conn, source) + "#" + urlencode(answer)


async def finish(
    sm: Sessionmaker,
    importers: framework.Importers,
    caller: Caller,
    source: str,
    *,
    settings: Settings,
    state_token: str,
    code: str,
    location: str | None = None,
    transport: Transport | None = None,
    now: datetime | None = None,
) -> Finished:
    """Exchanges the code and saves the connection, only for the signed-in member who
    started this consent round trip, in their workspace."""
    require(caller, Action.settings)
    if source not in rules.SOURCES:
        raise NotFound("This source isn't connected with a sign-in page.")
    try:
        state = rules.read_state(
            _secret(settings), state_token, source, now=now or datetime.now(UTC)
        )
    except rules.BadState:
        return Finished("expired")
    if state.workspace_id != caller.workspace_id or state.member_id != caller.member_id:
        return Finished("wrong_member")
    result, conn = await _complete(
        sm, importers, caller, state, source, settings=settings, code=code,
        location=location, transport=transport or Transport(),
    )  # fmt: skip
    return Finished(result, conn)


async def _complete(
    sm: Sessionmaker,
    importers: framework.Importers,
    caller: Caller,
    state: rules.State,
    source: str,
    *,
    settings: Settings,
    code: str,
    location: str | None,
    transport: Transport,
) -> tuple[str, UUID | None]:
    conn = state.connection_id
    app = _app(settings, source)
    if app is None:
        return "unavailable", conn
    if not code or len(code) > 2048:
        return "denied", conn
    region: str | None = None
    if source == "zoho":
        if rules.zoho_unsupported(location):
            return "unsupported_region", conn
        region = rules.zoho_region(location)
        if region is None:
            return "refused", conn
    try:
        verifier = (
            rules.pkce_verifier(_secret(settings), state.nonce)
            if rules.PROVIDERS[source].pkce
            else None
        )
        data = await _exchange(source, code, app, settings, region, transport, verifier)
    except RateLimited:
        logger.info("import oauth: %s code exchange rate limited", source)
        return "try_again", conn
    except SourceError as exc:
        logger.info("import oauth: %s code exchange failed (%s)", source, exc.status or "-")
        return ("refused" if exc.permanent else "try_again"), conn
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        return "refused", conn
    refresh = data.get("refresh_token")
    credentials: dict[str, str] = rules.stored(
        token, refresh if isinstance(refresh, str) else None, data.get("expires_in"),
        now=time.time(),
    )  # fmt: skip
    options: dict[str, Any] = dict(state.settings)
    if source == "zoho":
        options["region"] = region
        options["include_archived"] = "true" if options.get("include_archived") == "true" else ""
        api_domain = data.get("api_domain")
        if isinstance(api_domain, str) and api_domain:
            credentials["api_domain"] = api_domain[:200]  # kept for reference; never used as a host
    try:
        if conn is None:
            view = await framework.connect(
                sm, importers, caller, source=source, settings=options, credentials=credentials
            )
            return "connected", view.id
        await framework.update_credentials(sm, importers, caller, conn, credentials=credentials)
        return "connected", conn
    except Conflict as exc:
        text = str(exc)
        if "several" in text.lower() and "organi" in text.lower():
            return "pick_org", conn
        if conn is not None and "another account" in text:
            return "wrong_account", conn
        if "already has data" in text:
            return "account_taken", conn
        return "refused", conn
    except Unavailable:
        return "try_again", conn
    except NotFound:
        return "expired", conn
    except ServiceError as exc:
        text = str(exc).lower()
        if "organi" in text and ("several" in text or "org_id" in text):
            return "pick_org", conn
        return "refused", conn
