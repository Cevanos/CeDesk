"""The AI foundation (AI-native plan PR 2, section 3.10), against the fake Cevanos of
test_ai.py, with RLS on: every AI call recorded with its Idempotency-Key and counted;
AI switched off, Cevanos down (and back after a good probe), credits used up and the
daily cap each refuse with their own code; background jobs run, wait, retry with the same
key, and are cancelled or skipped when AI can't run."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.cevanos_client import CevanosError, make_cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.service import ai_jobs, ai_state
from cedesk.helpdesk.service.ai_jobs import Job
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import DOWN, FakeAi, cv, desk, world  # noqa: F401 (fixtures)

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
NO_CREDITS = CevanosError("Cevanos answered 402 credits_exhausted", permanent=True, status=402)


def cevanos(world: FakeAi) -> Any:  # noqa: F811
    return make_cevanos(Settings(), connect=world.connect)


async def one(sm: Sm, ws: UUID, sql: str) -> Any:
    async with workspace_session(sm, ws) as s:
        return (await s.execute(text(sql))).mappings().all()


async def summary(c: AsyncClient, w: dict[str, Any]) -> Any:
    return await c.post(f"{T}/{w['ticket']}/summary", headers=w["admin"])


async def me_state(c: AsyncClient, w: dict[str, Any]) -> str:
    return str(ok(await c.get("/api/v1/me", headers=w["admin"]))["ai_state"])


async def test_every_call_is_recorded_with_its_key_and_counted(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    world.answers["summarize"]["meta"] = {"credits_used": 1.5, "credits_remaining": 98,
                                          "request_id": "req_1"}  # fmt: skip
    ok(await summary(cv, w))
    ok(await cv.post("/api/v1/assist/improve", headers=w["admin"], json={"text": "ok"}))
    ok(await cv.get("/api/v1/reports/ai", headers=w["admin"]))
    actions = await one(app_sessionmaker, w["ws"],
                        "SELECT * FROM hd_ai_action ORDER BY created_at")  # fmt: skip
    assert [a["feature"] for a in actions] == ["summary", "improve", "ai_report"]
    assert all(a["state"] == "done" for a in actions)
    # The log names what the AI did: a plain call's kind is its feature, never "ask".
    assert [a["kind"] for a in actions] == ["summary", "improve", "ai_report"]
    logged = ok(await cv.get("/api/v1/ai/actions", headers=w["admin"]))["actions"]
    assert sorted(a["kind"] for a in logged) == ["ai_report", "improve", "summary"]
    first = actions[0]
    assert str(first["ticket_id"]) == str(w["ticket"]) and first["member_id"] is not None
    assert float(first["credits"]) == 1.5 and first["request_id"] == "req_1"
    # The Idempotency-Key is the action's id, so a retried call is not charged twice.
    assert world.keys == [f"ai:{actions[0]['id']}", f"ai:{actions[1]['id']}"]
    # No customer text anywhere in the record.
    assert "parcel" not in repr(actions).lower()
    # Usage: AI calls counted per feature; reads (the report card) are not.
    usage = await one(app_sessionmaker, w["ws"], "SELECT feature, calls, credits FROM hd_ai_usage")
    assert {u["feature"]: (u["calls"], float(u["credits"])) for u in usage} == {
        "summary": (1, 1.5), "improve": (1, 0.0),
    }  # fmt: skip
    state = await one(app_sessionmaker, w["ws"], "SELECT credits_remaining FROM hd_ai_state")
    assert float(state[0]["credits_remaining"]) == 98


async def test_switched_off_is_409_ai_off(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("INSERT INTO hd_ai_settings (workspace_id, off, off_at) "
                             "VALUES (:ws, true, now())"), {"ws": w["ws"]})  # fmt: skip
    found = await summary(cv, w)
    assert found.status_code == 409 and found.json()["error"]["code"] == "ai_off"
    assert world.sent == [] and await me_state(cv, w) == "off"
    me = ok(await cv.get("/api/v1/me", headers=w["admin"]))
    assert me["ai_features"]["summary"]["state"] == "off"


async def test_three_failures_pause_ai_and_a_good_probe_brings_it_back(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    world.fail["summarize"] = CevanosError("Cevanos answered 500", permanent=False, status=500)
    for _ in range(3):
        assert (await summary(cv, w)).status_code == 503
    assert len(world.keys) == 3
    found = await summary(cv, w)
    assert found.json()["error"]["code"] == "ai_unavailable" and found.headers["Retry-After"]
    assert len(world.keys) == 3  # paused: Cevanos not asked again
    assert await me_state(cv, w) == "down"
    me = ok(await cv.get("/api/v1/me", headers=w["admin"]))
    assert me["ai_features"]["summary"]["state"] == "paused"
    # The probe is due a minute later; Cevanos still down: stays down.
    later = datetime.now(UTC) + timedelta(minutes=2)
    world.fail["me"] = DOWN
    assert await ai_state.probe_due(app_sessionmaker, cevanos(world), later) >= 1
    assert await me_state(cv, w) == "down"
    # Cevanos answers again: one good probe and AI is back.
    del world.fail["me"], world.fail["summarize"]
    await ai_state.probe_due(app_sessionmaker, cevanos(world), later + timedelta(minutes=2))
    assert await me_state(cv, w) == "ok"
    ok(await summary(cv, w))


async def test_a_failure_now_and_then_does_not_pause(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    for _ in range(3):  # fail, then succeed: the count starts again
        world.fail["summarize"] = DOWN
        assert (await summary(cv, w)).status_code == 503
        del world.fail["summarize"]
        ok(await summary(cv, w))
    assert await me_state(cv, w) == "ok"
    # A refused request (permanent) is not Cevanos being down.
    world.fail["summarize"] = CevanosError("Cevanos answered 400", permanent=True, status=400)
    for _ in range(4):
        assert (await summary(cv, w)).status_code == 409
    assert await me_state(cv, w) == "ok"


async def test_no_credits_is_402_until_cevanos_has_some_again(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    world.fail["summarize"] = NO_CREDITS
    found = await summary(cv, w)
    assert found.status_code == 402 and found.json()["error"]["code"] == "ai_credits_exhausted"
    assert await me_state(cv, w) == "credits_exhausted"
    del world.fail["summarize"]
    found = await summary(cv, w)  # refused by the gate now, Cevanos not asked
    assert found.status_code == 402 and len(world.keys) == 1
    # The AI report card reads numbers: it spends no credits, so it still works.
    ok(await cv.get("/api/v1/reports/ai", headers=w["admin"]))
    # The probe (every 15 minutes) sees credits again.
    world.credits = 0
    later = datetime.now(UTC) + timedelta(minutes=16)
    await ai_state.probe_due(app_sessionmaker, cevanos(world), later)
    assert await me_state(cv, w) == "credits_exhausted"
    world.credits = 50
    await ai_state.probe_due(app_sessionmaker, cevanos(world), later + timedelta(minutes=16))
    assert await me_state(cv, w) == "ok"
    ok(await summary(cv, w))


async def test_the_daily_cap(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("INSERT INTO hd_ai_settings (workspace_id, daily_cap) "
                             "VALUES (:ws, 2)"), {"ws": w["ws"]})  # fmt: skip
    ok(await summary(cv, w))
    ok(await summary(cv, w))
    found = await summary(cv, w)
    assert found.status_code == 429 and found.json()["error"]["code"] == "ai_daily_cap"
    assert 0 < int(found.headers["Retry-After"]) <= 86400
    assert len(world.keys) == 2 and await me_state(cv, w) == "daily_cap"
    ok(await cv.get("/api/v1/reports/ai", headers=w["admin"]))  # a read: not capped


async def test_without_cevanos_jobs_are_cancelled_and_calls_409(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    found = await summary(cv, w)
    assert found.status_code == 409
    assert found.json()["error"]["code"] == "cevanos_not_connected"
    assert await one(app_sessionmaker, w["ws"], "SELECT id FROM hd_ai_action") == []
    ran: list[Job] = []

    async def handler(sm: Sm, job: Job) -> Any:
        ran.append(job)

    await ai_jobs.enqueue(app_sessionmaker, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1")
    await ai_jobs.run_due(app_sessionmaker, cevanos(world), {"test": handler})
    assert ran == []
    jobs = await one(app_sessionmaker, w["ws"], "SELECT state, last_error FROM hd_ai_job")
    assert [j["state"] for j in jobs] == ["cancelled"]


async def test_jobs_run_once_and_retry_with_the_same_key(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm, api = app_sessionmaker, cevanos(world)
    keys: list[str] = []
    fail = [True, True]

    async def handler(sm: Sm, job: Job) -> Any:
        keys.append(job.key)
        if fail and fail.pop():
            raise DOWN
        return await job.api.summarize(text="hello", key=job.key)

    first = await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1")
    assert first is not None
    # The same work while it waits is not queued twice.
    assert (
        await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1") is None
    )
    now = datetime.now(UTC)
    assert (await ai_jobs.run_due(sm, api, {"test": handler}, now))["retry"] == 1
    # Not due again yet (1 minute); then due, fails again; then (5 minutes) done.
    assert await ai_jobs.run_due(sm, api, {"test": handler}, now) == {}
    assert (await ai_jobs.run_due(sm, api, {"test": handler}, now + timedelta(minutes=2)))[
        "retry"
    ] == 1
    done = await ai_jobs.run_due(sm, api, {"test": handler}, now + timedelta(minutes=10))
    assert done == {"done": 1}
    assert len(keys) == 3 and len(set(keys)) == 1 and keys[0].startswith("ai:")
    assert world.keys == [keys[0]]
    job = (await one(sm, w["ws"], "SELECT * FROM hd_ai_job"))[0]
    assert job["state"] == "done" and job["attempts"] == 3
    assert f"ai:{job['ai_action_id']}" == keys[0]
    action = (await one(sm, w["ws"], "SELECT * FROM hd_ai_action"))[0]
    assert action["state"] == "done" and action["member_id"] is None
    # Done: the same work may be queued again (then cancelled: `run_due` is server-wide).
    assert await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1")
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ai_job SET state = 'cancelled', finished_at = now() "
                             "WHERE state = 'queued'"))  # fmt: skip


async def test_jobs_give_up_after_three_retries(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm, api = app_sessionmaker, cevanos(world)

    async def handler(sm: Sm, job: Job) -> Any:
        raise CevanosError("Cevanos answered 504", permanent=False, status=504)

    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1")
    at = datetime.now(UTC)
    for _ in range(3):
        await ai_jobs.run_due(sm, api, {"test": handler}, at)
        at += timedelta(minutes=16)
    # 3 failures in 5 minutes: Cevanos is down, and the job waits (no try spent) ...
    assert await me_state(cv, w) == "down"
    assert await ai_jobs.run_due(sm, api, {"test": handler}, at) == {}
    # ... until a probe finds it back; then its last try fails for good.
    await ai_state.probe_due(sm, api, at + timedelta(minutes=2))
    assert await ai_jobs.run_due(sm, api, {"test": handler}, at + timedelta(minutes=3)) == {
        "failed": 1
    }
    job = (await one(sm, w["ws"], "SELECT state, attempts, last_error FROM hd_ai_job"))[0]
    assert job["state"] == "failed" and job["attempts"] == 4 and "504" in job["last_error"]
    action = (await one(sm, w["ws"], "SELECT state FROM hd_ai_action"))[0]
    assert action["state"] == "failed"


async def test_jobs_wait_while_paused_and_are_cancelled_when_off(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm, api = app_sessionmaker, cevanos(world)
    ran: list[Job] = []

    async def handler(sm: Sm, job: Job) -> Any:
        ran.append(job)

    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1")
    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "unknown", dedupe_key="t:2")
    now = datetime.now(UTC)
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("INSERT INTO hd_ai_state (workspace_id, health, next_probe_at) "
                             "VALUES (:ws, 'down', :at)"),
                        {"ws": w["ws"], "at": now + timedelta(minutes=1)})  # fmt: skip
    assert await ai_jobs.run_due(sm, api, {"test": handler}, now) == {}
    jobs = await one(sm, w["ws"], "SELECT state, attempts, run_after FROM hd_ai_job")
    assert all(j["state"] == "queued" and j["attempts"] == 0 for j in jobs)  # no try spent
    assert all(j["run_after"] >= now + timedelta(seconds=59) for j in jobs)
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ai_state SET health = 'ok', next_probe_at = NULL"))
    found = await ai_jobs.run_due(sm, api, {"test": handler}, now + timedelta(minutes=2))
    assert found == {"done": 1, "skipped": 1} and len(ran) == 1  # no handler: skipped
    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:3")
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("INSERT INTO hd_ai_settings (workspace_id, off, off_at) "
                             "VALUES (:ws, true, now())"), {"ws": w["ws"]})  # fmt: skip
    await ai_jobs.run_due(sm, api, {"test": handler}, now + timedelta(minutes=3))
    last = await one(sm, w["ws"], "SELECT state FROM hd_ai_job WHERE dedupe_key = 't:3'")
    assert last[0]["state"] == "cancelled" and len(ran) == 1  # off: cancelled (plan G5)


async def test_a_stopped_workers_job_is_picked_up_again(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm, api = app_sessionmaker, cevanos(world)
    await ai_jobs.enqueue(sm, w["ws"], Feature.drafts_ahead, "test", dedupe_key="t:1")
    async with workspace_session(sm, w["ws"]) as s:  # as if a worker claimed it, then died
        await s.execute(text("UPDATE hd_ai_job SET state = 'running', attempts = 1, "
                             "claimed_until = now() - interval '1 minute'"))  # fmt: skip
    ran: list[Job] = []

    async def handler(sm: Sm, job: Job) -> Any:
        ran.append(job)

    assert await ai_jobs.run_due(sm, api, {"test": handler}) == {"done": 1}
    assert ran[0].attempt == 2
    # Ended jobs go after 30 days.
    assert await ai_jobs.prune_everywhere(sm, datetime.now(UTC) + timedelta(days=31)) >= 1
    assert await one(sm, w["ws"], "SELECT id FROM hd_ai_job") == []
