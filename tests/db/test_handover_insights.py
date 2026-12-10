"""Every handover teaches Cevanos (AI-native plan PR 13, Feature W1), against the fake
Cevanos, with RLS on: grouping, no names or emails sent, one suggestion when sent twice."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_summary as weeks
from cedesk.helpdesk.service import ai_jobs, handover_insights
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

H = "/api/v1/ai/handover-insights"


async def run(sm: Sm, fake: FakeAi, now: datetime) -> None:
    """Passes until no workspace has a due job left: other tests' jobs may fill a pass."""
    cevanos = make_cevanos(Settings(), connect=fake.connect)
    await handover_insights.run_due(sm, cevanos, now)
    for _ in range(20):
        if not await ai_jobs.run_due(sm, cevanos, handover_insights.HANDLERS,
                                     now=datetime.now(UTC)):  # fmt: skip
            break


async def last_week(sm: Sm, w: dict[str, Any], now: datetime) -> tuple[Any, datetime]:
    async with workspace_session(sm, w["ws"]) as s:
        week = weeks.last_week(now, await handover_insights._timezone(s))
        start, _ = weeks.bounds(week, await handover_insights._timezone(s))
    return week, start


async def handed_over(c: AsyncClient, sm: Sm, w: dict[str, Any], at: datetime, *, reason: str,
                      topic: str | None, name: str, email: str) -> str:  # fmt: skip
    made = ok(await c.post(T, headers=w["admin"], json={
        "subject": f"{name} here, {email}: refund for order 1042?",
        "contact": {"email": email, "name": name}}), 201)  # fmt: skip
    await sql(sm, w["ws"], "UPDATE hd_ticket SET source = 'cevanos', source_id = :sid, "
              "handover = CAST(:h AS jsonb), topic = :topic, status = 'resolved', "
              "resolved_at = :at WHERE id = :id", sid=f"conv-{made['id']}",
              h=json.dumps({"reason": reason}), topic=topic, at=at,
              id=UUID(made["id"]))  # fmt: skip
    return str(made["id"])


async def test_last_weeks_handovers_are_grouped_and_sent_once(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    now = datetime.now(UTC)
    week, start = await last_week(sm, w, now)
    refunds = [await handed_over(cv, sm, w, start + timedelta(hours=10 + i),
                                 reason="low_confidence", topic="Refund status",
                                 name=f"Meera{i}", email=f"m{i}@example.org")
               for i in range(6)]  # fmt: skip
    await handed_over(cv, sm, w, start + timedelta(hours=3), reason="customer_asked",
                      topic=None, name="Kabir", email="kabir@example.org")  # fmt: skip
    await handed_over(
        cv,
        sm,
        w,
        start - timedelta(days=2),
        reason="customer_asked",
        topic="Old",
        name="Old",
        email="old@example.org",
    )  # the week before: left out
    world.answers["handover_insights"] = {"data": {"insights": [
        {"group": "g1", "suggestion": "Add the refund-times article to Cevanos knowledge.",
         "kind": "knowledge", "article_title": "Refund times"},
        {"group": "g9", "suggestion": "Made up group"}]}}  # fmt: skip
    await run(sm, world, now)
    jobs = await sql(
        sm, w["ws"], "SELECT state FROM hd_ai_job WHERE kind = :k", k="handover_insights"
    )
    assert [j["state"] for j in jobs] == ["done"]
    [sent] = [b for a, b in world.sent if a == "handover_insights"]
    assert sent["week"] == week.isoformat()
    assert [(g["reason"], g["topic"], g["count"]) for g in sent["groups"]] == [
        ("low_confidence", "refund status", 6), ("customer_asked", "other", 1)]  # fmt: skip
    assert len(sent["groups"][0]["examples"]) == 5
    wire = json.dumps(sent)
    assert "Meera" not in wire and "@example.org" not in wire and "Kabir" not in wire
    # Once a week: running again makes nothing.
    await run(sm, world, now + timedelta(hours=1))
    assert len([a for a, _ in world.sent if a == "handover_insights"]) == 1

    found = ok(await cv.get(H, headers=w["admin"]))
    assert found["ai_state"] == "available" and found["week"] == week.isoformat()
    first, second = found["items"]
    assert first["count"] == 6 and first["state"] == "new" and len(first["examples"]) == 5
    assert set(first["example_ticket_ids"]) <= set(refunds)
    assert first["suggestion"]["text"].startswith("Add the refund-times")
    assert second["suggestion"] is None
    assert (await cv.get(H, headers=w["asha"])).status_code == 403
    # Sent twice: one suggestion, the same key.
    world.answers["send_suggestion"] = {"data": {"id": "sug_123"}}
    one = ok(await cv.post(f"{H}/{first['id']}/send", headers=w["admin"]))
    two = ok(await cv.post(f"{H}/{first['id']}/send", headers=w["admin"]))
    assert (
        one["state"] == "sent"
        and one["cevanos_suggestion_id"] == "sug_123" == two["cevanos_suggestion_id"]
    )
    assert len([a for a, _ in world.sent if a == "send_suggestion"]) == 1
    assert f"insight:{first['id']}" in world.keys
    assert (await cv.post(f"{H}/{first['id']}/dismiss", headers=w["admin"])).status_code == 409
    # No suggestion: nothing to send; dismissed instead.
    assert (await cv.post(f"{H}/{second['id']}/send", headers=w["admin"])).status_code == 409
    assert (await cv.post(f"{H}/{second['id']}/dismiss", headers=w["admin"])).status_code == 204
    states = [i["state"] for i in ok(await cv.get(H, headers=w["admin"]))["items"]]
    assert states == ["sent", "dismissed"]
    bad = await cv.get(H, headers=w["admin"], params={"week": "2026-11-25"})
    assert bad.status_code == 422


async def test_locked_without_cevanos_and_no_job(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    now = datetime.now(UTC)
    _, start = await last_week(sm, w, now)
    await handed_over(cv, sm, w, start + timedelta(hours=5), reason="low_confidence",
                      topic="Refund", name="Meera", email="m@example.org")  # fmt: skip
    await run(sm, world, now)
    assert await sql(sm, w["ws"], "SELECT * FROM hd_ai_job") == [] and world.sent == []
    found = ok(await cv.get(H, headers=w["admin"]))
    assert found["ai_state"] == "locked" and found["items"] == []
