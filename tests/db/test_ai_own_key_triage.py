"""AI Triage on the business's own AI key (own-key plan, Phase 2) end to end, with RLS on.
The provider is a fake OpenAI (`FakeProvider`): no real keys, no network. The answers are
made up to drive CeDesk's code paths; they say nothing about real model accuracy."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.service import ai_jobs, ai_triage, similar_tickets, triage_backfill
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_ai_provider import FakeProvider, P, app, cv, openai, provider  # noqa: F401
from tests.db.test_ai_triage import I, S, T, answer, get, new_ticket, triage
from tests.db.test_imports import sql

# The fixtures imported above are taken as test arguments, which ruff reads as redefinitions.
# ruff: noqa: F811

pytestmark = pytest.mark.db


async def own_desk(
    c: AsyncClient, sm: Sm, fake: FakeAi, provider: FakeProvider, *, mode: str = "suggest",
    connect: bool = False, **key: Any,
) -> dict[str, Any]:  # fmt: skip
    """A desk without Cevanos, with an own OpenAI key and AI Triage on."""
    w = await desk(c, sm, fake, connect=connect)
    ok(await c.put(P, headers=w["admin"], json=openai(**key)))
    ok(await c.put(S, headers=w["admin"], json={"mode": mode}))
    for k, label in (("refund_request", "Refund request"), ("delivery_status", "Delivery")):
        ok(await c.post(I, headers=w["admin"], json={"key": k, "label": label}), 201)
    team = ok(await c.post("/api/v1/teams", headers=w["admin"], json={"name": "Billing"}), 201)
    w["team"] = team["id"]
    ok(await c.patch(f"{T}/{w['ticket']}", headers=w["admin"], json={"add_tags": ["refund"]}))
    provider.answer = answer(team["id"])["data"]
    fake.answers["triage_ticket"] = answer(team["id"])
    return w


async def run(sm: Sm, fake: FakeAi, app: FastAPI, at: datetime | None = None) -> dict[str, int]:
    cevanos = make_cevanos(Settings(), connect=fake.connect)
    return await ai_jobs.run_due(
        sm, cevanos, ai_triage.HANDLERS, now=at or datetime.now(UTC) + timedelta(seconds=1),
        own_keys=app.state.own_keys,
    )  # fmt: skip


async def usage(c: AsyncClient, w: dict[str, Any]) -> dict[str, int]:
    return dict(ok(await c.get(P, headers=w["admin"]))["usage_today"])


async def me_triage(c: AsyncClient, w: dict[str, Any], who: str = "admin") -> dict[str, Any]:
    features = ok(await c.get("/api/v1/me", headers=w[who]))["ai_features"]
    return dict(features["triage"])


async def test_triage_runs_on_the_own_key_without_cevanos(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    features = ok(await cv.get("/api/v1/me", headers=w["admin"]))["ai_features"]
    assert features["triage"]["state"] == "available"
    assert features["summary"]["state"] == "locked"  # only Triage opens with an own key
    settings = ok(await cv.get(S, headers=w["admin"]))
    assert settings["engine"] == "own_key" and settings["ai_state"] == "ok"
    ticket = await new_ticket(cv, w)
    ok(await cv.post(f"{T}/{ticket}/messages", headers=w["admin"],
                     json={"kind": "note", "body": "Secret note about Ravi"}), 201)  # fmt: skip
    assert (await run(sm, world, app)).get("done") == 1
    [call] = provider.calls()
    assert call.url.path == "/v1/chat/completions"
    wire = json.loads(call.content)
    assert wire["model"] == "gpt-5.4-mini"
    text = json.dumps(wire)
    assert "charged twice" in text.lower() and "<ticket>" in text
    for private in ("Secret note", "admin@example.com", "sk-test"):
        assert private not in text  # no notes, no agents' emails, never the key
    assert [a for a, _ in world.sent if a == "triage_ticket"] == []  # Cevanos never called
    t = await get(cv, w, ticket)
    assert t["triage_state"] == "done" and t["ai_intent"] == "refund_request"
    assert t["ai_urgency"] == "high" and t["priority"] != "high"  # Suggest
    card = await triage(cv, w, ticket)
    assert card["feature"] == "available" and card["latest"]["status"] == "applied"
    assert {x["kind"] for x in card["proposals"]} >= {"priority", "route"}
    assert await usage(cv, w) == {"calls": 1, "failed": 0, "input_tokens": 1200,
                                  "output_tokens": 300}  # fmt: skip
    cevanos_usage = await sql(sm, w["ws"], "SELECT * FROM hd_ai_usage")
    assert cevanos_usage == []  # never counted as Cevanos usage


async def test_cevanos_wins_when_connected(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider, connect=True)
    assert ok(await cv.get(S, headers=w["admin"]))["engine"] == "cevanos"
    assert ok(await cv.get(P, headers=w["admin"]))["in_use"] == "cevanos"
    ticket = await new_ticket(cv, w)
    assert (await run(sm, world, app)).get("done") == 1
    assert len([a for a, _ in world.sent if a == "triage_ticket"]) == 1
    assert provider.calls() == []
    assert (await get(cv, w, ticket))["ai_intent"] == "refund_request"


async def test_only_triage_runs_on_the_key_other_ai_work_is_cancelled(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    other = await ai_jobs.enqueue(sm, w["ws"], Feature.summary, "summary_ticket",
                                  dedupe_key="other-1")  # fmt: skip
    await new_ticket(cv, w)
    assert (await run(sm, world, app)).get("done") == 1
    [row] = await sql(sm, w["ws"], "SELECT state, last_error FROM hd_ai_job WHERE id = :id",
                      id=other)  # fmt: skip
    assert row["state"] == "cancelled" and row["last_error"] == ai_jobs.NEEDS_CEVANOS
    assert len(provider.calls()) == 1


async def test_the_daily_limit_holds_triage_until_midnight(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider, daily_limit=1)
    first = await new_ticket(cv, w)
    second = await new_ticket(cv, w, text="Where is my parcel? Order 2001.")
    ran = await run(sm, world, app)
    assert ran.get("done") == 1 and len(provider.calls()) == 1
    held = await sql(sm, w["ws"], "SELECT run_after FROM hd_ai_job WHERE state = 'queued'")
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    assert len(held) == 1 and held[0]["run_after"].date() >= tomorrow
    assert {(await get(cv, w, t))["triage_state"] for t in (first, second)} == {"done", "pending"}
    shown = await me_triage(cv, w)
    assert shown["state"] == "paused" and "limit for your AI key" in shown["reason"]
    assert ok(await cv.get(S, headers=w["admin"]))["ai_state"] == "daily_cap"
    error(await cv.post(f"{T}/{first}/triage", headers=w["admin"]), 429)
    # Raising the limit lets it run again (the job waits for its time, or a new run).
    ok(await cv.put(P, headers=w["admin"], json={"provider": "openai", "model": "gpt-5.4-mini",
                                                 "daily_limit": 5}))  # fmt: skip
    assert (await me_triage(cv, w))["state"] == "available"


async def test_a_bad_answer_is_tried_again_and_counted_as_failed(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    provider.answer = "I think it is a refund."
    ticket = await new_ticket(cv, w)
    assert (await run(sm, world, app)).get("retry") == 1
    assert (await usage(cv, w))["failed"] == 1
    provider.answer = answer(w["team"])["data"]
    later = datetime.now(UTC) + timedelta(minutes=2)
    assert (await run(sm, world, app, at=later)).get("done") == 1
    assert (await get(cv, w, ticket))["ai_intent"] == "refund_request"
    assert (await usage(cv, w))["calls"] == 2


async def test_a_refused_key_fails_the_run_and_keyword_triage_stays(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    provider.status = 401
    ticket = await new_ticket(cv, w)
    assert (await run(sm, world, app)).get("failed") == 1
    t = await get(cv, w, ticket)
    assert t["triage_state"] == "failed" and t["topic"]  # keyword triage still set a topic
    [failed] = await sql(sm, w["ws"], "SELECT status, error FROM hd_ai_triage "
                                      "WHERE ticket_id = :t", t=ticket)  # fmt: skip
    assert failed["status"] == "failed" and "refused the key" in failed["error"]
    assert "sk-test" not in failed["error"]
    health = await sql(sm, w["ws"], "SELECT * FROM hd_ai_state")
    assert health == []  # Cevanos's health is never touched by an own-key failure


async def test_the_ai_off_switch_stops_own_key_triage(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    await new_ticket(cv, w)
    ok(await cv.put("/api/v1/ai/off", headers=w["admin"], json={"off": True}))
    await run(sm, world, app)
    assert provider.calls() == []
    states = await sql(sm, w["ws"], "SELECT state FROM hd_ai_job WHERE feature = 'triage'")
    assert {r["state"] for r in states} <= {"cancelled"}
    assert (await me_triage(cv, w))["state"] == "off"


async def test_turning_triage_on_needs_cevanos_or_an_own_key(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    refused = error(await cv.put(S, headers=w["admin"], json={"mode": "suggest"}), 409)
    assert "own AI key" in refused["message"]
    assert (await me_triage(cv, w))["state"] == "locked"
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    ok(await cv.put(S, headers=w["admin"], json={"mode": "suggest"}))


async def test_a_person_can_run_triage_again_on_the_key(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    ticket = await new_ticket(cv, w)
    await run(sm, world, app)
    ok(await cv.post(f"{T}/{ticket}/triage", headers=w["admin"]), 202)
    assert (await run(sm, world, app)).get("done") == 1
    assert len(provider.calls()) == 2


async def test_removing_the_key_locks_triage_and_cancels_waiting_runs(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    await new_ticket(cv, w)
    assert (await cv.delete(P, headers=w["admin"])).status_code == 204
    assert (await me_triage(cv, w))["state"] == "locked"
    await run(sm, world, app)
    assert provider.calls() == []
    states = await sql(sm, w["ws"], "SELECT state FROM hd_ai_job WHERE feature = 'triage'")
    assert {r["state"] for r in states} == {"cancelled"}


async def test_a_server_without_own_keys_never_uses_a_saved_key(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    await new_ticket(cv, w)
    app.state.own_keys = None  # CEDESK_AI_OWN_KEY=false
    assert (await me_triage(cv, w))["state"] == "locked"
    await run(sm, world, app)
    assert provider.calls() == []


async def test_an_unreadable_key_locks_triage_with_its_own_reason(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    await new_ticket(cv, w)
    await sql(sm, w["ws"], "UPDATE hd_ai_provider SET credentials_sealed = '\\x00'")
    shown = await me_triage(cv, w)
    assert shown["state"] == "locked" and "AI key can't be read" in shown["reason"]
    await run(sm, world, app)
    assert provider.calls() == []


# Phase 3: backfill and similar tickets on the own key

B = "/api/v1/ai/triage/backfill"


def window() -> dict[str, Any]:
    now = datetime.now(UTC)
    return {"start": (now - timedelta(days=1)).isoformat(), "end": now.isoformat()}


async def old_own_desk(
    c: AsyncClient, sm: Sm, fake: FakeAi, provider: FakeProvider, **key: Any
) -> dict[str, Any]:
    """No Cevanos, an own key, three tickets made while AI Triage was off; then it is on."""
    w = await desk(c, sm, fake, connect=False)
    for k, label in (("refund_request", "Refund request"), ("delivery_status", "Delivery")):
        ok(await c.post(I, headers=w["admin"], json={"key": k, "label": label}), 201)
    ok(await c.put(P, headers=w["admin"], json=openai(**key)))
    w["old"] = [w["ticket"]] + [await new_ticket(c, w) for _ in range(2)]
    ok(await c.put(S, headers=w["admin"], json={"mode": "suggest"}))
    provider.answer = answer()["data"]
    return w


async def backfill_pass(sm: Sm, fake: FakeAi, app: FastAPI) -> int:
    return await triage_backfill.run_everywhere(
        sm, make_cevanos(Settings(), connect=fake.connect), own_keys=app.state.own_keys
    )


async def test_backfill_runs_on_the_own_key_with_a_token_estimate(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await old_own_desk(cv, sm, world, provider)
    est = ok(await cv.post(f"{B}/estimate", headers=w["admin"], json=window()))
    assert est["engine"] == "own_key" and est["tickets"] == 3
    assert est["credits"] is None and est["tokens"] is None and est["days"] == 1  # no calls yet
    await new_ticket(cv, w)  # one live run: 1200 + 300 tokens
    assert (await run(sm, world, app)).get("done") == 1
    est = ok(await cv.post(f"{B}/estimate", headers=w["admin"], json=window()))
    assert est["tickets"] == 3 and est["tokens_per_ticket"] == 1500 and est["tokens"] == 4500
    made = ok(await cv.post(B, headers=w["admin"], json={**window(), "confirm": True}), 201)
    assert made["engine"] == "own_key" and made["estimate_tokens"] == 4500
    assert await backfill_pass(sm, world, app) == 3
    assert (await run(sm, world, app)).get("done") == 3
    assert len(provider.calls()) == 4
    for t in w["old"]:
        [r] = await sql(sm, w["ws"], "SELECT status, backfill_id FROM hd_ai_triage "
                                     "WHERE ticket_id = :t", t=t)  # fmt: skip
        assert r["status"] == "stored_only" and str(r["backfill_id"]) == made["id"]
    assert [a for a, _ in world.sent if a == "triage_ticket"] == []  # never Cevanos
    assert (await usage(cv, w))["calls"] == 4


async def test_backfill_leaves_a_fifth_of_the_daily_limit_for_new_tickets(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await old_own_desk(cv, sm, world, provider, daily_limit=3)  # backfill: 2 a day
    est = ok(await cv.post(f"{B}/estimate", headers=w["admin"], json=window()))
    assert est["days"] == 2
    ok(await cv.post(B, headers=w["admin"], json={**window(), "confirm": True}), 201)
    assert await backfill_pass(sm, world, app) == 2  # not 3
    assert await backfill_pass(sm, world, app) == 0  # the 2 still wait: nothing more
    await run(sm, world, app)
    assert len(provider.calls()) == 2
    assert await backfill_pass(sm, world, app) == 0  # today's share is used
    new = await new_ticket(cv, w)  # a new ticket still gets the last call
    assert (await run(sm, world, app)).get("done") == 1
    assert (await get(cv, w, new))["ai_intent"] == "refund_request"


async def test_backfill_needs_cevanos_or_an_own_key(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    refused = await cv.post(f"{B}/estimate", headers=w["admin"], json=window())
    assert refused.status_code == 409


async def test_similar_tickets_on_an_own_key_use_cedesks_own_match(
    cv: AsyncClient, app: FastAPI, app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider
) -> None:
    sm = app_sessionmaker
    w = await own_desk(cv, sm, world, provider)
    ok(await cv.put(S, headers=w["admin"], json={"mode": "suggest", "similar_index": True}))
    old = await new_ticket(cv, w, text="I was charged twice for order 1042.")
    await run(sm, world, app)
    ok(await cv.patch(f"{T}/{old}", headers=w["admin"], json={"status": "resolved"}))
    other = await new_ticket(cv, w, text="Charged twice again for order 1042, refund please.",
                             contact={"email": "mia@example.org", "name": "Mia"})  # fmt: skip
    await run(sm, world, app)
    found = ok(await cv.get(f"{T}/{other}/similar", headers=w["admin"]))
    assert found["source"] == "fallback"
    assert [x["ticket_id"] for x in found["tickets"]] == [old]  # shared order id, resolved
    # No index job is queued without Cevanos, even with the index setting on.
    await similar_tickets.plan_everywhere(sm)
    jobs = await sql(sm, w["ws"], "SELECT * FROM hd_ai_job WHERE kind LIKE 'similar%'")
    assert jobs == []
    assert [a for a, _ in world.sent if a.startswith("similar")] == []
