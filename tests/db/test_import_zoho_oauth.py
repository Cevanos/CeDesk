"""Connecting Zoho Desk with CeDesk's own Zoho client, end to end with RLS on (remaining
importers plan, ZD-1..ZD-7): the data centre comes from Zoho's `location` (a fixed table,
never a typed host), the code is exchanged once at that data centre with the redirect URI,
the stored access token is used first (none of Zoho's 10 token requests per 10 minutes is
spent on connecting), an account with several organisations is asked which one, a second
organisation is refused, CA/SA/UK say so, the import runs twice without duplicates, and the
legacy Self Client still connects."""

import json
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from cedesk.helpdesk.service.imports import framework, oauth_connect, zoho
from cedesk.helpdesk.service.imports.oauth_tokens import OAuthApp
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_import_helpscout_oauth import finish
from tests.db.test_imports import I, desk, end_runs, run_state, sql, work
from tests.unit.test_import_zoho import REFRESH, SECRET, allow, route

pytestmark = pytest.mark.db

SETTINGS = Settings(
    sign_in_limit=100_000,
    api_url="https://api.test",
    app_url="https://app.test",
    import_zoho_client_id="cedesk-zoho",
    import_zoho_client_secret=SecretStr("cedesk-zoho-secret"),
)
APP = OAuthApp("cedesk-zoho", "cedesk-zoho-secret")
CALLBACK = "https://api.test/api/v1/imports/oauth/zoho/callback"


class Zoho:
    def __init__(self) -> None:
        self.codes: dict[str, list[dict[str, str]]] = {"code-1": [{"id": "6001"}]}
        self.orgs_of: dict[str, list[dict[str, str]]] = {}
        self.n = 0
        self.exchanges: list[tuple[str, dict[str, str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            form = dict(httpx.QueryParams(request.content.decode()))
            if form["grant_type"] != "authorization_code":
                return route(request)
            self.exchanges.append((request.url.host, form))
            assert (form["client_id"], form["client_secret"]) == (APP.client_id, APP.client_secret)
            assert form["redirect_uri"] == CALLBACK
            if form["code"] not in self.codes:
                return httpx.Response(200, json={"error": "invalid_code"})  # Zoho's 200 error
            self.n += 1
            token = f"zat-{self.n}"
            self.orgs_of[token] = self.codes.pop(form["code"])
            return httpx.Response(
                200, json={"access_token": token, "refresh_token": f"zrt-{self.n}",
                           "api_domain": "https://www.zohoapis.in", "token_type": "Bearer",
                           "expires_in": 3600},
            )  # fmt: skip
        token = request.headers.get("authorization", "").removeprefix("Zoho-oauthtoken ")
        if request.url.path == "/api/v1/organizations" and token in self.orgs_of:
            orgs = [{**o, "companyName": f"Org {o['id']}"} for o in self.orgs_of[token]]
            return httpx.Response(200, json={"data": orgs})
        return route(request)


@pytest.fixture(autouse=True)
def no_cached_tokens() -> Iterator[None]:
    zoho._TOKENS.clear()
    zoho._ORGS.clear()
    yield
    zoho._TOKENS.clear()
    zoho._ORGS.clear()


@pytest.fixture
async def zd(app_sessionmaker: Sm) -> Any:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    fake = Zoho()
    transport = httpx.MockTransport(fake)
    app.state.import_oauth_transport = oauth_connect.Transport(transport, allow)

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Any:
        assert name == "zoho" and secret is not None
        return zoho.make(
            dict(settings), json.loads(secret), transport=transport, guard=allow, oauth_app=APP
        )

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build,
        oauth_apps={"zoho": APP},
    )  # fmt: skip
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.desk_app = app  # type: ignore[attr-defined]
        c.fake = fake  # type: ignore[attr-defined]
        yield c


def _q(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def _connect(
    c: AsyncClient, w: dict[str, Any], code: str, location: str | None = "in",
    settings: dict[str, Any] | None = None,
) -> dict[str, str]:  # fmt: skip
    url = ok(
        await c.post(f"{I}/oauth/zoho/start", headers=w["admin"], json={"settings": settings or {}})
    )["authorize_url"]
    link = _q(url)
    assert link["redirect_uri"] == CALLBACK and link["access_type"] == "offline"
    params = {"state": link["state"], "code": code, "accounts-server": "https://evil.example"}
    if location is not None:
        params["location"] = location
    r = await c.get(f"{I}/oauth/zoho/callback", params=params)
    assert r.status_code == 303 and "zat-" not in r.headers["location"]
    assert "accounts-server" not in r.headers["location"]  # only location goes on
    return await finish(c, r.headers["location"], w["admin"])


async def test_zoho_oauth_import_twice_and_organisations(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm, fake = app_sessionmaker, zd.fake  # type: ignore[attr-defined]
    w = await desk(zd, sm)
    back = await _connect(zd, w, "code-1")
    assert back["import_oauth"] == "connected"
    host, form = fake.exchanges[0]
    assert host == "accounts.zoho.in" and form["grant_type"] == "authorization_code"
    conn = back["connection"]
    view = ok(await zd.get(f"{I}/connections/{conn}", headers=w["admin"]))
    assert view["label"] == "Org 6001 (desk.zoho.in)" and view["credentials_hint"] is None
    [row] = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection")
    assert row["settings"]["source_account"] == "6001" and row["settings"]["region"] == "in"

    body = {"kinds": ["contacts", "tickets"]}
    started = ok(await zd.post(f"{I}/connections/{conn}/run", headers=w["admin"], json=body), 202)
    await work(zd, sm)
    assert (await run_state(zd, w, started["id"]))["state"] == "done"
    first = await sql(
        sm, w["ws"],
        "SELECT source_id, fields->>'source_assignee' AS was FROM hd_ticket "
        "WHERE source = 'zoho' ORDER BY source_id",
    )  # fmt: skip
    assert len(first) == 2 and first[0]["was"] == "Neha <neha@acme.com>"

    fake.codes["code-2"] = [{"id": "6001"}]  # the same organisation again: nothing twice
    again = (await _connect(zd, w, "code-2"))["connection"]
    zoho._TOKENS.clear()
    started = ok(await zd.post(f"{I}/connections/{again}/run", headers=w["admin"], json=body), 202)
    await work(zd, sm)
    assert (await run_state(zd, w, started["id"]))["state"] == "done"
    assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_ticket WHERE source = 'zoho'")) == 2

    fake.codes["code-3"] = [{"id": "6001"}, {"id": "7001"}]  # several: asked which one
    zoho._ORGS.clear()
    assert (await _connect(zd, w, "code-3"))["import_oauth"] == "pick_org"
    fake.codes["code-4"] = [{"id": "6001"}, {"id": "7001"}]
    zoho._ORGS.clear()
    picked = await _connect(zd, w, "code-4", settings={"org_id": "7001"})
    assert picked["import_oauth"] == "account_taken"  # another organisation: refused
    assert len(await sql(sm, w["ws"], "SELECT id FROM hd_import_connection")) == 2
    await end_runs(sm, w["ws"])


async def test_zoho_data_centres_come_only_from_location(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm, fake = app_sessionmaker, zd.fake  # type: ignore[attr-defined]
    w = await desk(zd, sm)
    for location in (None, "evil.example", "zohocloud.ca"):
        fake.codes["code-x"] = [{"id": "6001"}]
        assert (await _connect(zd, w, "code-x", location))["import_oauth"] == "refused"
    assert fake.exchanges == []  # no code was sent anywhere
    fake.codes["code-eu"] = [{"id": "6001"}]
    await _connect(zd, w, "code-eu", "eu")
    assert fake.exchanges[-1][0] == "accounts.zoho.eu"
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_import_connection") != []
    # Canada, Saudi Arabia, UK and China: from Zoho's documented data-centre domains (not yet
    # tried on a live account); Canada's is zohocloud.ca.
    for location, accounts in (
        ("ca", "accounts.zohocloud.ca"),
        ("sa", "accounts.zoho.sa"),
        ("uk", "accounts.zoho.uk"),
        ("cn", "accounts.zoho.com.cn"),
    ):
        other = await desk(zd, sm)
        fake.codes[f"code-{location}"] = [{"id": "6001"}]
        got = await _connect(zd, other, f"code-{location}", location)
        assert got["import_oauth"] == "connected" and fake.exchanges[-1][0] == accounts
        [row] = await sql(sm, other["ws"], "SELECT settings FROM hd_import_connection")
        assert row["settings"]["region"] == location


async def test_the_legacy_self_client_still_connects(zd: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    creds = {"client_id": "1000.CLIENT", "client_secret": SECRET, "refresh_token": REFRESH}
    r = await zd.post(
        f"{I}/connections", headers=w["admin"],
        json={"source": "zoho", "settings": {"region": "in"}, "credentials": creds},
    )  # fmt: skip
    ok(r, 201)
    assert SECRET not in r.text and REFRESH not in r.text
    [row] = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection")
    assert row["settings"]["source_account"] == "6001"
