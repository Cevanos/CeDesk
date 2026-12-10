"""Help-center gaps (AI-native plan PR 15, Feature 9), against the fake Cevanos, with RLS
on: search misses and vote reasons without AI, then the nightly gaps and suggested edits."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.helpdesk.service import ai_jobs, help_gaps
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

A = "/api/v1/articles"
G = "/api/v1/help-center/gaps"


def cevanos(fake: FakeAi) -> Any:
    return make_cevanos(Settings(), connect=fake.connect)


async def run(sm: Sm, fake: FakeAi, now: datetime | None = None) -> None:
    """Passes until no workspace has a due job left: other tests' jobs may fill a pass."""
    await help_gaps.run_due(sm, cevanos(fake), now)
    for _ in range(20):
        if not await ai_jobs.run_due(sm, cevanos(fake), help_gaps.HANDLERS, now=datetime.now(UTC)):
            break


async def article(c: AsyncClient, w: dict[str, Any], title: str, body: str = "Text") -> Any:
    new = {"title": title, "body": body, "status": "published", "category_id": None}
    return ok(await c.post(A, headers=w["admin"], json=new), 201)


async def test_searches_that_find_nothing_are_kept_without_an_ip(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    await article(cv, w, "Refund policy", "How refunds work")
    pub = f"/api/v1/public/{w['slug']}/articles"
    for q, visitor in (("change delivery address", "visitor-one"),
                       ("Change  Delivery address", "visitor-one"),  # same visitor: once
                       ("change delivery address", "visitor-two"),
                       ("change delivery address", None), ("refund", "visitor-one")):  # fmt: skip
        params = {"q": q} | ({"visitor": visitor} if visitor else {})
        ok(await cv.get(pub, params=params, headers={"x-forwarded-for": "203.0.113.9"}))
    rows = await sql(sm, w["ws"], "SELECT * FROM hd_search_miss")
    assert len(rows) == 3 and {r["query"] for r in rows} == {"change delivery address"}
    assert "ip" not in " ".join(rows[0].keys()) and b"visitor-one" not in rows[0]["visitor_hash"]
    found = ok(await cv.get("/api/v1/help-center/search-misses", headers=w["admin"]))
    assert found["items"][0]["query"] == "change delivery address"
    assert found["items"][0]["count"] == 3
    # A bare date in `from`, as the console sends it, is read as UTC midnight.
    since = (datetime.now(UTC) - timedelta(days=30)).date().isoformat()
    dated = ok(await cv.get("/api/v1/help-center/search-misses", headers=w["admin"],
                            params={"from": since}))  # fmt: skip
    assert dated["items"] == found["items"]
    assert (await cv.get("/api/v1/help-center/search-misses",
                         headers=w["asha"])).status_code == 403  # fmt: skip
    # Pruned after 90 days.
    await sql(sm, w["ws"], "UPDATE hd_search_miss SET at = now() - interval '91 days'")
    assert await help_gaps.prune_everywhere(sm) >= 3
    assert await sql(sm, w["ws"], "SELECT * FROM hd_search_miss") == []
    # Without Cevanos the gaps are locked, and no job is made.
    gaps = ok(await cv.get(G, headers=w["admin"]))
    assert gaps["ai_state"] == "locked" and gaps["items"] == []
    await run(sm, world)
    assert await sql(sm, w["ws"], "SELECT * FROM hd_ai_job") == [] and world.sent == []


async def test_a_vote_can_say_why_it_did_not_help(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    a = await article(cv, w, "Refund policy")
    vote = f"/api/v1/public/{w['slug']}/articles/{a['id']}/vote"
    r = await cv.post(vote, json={"helpful": False, "visitor": "visitor-1", "reason": "Too  vague"})
    assert r.status_code == 204
    bad = await cv.post(vote, json={"helpful": True, "visitor": "visitor-2", "reason": "Great"})
    assert bad.status_code == 422
    found = ok(await cv.get(f"{A}/{a['id']}/vote-reasons", headers=w["admin"]))
    assert [i["reason"] for i in found["items"]] == ["Too vague"]


def answer(w: dict[str, Any], tickets: list[str]) -> dict[str, Any]:
    return {"data": {"gaps": [
        {"title": "Change the delivery address", "ticket_ids": tickets[:2],
         "searches": ["change delivery address"], "confidence": 0.9,
         "draft": {"title": "How to change your delivery address",
                   "body": "Open your order and choose **Change address**."}},
        {"title": "Too few", "ticket_ids": tickets[:1], "searches": []},  # dropped: 1 example
        {"title": "Refund policy", "ticket_ids": tickets, "searches": []},  # already an article
        {"title": "Made up", "ticket_ids": ["00000000-0000-0000-0000-000000000000"] * 3},
    ]}}  # fmt: skip


async def test_gaps_need_three_examples_and_the_ai_never_publishes(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    await article(cv, w, "Refund policy")
    made = [w["ticket"]]
    for i in range(2):
        t = ok(await cv.post(T, headers=w["admin"], json={
            "subject": f"Change address for order {i} - call +91 98765 43210",
            "contact": {"email": f"buyer{i}@example.org", "name": f"Buyer {i}"}}), 201)  # fmt: skip
        made.append(t["id"])
    ok(await cv.get(f"/api/v1/public/{w['slug']}/articles",
                    params={"q": "change delivery address", "visitor": "visitor-one"}))  # fmt: skip
    world.answers["knowledge_gaps"] = answer(w, made[1:] + made[:1])
    await run(sm, world)
    jobs = await sql(sm, w["ws"], "SELECT state FROM hd_ai_job WHERE kind = :k", k="help_gaps")
    assert [j["state"] for j in jobs] == ["done"]
    [sent] = [b for a, b in world.sent if a == "knowledge_gaps"]
    wire = json.dumps(sent)
    assert "98765" not in wire and "buyer0@example.org" not in wire  # redacted
    assert {"query": "change delivery address", "count": 1} in sent["searches"]
    found = ok(await cv.get(G, headers=w["admin"]))
    assert found["ai_state"] == "available"
    [gap] = found["items"]
    assert gap["title"] == "Change the delivery address" and gap["question_count"] == 3
    assert len(gap["examples"]) == 2 and gap["example_searches"] == ["change delivery address"]
    assert gap["state"] == "open"
    # Once a night: a second run the same day makes nothing.
    await run(sm, world)
    assert len([a for a, _ in world.sent if a == "knowledge_gaps"]) == 1
    # A draft article, never published.
    art = ok(await cv.post(f"{G}/{gap['id']}/draft-article", headers=w["admin"]), 201)
    assert art["status"] == "draft" and art["title"] == "How to change your delivery address"
    again = await cv.post(f"{G}/{gap['id']}/draft-article", headers=w["admin"])
    assert again.status_code == 409
    rows = await sql(sm, w["ws"], "SELECT status FROM hd_article ORDER BY created_at")
    assert [r["status"] for r in rows] == ["published", "draft"]
    drafted = ok(await cv.get(G, headers=w["admin"], params={"state": "drafted"}))["items"]
    assert drafted[0]["article_id"] == art["id"]
    assert (await cv.get(G, headers=w["asha"])).status_code == 403  # `settings` only
    # The next night: drafted gaps stay; dismissed ones are not suggested again.
    world.answers["knowledge_gaps"] = {"data": {"gaps": [
        {"title": "Change the delivery address", "ticket_ids": made},
        {"title": "Track my parcel", "ticket_ids": made}]}}  # fmt: skip
    await run(sm, world, datetime.now(UTC) + timedelta(hours=25))
    found = ok(await cv.get(G, headers=w["admin"], params={"state": "open"}))["items"]
    assert [g["title"] for g in found] == ["Track my parcel"]
    assert (await cv.post(f"{G}/{found[0]['id']}/dismiss", headers=w["admin"])).status_code == 204
    assert ok(await cv.get(G, headers=w["admin"], params={"state": "open"}))["items"] == []


async def test_an_article_many_found_unhelpful_gets_a_suggested_edit(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    a = await article(cv, w, "Refund policy", "Refunds take time.")
    vote = f"/api/v1/public/{w['slug']}/articles/{a['id']}/vote"
    for i in range(5):
        r = await cv.post(vote, json={"helpful": False, "visitor": f"visitor-{i}",
                                      "reason": "How many days?"})  # fmt: skip
        assert r.status_code == 204
    await cv.post(vote, json={"helpful": True, "visitor": "visitor-9"})
    none = await cv.get(f"{A}/{a['id']}/ai-edit-suggestion", headers=w["admin"])
    assert none.status_code == 404
    world.answers["knowledge_gaps"] = {"data": {"gaps": []}}
    edited = {"title": "Refund policy", "body": "Refunds reach you in 5-7 working days.",
              "reason": "Says how many days."}  # fmt: skip
    world.answers["article_draft"] = {"data": edited}
    await run(sm, world)
    [sent] = [b for a, b in world.sent if a == "article_draft"]
    assert sent["not_helpful"] == 5 and sent["reasons"][0] == "How many days?"
    edit = ok(await cv.get(f"{A}/{a['id']}/ai-edit-suggestion", headers=w["admin"]))
    assert edit["body"].startswith("Refunds reach you") and edit["not_helpful"] == 5
    kept = ok(await cv.get(f"{A}/{a['id']}", headers=w["admin"]))
    assert kept["body"] == "Refunds take time."  # never applied
    # Disconnected: locked.
    await sql(sm, w["ws"], "DELETE FROM hd_cevanos_connection")
    locked = await cv.get(f"{A}/{a['id']}/ai-edit-suggestion", headers=w["admin"])
    assert error(locked, 409)["code"] == "cevanos_not_connected"
