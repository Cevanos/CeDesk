"""Final verification of the Help Scout, HubSpot and Zoho Desk OAuth work (remaining
importers plan, final gate), with RLS on and the real connectors against recorded-shape fakes:

- the callback against every way the token endpoint can fail (400, 401, 429, 500, a timeout,
  JSON that isn't, an answer with no token, Zoho's 200-with-error), a callback sent twice, a
  state that was changed, a member who was deactivated or lost Admin in between;
- isolation: one source account per workspace, the same or other accounts in other
  workspaces allowed, no reconnecting another workspace's connection;
- two connectors of one connection renewing at once: one renewal, the newest refresh token
  sealed, both go on (the framework's coordinator);
- no token, code or secret in the logs, the audit log, the connection history or any API
  answer;
- for each platform through OAuth: first import, the same import again, a resume after the
  source failed mid-run, and a sync look, with nothing made twice and the historical
  assignee kept.
"""

import asyncio
import dataclasses
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.helpdesk.domain.imports import RetryPolicy
from cedesk.helpdesk.service.imports import framework, helpscout, hubspot, oauth_connect, zoho
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db import test_import_helpscout_oauth as hs_mod
from tests.db import test_import_hubspot_oauth as hub_mod
from tests.db import test_import_zoho_oauth as zd_mod
from tests.db.helpers import Sm, ok
from tests.db.test_imports import I, desk, end_runs, run_state, sql, work
from tests.unit.test_import_helpscout import no_guard

pytestmark = pytest.mark.db

ONE_TRY = RetryPolicy(attempts=1, base_seconds=30, max_seconds=3600)


def server_logs(caplog: pytest.LogCaptureFixture) -> str:
    """What the server wrote: every logger but the test's own HTTP client (`httpx` logs each
    request it sends, callback URL included; CeDesk's request log keeps only the route)."""
    return "\n".join(
        f"{r.name} {r.getMessage()} {r.exc_text or ''}"
        for r in caplog.records
        if not r.name.startswith(("httpx", "httpcore"))
    )


@pytest.fixture(autouse=True)
def no_cached_zoho_tokens() -> Any:
    zoho._TOKENS.clear()
    zoho._ORGS.clear()
    yield
    zoho._TOKENS.clear()
    zoho._ORGS.clear()


@dataclasses.dataclass
class Platform:
    source: str
    settings: Settings
    fake: Any
    make: Callable[..., Any]
    app: Any
    first_code: str
    tickets_path: str  # the ticket list, failed on purpose for the resume
    location: str | None = None
    down: bool = False
    seen: list[httpx.Request] = dataclasses.field(default_factory=list)
    raise_on_token: Exception | None = None
    token_answer: httpx.Response | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        token_paths = ("/v2/oauth2/token", "/oauth/2026-03/token", "/oauth/v2/token")
        if request.method == "POST" and request.url.path in token_paths:
            if self.raise_on_token is not None:
                raise self.raise_on_token
            if self.token_answer is not None:
                return self.token_answer
        if self.down and request.url.path == self.tickets_path:
            return httpx.Response(503, json={})
        response: httpx.Response = self.fake(request)
        return response


def platform(source: str) -> Platform:
    if source == "helpscout":
        return Platform("helpscout", hs_mod.SETTINGS, hs_mod.HelpScout(), helpscout.make,
                        hs_mod.APP, "code-1", "/v2/conversations")  # fmt: skip
    if source == "hubspot":
        return Platform("hubspot", hub_mod.SETTINGS, hub_mod.HubSpot(), hubspot.make,
                        hub_mod.APP, "code-1", "/crm/v3/objects/tickets")  # fmt: skip
    return Platform("zoho", zd_mod.SETTINGS, zd_mod.Zoho(), zoho.make, zd_mod.APP, "code-1",
                    "/api/v1/tickets", location="in")  # fmt: skip


async def client(p: Platform, sm: Sm) -> AsyncClient:
    app = create_app(p.settings)
    app.state.sessionmaker = sm
    transport = httpx.MockTransport(p.handler)
    app.state.import_oauth_transport = oauth_connect.Transport(transport, no_guard)

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Any:
        assert name == p.source and secret is not None
        return p.make(
            dict(settings), json.loads(secret), transport=transport, guard=no_guard,
            oauth_app=p.app,
        )  # fmt: skip

    app.state.importers = framework.make_importers(
        p.settings.secret_key.get_secret_value(), app.state.store, build=build,
        oauth_apps={p.source: p.app}, retry=ONE_TRY,
    )  # fmt: skip
    c = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    c.desk_app = app  # type: ignore[attr-defined]
    return c


def _q(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def start(c: AsyncClient, p: Platform, w: dict[str, Any], **body: Any) -> str:
    url = ok(await c.post(f"{I}/oauth/{p.source}/start", headers=w["admin"], json=body))[
        "authorize_url"]  # fmt: skip
    return _q(url)["state"]


async def back(
    c: AsyncClient, p: Platform, w: dict[str, Any], state: str | None, code: str | None,
    **extra: str,
) -> dict[str, str]:  # fmt: skip
    """The vendor's redirect, then the app finishing it signed in as `w`'s Admin."""
    params = {k: v for k, v in {"state": state, "code": code}.items() if v is not None}
    if p.location:
        params["location"] = p.location
    params.update(extra)
    r = await c.get(f"{I}/oauth/{p.source}/callback", params=params)
    assert r.status_code == 303, r.text
    return await hs_mod.finish(c, r.headers["location"], w["admin"])


async def finish_raw(
    c: AsyncClient, p: Platform, headers: Mapping[str, str], state: str, code: str
) -> httpx.Response:
    """The vendor's redirect, then `finish` posted with `headers` (any answer)."""
    params = {"state": state, "code": code, **({"location": p.location} if p.location else {})}
    r = await c.get(f"{I}/oauth/{p.source}/callback", params=params)
    assert r.status_code == 303 and _q(r.headers["location"])["import_oauth"] == "finish"
    answer = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).fragment).items()}
    return await c.post(f"{I}/oauth/{p.source}/finish", headers=dict(headers), json=answer)


def add_code(p: Platform, code: str, account: Any) -> None:
    if p.source == "zoho":
        p.fake.codes[code] = [{"id": str(account)}]
    else:
        p.fake.codes[code] = int(account)


ACCOUNT = {"helpscout": 12345, "hubspot": 1234567, "zoho": 6001}
OTHER = {"helpscout": 99999, "hubspot": 7654321, "zoho": 7001}
SOURCES = ("helpscout", "hubspot", "zoho")


# The callback against a token endpoint that fails ---------------------------------------


TOKEN_FAILURES: list[tuple[str, httpx.Response | Exception, str]] = [
    ("400", httpx.Response(400, json={"error": "invalid_grant"}), "refused"),
    ("401", httpx.Response(401, json={"error": "invalid_client"}), "refused"),
    ("429", httpx.Response(429, headers={"Retry-After": "30"}), "try_again"),
    ("500", httpx.Response(500, text="oops"), "try_again"),
    ("timeout", httpx.ReadTimeout("slow"), "try_again"),
    ("not json", httpx.Response(200, text="<html>"), "try_again"),
    ("no token", httpx.Response(200, json={"token_type": "bearer"}), "refused"),
    ("200 error", httpx.Response(200, json={"error": "invalid_code"}), "refused"),
]


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize(
    ("name", "answer", "result"), TOKEN_FAILURES, ids=[t[0] for t in TOKEN_FAILURES]
)
async def test_a_failing_token_endpoint_lands_on_a_clear_result_and_saves_nothing(
    app_sessionmaker: Sm, source: str, name: str, answer: Any, result: str,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    sm, p = app_sessionmaker, platform(source)
    if isinstance(answer, Exception):
        p.raise_on_token = answer
    else:
        p.token_answer = answer
    caplog.set_level(logging.DEBUG)
    async with await client(p, sm) as c:
        w = await desk(c, sm)
        got = await back(c, p, w, await start(c, p, w), "code-1")
        assert got["import_oauth"] == result, name
        assert await sql(sm, w["ws"], "SELECT id FROM hd_import_connection") == []
    logged = server_logs(caplog)
    for secret in ("code-1", p.app.client_secret):
        assert secret not in logged


# The state and who it belongs to ---------------------------------------------------------


@pytest.mark.parametrize("source", SOURCES)
async def test_states_that_were_changed_reused_or_outlived_their_admin_are_refused(
    app_sessionmaker: Sm, source: str
) -> None:
    sm, p = app_sessionmaker, platform(source)
    async with await client(p, sm) as c:
        w = await desk(c, sm)
        other = await desk(c, sm)
        state = await start(c, p, w)
        body, mac = state.split(".")
        payload = json.loads(__import__("base64").urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        payload["w"] = str(other["ws"])  # moved to another workspace: the signature breaks
        forged = __import__("base64").urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()  # fmt: skip
        assert (await back(c, p, w, f"{forged}.{mac}", "code-1"))["import_oauth"] == "expired"
        assert (await back(c, p, w, None, "code-1"))["import_oauth"] == "expired"
        assert (await back(c, p, w, state, None))["import_oauth"] == "denied"
        assert (await back(c, p, w, state, None, error="access_denied"))["import_oauth"] == "denied"

        first = await back(c, p, w, state, "code-1")  # works once...
        assert first["import_oauth"] == "connected"
        again = await back(c, p, w, state, "code-1")  # ...the same answer sent again does nothing
        assert again["import_oauth"] in ("refused", "account_taken")
        assert len(await sql(sm, w["ws"], "SELECT id FROM hd_import_connection")) == 1

        # The Admin who started it is demoted, then deactivated, before coming back.
        later = await start(c, p, w)
        add_code(p, "code-2", ACCOUNT[source])
        await sql(sm, w["ws"], "UPDATE member SET role = 'agent' WHERE email = 'admin@example.com'")
        assert (await finish_raw(c, p, w["admin"], later, "code-2")).status_code == 403
        await sql(sm, w["ws"], "UPDATE member SET role = 'admin', is_active = false "
                               "WHERE email = 'admin@example.com'")  # fmt: skip
        assert (await finish_raw(c, p, w["admin"], later, "code-2")).status_code == 401
        assert len(await sql(sm, w["ws"], "SELECT id FROM hd_import_connection")) == 1

        # Another workspace's connection can't be named for a reconnect.
        own = (await sql(sm, w["ws"], "SELECT id FROM hd_import_connection"))[0]["id"]
        r = await c.post(
            f"{I}/oauth/{source}/start", headers=other["admin"], json={"connection_id": str(own)}
        )
        assert r.status_code == 404
        assert (await c.post(f"{I}/oauth/{source}/start", headers=other["asha"], json={})
                ).status_code == 403  # fmt: skip
        await end_runs(sm, w["ws"])


# A consent link that reaches someone else ------------------------------------------------


@pytest.mark.parametrize("source", SOURCES)
async def test_a_consent_link_finished_by_anyone_but_its_starter_saves_nothing(
    app_sessionmaker: Sm, source: str
) -> None:
    """An Admin starts a connection and sends the vendor's link to someone else, who approves
    it: their account must not land in the sender's workspace."""
    sm, p = app_sessionmaker, platform(source)
    async with await client(p, sm) as c:
        sender, victim = await desk(c, sm), await desk(c, sm)
        state = await start(c, p, sender)

        # The vendor's redirect alone saves nothing, and finishing needs a sign-in.
        params = {"state": state, "code": "code-1", **({"location": p.location} if p.location
                                                       else {})}  # fmt: skip
        r = await c.get(f"{I}/oauth/{p.source}/callback", params=params)
        assert r.status_code == 303 and "set-cookie" not in r.headers
        assert (await finish_raw(c, p, {}, state, "code-1")).status_code == 401

        # The victim, signed in to their own workspace, finishes it: refused.
        r = await finish_raw(c, p, victim["admin"], state, "code-1")
        assert ok(r) == {"result": "wrong_member", "connection_id": None}
        # Another Admin of the sender's own workspace: refused too.
        await sql(sm, sender["ws"], "UPDATE member SET role = 'admin' "
                                    "WHERE email = 'asha@example.com'")  # fmt: skip
        r = await finish_raw(c, p, sender["asha"], state, "code-1")
        assert ok(r) == {"result": "wrong_member", "connection_id": None}
        for ws in (sender["ws"], victim["ws"]):
            assert await sql(sm, ws, "SELECT id FROM hd_import_connection") == []
        assert not [g for g in getattr(p.fake, "grants", []) if g == "authorization_code"]

        # The member who started it still finishes it.
        assert (await back(c, p, sender, state, "code-1"))["import_oauth"] == "connected"
        assert len(await sql(sm, sender["ws"], "SELECT id FROM hd_import_connection")) == 1
        await end_runs(sm, sender["ws"])


# Isolation: one source account per workspace ---------------------------------------------


@pytest.mark.parametrize("source", SOURCES)
async def test_accounts_are_kept_apart_per_workspace(app_sessionmaker: Sm, source: str) -> None:
    sm, p = app_sessionmaker, platform(source)
    async with await client(p, sm) as c:
        a, b = await desk(c, sm), await desk(c, sm)
        conn_a = (await back(c, p, a, await start(c, p, a), "code-1"))["connection"]
        body = {"kinds": ["contacts"]}
        ok(await c.post(f"{I}/connections/{conn_a}/run", headers=a["admin"], json=body), 202)
        await work(c, sm)

        add_code(p, "code-b1", OTHER[source])  # another account, in another workspace: fine
        assert (await back(c, p, b, await start(c, p, b), "code-b1"))["import_oauth"] == "connected"
        add_code(p, "code-a2", ACCOUNT[source])  # the same account again in A: fine
        assert (await back(c, p, a, await start(c, p, a), "code-a2"))["import_oauth"] == "connected"
        add_code(p, "code-a3", OTHER[source])  # B's account in A, where A has data: refused
        assert (await back(c, p, a, await start(c, p, a), "code-a3"))[
            "import_oauth"
        ] == "account_taken"

        rows_a = await sql(
            sm, a["ws"], "SELECT settings->>'source_account' AS acc FROM hd_import_connection"
        )
        rows_b = await sql(
            sm, b["ws"], "SELECT settings->>'source_account' AS acc FROM hd_import_connection"
        )
        assert {r["acc"] for r in rows_a} == {str(ACCOUNT[source])}
        assert {r["acc"] for r in rows_b} == {str(OTHER[source])}
        await end_runs(sm, a["ws"])
        await end_runs(sm, b["ws"])


# Two connectors renewing at once ---------------------------------------------------------


async def test_two_connectors_of_one_connection_renew_once(app_sessionmaker: Sm) -> None:
    """Help Scout rotates the refresh token and (in this fake) accepts each one once."""
    sm, p = app_sessionmaker, platform("helpscout")
    async with await client(p, sm) as c:
        w = await desk(c, sm)
        conn = (await back(c, p, w, await start(c, p, w), "code-1"))["connection"]
        importers: framework.Importers = c.desk_app.state.importers  # type: ignore[attr-defined]
        [row] = await sql(sm, w["ws"], "SELECT * FROM hd_import_connection WHERE id = :i", i=conn)
        one = await framework._build(importers, w["ws"], row, sm)
        two = await framework._build(importers, w["ws"], row, sm)
        p.fake.expire()  # both hold the same stored token; it is refused from now on
        before = p.fake.grants.count("refresh_token")
        infos = await asyncio.gather(one.check(), two.check())
        assert [i.account_id for i in infos] == ["12345", "12345"]
        assert p.fake.grants.count("refresh_token") - before == 1
        sealed = await hs_mod._sealed(c, sm, w["ws"], conn)
        assert (
            sealed["refresh_token"] == f"rt-{p.fake.tokens}"
            and sealed["access_token"] == p.fake.valid
        )


# No secret anywhere ----------------------------------------------------------------------


@pytest.mark.parametrize("source", SOURCES)
async def test_no_token_code_or_secret_shows_anywhere(
    app_sessionmaker: Sm, source: str, caplog: pytest.LogCaptureFixture
) -> None:
    sm, p = app_sessionmaker, platform(source)
    caplog.set_level(logging.DEBUG)
    async with await client(p, sm) as c:
        w = await desk(c, sm)
        back_to = await back(c, p, w, await start(c, p, w), "code-1")
        conn = back_to["connection"]
        body = {"kinds": ["contacts", "tickets"]}
        run = ok(await c.post(f"{I}/connections/{conn}/run", headers=w["admin"], json=body), 202)
        await work(c, sm)
        answers = [
            (await c.get(f"{I}/connections", headers=w["admin"])).text,
            (await c.get(f"{I}/connections/{conn}", headers=w["admin"])).text,
            (await c.get(f"{I}/runs/{run['id']}", headers=w["admin"])).text,
            (await c.get(f"{I}/history", headers=w["admin"])).text,
            (await c.get(f"{I}/oauth", headers=w["admin"])).text,
            json.dumps(back_to),
        ]
        stored = await sql(
            sm, w["ws"],
            "SELECT (SELECT coalesce(json_agg(a), '[]') FROM hd_audit a)::text AS audit, "
            "(SELECT coalesce(json_agg(e), '[]') FROM hd_import_event e)::text AS events, "
            "(SELECT coalesce(json_agg(r.counts), '[]') FROM hd_import_run r)::text AS runs, "
            "(SELECT coalesce(json_agg(c.settings), '[]') FROM hd_import_connection c)::text AS s",
        )  # fmt: skip
    secrets = ["code-1", p.app.client_secret]
    secrets += {"helpscout": ["tok-1", "rt-1"], "hubspot": ["hub-1", "hrt-1"],
                "zoho": ["zat-1", "zrt-1"]}[source]  # fmt: skip
    haystack = "\n".join([*answers, server_logs(caplog), *stored[0].values()])
    for secret in secrets:
        assert secret not in haystack, secret
    await end_runs(sm, w["ws"])


# First import, again, resume, sync -------------------------------------------------------


async def _counts(sm: Sm, ws: UUID, source: str) -> dict[str, Any]:
    [row] = await sql(
        sm, ws,
        "SELECT (SELECT count(*) FROM hd_ticket WHERE source = :s) AS tickets, "
        "(SELECT count(DISTINCT source_id) FROM hd_ticket WHERE source = :s) AS unique_tickets, "
        "(SELECT count(*) FROM hd_message m JOIN hd_ticket t ON t.id = m.ticket_id "
        " WHERE t.source = :s) AS messages, "
        "(SELECT count(*) FROM hd_contact) AS contacts, "
        "(SELECT count(*) FROM hd_import_map WHERE source = :s AND kind = 'contact') AS mapped, "
        "(SELECT count(DISTINCT local_id) FROM hd_import_map WHERE source = :s "
        " AND kind = 'contact') AS mapped_unique, "
        "(SELECT count(email) - count(DISTINCT lower(email)) FROM hd_contact) AS same_email, "
        "(SELECT count(*) FROM hd_attachment) AS files, "
        "(SELECT count(*) FROM member) AS members, "
        "(SELECT string_agg(fields->>'source_assignee', ',' ORDER BY source_id) FROM hd_ticket "
        " WHERE source = :s) AS assignees",
        s=source,
    )  # fmt: skip
    return dict(row)


async def _pass(c: AsyncClient, sm: Sm, ws: UUID) -> None:
    await sql(sm, ws, "UPDATE hd_import_run SET next_run_at = now() WHERE state <> 'failed'")
    await work(c, sm)


@pytest.mark.parametrize("source", SOURCES)
async def test_first_import_again_resume_and_sync_make_nothing_twice(
    app_sessionmaker: Sm, source: str
) -> None:
    sm, p = app_sessionmaker, platform(source)
    async with await client(p, sm) as c:
        w = await desk(c, sm)
        ws = w["ws"]
        body = {"kinds": ["contacts", "tickets"]}

        # 1. First import, interrupted: the ticket list fails (503) every time, after the
        #    contacts are in; the run fails, then is resumed once the source is back.
        conn = (await back(c, p, w, await start(c, p, w), "code-1"))["connection"]
        p.down = True
        run = ok(await c.post(f"{I}/connections/{conn}/run", headers=w["admin"], json=body), 202)
        for _ in range(4):
            await _pass(c, sm, ws)
        failed = await run_state(c, w, run["id"])
        assert failed["state"] == "failed", failed
        partial = await _counts(sm, ws, source)
        assert partial["tickets"] == 0 and partial["contacts"] > 0
        p.down = False
        ok(await c.post(f"{I}/runs/{run['id']}/resume", headers=w["admin"]), 202)
        await _pass(c, sm, ws)
        assert (await run_state(c, w, run["id"]))["state"] == "done"
        first = await _counts(sm, ws, source)
        assert first["tickets"] > 0 and first["tickets"] == first["unique_tickets"]
        # The resume made no contact twice: one CeDesk contact per source contact, no email
        # twice (a ticket's requester missing from the contact list is added once).
        assert first["mapped"] == first["mapped_unique"] == first["contacts"]
        assert first["same_email"] == 0 and first["mapped"] >= partial["mapped"]
        assert first["assignees"] and "<" in first["assignees"]
        assert first["members"] == partial["members"]

        # 2. The same import again, through a new sign-in to the same account, with sync on.
        add_code(p, "code-again", ACCOUNT[source])
        again = (await back(c, p, w, await start(c, p, w), "code-again"))["connection"]
        synced = ok(
            await c.post(f"{I}/connections/{again}/run", headers=w["admin"],
                         json={**body, "sync": True}),
            202,
        )  # fmt: skip
        await _pass(c, sm, ws)
        assert (await run_state(c, w, synced["id"]))["state"] in ("done", "syncing")
        second = await _counts(sm, ws, source)
        assert second == first, (first, second)

        # 3. A sync look: changes are applied to the tickets already here.
        await sql(sm, ws, "UPDATE hd_import_run SET next_run_at = now()")
        await work(c, sm)
        look = (await run_state(c, w, synced["id"]))["counts"].get("sync", {})
        assert look.get("created", 0) == 0, look
        third = await _counts(sm, ws, source)
        assert {k: third[k] for k in ("tickets", "unique_tickets", "contacts", "members")} == {
            k: first[k] for k in ("tickets", "unique_tickets", "contacts", "members")}  # fmt: skip
        assert third["messages"] >= first["messages"]
        assert third["assignees"] == first["assignees"]
        ok(await c.post(f"{I}/runs/{synced['id']}/sync-stop", headers=w["admin"]))
        await end_runs(sm, ws)
