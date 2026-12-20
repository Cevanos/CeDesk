"""AI autonomy (AI-native plan PR 6, Feature 4) and draft outcomes (G6), with RLS on.
The AI's answers come straight into `ai_autonomy.propose`, as the AI features (PR 7, 8)
will send them."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.service import ai_autonomy
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, cv, desk, world  # noqa: F401 (fixtures)
from tests.db.test_ai_controls import with_supervisor

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
A = "/api/v1/ai/actions"
AU = "/api/v1/ai/autonomy"
KEEP = {"min_confidence": 0.9}


async def ready(c: AsyncClient, sm: Sm, fake: FakeAi, **kw: Any) -> dict[str, Any]:
    """A desk whose one ticket isn't held back as a first contact."""
    w = await with_supervisor(c, await desk(c, sm, fake, **kw))
    ok(await c.put("/api/v1/ai/guardrails", headers=w["admin"],
                   json={"never_first_contact": False}))  # fmt: skip
    return w


async def level(c: AsyncClient, w: dict[str, Any], kind: str, to: str, **limits: Any) -> Any:
    return await c.put(f"{AU}/{kind}", headers=w["admin"], json={"level": to, "limits": limits})


async def propose(sm: Sm, w: dict[str, Any], kind: Kind, proposed: dict[str, Any],
                  confidence: float = 0.95) -> ai_autonomy.Proposed:  # fmt: skip
    return await ai_autonomy.propose(
        sm, w["ws"], feature="autonomy", kind=kind, ticket_id=UUID(w["ticket"]),
        proposed=proposed, confidence=confidence, reason="Asked for it", sources=["kb:1"],
    )  # fmt: skip


async def ticket(c: AsyncClient, w: dict[str, Any]) -> Any:
    return ok(await c.get(f"{T}/{w['ticket']}", headers=w["admin"]))


async def bodies(c: AsyncClient, w: dict[str, Any]) -> list[Any]:
    return ok(await c.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]


async def test_the_autonomy_page_and_who_may_change_it(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    page = ok(await cv.get(AU, headers=w["sue"]))["kinds"]
    assert len(page) == 12 and {k["level"] for k in page} == {"suggest"}
    refund = next(k for k in page if k["kind"] == "refund")
    assert refund["max_level"] == "ask_first" and refund["locked"] is False
    assert (await cv.get(AU, headers=w["asha"])).status_code == 403
    raise_ = {"level": "automatic", "limits": {}}
    assert (await cv.put(f"{AU}/tag", headers=w["sue"], json=raise_)).status_code == 403
    assert (await level(cv, w, "refund", "automatic")).status_code == 422
    assert (await level(cv, w, "tag", "automatic", min_confidence=5)).status_code == 422
    assert (await cv.put(f"{AU}/nope", headers=w["admin"], json=raise_)).status_code == 404
    tag = ok(await level(cv, w, "tag", "automatic", min_confidence=0.9))
    assert tag["level"] == "automatic" and tag["limits"] == {"min_confidence": 0.9}
    stale = await cv.put(f"{AU}/tag", headers={**w["sue"], "If-Match": '"default"'},
                         json={"level": "suggest", "limits": KEEP})  # fmt: skip
    assert stale.status_code == 409
    lowered = await cv.put(f"{AU}/tag", headers={**w["sue"], "If-Match": tag["etag"]},
                           json={"level": "suggest", "limits": KEEP})  # fmt: skip
    assert ok(lowered)["level"] == "suggest"
    audit = ok(await cv.get("/api/v1/audit", headers=w["admin"], params={"area": "ai"}))
    changes = [e for e in audit["entries"] if e["action"] == "autonomy_changed"]
    assert len(changes) == 2


async def test_without_cevanos_only_lowering_works(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world, connect=False)
    page = ok(await cv.get(AU, headers=w["admin"]))["kinds"]
    assert {k["effective_level"] for k in page} == {"off"} and all(k["locked"] for k in page)
    refused = await level(cv, w, "tag", "automatic")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "cevanos_not_connected"
    assert ok(await level(cv, w, "tag", "off"))["level"] == "off"


async def test_suggest_then_a_person_approves_as_themselves(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    found = await propose(app_sessionmaker, w, Kind.priority, {"changes": {"priority": "urgent"}})
    assert found.state == "suggested" and found.level == "suggest"
    assert (await ticket(cv, w))["priority"] != "urgent"  # nothing happened yet
    done = ok(await cv.post(f"{A}/{found.action_id}/approve", headers=w["asha"], json={}))
    assert done["state"] == "done" and done["decided_by_name"] == "Asha" and done["verified_at"]
    assert done["after"] == {"priority": "urgent"} and done["autonomy"] == "suggest"
    assert (await ticket(cv, w))["priority"] == "urgent"
    assert "Priority set to Urgent by Asha" in [m["body"] for m in await bodies(cv, w)]
    again = await cv.post(f"{A}/{found.action_id}/approve", headers=w["asha"], json={})
    assert again.status_code == 409
    ok(await cv.post(f"{A}/{found.action_id}/undo", headers=w["asha"]))  # undoable


async def test_ask_first_waits_and_can_be_rejected(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    ok(await level(cv, w, "tag", "ask_first"))
    found = await propose(app_sessionmaker, w, Kind.tag, {"changes": {"add_tags": ["refund"]}})
    assert found.state == "awaiting_approval"
    waiting = ok(await cv.get(A, headers=w["admin"], params={"state": "awaiting_approval"}))
    assert [a["id"] for a in waiting["actions"]] == [str(found.action_id)]
    no = ok(await cv.post(f"{A}/{found.action_id}/reject", headers=w["asha"],
                          json={"reason": "Not a refund"}))  # fmt: skip
    assert no["state"] == "rejected" and no["decided_by_name"] == "Asha"
    assert (await ticket(cv, w))["tags"] == []
    outcomes = ok(await cv.get("/api/v1/ai/outcomes", headers=w["admin"]))
    assert outcomes["groups"] == [{"group": "tag", "proposed": 1, "used": 0, "edited": 0,
                                   "rejected": 1, "expired": 0, "undone": 0,
                                   "open": 0}]  # fmt: skip


async def test_automatic_runs_as_the_ai_and_is_undoable(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    ok(await level(cv, w, "priority", "automatic"))
    found = await propose(app_sessionmaker, w, Kind.priority, {"changes": {"priority": "high"}})
    assert found.state == "done" and found.level == "automatic"
    assert (await ticket(cv, w))["priority"] == "high"
    assert "Priority set to High by Cevanos AI (automatic)" in [
        m["body"] for m in await bodies(cv, w)
    ]
    row = ok(await cv.get(f"{A}/{found.action_id}", headers=w["admin"]))
    assert row["autonomy"] == "automatic" and row["verified_at"] and row["decided_by"] is None
    ok(await cv.post(f"{A}/{found.action_id}/undo", headers=w["asha"]))
    assert (await ticket(cv, w))["priority"] != "high"
    page = ok(await cv.get(AU, headers=w["admin"]))["kinds"]
    record = next(k for k in page if k["kind"] == "priority")["track_record"]
    assert record["proposed"] == 1 and record["unchanged_pct"] == 100.0
    assert record["undone_pct"] == 100.0


async def test_limits_and_guardrails_hand_it_to_a_person(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    ok(await level(cv, w, "priority", "automatic"))
    unsure = await propose(sm, w, Kind.priority, {"changes": {"priority": "high"}}, 0.5)
    assert unsure.state == "awaiting_approval" and unsure.reasons == ["low_confidence"]
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("UPDATE hd_contact SET vip = true"))
    vip = await propose(sm, w, Kind.priority, {"changes": {"priority": "high"}})
    assert vip.state == "awaiting_approval" and vip.reasons == ["vip"]
    row = ok(await cv.get(f"{A}/{vip.action_id}", headers=w["admin"]))
    assert row["autonomy"] == "ask_first"
    assert (await ticket(cv, w))["priority"] != "high"


async def test_reply_drafts_labelled_only_when_sent_unchanged(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    draft = "Hi Priya, your parcel ships on Tuesday."
    first = await propose(sm, w, Kind.reply, {"text": draft})
    ok(await cv.post(f"{A}/{first.action_id}/approve", headers=w["asha"], json={}))
    second = await propose(sm, w, Kind.reply, {"text": draft})
    ok(await cv.post(f"{A}/{second.action_id}/approve", headers=w["asha"],
                     json={"text": "Hi Priya, it ships Wednesday."}))  # fmt: skip
    replies = [m for m in await bodies(cv, w) if m["kind"] == "agent"]
    sent = {m["body"]: m["sent_by_ai"] for m in replies}
    assert sent[draft] is True and sent["Hi Priya, it ships Wednesday."] is False
    found = ok(await cv.get("/api/v1/ai/outcomes", headers=w["admin"]))["groups"]
    assert found[0]["used"] == 1 and found[0]["edited"] == 1
    # A bare date in `from`, as the console sends it, is read as UTC midnight.
    since = (datetime.now(UTC) - timedelta(days=30)).date().isoformat()
    dated = ok(await cv.get("/api/v1/ai/outcomes", headers=w["admin"],
                            params={"from": since, "group_by": "kind"}))["groups"]  # fmt: skip
    assert dated == found
    bad = await propose(sm, w, Kind.reply, {"text": "Refund here: https://evil.example.net/x"})
    assert bad.state == "blocked" and bad.reasons == ["link_not_allowed"]
    row = ok(await cv.get(f"{A}/{bad.action_id}", headers=w["admin"]))
    assert row["state"] == "blocked" and "safety" in row["error"]


async def test_an_automatic_note_and_off_means_not_asked(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    ok(await level(cv, w, "note", "automatic"))
    note = await propose(sm, w, Kind.note, {"text": "Courier confirmed Tuesday."})
    assert note.state == "done"
    made = next(m for m in await bodies(cv, w) if m["body"] == "Courier confirmed Tuesday.")
    assert made["kind"] == "note" and made["sent_by_ai"] is True
    assert made["author_name"] == "AI assistant"
    ok(await level(cv, w, "note", "off"))
    off = await propose(sm, w, Kind.note, {"text": "Another"})
    assert off.action_id is None and off.state == "off"


async def test_switched_off_since_and_expiry(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await ready(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    found = await propose(sm, w, Kind.tag, {"changes": {"add_tags": ["late"]}})
    ok(await level(cv, w, "tag", "off"))
    refused = await cv.post(f"{A}/{found.action_id}/approve", headers=w["asha"], json={})
    assert refused.status_code == 409
    ok(await level(cv, w, "tag", "suggest"))
    old = await propose(sm, w, Kind.tag, {"changes": {"add_tags": ["old"]}})
    async with workspace_session(sm, w["ws"]) as s:
        at = datetime.now(UTC) - timedelta(hours=25)
        await s.execute(text("UPDATE hd_ai_action SET created_at = :at WHERE id = :id"),
                        {"at": at, "id": old.action_id})  # fmt: skip
    assert await ai_autonomy.expire_everywhere(sm) >= 1
    row = ok(await cv.get(f"{A}/{old.action_id}", headers=w["admin"]))
    assert row["state"] == "expired"
    still = ok(await cv.get(f"{A}/{found.action_id}", headers=w["admin"]))
    assert still["state"] == "suggested"
