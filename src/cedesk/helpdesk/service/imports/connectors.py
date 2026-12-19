"""Which connector serves each source, and what an Admin must give to connect to it.

`build_connector` is what `framework.make_importers` calls for every source but CSV. It
reads the stored credentials (a JSON object of strings, sealed in the database), checks the
Admin gave what that source needs, and hands them to the source's module. A bad account
name or a missing credential is a permanent `SourceError`, which the API turns into a 422
and a running import into a failed run.

Each source module (`intercom`, `zendesk`, `freshdesk`, `gorgias`, `helpscout`, `hubspot`,
`zoho`) offers
`make(settings, credentials, *, transport=None, guard=None) -> SourceConnector`.

Help Scout, HubSpot and Zoho Desk are also connected through the vendor's consent page
(remaining importers plan): their credentials are then the tokens it gave
(`{"auth": "oauth", ...}`, `domain/import_oauth.py`), the legacy fields below aren't asked
for, and the module's `make` also gets CeDesk's own app at that source (`oauth_app`), which
it needs to renew the tokens.
"""

import importlib
import json
from collections.abc import Mapping
from typing import Any

import httpx

from cedesk.egress import BadAddress, Guard
from cedesk.helpdesk.domain import import_oauth as oauth_rules
from cedesk.helpdesk.domain.imports import AVAILABLE_SOURCES, SourceConnector, SourceError, label
from cedesk.helpdesk.service.imports.oauth_tokens import OAuthApp
from cedesk.helpdesk.service.imports.zendesk import WHERE as zendesk_where

# source -> (credentials the Admin must give, setting the Admin must give or None). Zendesk
# takes one of three sign-ins (OAuth client_id + client_secret, an OAuth access_token, or
# email + API token), so it names none here: `zendesk.make` checks that one is complete and
# says what is missing in the same words (`zendesk.auth_from`).
REQUIRED: Mapping[str, tuple[tuple[str, ...], str | None]] = {
    "intercom": (("token",), None),
    "zendesk": ((), "subdomain"),
    "freshdesk": (("api_key",), "domain"),
    "gorgias": (("email", "api_key"), "domain"),
    "helpscout": (("app_id", "app_secret"), None),
    "hubspot": (("token",), None),
    "zoho": (("client_id", "client_secret", "refresh_token"), "region"),
}
# what the key in the Settings screen asks for, so the message can name it
WHERE = {
    "intercom": "an access token (Developer Hub > your app > Authentication)",
    "zendesk": zendesk_where,
    "freshdesk": (
        "a service account's API key (recommended: Admin > Agents > Service accounts, read-only "
        "permissions, delete the key after the import) or an agent's (Profile settings)"
    ),
    "gorgias": "your email and an API key (Settings > REST API)",
    "helpscout": (
        "an app id and secret (Your Profile > My Apps; legacy: connect with Help Scout's "
        "sign-in page instead where this server offers it)"
    ),
    "hubspot": (
        "a private app's access token or a service key (Settings > Integrations > Private "
        "apps, or Service Keys) with the scopes crm.objects.tickets.read, "
        "crm.objects.contacts.read, crm.objects.owners.read, sales-email-read and files.read "
        "(optional: crm.objects.calls.read, crm.objects.meetings.read, conversations.read; "
        "legacy: connect with HubSpot's sign-in page instead where this server offers it)"
    ),
    "zoho": (
        "a Self Client's client id and secret and a refresh token (api-console.zoho.com) "
        "with the scopes Desk.tickets.READ, Desk.contacts.READ, Desk.basic.READ and "
        "Desk.articles.READ (archived tickets: also Desk.search.READ; legacy: connect with "
        "Zoho's sign-in page instead where this server offers it)"
    ),
}


def credentials_from(secret: str | None) -> dict[str, str]:
    """The stored credentials: a JSON object whose values are text."""
    try:
        found = json.loads(secret or "")
    except ValueError:
        found = None
    if not isinstance(found, dict) or not all(isinstance(v, str) for v in found.values()):
        raise SourceError("The saved credentials can't be read. Connect again.", permanent=True)
    return {str(k): v.strip() for k, v in found.items()}


async def build_connector(
    source: str,
    settings: Mapping[str, Any],
    secret: str | None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    guard: Guard | None = None,
    oauth_apps: Mapping[str, OAuthApp] | None = None,
) -> SourceConnector:
    if source not in AVAILABLE_SOURCES:
        raise SourceError(f"Importing from {label(source)} isn't available yet.", permanent=True)
    needed, setting = REQUIRED[source]
    credentials = credentials_from(secret)
    oauth = oauth_rules.is_oauth(credentials)
    if oauth and source not in oauth_rules.SOURCES:
        raise SourceError("The saved credentials can't be read. Connect again.", permanent=True)
    if oauth:
        needed = ("refresh_token",) if source == "zoho" else ("access_token",)
    missing = [k for k in needed if not credentials.get(k)]
    if missing and oauth:
        raise SourceError(
            f"The saved {label(source)} sign-in is incomplete. Connect again.", permanent=True
        )
    if missing:
        raise SourceError(
            f"{label(source)} needs {WHERE[source]}: missing {', '.join(missing)}.", permanent=True
        )
    plain = {str(k): str(v) for k, v in settings.items()}
    if setting is not None and not plain.get(setting, "").strip():
        raise SourceError(f"{label(source)} needs the account name ('{setting}').", permanent=True)
    module = importlib.import_module(f"cedesk.helpdesk.service.imports.{source}")
    extra: dict[str, Any] = {}
    if source in oauth_rules.SOURCES:  # the app is needed to renew an OAuth connection's tokens
        extra["oauth_app"] = (oauth_apps or {}).get(source)
    try:
        connector: SourceConnector = module.make(
            plain, credentials, transport=transport, guard=guard, **extra
        )
    except BadAddress as exc:
        raise SourceError(str(exc), permanent=True) from None
    return connector
