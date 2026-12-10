"""The AI action log and Undo (AI-native plan PR 5, Feature A) and the "sent by AI" label
(G7), with RLS on. The AI's own actions come in PR 6: here a test plays the AI by changing
the ticket and logging the change with `ai_log.log_change`, as the AI will."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import portal as portal_rules
from cedesk.helpdesk.domain.ai_log import Kind, snapshot
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai_log
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, cv, desk, world  # noqa: F401 (fixtures)

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
A = "/api/v1/ai/actions"


async def ai_did(
    c: AsyncClient, sm: Sm, w: dict[str, Any], kind: Kind, change: dict[str, Any],
    keys: frozenset[str], field_keys: frozenset[str] = frozenset(),
) -> str:  # fmt: skip
    """The AI changes the ticket (here through the Admin's PATCH) and logs it."""
    ticket = UUID(w["ticket"])
    async with workspace_session(sm, w["ws"]) as s:
        row = await ticket_repo.ticket_detail(s, ticket)
        assert row is not None
        before = snapshot(row, keys, field_keys)
    ok(await c.patch(f"{T}/{ticket}", headers=w["admin"], json=change))
    async with workspace_session(sm, w["ws"]) as s:
        row = await ticket_repo.ticket_detail(s, ticket)
        assert row is not None
        after = snapshot(row, keys, field_keys | frozenset(change.get("fields", {})))
        action = await ai_log.log_change(
            s, w["ws"], feature="autonomy", kind=kind, ticket_id=ticket, before=before,
            after=after, now=datetime.now(UTC), autonomy="automatic",
            reason="The customer asked twice", confidence=0.91, sources=["kb:12"],
        )  # fmt: skip
    return str(action)


async def ticket(c: AsyncClient, w: dict[str, Any]) -> Any:
    return ok(await c.get(f"{T}/{w['ticket']}", headers=w["admin"]))


async def test_undo_puts_the_priority_back_as_the_person(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    was = (await ticket(cv, w))["priority"]
    action = await ai_did(cv, app_sessionmaker, w, Kind.priority, {"priority": "urgent"},
                          frozenset({"priority"}))  # fmt: skip
    found = ok(await cv.get(f"{A}/{action}", headers=w["admin"]))
    assert found["state"] == "done" and found["reversible"] is True and found["verified_at"]
    assert found["before"] == {"priority": was} and found["after"] == {"priority": "urgent"}
    assert found["reason"] == "The customer asked twice" and found["sources"] == ["kb:12"]
    undone = ok(await cv.post(f"{A}/{action}/undo", headers=w["asha"]))
    assert undone["state"] == "undone" and undone["undone_by_name"] == "Asha"
    assert (await ticket(cv, w))["priority"] == was
    again = await cv.post(f"{A}/{action}/undo", headers=w["asha"])
    assert again.status_code == 409 and again.json()["error"]["code"] == "not_reversible"
    thread = ok(await cv.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))
    bodies = [m["body"] for m in thread["messages"]]
    assert "AI action undone by Asha (priority)" in bodies
    audit = ok(await cv.get("/api/v1/audit", headers=w["admin"], params={"area": "ai"}))
    assert [e["action"] for e in audit["entries"]] == ["undone"]


async def test_undo_never_overwrites_a_persons_change(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    action = await ai_did(cv, app_sessionmaker, w, Kind.priority, {"priority": "high"},
                          frozenset({"priority"}))  # fmt: skip
    ok(await cv.patch(f"{T}/{w['ticket']}", headers=w["asha"], json={"priority": "low"}))
    refused = await cv.post(f"{A}/{action}/undo", headers=w["admin"])
    assert refused.status_code == 409
    error = refused.json()["error"]
    assert error["code"] == "changed_since"
    assert error["details"] == [{"field": "priority", "location": "ticket", "message": "Now: low"}]
    assert (await ticket(cv, w))["priority"] == "low"
    assert ok(await cv.get(f"{A}/{action}", headers=w["admin"]))["state"] == "done"


async def test_tag_undo_takes_only_the_ais_tags(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    action = await ai_did(cv, app_sessionmaker, w, Kind.tag, {"add_tags": ["refund"]},
                          frozenset({"tags"}))  # fmt: skip
    ok(await cv.patch(f"{T}/{w['ticket']}", headers=w["asha"], json={"add_tags": ["vip"]}))
    ok(await cv.post(f"{A}/{action}/undo", headers=w["admin"]))
    assert (await ticket(cv, w))["tags"] == ["vip"]


async def test_status_and_assignee_undo(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    pending = await ai_did(cv, app_sessionmaker, w, Kind.pending, {"status": "pending"},
                           frozenset({"status"}))  # fmt: skip
    ok(await cv.post(f"{A}/{pending}/undo", headers=w["admin"]))
    assert (await ticket(cv, w))["status"] == "open"
    me = ok(await cv.get("/api/v1/me", headers=w["asha"]))["member"]["id"]
    assigned = await ai_did(cv, app_sessionmaker, w, Kind.assign, {"assignee_id": me},
                            frozenset({"assignee_id"}))  # fmt: skip
    ok(await cv.post(f"{A}/{assigned}/undo", headers=w["admin"]))
    assert (await ticket(cv, w))["assignee_id"] is None


async def test_what_cant_be_undone(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    async with workspace_session(sm, w["ws"]) as s:
        reply = await ai_repo.log_action(
            s, w["ws"], feature="autonomy", kind="reply", state="done",
            now=datetime.now(UTC), ticket_id=UUID(w["ticket"]),
        )  # fmt: skip
    refused = await cv.post(f"{A}/{reply}/undo", headers=w["admin"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "not_reversible"
    old = await ai_did(cv, sm, w, Kind.priority, {"priority": "high"}, frozenset({"priority"}))
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(
            text("UPDATE hd_ai_action SET finished_at = finished_at - interval '8 days', "
                 "created_at = created_at - interval '8 days' WHERE id = :id"),
            {"id": UUID(old)},
        )  # fmt: skip
    late = await cv.post(f"{A}/{old}/undo", headers=w["admin"])
    assert late.status_code == 410 and late.json()["error"]["code"] == "window_passed"


async def test_log_and_undo_work_without_cevanos(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    assert ok(await cv.get(A, headers=w["admin"])) == {"actions": [], "next_cursor": None}
    action = await ai_did(cv, app_sessionmaker, w, Kind.priority, {"priority": "high"},
                          frozenset({"priority"}))  # fmt: skip
    ok(await cv.put("/api/v1/ai/off", headers=w["admin"], json={"off": True}))
    ok(await cv.post(f"{A}/{action}/undo", headers=w["admin"]))


async def test_who_sees_the_log_paging_and_csv(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    for p in ("high", "urgent", "low"):
        await ai_did(cv, app_sessionmaker, w, Kind.priority, {"priority": p},
                     frozenset({"priority"}))  # fmt: skip
    assert (await cv.get(A, headers=w["asha"])).status_code == 403  # the whole workspace's
    mine = ok(await cv.get(A, headers=w["asha"], params={"ticket_id": w["ticket"]}))
    assert len(mine["actions"]) == 3
    first = ok(await cv.get(A, headers=w["admin"], params={"limit": 2}))
    assert [a["after"]["priority"] for a in first["actions"]] == ["low", "urgent"]
    rest = ok(await cv.get(A, headers=w["admin"], params={"cursor": first["next_cursor"]}))
    assert [a["after"]["priority"] for a in rest["actions"]] == ["high"]
    assert rest["next_cursor"] is None
    done = ok(await cv.get(A, headers=w["admin"], params={"state": "undone"}))
    assert done["actions"] == []
    csv = await cv.get(f"{A}/export.csv", headers=w["admin"])
    assert csv.status_code == 200 and csv.text.count("autonomy,priority,done") == 3
    assert (await cv.get(f"{A}/export.csv", headers=w["asha"])).status_code == 403
    bad = await cv.get(A, headers=w["admin"], params={"cursor": "nope"})
    assert bad.status_code == 422


async def test_erase_blanks_the_logs_text_and_rows_outlive_the_ticket(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    action = await ai_did(cv, sm, w, Kind.priority, {"priority": "high"}, frozenset({"priority"}))
    async with workspace_session(sm, w["ws"]) as s:
        contact = (await s.execute(text("SELECT contact_id FROM hd_ticket WHERE id = :id"),
                                   {"id": UUID(w["ticket"])})).scalar_one()  # fmt: skip
    erased = ok(await cv.post("/api/v1/privacy/erase", headers=w["admin"], json={
        "contact_id": str(contact), "confirm_email": "priya@example.org"}), 201)  # fmt: skip
    assert erased["counts"]["ai_actions"] == 1
    found = ok(await cv.get(f"{A}/{action}", headers=w["admin"]))
    assert found["reason"] is None and found["before"] is None and found["after"] is None
    assert found["kind"] == "priority" and found["state"] == "done"  # the fact stays
    # No foreign key to the ticket: an archived or deleted ticket keeps its AI history.
    async with workspace_session(sm, w["ws"]) as s:
        fks = (await s.execute(text(
            "SELECT count(*) FROM pg_constraint WHERE conrelid = 'hd_ai_action'::regclass "
            "AND contype = 'f' AND confrelid = 'hd_ticket'::regclass"))).scalar_one()  # fmt: skip
    assert fks == 0


async def test_sent_by_ai_shows_in_the_thread_and_portal(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    sm = app_sessionmaker
    thread = ok(await cv.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]
    reply = next(m for m in thread if m["kind"] == "agent")
    assert reply["sent_by_ai"] is False and reply["ai_action_id"] is None
    async with workspace_session(sm, w["ws"]) as s:
        action = await ai_repo.log_action(
            s, w["ws"], feature="drafts_ahead", kind="reply", state="done",
            now=datetime.now(UTC) - timedelta(seconds=1), ticket_id=UUID(w["ticket"]),
        )  # fmt: skip
        await ai_repo.mark_sent_by_ai(s, UUID(reply["id"]), action)
    thread = ok(await cv.get(f"{T}/{w['ticket']}/messages", headers=w["admin"]))["messages"]
    reply = next(m for m in thread if m["kind"] == "agent")
    assert reply["sent_by_ai"] is True and reply["ai_action_id"] == str(action)
    label = portal_rules.author_label("agent", "Neha", "Priya", "Acme", ai_label="Sent by AI")
    assert label == "Neha · Acme Support · Sent by AI"
    assert portal_rules.author_label("agent", "Neha", "Priya", "Acme") == "Neha · Acme Support"
