"""Connecting HubSpot with CeDesk's multi-account app, end to end with RLS on (remaining
importers plan, HUB-1..HUB-6): the consent link asks read-only scopes, the code is exchanged
once at the 2026-03 token endpoint with the redirect URI, the portal is the account (a second
portal refused), the import runs twice without duplicates, owners stay historical (no member
is created), and the legacy private-app token still connects."""

import base64
import hashlib
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from cedesk.helpdesk.service.imports import framework, hubspot, oauth_connect
from cedesk.helpdesk.service.imports.oauth_tokens import OAuthApp
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_import_helpscout_oauth import finish
from tests.db.test_imports import I, desk, end_runs, run_state, sql, work
from tests.unit.test_import_hubspot import TOKEN, allow, fixture, route

pytestmark = pytest.mark.db

SETTINGS = Settings(
    sign_in_limit=100_000,
    api_url="https://api.test",
    app_url="https://app.test",
    import_hubspot_client_id="cedesk-hub",
    import_hubspot_client_secret=SecretStr("cedesk-hub-secret"),
)
APP = OAuthApp("cedesk-hub", "cedesk-hub-secret")
CALLBACK = "https://api.test/api/v1/imports/oauth/hubspot/callback"


class HubSpot:
    def __init__(self) -> None:
        self.codes: dict[str, int] = {"code-1": 1234567}
        self.portal_of: dict[str, int] = {TOKEN: 1234567}
        self.n = 0
        self.forms: list[dict[str, str]] = []
        self.challenge_of: dict[str, str] = {}  # code -> the code_challenge its link carried

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/2026-03/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            self.forms.append(form)
            assert (form["client_id"], form["client_secret"]) == (APP.client_id, APP.client_secret)
            assert form["grant_type"] == "authorization_code" and form["redirect_uri"] == CALLBACK
            verifier = form.get("code_verifier", "")  # CeDesk always uses PKCE with HubSpot
            assert 43 <= len(verifier) <= 128, "PKCE code_verifier missing"
            if form["code"] in self.challenge_of:  # like HubSpot: S256(verifier) == challenge
                made = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                if made.rstrip(b"=").decode() != self.challenge_of[form["code"]]:
                    return httpx.Response(400, json={"status": "BAD_AUTH_CODE"})
            if form["code"] not in self.codes:
                return httpx.Response(400, json={"status": "BAD_AUTH_CODE"})
            self.n += 1
            token = f"hub-{self.n}"
            self.portal_of[token] = self.codes.pop(form["code"])
            return httpx.Response(
                200, json={"access_token": token, "refresh_token": f"hrt-{self.n}",
                           "expires_in": 1800, "token_type": "bearer"},
            )  # fmt: skip
        if request.url.host == "api.hubapi.com":
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            if token not in self.portal_of:
                return httpx.Response(401, json={})
            if request.url.path == "/account-info/v3/details":
                return httpx.Response(
                    200, json={**fixture("account"), "portalId": self.portal_of[token]}
                )
        return route(request)


@pytest.fixture
async def hub(app_sessionmaker: Sm) -> Any:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    fake = HubSpot()
    transport = httpx.MockTransport(fake)
    app.state.import_oauth_transport = oauth_connect.Transport(transport, allow)

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Any:
        assert name == "hubspot" and secret is not None
        return hubspot.make(
            settings, json.loads(secret), transport=transport, guard=allow, oauth_app=APP
        )

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build,
        oauth_apps={"hubspot": APP},
    )  # fmt: skip
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.desk_app = app  # type: ignore[attr-defined]
        c.fake = fake  # type: ignore[attr-defined]
        yield c


def _q(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def _connect(c: AsyncClient, w: dict[str, Any], code: str) -> dict[str, str]:
    url = ok(await c.post(f"{I}/oauth/hubspot/start", headers=w["admin"], json={}))[
        "authorize_url"]  # fmt: skip
    link = _q(url)
    assert url.startswith("https://app.hubspot.com/oauth/authorize?")
    assert link["redirect_uri"] == CALLBACK and "write" not in url
    assert link["code_challenge_method"] == "S256" and len(link["code_challenge"]) == 43
    c.fake.challenge_of[code] = link["code_challenge"]  # type: ignore[attr-defined]
    r = await c.get(f"{I}/oauth/hubspot/callback", params={"state": link["state"], "code": code})
    assert r.status_code == 303
    assert "hub-" not in r.headers["location"] and "hrt-" not in r.headers["location"]
    return await finish(c, r.headers["location"], w["admin"])


async def _run(c: AsyncClient, sm: Sm, w: dict[str, Any], conn: str) -> dict[str, Any]:
    started = ok(
        await c.post(
            f"{I}/connections/{conn}/run", headers=w["admin"],
            json={"kinds": ["contacts", "tickets"]},
        ),
        202,
    )  # fmt: skip
    await work(c, sm)
    return await run_state(c, w, started["id"])  # type: ignore[no-any-return]


async def test_hubspot_oauth_import_twice_and_a_second_portal_refused(
    hub: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm, fake = app_sessionmaker, hub.fake  # type: ignore[attr-defined]
    w = await desk(hub, sm)
    members = await sql(sm, w["ws"], "SELECT count(*) AS n FROM member")
    back = await _connect(hub, w, "code-1")
    assert back["import_oauth"] == "connected"
    conn = back["connection"]
    view = ok(await hub.get(f"{I}/connections/{conn}", headers=w["admin"]))
    assert view["label"] == "HubSpot account 1234567" and view["credentials_hint"] is None
    [row] = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection")
    assert row["settings"]["source_account"] == "1234567"
    assert (await _run(hub, sm, w, conn))["state"] == "done"
    first = await sql(
        sm, w["ws"],
        "SELECT source_id, assignee_id, fields->>'source_assignee' AS was FROM hd_ticket "
        "WHERE source = 'hubspot' ORDER BY source_id",
    )  # fmt: skip
    assert [t["source_id"] for t in first] == ["101", "102", "103"]
    assert first[0]["was"] == "Neha Rao <neha@acme.com>" and first[0]["assignee_id"] is None

    fake.codes["code-2"] = 1234567  # the same portal, connected again: nothing twice
    again = await _connect(hub, w, "code-2")
    assert again["import_oauth"] == "connected"
    assert (await _run(hub, sm, w, again["connection"]))["state"] == "done"
    rows = await sql(sm, w["ws"], "SELECT source_id FROM hd_ticket WHERE source = 'hubspot'")
    assert len(rows) == 3

    fake.codes["code-3"] = 7654321  # another portal: refused before anything is saved
    other = await _connect(hub, w, "code-3")
    assert other["import_oauth"] == "account_taken" and "connection" not in other
    assert len(await sql(sm, w["ws"], "SELECT id FROM hd_import_connection")) == 2
    assert await sql(sm, w["ws"], "SELECT count(*) AS n FROM member") == members
    await end_runs(sm, w["ws"])


async def test_hubspot_private_app_token_still_connects_and_is_bound(
    hub: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(hub, sm)
    r = await hub.post(
        f"{I}/connections", headers=w["admin"],
        json={"source": "hubspot", "settings": {}, "credentials": {"token": TOKEN}},
    )  # fmt: skip
    ok(r, 201)
    assert TOKEN not in r.text
    [row] = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection")
    assert row["settings"]["source_account"] == "1234567"
