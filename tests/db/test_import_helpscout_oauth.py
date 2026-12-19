"""Connecting Help Scout with its sign-in page, end to end with RLS on (remaining importers
plan, HS-1..HS-5): the consent link, the callback (code exchanged once, tokens sealed, never
shown), the account bound by Help Scout's `companyId`, a second account refused, a reconnect
to another account refused, renewed tokens (with a rotated refresh token) sealed at once by
the worker, a second run that makes nothing twice, the historical assignee kept by name, no
member ever created, and the legacy app id and secret still accepted."""

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from cedesk.helpdesk.service.imports import framework, helpscout, oauth_connect
from cedesk.helpdesk.service.imports.oauth_tokens import OAuthApp
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_imports import I, desk, end_runs, run_state, sql, work
from tests.unit.test_import_helpscout import SECRET, Fake, fx, no_guard

pytestmark = pytest.mark.db

SETTINGS = Settings(
    sign_in_limit=100_000,
    api_url="https://api.test",
    app_url="https://app.test",
    import_helpscout_client_id="cedesk-hs",
    import_helpscout_client_secret=SecretStr("cedesk-hs-secret"),
)
APP = OAuthApp("cedesk-hs", "cedesk-hs-secret")


class HelpScout(Fake):
    """Help Scout's APIs and its token endpoint: one-time codes, refresh grants (each answer
    rotates the refresh token), and the client-credentials grant of the legacy way."""

    def __init__(self) -> None:
        super().__init__()
        self.codes: dict[str, int] = {"code-1": 12345}
        self.company = 12345
        self.refresh_tokens: set[str] = set()
        self.grants: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v2/oauth2/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            self.grants.append(form["grant_type"])
            if form["grant_type"] == "client_credentials":
                return super().__call__(request)
            self.requests.append(request)
            assert form["client_id"] == "cedesk-hs" and form["client_secret"] == "cedesk-hs-secret"
            assert "redirect_uri" not in form  # Help Scout takes it from the app's settings
            if form["grant_type"] == "authorization_code":
                if form.get("code") not in self.codes:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.company = self.codes.pop(form["code"])  # a code works once
            elif form.get("refresh_token") not in self.refresh_tokens:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.tokens += 1
            self.valid = f"tok-{self.tokens}"
            refresh = f"rt-{self.tokens}"
            self.refresh_tokens = {refresh}  # the old one stops working
            return httpx.Response(
                200, json={"access_token": self.valid, "refresh_token": refresh,
                           "expires_in": 172800, "token_type": "bearer"},
            )  # fmt: skip
        if request.url.path == "/v2/users/me":
            self.requests.append(request)
            if request.headers.get("authorization") != f"Bearer {self.valid}":
                return httpx.Response(401, json={})
            return httpx.Response(200, json={**fx("user_me"), "companyId": self.company})
        return super().__call__(request)


@pytest.fixture
async def hs(app_sessionmaker: Sm) -> Any:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    fake = HelpScout()
    transport = httpx.MockTransport(fake)
    app.state.import_oauth_transport = oauth_connect.Transport(transport, no_guard)

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Any:
        assert name == "helpscout" and secret is not None
        return helpscout.make(
            settings, json.loads(secret), transport=transport, guard=no_guard, oauth_app=APP
        )

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build,
        oauth_apps={"helpscout": APP},
    )  # fmt: skip
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.desk_app = app  # type: ignore[attr-defined]
        c.fake = fake  # type: ignore[attr-defined]
        yield c


def _q(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def finish(c: AsyncClient, where: str, headers: Mapping[str, str]) -> dict[str, str]:
    """What the app does on `?import_oauth=finish`: posts the fragment's answer, signed in.
    Gives back the same keys a redirect's query has (import_oauth, source, connection)."""
    back_to = _q(where)
    if back_to["import_oauth"] != "finish":
        return back_to
    answer = {k: v[0] for k, v in parse_qs(urlsplit(where).fragment).items()}
    r = await c.post(f"{I}/oauth/{back_to['source']}/finish", headers=headers, json=answer)
    done = ok(r)
    out = {"import_oauth": done["result"], "source": back_to["source"]}
    if done["connection_id"]:
        out["connection"] = done["connection_id"]
    return out


async def _connect(
    c: AsyncClient, w: dict[str, Any], code: str = "code-1", body: dict[str, Any] | None = None
) -> dict[str, str]:
    started = ok(await c.post(f"{I}/oauth/helpscout/start", headers=w["admin"], json=body or {}))
    link = _q(started["authorize_url"])
    assert link["client_id"] == "cedesk-hs" and "client_secret" not in started["authorize_url"]
    r = await c.get(f"{I}/oauth/helpscout/callback", params={"state": link["state"], "code": code})
    assert r.status_code == 303, r.text
    where = r.headers["location"]
    assert where.startswith("https://app.test/settings/imports?")
    assert urlsplit(where).query.startswith("import_oauth=finish&")
    for secret in ("tok-", "rt-", "cedesk-hs-secret"):
        assert secret not in where
    assert code not in urlsplit(where).query  # the code rides only in the fragment
    return await finish(c, where, w["admin"])


async def _sealed(c: AsyncClient, sm: Sm, ws: UUID, conn: str) -> dict[str, str]:
    [row] = await sql(
        sm, ws, "SELECT credentials_sealed FROM hd_import_connection WHERE id = :id", id=conn
    )
    importers: framework.Importers = c.desk_app.state.importers  # type: ignore[attr-defined]
    plain = importers.sealer.open(
        row["credentials_sealed"], bound_to=f"{ws}:import:{conn}:credentials"
    )
    found: dict[str, str] = json.loads(plain)
    return found


async def test_connect_with_the_sign_in_page_then_import_twice(
    hs: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm, fake = app_sessionmaker, hs.fake  # type: ignore[attr-defined]
    w = await desk(hs, sm)
    offered = ok(await hs.get(f"{I}/oauth", headers=w["admin"]))
    assert {o["source"]: o["available"] for o in offered} == {
        "helpscout": True, "hubspot": False, "zoho": False}  # fmt: skip
    members = await sql(sm, w["ws"], "SELECT count(*) AS n FROM member")

    back = await _connect(hs, w)
    assert back["import_oauth"] == "connected" and back["source"] == "helpscout"
    conn = back["connection"]
    listed = (await hs.get(f"{I}/connections", headers=w["admin"])).text
    for secret in ("tok-1", "rt-1"):
        assert secret not in listed
    view = ok(await hs.get(f"{I}/connections/{conn}", headers=w["admin"]))
    assert view["label"] == "Help Scout (sam@example.com)" and view["credentials_hint"] is None
    [row] = await sql(
        sm, w["ws"], "SELECT settings FROM hd_import_connection WHERE id = :i", i=conn
    )
    assert row["settings"]["source_account"] == "12345"
    sealed = await _sealed(hs, sm, w["ws"], conn)
    assert sealed["auth"] == "oauth" and sealed["refresh_token"] == "rt-1"

    fake.expire()  # the stored access token is refused: renewed, and the new one sealed
    ok(await hs.post(f"{I}/connections/{conn}/dry-run", headers=w["admin"], json={}))
    sealed = await _sealed(hs, sm, w["ws"], conn)
    assert sealed["refresh_token"] == "rt-2" and sealed["access_token"] == "tok-2"
    assert fake.grants == ["authorization_code", "refresh_token"]

    started = ok(
        await hs.post(
            f"{I}/connections/{conn}/run",
            headers=w["admin"],
            json={"kinds": ["contacts", "tickets"]},
        ),
        202,
    )
    await work(hs, sm)
    run = await run_state(hs, w, started["id"])
    assert run["state"] == "done", run

    tickets = await sql(
        sm, w["ws"],
        "SELECT source_id, assignee_id, fields->>'source_assignee' AS was FROM hd_ticket "
        "WHERE source = 'helpscout' ORDER BY source_id",
    )  # fmt: skip
    assert tickets
    assigned = [t for t in tickets if t["was"]]
    assert assigned and assigned[0]["was"] == "Sam Agent <sam@example.com>"
    assert all(t["assignee_id"] is None for t in tickets)

    fake.codes["code-2"] = 12345  # the same Help Scout account, connected again later
    back = await _connect(hs, w, "code-2")
    assert back["import_oauth"] == "connected"
    again = ok(
        await hs.post(
            f"{I}/connections/{back['connection']}/run", headers=w["admin"],
            json={"kinds": ["contacts", "tickets"]},
        ),
        202,
    )  # fmt: skip
    await work(hs, sm)
    assert (await run_state(hs, w, again["id"]))["state"] == "done"
    after = await sql(sm, w["ws"], "SELECT source_id FROM hd_ticket WHERE source = 'helpscout'")
    assert sorted(r["source_id"] for r in after) == sorted(t["source_id"] for t in tickets)
    assert await sql(sm, w["ws"], "SELECT count(*) AS n FROM member") == members
    await end_runs(sm, w["ws"])


async def test_refusals_land_on_clear_results(hs: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(hs, sm)
    cb = f"{I}/oauth/helpscout/callback"
    for params, result in (
        ({"state": "forged.mac", "code": "code-1"}, "expired"),
        ({}, "expired"),
    ):
        r = await hs.get(cb, params=params)
        assert _q(r.headers["location"])["import_oauth"] == result
    state = _q(ok(await hs.post(f"{I}/oauth/helpscout/start", headers=w["admin"], json={}))[
        "authorize_url"])["state"]  # fmt: skip
    r = await hs.get(cb, params={"state": state, "error": "access_denied"})
    assert _q(r.headers["location"])["import_oauth"] == "denied"
    r = await hs.get(cb, params={"state": state, "code": "never-issued"})
    assert (await finish(hs, r.headers["location"], w["admin"]))["import_oauth"] == "refused"
    other = await hs.get(f"{I}/oauth/hubspot/callback", params={"state": state, "code": "x"})
    assert _q(other.headers["location"])["import_oauth"] == "expired"  # not this source's link
    assert (
        await hs.post(f"{I}/oauth/helpscout/start", headers=w["asha"], json={})
    ).status_code == 403
    assert (
        await hs.post(f"{I}/oauth/hubspot/start", headers=w["admin"], json={})
    ).status_code == 503
    assert await sql(sm, w["ws"], "SELECT id FROM hd_import_connection") == []


async def test_a_second_help_scout_account_is_refused(
    hs: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm, fake = app_sessionmaker, hs.fake  # type: ignore[attr-defined]
    w = await desk(hs, sm)
    first = (await _connect(hs, w))["connection"]
    ok(await hs.post(f"{I}/connections/{first}/run", headers=w["admin"],
                     json={"kinds": ["contacts"]}), 202)  # fmt: skip
    await work(hs, sm)
    fake.codes["code-2"] = 99999  # another Help Scout account approves CeDesk
    back = await _connect(hs, w, "code-2")
    assert back["import_oauth"] == "account_taken"
    rows = await sql(sm, w["ws"], "SELECT id FROM hd_import_connection")
    assert [str(r["id"]) for r in rows] == [first]  # nothing was saved

    fake.codes["code-3"] = 12345  # the first account again: a new open connection
    second = (await _connect(hs, w, "code-3"))["connection"]
    assert second != first
    kept = (await _sealed(hs, sm, w["ws"], second))["refresh_token"]

    fake.codes["code-4"] = 99999  # reconnecting it reaches the other account: refused
    back = await _connect(hs, w, "code-4", {"connection_id": second})
    assert back["import_oauth"] == "wrong_account" and back["connection"] == second
    assert (await _sealed(hs, sm, w["ws"], second))["refresh_token"] == kept

    fake.codes["code-5"] = 12345  # the same account: new tokens, same connection
    back = await _connect(hs, w, "code-5", {"connection_id": second})
    assert back["import_oauth"] == "connected" and back["connection"] == second
    assert (await _sealed(hs, sm, w["ws"], second))["refresh_token"] == f"rt-{fake.tokens}"
    closed = await hs.post(
        f"{I}/oauth/helpscout/start", headers=w["admin"], json={"connection_id": first}
    )
    assert closed.status_code == 409  # the first one was closed when its run ended
    await end_runs(sm, w["ws"])


async def test_the_legacy_app_id_and_secret_still_connect(
    hs: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(hs, sm)
    r = await hs.post(
        f"{I}/connections", headers=w["admin"],
        json={"source": "helpscout", "settings": {},
              "credentials": {"app_id": "app-1", "app_secret": SECRET}},
    )  # fmt: skip
    conn = ok(r, 201)
    assert SECRET not in r.text and conn["credentials_hint"] == SECRET[-4:]
    [row] = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection")
    assert row["settings"]["source_account"] == "12345"
    assert hs.fake.grants == ["client_credentials"]  # type: ignore[attr-defined]
