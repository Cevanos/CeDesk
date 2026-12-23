"""AI Triage end to end for where tickets come from: email in (new ticket and reply),
the phone channel (off by default), a channel the Admin left out, and imported tickets
(never triaged). Against the fake Cevanos; the answers are made up."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.helpdesk.service.email_in import Outcome, receive
from cedesk.helpdesk.service.imports import framework
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, ok
from tests.db.test_ai import FakeAi, world  # noqa: F401 (fixtures)
from tests.db.test_ai_triage import get, jobs, new_ticket, ready, run, triage
from tests.db.test_email_in import email
from tests.db.test_imports import CSV, end_runs, sql, upload

pytestmark = pytest.mark.db

A = "/api/v1/email-addresses"
S = "/api/v1/ai/triage/settings"


@pytest.fixture
async def app_cv(app_sessionmaker: Sm, world: FakeAi) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:  # noqa: F811
    settings = Settings(sign_in_limit=100_000)
    app = create_app(settings)
    app.state.sessionmaker = app_sessionmaker
    app.state.cevanos = make_cevanos(settings, connect=world.connect)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield app, c


async def test_an_email_ticket_and_its_email_reply_are_triaged(
    app_cv: tuple[FastAPI, AsyncClient],
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    _, c = app_cv
    sm = app_sessionmaker
    w = await ready(c, sm, world)
    address = f"support@{w['slug']}.test"
    ok(await c.post(A, headers=w["admin"], json={"address": address, "name": "Acme"}), 201)

    got = await receive(sm, email(to=address, subject="Refund", body="Charged twice, no refund.",
                                  message_id="<tri1@gmail.com>"))  # fmt: skip
    assert got.outcome is Outcome.created
    ticket = str(got.ticket_id)
    assert (await get(c, w, ticket))["channel"] == "email"
    assert (await get(c, w, ticket))["triage_state"] == "pending"
    assert (await run(sm, world)).get("done") == 1
    found = await triage(c, w, ticket)
    assert found["state"] == "done" and found["latest"]["intent"] == "refund_request"
    sent = [b for k, b in world.sent if k == "triage_ticket"][-1]
    assert sent["ticket"]["channel"] == "email" and sent["ticket"]["trigger"] == "created"

    # The customer answers by email: a reply run is queued (after the debounce wait).
    again = await receive(sm, email(to=address, subject="Re: Refund", body="Any news?",
                                    in_reply_to="<tri1@gmail.com>"))  # fmt: skip
    assert again.ticket_id == got.ticket_id
    waiting = [j for j in await jobs(sm, w) if j["state"] == "queued"]
    assert len(waiting) == 1


async def test_phone_is_off_by_default_and_a_left_out_channel_is_not_triaged(
    app_cv: tuple[FastAPI, AsyncClient],
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    _, c = app_cv
    sm = app_sessionmaker
    w = await ready(c, sm, world)
    found = ok(await c.get(S, headers=w["admin"]))
    assert "phone" not in found["settings"]["channels"]
    phone = await new_ticket(c, w, channel="phone")
    assert (await get(c, w, phone))["triage_state"] == "none"

    channels = [ch for ch in found["settings"]["channels"] if ch != "web"]
    ok(await c.put(S, headers=w["admin"], json={"channels": channels}))
    web = await new_ticket(c, w, channel="web")
    assert (await get(c, w, web))["triage_state"] == "none"
    assert await jobs(sm, w) == []


async def test_imported_tickets_are_never_triaged(
    app_cv: tuple[FastAPI, AsyncClient],
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    app, c = app_cv
    sm = app_sessionmaker
    w = await ready(c, sm, world)
    before = len(await jobs(sm, w))
    conn = await upload(c, w, CSV)
    ok(await c.post(f"/api/v1/imports/connections/{conn['id']}/run", headers=w["admin"],
                    json={}), 202)  # fmt: skip
    await framework.run_due(sm, app.state.importers)
    imported = await sql(sm, w["ws"], "SELECT id, triage_state FROM hd_ticket "
                                      "WHERE source = 'csv'")  # fmt: skip
    assert len(imported) == 2
    assert {r["triage_state"] for r in imported} == {"none"}
    assert len(await jobs(sm, w)) == before
    await end_runs(sm, w["ws"])
    # A live ticket in the same workspace still is.
    live = await new_ticket(c, w)
    assert (await get(c, w, live))["triage_state"] == "pending"


async def test_approving_the_ai_team_routes_through_the_engine_and_undo_puts_it_back(
    app_cv: tuple[FastAPI, AsyncClient],
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    _, c = app_cv
    sm = app_sessionmaker
    w = await ready(c, sm, world)
    token = w["admin"]["Authorization"].split()[1]
    bo = await add(c, token, "bo@example.com", "agent", "Bo")
    ok(await c.patch(f"/api/v1/teams/{w['team']}", headers=w["admin"], json={"member_ids": [bo]}))
    ticket = await new_ticket(c, w)
    assert (await run(sm, world)).get("done") == 1
    route = next(p for p in (await triage(c, w, ticket))["proposals"] if p["kind"] == "route")
    assert route["state"] in ("suggested", "awaiting_approval")
    assert (await get(c, w, ticket))["team_id"] is None  # Suggest: nothing moved yet

    ok(await c.post(f"/api/v1/ai/actions/{route['id']}/approve", headers=w["admin"], json={}))
    await run(sm, world)  # an approved action may be carried out by the job runner
    moved = await get(c, w, ticket)
    assert moved["team_id"] == w["team"]
    assert moved["assignee_name"] == "Bo"  # the existing routing engine picked the agent

    ok(await c.post(f"/api/v1/ai/actions/{route['id']}/undo", headers=w["admin"], json={}))
    back = await get(c, w, ticket)
    assert back["team_id"] is None
