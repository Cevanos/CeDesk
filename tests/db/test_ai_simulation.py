"""Test autonomy before switching it on (AI-native plan PR 9, Feature W2), with RLS on."""

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.service import ai_simulation
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_ai_drafts import ready  # first contact allowed: the ticket is a first one

pytestmark = pytest.mark.db

S = "/api/v1/ai/autonomy/simulate"
TAGS_AUTOMATIC = {"tag": {"level": "automatic", "limits": {"min_confidence": 0.8}}}


async def stored(
    sm: Sm,
    w: dict[str, Any],
    *,
    kind: str = "tag",
    state: str = "done",
    confidence: float | None = 0.9,
    outcome: str | None = None,
    autonomy: str | None = "suggest",
    days_ago: float = 1,
    ticket: bool = True,
) -> None:
    """An AI action as Feature 4 stores it."""
    at = datetime.now(UTC) - timedelta(days=days_ago)
    ended = state not in ("suggested", "awaiting_approval", "executing")
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(
            text(
                "INSERT INTO hd_ai_action (workspace_id, feature, kind, state, ticket_id, "
                "autonomy, confidence, proposed, outcome, outcome_at, created_at, finished_at, "
                "undone_at) VALUES (:ws, 'autonomy', :kind, :state, :t, :autonomy, :conf, "
                "CAST(:proposed AS jsonb), :outcome, :outcome_at, :at, :ended, :undone)"
            ),
            {"ws": w["ws"], "kind": kind, "state": state,
             "t": UUID(w["ticket"]) if ticket else None, "autonomy": autonomy,
             "conf": confidence, "proposed": json.dumps({"changes": {"tags": ["late"]}}),
             "outcome": outcome, "outcome_at": at if outcome else None, "at": at,
             "ended": at if ended else None, "undone": at if state == "undone" else None},
        )  # fmt: skip


async def finish(sm: Sm) -> None:
    for _ in range(20):
        if not await ai_simulation.run_due(sm):
            return


async def test_counts_match_a_hand_count(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    await stored(sm, w, confidence=0.9, outcome="used")  # would run by itself
    await stored(sm, w, state="rejected", confidence=0.95, outcome="rejected")  # ... rejected
    await stored(sm, w, state="undone", confidence=0.9, outcome="used")  # ... undone later
    await stored(sm, w, confidence=0.5, outcome="used")  # too unsure: a person decides
    await stored(sm, w, state="blocked", confidence=0.99)  # the safety checks stopped it
    await stored(sm, w, kind="reply", confidence=0.9, outcome="edited")  # replies: Suggest
    await stored(sm, w, ticket=False)  # its ticket is gone
    await stored(sm, w, days_ago=10)  # before the period
    await stored(sm, w, kind="summary", autonomy=None)  # an AI call, not an action
    before = len(world.sent)
    started = ok(await cv.post(S, headers=w["admin"], json={"settings": TAGS_AUTOMATIC}), 202)
    path = f"/api/v1/ai/simulations/{started['id']}"
    assert ok(await cv.get(path, headers=w["admin"]))["state"] == "queued"
    await finish(sm)
    found = ok(await cv.get(path, headers=w["admin"]))
    assert found["state"] == "done" and found["mode"] == "history"
    counters = found["counters"]
    assert {k: v for k, v in counters.items() if k != "by_kind"} == {
        "checked": 7, "would_execute": 3, "would_ask": 1, "would_suggest": 1, "would_off": 0,
        "blocked": 1, "skipped": 1, "later_edited": 0, "later_rejected": 1, "later_undone": 1,
    }  # fmt: skip
    assert counters["by_kind"]["tag"]["would_execute"] == 3
    assert counters["by_kind"]["reply"] == {"would_suggest": 1}
    assert found["settings"]["tag"] == {"level": "automatic", "limits": {}}
    assert found["settings"]["reply"] == {"level": "suggest", "limits": {}}  # as saved
    assert len(found["samples"]) == 4
    asked = [x for x in found["samples"] if x["would"] == "ask_first"]
    assert asked[0]["lowered"] == ["low_confidence"] and asked[0]["ticket_number"]
    assert world.sent[before:] == []  # no Cevanos call, no credits
    async with workspace_session(sm, w["ws"]) as s:
        jobs = (await s.execute(text("SELECT count(*) FROM hd_ai_job"))).scalar_one()
        actions = (await s.execute(text("SELECT count(*) FROM hd_ai_action"))).scalar_one()
    assert jobs == 0 and actions == 9  # nothing queued, nothing logged


async def test_locked_rights_and_one_at_a_time(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    off = await desk(cv, sm, world, connect=False)
    found = error(await cv.post(S, headers=off["admin"], json={"settings": TAGS_AUTOMATIC}), 409)
    assert found["code"] == "cevanos_not_connected"
    w = await desk(cv, sm, world)
    h = w["admin"]
    assert (await cv.post(S, headers=w["asha"], json={"settings": TAGS_AUTOMATIC})).status_code \
        == 403  # fmt: skip
    for bad in ({"settings": {}}, {"settings": {"refund": {"level": "automatic"}}},
                {"settings": {"tag": {"level": "always"}}},
                {"settings": {"nope": {"level": "off"}}},
                {"settings": TAGS_AUTOMATIC, "days": 31}):  # fmt: skip
        assert (await cv.post(S, headers=h, json=bad)).status_code == 422, bad
    first = ok(await cv.post(S, headers=h, json={"settings": TAGS_AUTOMATIC, "days": 30}), 202)
    assert error(await cv.post(S, headers=h, json={"settings": TAGS_AUTOMATIC}), 409)
    path = f"/api/v1/ai/simulations/{first['id']}"
    assert (await cv.get(path, headers=w["asha"])).status_code == 403
    gone = ok(await cv.post(f"{path}/cancel", headers=h))
    assert gone["state"] == "cancelled"
    await finish(sm)
    assert ok(await cv.get(path, headers=h))["counters"]["checked"] == 0  # cancel stopped it
    assert (await cv.post(f"{path}/cancel", headers=h)).status_code == 409
    ok(await cv.post(S, headers=h, json={"settings": TAGS_AUTOMATIC}), 202)  # free again
    # Another workspace's test is not found.
    assert (await cv.get(path, headers=off["admin"])).status_code == 404


async def test_ten_thousand_actions_in_under_a_minute(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(
            text(
                "INSERT INTO hd_ai_action (workspace_id, feature, kind, state, ticket_id, "
                "autonomy, confidence, outcome, outcome_at, created_at, finished_at) "
                "SELECT :ws, 'autonomy', 'tag', 'done', :t, 'suggest', "
                "CASE WHEN g % 10 = 0 THEN 0.5 ELSE 0.9 END, "
                "CASE WHEN g % 50 = 1 THEN 'rejected' ELSE 'used' END, now(), "
                "now() - make_interval(secs => g * 50), now() FROM generate_series(1, 10000) g"
            ),
            {"ws": w["ws"], "t": UUID(w["ticket"])},
        )
    started = ok(await cv.post(S, headers=w["admin"], json={"settings": TAGS_AUTOMATIC}), 202)
    began = time.monotonic()
    await finish(sm)
    took = time.monotonic() - began
    found = ok(await cv.get(f"/api/v1/ai/simulations/{started['id']}", headers=w["admin"]))
    assert found["state"] == "done", found
    assert found["counters"]["checked"] == 10000
    assert found["counters"]["would_ask"] == 1000
    assert found["counters"]["would_execute"] == 9000
    assert found["counters"]["later_rejected"] == 200  # every 50th, all of them sure
    assert len(found["samples"]) == 200
    assert took < 60, took
