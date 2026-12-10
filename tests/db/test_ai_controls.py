"""Controls for Cevanos AI (AI-native plan PR 3 onwards), against the fake Cevanos of
test_ai.py, with RLS on. PR 3: usage, daily and per-feature caps, the `manage_ai` right
(Admins, custom roles with `ai`, never API keys), the audit area `ai`, and the low-credit
bell notice. PR 4: the off switch, guardrails settings, health and the "AI paused"
notice; queued work cancelled when off, skipped without credits."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.cevanos_client import CevanosError, make_cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.service import ai_jobs
from cedesk.settings import Settings
from tests.db.helpers import PASSWORD, Sm, add, bearer, ok, sign_in
from tests.db.test_ai import DOWN, FakeAi, cv, desk, world  # noqa: F401 (fixtures)

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
S = "/api/v1/ai/settings"
U = "/api/v1/ai/usage"
OFF = "/api/v1/ai/off"
G = "/api/v1/ai/guardrails"
H = "/api/v1/ai/health"
NO_CREDITS = CevanosError("Cevanos answered 402 credits_exhausted", permanent=True, status=402)


async def summary(c: AsyncClient, w: dict[str, Any], who: str = "admin") -> Any:
    return await c.post(f"{T}/{w['ticket']}/summary", headers=w[who])


async def with_supervisor(c: AsyncClient, w: dict[str, Any]) -> dict[str, Any]:
    admin_token = w["admin"]["Authorization"].split(" ", 1)[1]
    await add(c, admin_token, "sue@example.com", "supervisor", "Sue")
    w["sue"] = bearer(await sign_in(c, w["slug"], "sue@example.com"))
    return w


async def test_usage_counts_ai_calls_per_feature(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await with_supervisor(cv, await desk(cv, app_sessionmaker, world))
    world.answers["summarize"]["meta"] = {"credits_used": 2, "credits_remaining": 500}
    ok(await summary(cv, w))
    ok(await summary(cv, w))
    ok(await cv.get("/api/v1/reports/ai", headers=w["admin"]))  # a read: not counted
    found = ok(await cv.get(U, headers=w["sue"]))  # Supervisors read usage (`reports`)
    assert [(d["feature"], d["calls"], d["credits"]) for d in found["days"]] == [
        ("summary", 2, "4.00")
    ]
    assert found["today_calls"] == 2 and found["daily_cap"] == 200
    assert found["today_by_feature"] == {"summary": 2}
    assert found["credits_remaining"] == "500.00"
    csv = await cv.get(U, headers=w["admin"], params={"format": "csv"})
    assert csv.status_code == 200 and "summary,2,0,4.0" in csv.text
    assert (await cv.get(U, headers=w["asha"])).status_code == 403  # an agent
    bad = await cv.get(U, headers=w["admin"], params={"from": "2026-02-01", "to": "2026-01-01"})
    assert bad.status_code == 422


async def test_caps_need_manage_ai_and_are_audited(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await with_supervisor(cv, await desk(cv, app_sessionmaker, world))
    assert ok(await cv.get(S, headers=w["sue"]))["daily_cap"] == 200
    body = {"daily_cap": 50, "feature_caps": {"draft": 1}}
    assert (await cv.put(S, headers=w["sue"], json=body)).status_code == 403
    assert (await cv.put(S, headers=w["asha"], json=body)).status_code == 403
    for bad in ({"daily_cap": 5, "feature_caps": {"nope": 1}},
                {"daily_cap": 5, "feature_caps": {"draft": -1}},
                {"daily_cap": -1}):  # fmt: skip
        assert (await cv.put(S, headers=w["admin"], json=bad)).status_code == 422
    found = ok(await cv.put(S, headers=w["admin"], json=body))
    assert found["daily_cap"] == 50 and found["feature_caps"] == {"draft": 1}
    audit = ok(await cv.get("/api/v1/audit", headers=w["admin"], params={"area": "ai"}))
    entries = audit["entries"] if isinstance(audit, dict) else audit
    assert [e["action"] for e in entries] == ["caps_changed"]
    # The draft feature's own cap: one draft today, then 429; other features still work.
    ok(await cv.post(f"{T}/{w['ticket']}/draft", headers=w["admin"]))
    capped = await cv.post(f"{T}/{w['ticket']}/draft", headers=w["admin"])
    assert capped.status_code == 429 and capped.json()["error"]["code"] == "ai_daily_cap"
    ok(await summary(cv, w))
    me = ok(await cv.get("/api/v1/me", headers=w["admin"]))
    assert me["ai_state"] == "ok"
    assert me["ai_features"]["draft"]["state"] == "paused"
    assert me["ai_features"]["summary"]["state"] == "available"


async def test_the_ai_right_on_custom_roles_never_api_keys(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    h = w["admin"]
    role = ok(await cv.post("/api/v1/roles", headers=h, json={"name": "AI lead", "ai": True}), 201)
    assert role["ai"] is True
    plain = ok(await cv.post("/api/v1/roles", headers=h, json={"name": "Desk"}), 201)
    assert plain["ai"] is False
    for email, role_id in (("ana@example.com", role["id"]), ("dev@example.com", plain["id"])):
        ok(await cv.post("/api/v1/members", headers=h, json={
            "email": email, "name": email, "role": "custom", "role_id": role_id,
            "password": PASSWORD}), 201)  # fmt: skip
    ana = bearer(await sign_in(cv, w["slug"], "ana@example.com"))
    dev = bearer(await sign_in(cv, w["slug"], "dev@example.com"))
    body = {"daily_cap": 10}
    assert ok(await cv.put(S, headers=ana, json=body))["daily_cap"] == 10
    assert (await cv.put(S, headers=dev, json=body)).status_code == 403
    key = ok(await cv.post("/api/v1/api-keys", headers=h,
                           json={"name": "Ops", "access": "admin"}), 201)["key"]  # fmt: skip
    assert (await cv.put(S, headers=bearer(key), json=body)).status_code == 403


async def test_low_credits_tell_the_ai_managers_once(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)

    async def left(n: int) -> None:
        world.answers["summarize"]["meta"] = {"credits_remaining": n}
        ok(await summary(cv, w))

    async def notices(who: str = "admin") -> int:
        found = ok(await cv.get("/api/v1/notifications", headers=w[who]))
        return [n["kind"] for n in found["notifications"]].count("ai_low_credits")

    await left(1000)
    await left(150)
    assert await notices() == 0
    await left(90)  # under 10 % of 1000
    assert await notices() == 1
    await left(40)  # still low: no second notice
    assert await notices() == 1 and await notices("asha") == 0
    await left(800)  # topped up ...
    await left(50)  # ... and low again
    assert await notices() == 2
    found = ok(await cv.get("/api/v1/notifications", headers=w["admin"]))["notifications"]
    first = next(n for n in found if n["kind"] == "ai_low_credits")
    assert first["ticket_id"] is None and "50 left" in first["text"]
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        row = (await s.execute(text("SELECT credits_high FROM hd_ai_state"))).scalar_one()
    assert int(row) == 1000


# PR 4: the off switch, guardrails, health, the "AI paused" notice


async def notices(c: AsyncClient, w: dict[str, Any], kind: str, who: str = "admin") -> int:
    found = ok(await c.get("/api/v1/notifications", headers=w[who]))
    return [n["kind"] for n in found["notifications"]].count(kind)


async def test_the_off_switch(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await with_supervisor(cv, await desk(cv, app_sessionmaker, world))
    sm = app_sessionmaker
    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="off:1")
    assert (await cv.put(OFF, headers=w["asha"], json={"off": True})).status_code == 403
    found = ok(await cv.put(OFF, headers=w["sue"], json={"off": True, "reason": "Odd replies"}))
    assert found["off"] is True and found["off_reason"] == "Odd replies" and found["off_at"]
    stopped = await summary(cv, w)
    assert stopped.status_code == 409 and stopped.json()["error"]["code"] == "ai_off"
    me = ok(await cv.get("/api/v1/me", headers=w["admin"]))
    assert me["ai_state"] == "off" and me["ai_features"]["draft"]["state"] == "off"
    async with workspace_session(sm, w["ws"]) as s:
        jobs = (await s.execute(text("SELECT state FROM hd_ai_job"))).scalars().all()
    assert jobs == ["cancelled"]
    # Supervisors switch AI off, never back on; the AI usage page still works.
    assert (await cv.put(OFF, headers=w["sue"], json={"off": False})).status_code == 403
    ok(await cv.get(U, headers=w["sue"]))
    assert ok(await cv.put(OFF, headers=w["admin"], json={"off": False}))["off"] is False
    ok(await summary(cv, w))
    audit = ok(await cv.get("/api/v1/audit", headers=w["admin"], params={"area": "ai"}))
    assert [e["action"] for e in audit["entries"]] == ["switched_on", "switched_off"]
    too_long = await cv.put(OFF, headers=w["admin"], json={"off": True, "reason": "x" * 301})
    assert too_long.status_code == 422


async def test_guardrails_settings(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await with_supervisor(cv, await desk(cv, app_sessionmaker, world))
    found = ok(await cv.get(G, headers=w["sue"]))
    assert found["never_vip"] is True and found["max_reopens"] == 2
    assert found["link_hosts"] == [] and found["max_amount"] is None
    body = {"link_hosts": ["Help.Acme.com"], "block_words": ["lawsuit"], "never_vip": False,
            "max_amount": "25", "currency": "USD"}  # fmt: skip
    assert (await cv.put(G, headers=w["sue"], json=body)).status_code == 403
    for bad in ({"link_hosts": ["not a host"]}, {"max_amount": "5"}, {"currency": "usd"}):
        assert (await cv.put(G, headers=w["admin"], json=bad)).status_code == 422
    saved = ok(await cv.put(G, headers=w["admin"], json=body))
    assert saved["link_hosts"] == ["help.acme.com"] and saved["never_vip"] is False
    assert saved["max_amount"] == "25" and ok(await cv.get(G, headers=w["admin"])) == saved
    audit = ok(await cv.get("/api/v1/audit", headers=w["admin"], params={"area": "ai"}))
    assert [e["action"] for e in audit["entries"]] == ["guardrails_changed"]


async def test_health_and_the_paused_notice(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    assert ok(await cv.get(H, headers=w["admin"]))["health"] == "ok"
    world.fail["summarize"] = DOWN
    for _ in range(5):
        await summary(cv, w)
    found = ok(await cv.get(H, headers=w["admin"]))
    assert found["state"] == "down" and found["health"] == "down"
    assert found["next_check_at"] and "503" in found["reason"]
    assert await notices(cv, w, "ai_paused") == 1  # once, not per failed call
    assert await notices(cv, w, "ai_paused", "asha") == 0
    assert (await cv.get(H, headers=w["asha"])).status_code == 403


async def test_no_credits_skips_queued_work_and_says_so(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="cr:1")
    world.fail["summarize"] = NO_CREDITS
    assert (await summary(cv, w)).status_code == 402
    assert await notices(cv, w, "ai_paused") == 1
    await ai_jobs.run_due(sm, make_cevanos(Settings(), connect=world.connect), {})
    async with workspace_session(sm, w["ws"]) as s:
        jobs = (await s.execute(text("SELECT state FROM hd_ai_job"))).scalars().all()
    assert jobs == ["skipped"]
    assert ok(await cv.get(H, headers=w["admin"]))["health"] == "credits_exhausted"
