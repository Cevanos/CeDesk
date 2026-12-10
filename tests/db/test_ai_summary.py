"""Weekly report summary (AI-native plan PR 14, Feature 7), against the fake Cevanos, with
RLS on."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.helpdesk.domain import ai_summary as rules
from cedesk.helpdesk.service import ai_jobs, ai_summary, report_schedules
from cedesk.helpdesk.service.password_reset import Sender
from cedesk.settings import Settings
from tests.db.helpers import PASSWORD, Sm, bearer, ok, sign_in
from tests.db.test_ai import FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

R = "/api/v1/reports/ai-summary"
ANSWER = {"data": {"text": "6 tickets came in last week, all still open.",
                   "suggestion": "Reply to the 6 open tickets first."}}  # fmt: skip


def cevanos(fake: FakeAi) -> Any:
    return make_cevanos(Settings(), connect=fake.connect)


async def week_of(c: AsyncClient, sm: Sm, w: dict[str, Any], tickets: int) -> None:
    """`tickets` in all (the desk has one) made in last week; the summary due from Monday 0:00."""
    for i in range(tickets - 1):
        ok(await c.post(T, headers=w["admin"], json={
            "subject": f"Delivery {i}", "description": "Where is it?",
            "contact": {"email": f"buyer{i}@example.org", "name": f"Buyer {i}"}}), 201)  # fmt: skip
    start = rules.last_week(datetime.now(UTC), "UTC")
    at = datetime.combine(start + timedelta(days=2), datetime.min.time(), UTC) + timedelta(hours=10)
    await sql(sm, w["ws"], "UPDATE hd_ticket SET created_at = :at", at=at)
    ok(await c.put(f"{R}/settings", headers=w["admin"], json={"day": 1, "hour": 0}))


async def run(sm: Sm, fake: FakeAi) -> None:
    await ai_summary.run_due(sm, cevanos(fake))
    await ai_jobs.run_due(sm, cevanos(fake), ai_summary.HANDLERS, now=datetime.now(UTC))


async def test_one_summary_a_week_with_only_numbers_sent(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    await week_of(cv, sm, w, 6)
    world.answers["report_summary"] = ANSWER
    await run(sm, world)
    found = ok(await cv.get(R, headers=w["admin"]))
    assert found["state"] == "ready" and found["ai_state"] == "available"
    assert found["text"] == ANSWER["data"]["text"]
    assert found["suggestion"] == ANSWER["data"]["suggestion"]
    assert found["numbers"]["tickets"]["created"] == 6
    sent = [b for a, b in world.sent if a == "report_summary"]
    assert len(sent) == 1
    wire = json.dumps(sent[0])
    for private in ("@", "Priya", "Buyer", "Asha", "Lee", "Parcel", "Where is"):
        assert private not in wire  # rule 1: numbers, team names and topics only
    # Running again the same week asks nothing more: one per week.
    await run(sm, world)
    assert len([a for a, _ in world.sent if a == "report_summary"]) == 1
    assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_ai_summary")) == 1
    # Regenerate: once an hour.
    again = ok(await cv.post(f"{R}/regenerate", headers=w["admin"]), 202)
    assert again["state"] == "waiting"
    assert error(await cv.post(f"{R}/regenerate", headers=w["admin"]), 429)
    # An agent has no reports right; a team-only supervisor sees only their team: neither.
    assert (await cv.get(R, headers=w["asha"])).status_code == 403
    team = ok(await cv.post("/api/v1/teams", headers=w["admin"], json={"name": "Billing"}), 201)
    role = ok(await cv.post("/api/v1/roles", headers=w["admin"], json={
        "name": "Billing reports", "scope": "team_only", "team_id": team["id"],
        "reports": True}), 201)  # fmt: skip
    ok(await cv.post("/api/v1/members", headers=w["admin"], json={
        "email": "tia@example.com", "name": "Tia", "role": "custom", "role_id": role["id"],
        "password": PASSWORD}), 201)  # fmt: skip
    tia = bearer(await sign_in(cv, w["slug"], "tia@example.com"))
    assert (await cv.get(R, headers=tia)).status_code == 403


async def test_bad_answers_little_data_and_no_connection(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    # Not connected: no job, no row.
    unplugged = await desk(cv, sm, world, connect=False)
    await week_of(cv, sm, unplugged, 6)
    await run(sm, world)
    assert await sql(sm, unplugged["ws"], "SELECT 1 FROM hd_ai_summary") == []
    assert await sql(sm, unplugged["ws"], "SELECT 1 FROM hd_ai_job") == []
    assert (await cv.get(R, headers=unplugged["admin"])).status_code == 404
    # Too little data: stored as such, no Cevanos call.
    small = await desk(cv, sm, world)
    await week_of(cv, sm, small, 2)
    await run(sm, world)
    found = ok(await cv.get(R, headers=small["admin"]))
    assert found["state"] == "not_enough_data" and found["text"] is None
    assert not [a for a, _ in world.sent if a == "report_summary"]
    # A number CeDesk didn't work out: not shown, asked again within the day.
    w = await desk(cv, sm, world)
    await week_of(cv, sm, w, 6)
    world.answers["report_summary"] = {"data": {"text": "Tickets up 400%!"}}
    await run(sm, world)
    assert (await cv.get(R, headers=w["admin"])).status_code == 404  # nothing to show yet
    week = rules.last_week(datetime.now(UTC), "UTC").isoformat()
    found = ok(await cv.get(R, headers=w["admin"], params={"week": week}))
    assert found["state"] == "waiting" and found["text"] is None
    stored = await sql(sm, w["ws"], "SELECT error FROM hd_ai_summary")
    assert "number" in stored[0]["error"]


async def test_a_regenerate_of_an_older_week_is_asked_again_before_giving_up(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    await week_of(cv, sm, w, 6)
    world.answers["report_summary"] = ANSWER
    await run(sm, world)
    # The week's summary was made two days ago; today's regenerate gets a bad answer.
    await sql(sm, w["ws"], "UPDATE hd_ai_summary SET created_at = now() - interval '2 days', "
                           "regenerated_at = NULL")  # fmt: skip
    world.answers["report_summary"] = {"data": {"text": "Tickets up 400%!"}}
    ok(await cv.post(f"{R}/regenerate", headers=w["admin"]), 202)
    await run(sm, world)
    # Not given up at the next pass: still waiting, the earlier text still shown.
    await sql(sm, w["ws"], "UPDATE hd_ai_summary SET tried_at = now() - interval '2 hours'")
    world.answers["report_summary"] = ANSWER
    await run(sm, world)
    found = ok(await cv.get(R, headers=w["admin"]))
    assert found["state"] == "ready" and found["text"] == ANSWER["data"]["text"]
    asked = [a for a, _ in world.sent if a == "report_summary"]
    assert len(asked) == 3  # the first, the bad regenerate, the retry


async def test_a_schedule_that_opted_in_gets_the_summary(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    await week_of(cv, sm, w, 6)
    world.answers["report_summary"] = ANSWER
    await run(sm, world)
    me = ok(await cv.get("/api/v1/me", headers=w["admin"]))
    made = {}
    for name in ("With summary", "Without"):
        made[name] = ok(await cv.post("/api/v1/report-schedules", headers=w["admin"], json={
            "name": name, "preset": "created_by_team", "cadence": "weekly", "weekday": 1,
            "hour": 9, "recipient_ids": [me["member"]["id"]]}), 201)  # fmt: skip
    on = ok(await cv.patch(f"/api/v1/report-schedules/{made['With summary']['id']}",
                           headers=w["admin"], json={"include_ai_summary": True}))  # fmt: skip
    assert on["include_ai_summary"] is True
    await sql(
        sm, w["ws"], "UPDATE hd_report_schedule SET next_run_at = now() - interval '1 minute'"
    )
    sent = await report_schedules.run_scheduled_reports(
        sm, base_url="https://desk.example", fallback=Sender("reports@desk.test", "Reports"),
        timeout_ms=10_000, budget_ms=600_000, workspace_ids=[UUID(str(w["ws"]))],
    )  # fmt: skip
    assert sent == 2
    query = "SELECT subject, body_text FROM hd_email_out WHERE ticket_id IS NULL"
    out = await sql(sm, w["ws"], query)
    bodies = {r["subject"]: r["body_text"] for r in out}
    with_it = next(b for s, b in bodies.items() if "With summary" in s)
    without = next(b for s, b in bodies.items() if "Without" in s)
    assert ANSWER["data"]["text"] in with_it and "Suggestion:" in with_it
    assert ANSWER["data"]["text"] not in without
