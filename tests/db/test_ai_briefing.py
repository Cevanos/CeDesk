"""Today briefing and rules in plain words (AI-native plan PR 8, Features 1 and 5),
against the fake Cevanos, with RLS on."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.cevanos_client import make_cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.service import ai_jobs, briefing
from cedesk.settings import Settings
from tests.db.helpers import PASSWORD, Sm, bearer, ok, sign_in
from tests.db.test_ai import DOWN, FakeAi, cv, desk, world  # noqa: F401 (fixtures)
from tests.db.test_ai_drafts import customer_writes, ready
from tests.db.test_ai_drafts import run as run_drafts

pytestmark = pytest.mark.db

B = "/api/v1/briefing"
R = "/api/v1/rules/from-text"


async def breach(sm: Sm, w: dict[str, Any]) -> None:
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ticket SET sla_due_at = now() - interval '1 hour' "
                             "WHERE id = :t"), {"t": UUID(w["ticket"])})  # fmt: skip


async def run(sm: Sm, fake: FakeAi) -> dict[str, int]:
    cevanos = make_cevanos(Settings(), connect=fake.connect)
    return await ai_jobs.run_due(sm, cevanos, briefing.HANDLERS, now=datetime.now(UTC))


async def test_briefing_lists_what_needs_you_and_one_sentence(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["draft_ahead"]["data"]["confidence"] = 0.5
    await customer_writes(sm, w, "Any news?")
    await run_drafts(sm, world)
    await breach(sm, w)
    first = ok(await cv.get(B, headers=w["admin"]))
    assert first["state"] == "ok" and first["summary"] is None  # written by the worker
    assert [(i["kind"], i["rank"]) for i in first["needs_you"]] == [("sla", 2), ("draft", 4)]
    assert first["needs_you"][1]["why"] == "AI draft to check: low confidence"
    assert first["since"]["drafts_ready"] == 1
    await run(sm, world)
    sent = [body for action, body in world.sent if action == "briefing"]
    assert len(sent) == 1 and set(sent[0]) == {"numbers", "period_hours"}  # counts only
    again = ok(await cv.get(B, headers=w["admin"]))
    assert again["summary"] == "Overnight the AI handled 3 chats." and again["built_at"]
    await run(sm, world)
    assert len([a for a, _ in world.sent if a == "briefing"]) == 1  # not again within 10 min


async def test_a_team_only_agent_sees_only_their_team(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    h = w["admin"]
    teams = {}
    for name in ("Billing", "Shipping"):
        made = ok(await cv.post("/api/v1/teams", headers=h,
                                json={"name": name, "auto_assign": False}), 201)  # fmt: skip
        teams[name] = made["id"]
    ok(await cv.patch(f"/api/v1/tickets/{w['ticket']}", headers=h,
                      json={"team_id": teams["Billing"]}))  # fmt: skip
    await breach(sm, w)
    only = {"name": "Shipping only", "scope": "team_only", "team_id": teams["Shipping"]}
    role = ok(await cv.post("/api/v1/roles", headers=h, json=only), 201)
    ok(await cv.post("/api/v1/members", headers=h, json={
        "email": "sam@example.com", "name": "Sam", "role": "custom", "role_id": role["id"],
        "password": PASSWORD}), 201)  # fmt: skip
    sam = bearer(await sign_in(cv, w["slug"], "sam@example.com"))
    assert ok(await cv.get(B, headers=sam))["needs_you"] == []
    sneaky = ok(await cv.get(B, headers=sam, params={"team_id": teams["Billing"]}))
    assert sneaky["needs_you"] == []  # a team-only role can't ask for another team
    assert [i["kind"] for i in ok(await cv.get(B, headers=h))["needs_you"]] == ["sla"]


async def test_the_list_still_loads_without_cevanos(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await breach(sm, w)
    world.fail["summarize"] = DOWN
    for _ in range(3):
        await cv.post(f"/api/v1/tickets/{w['ticket']}/summary", headers=w["admin"])
    down = ok(await cv.get(B, headers=w["admin"]))
    assert down["state"] == "down" and down["summary"] is None
    assert [i["kind"] for i in down["needs_you"]] == ["sla"]
    async with workspace_session(sm, w["ws"]) as s:
        queued = await s.execute(text("SELECT count(*) FROM hd_ai_job WHERE kind = :k"),
                                 {"k": briefing.JOB_KIND})  # fmt: skip
        assert queued.scalar_one() == 0  # down: no sentence is asked for
    unplugged = await ready(cv, sm, world, connect=False)
    locked = ok(await cv.get(B, headers=unplugged["admin"]))
    assert locked["state"] == "not_connected"


@pytest.mark.parametrize("scope", [{"include_resolved": True}, {"include_resolved": False}, {}])
async def test_a_rule_from_plain_words_replays_the_chosen_ticket_scope(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
    scope: dict[str, bool],
) -> None:
    """The replay it starts keeps the "include resolved tickets" choice; omitted means off."""
    w = await ready(cv, app_sessionmaker, world)
    found = ok(
        await cv.post(R, headers=w["admin"], json={"text": "VIP emails are high priority", **scope})
    )
    assert found["replay_id"] is not None
    replay = ok(await cv.get(f"/api/v1/replays/{found['replay_id']}", headers=w["admin"]))
    assert replay["include_resolved"] is scope.get("include_resolved", False)


async def test_a_rule_from_plain_words(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    words = {"text": "VIP emails are high priority"}
    agent = await cv.post(R, headers=w["asha"], json=words)
    assert agent.status_code == 403
    assert [a for a, _ in world.sent if a == "compose_rule"] == []  # checked before Cevanos
    found = ok(await cv.post(R, headers=w["admin"], json=words))
    assert found["problems"] == [] and found["replay_id"] is not None
    assert found["rule"]["actions"] == [{"kind": "set_priority", "priority": "high"}]
    sent = next(body for action, body in world.sent if action == "compose_rule")
    assert sent["text"] == words["text"] and set(sent["names"]) == {
        "teams", "ticket_types", "members"}  # fmt: skip
    assert "Parcel" not in str(sent)  # never ticket content
    busy = ok(await cv.post(R, headers=w["admin"], json=words))
    assert busy["replay_id"] is None and busy["replay_note"].startswith("Replay busy")
    rule = world.answers["compose_rule"]["data"]["rule"]
    rule["actions"] = [{"kind": "set_team", "team_id": "00000000-0000-0000-0000-00000000beef"}]
    unknown = ok(await cv.post(R, headers=w["admin"], json=words))
    assert unknown["problems"] and unknown["replay_id"] is None
    rule["event"] = "whenever"
    assert ok(await cv.post(R, headers=w["admin"], json=words))["problems"]
    async with workspace_session(sm, w["ws"]) as s:
        assert (await s.execute(text("SELECT count(*) FROM hd_rule"))).scalar_one() == 0
    unplugged = await ready(cv, sm, world, connect=False)
    assert (await cv.post(R, headers=unplugged["admin"], json=words)).status_code == 409
