"""Replies drafted in advance (AI-native plan PR 7, Feature 2), against the fake Cevanos,
with RLS on. The worker's AI job pass runs here with the time moved on past the minute."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.cevanos_client import make_cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.service import ai_drafts, ai_jobs, customer_replies
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, cv, desk, world  # noqa: F401 (fixtures)

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
GUARDS = {"never_first_contact": False}


async def ready(c: AsyncClient, sm: Sm, fake: FakeAi, **kw: Any) -> dict[str, Any]:
    w = await desk(c, sm, fake, **kw)
    if kw.get("connect", True):
        ok(await c.put("/api/v1/ai/guardrails", headers=w["admin"], json=GUARDS))
    return w


async def customer_writes(sm: Sm, w: dict[str, Any], body: str) -> None:
    await customer_replies.customer_reply(sm, w["ws"], UUID(w["ticket"]), body)


async def jobs(sm: Sm, w: dict[str, Any]) -> list[Any]:
    async with workspace_session(sm, w["ws"]) as s:
        found = await s.execute(text("SELECT kind, state, dedupe_key FROM hd_ai_job"))
        return list(found.mappings().all())


async def run(sm: Sm, fake: FakeAi) -> dict[str, int]:
    later = datetime.now(UTC) + timedelta(seconds=61)
    cevanos = make_cevanos(Settings(), connect=fake.connect)
    return await ai_jobs.run_due(sm, cevanos, ai_drafts.HANDLERS, now=later)


async def draft_of(c: AsyncClient, w: dict[str, Any], who: str = "admin") -> Any:
    return ok(await c.get(f"{T}/{w['ticket']}/ai-draft", headers=w[who]))


def sent_to_cevanos(fake: FakeAi) -> list[dict[str, Any]]:
    return [body for action, body in fake.sent if action == "draft_ahead"]


async def test_a_customer_message_gets_a_draft_a_minute_later(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    assert (await draft_of(cv, w))["state"] == "none"
    await customer_writes(sm, w, "Any news on my parcel?")
    await customer_writes(sm, w, "My card is 4111 1111 1111 1111, order 1042.")
    queued = await jobs(sm, w)
    assert [(j["kind"], j["state"]) for j in queued] == [("draft_ticket", "queued")]  # one job
    await run(sm, world)
    found = await draft_of(cv, w)
    assert found["state"] == "ready"
    draft = found["draft"]
    assert draft["body"] == "Hi Priya, your parcel ships on Tuesday."
    assert draft["confidence_band"] == "high" and draft["state"] == "ready"
    sent = sent_to_cevanos(world)
    assert len(sent) == 1
    assert "4111" not in sent[0]["customer_text"] and "order 1042" in sent[0]["customer_text"]
    assert "Courier says Tuesday" not in sent[0]["conversation"]  # notes never go to Cevanos
    # The draft is a suggestion in the action log: nothing was sent to the customer.
    log = ok(await cv.get("/api/v1/ai/actions", headers=w["admin"],
                          params={"ticket_id": w["ticket"], "state": "suggested"}))  # fmt: skip
    assert [a["kind"] for a in log["actions"]] == ["reply"]
    messages = ok(await cv.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]
    assert not any(m["body"] == draft["body"] for m in messages)


async def test_a_new_message_makes_the_draft_stale(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await customer_writes(sm, w, "Any news?")
    await run(sm, world)
    first = (await draft_of(cv, w))["draft"]
    await customer_writes(sm, w, "Hello??")
    assert (await draft_of(cv, w))["state"] == "none"
    row = ok(await cv.get(f"/api/v1/ai/actions/{first['ai_action_id']}", headers=w["admin"]))
    assert row["state"] == "discarded"
    await run(sm, world)
    assert (await draft_of(cv, w))["draft"]["id"] != first["id"]


async def test_no_draft_when_nothing_waits_on_us_or_no_cevanos(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await customer_writes(sm, w, "Any news?")
    ok(await cv.patch(f"{T}/{w['ticket']}", headers=w["admin"], json={"status": "resolved"}))
    await run(sm, world)
    assert sent_to_cevanos(world) == [] and (await draft_of(cv, w))["state"] == "none"
    unplugged = await ready(cv, sm, world, connect=False)
    await customer_writes(sm, unplugged, "Any news?")
    assert await jobs(sm, unplugged) == []  # no connection: no job
    assert (await draft_of(cv, unplugged))["state"] == "locked"
    reply_off = await ready(cv, sm, world)
    ok(await cv.put("/api/v1/ai/autonomy/reply", headers=reply_off["admin"],
                    json={"level": "off"}))  # fmt: skip
    await customer_writes(sm, reply_off, "Any news?")
    assert await jobs(sm, reply_off) == []  # reply autonomy Off: Cevanos isn't asked


async def test_sources_only_from_the_candidates(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    article = ok(await cv.post("/api/v1/articles", headers=w["admin"], json={
        "title": "Where is my parcel", "body": "Parcels ship within 3 days.",
        "status": "published"}), 201)  # fmt: skip
    world.answers["draft_ahead"]["data"]["sources"] = [article["id"], "made-up-id"]
    await customer_writes(sm, w, "Where is my parcel?")
    await run(sm, world)
    offered = [c["id"] for c in sent_to_cevanos(world)[0]["candidates"]]
    assert offered == [article["id"]]
    assert (await draft_of(cv, w))["draft"]["sources"] == [article["id"]]


async def test_sending_the_draft_records_its_outcome_and_label(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await customer_writes(sm, w, "Any news?")
    await run(sm, world)
    draft = (await draft_of(cv, w))["draft"]
    sent = ok(await cv.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json={
        "kind": "reply", "body": draft["body"], "ai_draft_id": draft["id"]}), 201)  # fmt: skip
    assert sent["sent_by_ai"] is True and sent["ai_action_id"] == draft["ai_action_id"]
    row = ok(await cv.get(f"/api/v1/ai/actions/{draft['ai_action_id']}", headers=w["admin"]))
    assert row["state"] == "done" and row["decided_by_name"] == "Asha"
    again = await cv.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json={
        "kind": "reply", "body": "x", "ai_draft_id": draft["id"]})  # fmt: skip
    assert again.status_code == 409
    # A second round, edited before it goes: the person's reply, no label.
    await customer_writes(sm, w, "Thanks, and the refund?")
    await run(sm, world)
    second = (await draft_of(cv, w))["draft"]
    edited = ok(await cv.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json={
        "kind": "reply", "body": "The refund went out today.",
        "ai_draft_id": second["id"]}), 201)  # fmt: skip
    assert edited["sent_by_ai"] is False
    outcomes = ok(await cv.get("/api/v1/ai/outcomes", headers=w["admin"]))["groups"]
    assert outcomes[0]["used"] == 1 and outcomes[0]["edited"] == 1
    note = await cv.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json={
        "kind": "note", "body": "x", "ai_draft_id": second["id"]})  # fmt: skip
    assert note.status_code == 422


async def test_reject_and_refresh(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await customer_writes(sm, w, "Any news?")
    await run(sm, world)
    draft = (await draft_of(cv, w))["draft"]
    path = f"{T}/{w['ticket']}/ai-draft/{draft['id']}/reject"
    assert (await cv.post(path, headers=w["asha"], json={"reason": "nope"})).status_code == 422
    no = ok(await cv.post(path, headers=w["asha"], json={"reason": "wrong_facts", "note": "Mon"}))
    assert no["state"] == "rejected"
    action = ok(await cv.get(f"/api/v1/ai/actions/{draft['ai_action_id']}", headers=w["admin"]))
    assert action["state"] == "rejected"
    assert (await cv.post(path, headers=w["asha"], json={"reason": "tone"})).status_code == 409
    queued = ok(await cv.post(f"{T}/{w['ticket']}/ai-draft/refresh", headers=w["asha"]), 202)
    assert queued["job_id"] is not None
    assert (await cv.post(f"{T}/{w['ticket']}/ai-draft/refresh",
                          headers=w["lee"])).status_code == 403  # fmt: skip
    ok(await cv.put("/api/v1/ai/off", headers=w["admin"], json={"off": True}))
    off = await cv.post(f"{T}/{w['ticket']}/ai-draft/refresh", headers=w["asha"])
    assert off.status_code == 409 and off.json()["error"]["code"] == "ai_off"


async def test_automatic_replies_send_by_themselves_with_the_label(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ok(await cv.put("/api/v1/ai/autonomy/reply", headers=w["admin"],
                    json={"level": "automatic"}))  # fmt: skip
    await customer_writes(sm, w, "Any news?")
    await run(sm, world)
    messages = ok(await cv.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]
    sent = next(m for m in messages if m["body"] == "Hi Priya, your parcel ships on Tuesday.")
    assert sent["kind"] == "agent" and sent["sent_by_ai"] is True
    assert (await draft_of(cv, w))["state"] == "none"  # used: nothing waits
    world.answers["draft_ahead"]["data"]["confidence"] = 0.5  # unsure: a person decides
    await customer_writes(sm, w, "And the refund?")
    await run(sm, world)
    waiting = (await draft_of(cv, w))["draft"]
    row = ok(await cv.get(f"/api/v1/ai/actions/{waiting['ai_action_id']}", headers=w["admin"]))
    assert row["state"] == "awaiting_approval"


async def draft_ready(c: AsyncClient, sm: Sm, fake: FakeAi) -> tuple[dict[str, Any], Any]:
    w = await ready(c, sm, fake)
    await customer_writes(sm, w, "Any news?")
    await run(sm, fake)
    return w, (await draft_of(c, w))["draft"]


async def replies(c: AsyncClient, w: dict[str, Any], body: str) -> int:
    found = ok(await c.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]
    return sum(1 for m in found if m["body"] == body)


async def test_a_double_click_sends_the_draft_once(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w, draft = await draft_ready(cv, app_sessionmaker, world)
    send = {"kind": "reply", "body": draft["body"], "ai_draft_id": draft["id"]}
    path = f"{T}/{w['ticket']}/messages"
    both = await asyncio.gather(
        cv.post(path, headers=w["asha"] | {"Idempotency-Key": "click-1"}, json=send),
        cv.post(path, headers=w["asha"] | {"Idempotency-Key": "click-2"}, json=send),
    )
    assert sorted(r.status_code for r in both) == [201, 409]
    assert await replies(cv, w, draft["body"]) == 1


async def test_a_used_draft_is_not_sent_again_with_a_new_key(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w, draft = await draft_ready(cv, app_sessionmaker, world)
    send = {"kind": "reply", "body": draft["body"], "ai_draft_id": draft["id"]}
    path = f"{T}/{w['ticket']}/messages"
    first = ok(await cv.post(path, headers=w["asha"] | {"Idempotency-Key": "k1"}, json=send), 201)
    again = await cv.post(path, headers=w["asha"] | {"Idempotency-Key": "k1"}, json=send)
    assert again.status_code == 201 and again.json()["id"] == first["id"]  # a replay
    assert again.headers.get("Idempotent-Replayed") == "true"
    other = await cv.post(path, headers=w["asha"] | {"Idempotency-Key": "k2"}, json=send)
    assert other.status_code == 409
    assert await replies(cv, w, draft["body"]) == 1


async def test_deciding_in_the_action_log_closes_the_draft(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w, draft = await draft_ready(cv, sm, world)
    actions = f"/api/v1/ai/actions/{draft['ai_action_id']}"
    ok(await cv.post(f"{actions}/approve", headers=w["asha"], json={}))
    assert (await draft_of(cv, w))["state"] == "none"  # not offered again
    send = {"kind": "reply", "body": draft["body"], "ai_draft_id": draft["id"]}
    late = await cv.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json=send)
    assert late.status_code == 409
    assert await replies(cv, w, draft["body"]) == 1
    await customer_writes(sm, w, "And the refund?")
    await run(sm, world)
    second = (await draft_of(cv, w))["draft"]
    ok(await cv.post(f"/api/v1/ai/actions/{second['ai_action_id']}/reject", headers=w["asha"],
                     json={"reason": "wrong"}))  # fmt: skip
    assert (await draft_of(cv, w))["state"] == "none"
    async with workspace_session(sm, w["ws"]) as s:
        state = await s.execute(text("SELECT state FROM hd_ai_draft WHERE id = :d"),
                                {"d": UUID(second["id"])})  # fmt: skip
        assert state.scalar_one() == "rejected"


async def test_the_stored_draft_follows_the_workspace_guardrails(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ok(await cv.put("/api/v1/ai/guardrails", headers=w["admin"],
                    json=GUARDS | {"link_hosts": ["shop.example.com"]}))  # fmt: skip
    linked = "Track it at https://shop.example.com/track/1042 please."
    world.answers["draft_ahead"]["data"]["text"] = linked
    await customer_writes(sm, w, "Any news?")
    await run(sm, world)
    assert (await draft_of(cv, w))["draft"]["body"] == linked


async def test_remove_it_stales_the_draft_and_refresh_writes_a_clean_one(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await customer_writes(sm, w, "I can't log in. My password is Blue-Tree-42, please check.")
    await run(sm, world)
    first = (await draft_of(cv, w))["draft"]
    assert "Blue-Tree-42" not in str(sent_to_cevanos(world)[-1])  # never left, before any click
    messages = ok(await cv.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]
    message = next(m for m in messages if "Blue-Tree-42" in m["body"])
    ok(await cv.post(f"/api/v1/messages/{message['id']}/redact", headers=w["admin"],
                     json={"kind": "password"}))  # fmt: skip
    assert (await draft_of(cv, w))["state"] == "none"
    row = ok(await cv.get(f"/api/v1/ai/actions/{first['ai_action_id']}", headers=w["admin"]))
    assert row["state"] == "discarded"
    ok(await cv.post(f"{T}/{w['ticket']}/ai-draft/refresh", headers=w["asha"]), 202)
    await run(sm, world)
    again = await draft_of(cv, w)
    assert again["state"] == "ready" and again["draft"]["id"] != first["id"]
    assert "[password removed]" in sent_to_cevanos(world)[-1]["customer_text"]
