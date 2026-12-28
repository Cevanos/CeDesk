"""The universal AI agent interface (differentiator plan #8) through the real API with
RLS on: the ai_agent key, proposals and their decisions, action requests, handover."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.service import agent
from tests.db.helpers import Sm, bearer, ok
from tests.db.test_ticket_tools import desk, ticket

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
A = "/api/v1/agent"


async def agent_key(
    client: AsyncClient, w: dict[str, Any], teams: list[str] | None = None
) -> dict[str, str]:
    body: dict[str, Any] = {"name": "Support bot", "access": "ai_agent"}
    if teams is not None:
        body["team_ids"] = [w["teams"][t] for t in teams]
    made = ok(await client.post("/api/v1/api-keys", headers=w["h"], json=body), 201)
    return bearer(made["key"])


async def events_of(sm: Sm, ws: UUID, name: str) -> list[dict[str, Any]]:
    async with workspace_session(sm, ws) as s:
        rows = await s.execute(
            text("SELECT payload FROM hd_outbox WHERE event = :e ORDER BY occurred_at"),
            {"e": name},
        )
        return [r[0] for r in rows.all()]


async def test_an_agent_reads_proposes_and_a_person_approves(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(
        client, w, "Where is my parcel?", description="My card 4111 1111 1111 1111 was charged"
    )
    ok(
        await client.post(
            f"{T}/{t['id']}/messages",
            headers=w["h"],
            json={"kind": "note", "body": "Internal: VIP, be quick"},
        ),
        201,
    )

    page = ok(await client.get(f"{A}/tickets", headers=bot))
    assert t["id"] in [x["id"] for x in page["tickets"]]
    r = await client.get(f"{A}/tickets/{t['id']}", headers=bot)
    assert r.headers["X-CeDesk-Agent-Contract"] == "1"
    found = ok(r)
    bodies = [m["body"] for m in found["messages"]]
    assert all("4111" not in b for b in bodies)  # card numbers taken out
    assert all("Internal" not in b for b in bodies)  # private notes never shown
    assert found["customer"]["name"] == "Priya Sharma" and "email" not in found["customer"]

    made = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "reply", "body": {"text": "It ships today."}},
        ),
        201,
    )
    assert made["state"] == "proposed" and made["key_name"] == "Support bot"
    listed = ok(await client.get(f"{T}/{t['id']}/proposals", headers=w["who"]["neha"]))
    assert [p["id"] for p in listed] == [made["id"]]

    url = f"/api/v1/proposals/{made['id']}/approve"
    done = ok(await client.post(url, headers=w["who"]["neha"]))
    assert done["state"] == "approved" and done["decided_by_name"] == "Neha"
    again = await client.post(url, headers=w["who"]["neha"])
    assert again.status_code == 409  # approved once, sent once
    msgs = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["messages"]
    sent = [m for m in msgs if m["kind"] == "agent" and m["body"] == "It ships today."]
    assert len(sent) == 1 and sent[0]["author_name"] == "Neha"
    [decided] = await events_of(app_sessionmaker, w["ws"], "proposal.decided")
    assert decided["proposal"]["state"] == "approved"
    mine = ok(await client.get(f"{A}/proposals", headers=bot, params={"ticket_id": t["id"]}))
    assert [p["state"] for p in mine] == ["approved"]


async def test_a_reply_edited_then_sent_and_a_rejection(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(client, w, "Refund")
    one = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "reply", "body": {"text": "Draft"}},
        ),
        201,
    )
    done = ok(
        await client.post(
            f"/api/v1/proposals/{one['id']}/approve", headers=w["h"], json={"text": "Better words"}
        )
    )
    assert done["state"] == "edited_and_sent" and done["body"]["text"] == "Better words"
    two = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "note", "body": {"text": "Maybe"}},
        ),
        201,
    )
    edited_note = await client.post(
        f"/api/v1/proposals/{two['id']}/approve", headers=w["h"], json={"text": "x"}
    )
    assert edited_note.status_code == 422  # only a reply can be edited
    no = ok(
        await client.post(
            f"/api/v1/proposals/{two['id']}/reject", headers=w["h"], json={"reason": "Not needed"}
        )
    )
    assert no["state"] == "rejected" and no["reason"] == "Not needed"
    late = await client.post(f"/api/v1/proposals/{two['id']}/approve", headers=w["h"])
    assert late.status_code == 409
    msgs = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["messages"]
    assert [m["body"] for m in msgs if m["kind"] in ("agent", "note")] == ["Better words"]


async def test_a_field_change_is_applied_the_normal_way(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(client, w, "Late order")
    bad = await client.post(
        f"{A}/tickets/{t['id']}/proposals",
        headers=bot,
        json={"kind": "field_change", "body": {"status": "resolved"}},
    )
    assert bad.status_code == 422
    made = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "field_change", "body": {"priority": "urgent", "tags": ["late"]}},
        ),
        201,
    )
    ok(await client.post(f"/api/v1/proposals/{made['id']}/approve", headers=w["who"]["neha"]))
    after = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))
    assert after["priority"] == "urgent" and "late" in after["tags"]
    # A light agent can't change fields, so can't approve one.
    other = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "field_change", "body": {"priority": "low"}},
        ),
        201,
    )
    refused = await client.post(
        f"/api/v1/proposals/{other['id']}/approve", headers=w["who"]["lata"]
    )
    assert refused.status_code == 403


async def test_what_an_agent_key_may_not_do(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(client, w, "A")
    forbidden = [
        ("GET", f"{T}/{t['id']}", None),
        ("POST", f"{T}/{t['id']}/messages", {"kind": "reply", "body": "hi"}),
        ("PATCH", f"{T}/{t['id']}", {"priority": "low"}),
        ("GET", "/api/v1/members", None),
        ("GET", "/api/v1/teams", None),
        ("GET", "/api/v1/api-keys", None),
        ("GET", "/api/v1/roles", None),
        ("GET", "/api/v1/privacy/requests", None),
        ("GET", "/api/v1/audit", None),
        ("POST", f"/api/v1/proposals/{uuid4()}/approve", None),
    ]
    for method, url, body in forbidden:
        r = await client.request(method, url, headers=bot, json=body)
        assert r.status_code == 403, (method, url, r.status_code)
    # And a person (or another key) can't use the agent routes.
    assert (await client.get(f"{A}/tickets", headers=w["h"])).status_code == 403
    rw = ok(
        await client.post(
            "/api/v1/api-keys", headers=w["h"], json={"name": "sync", "access": "read_write"}
        ),
        201,
    )
    assert (await client.get(f"{A}/tickets", headers=bearer(rw["key"]))).status_code == 403
    # Another contract version is refused.
    r = await client.get(f"{A}/tickets", headers=bot | {"X-CeDesk-Agent-Contract": "2"})
    assert r.status_code == 422


async def test_a_key_sees_only_its_teams(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w, teams=["Shipping"])
    ship = await ticket(client, w, "Damaged box", team_id=w["teams"]["Shipping"], assignee_id=None)
    bill = await ticket(client, w, "Invoice copy", team_id=w["teams"]["Billing"])
    ids = [x["id"] for x in ok(await client.get(f"{A}/tickets", headers=bot))["tickets"]]
    assert ship["id"] in ids and bill["id"] not in ids
    assert (await client.get(f"{A}/tickets/{bill['id']}", headers=bot)).status_code == 404
    r = await client.post(
        f"{A}/tickets/{bill['id']}/proposals",
        headers=bot,
        json={"kind": "note", "body": {"text": "x"}},
    )
    assert r.status_code == 404
    # Teams only on an ai_agent key.
    bad = await client.post(
        "/api/v1/api-keys",
        headers=w["h"],
        json={"name": "x", "access": "read", "team_ids": [w["teams"]["Billing"]]},
    )
    assert bad.status_code == 422


async def test_an_action_request_and_a_handover(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(client, w, "Refund please")
    asked = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/action-requests",
            headers=bot,
            json={"amount": "499", "currency": "INR"},
        ),
        201,
    )
    waiting = ok(await client.get("/api/v1/approvals/waiting", headers=w["who"]["adarsh"]))
    assert asked["approval_id"] in [a["id"] for a in waiting]
    ok(
        await client.post(
            f"/api/v1/approvals/{asked['approval_id']}/decide",
            headers=w["who"]["adarsh"],
            json={"decision": "approve"},
        )
    )

    handed = await client.post(
        f"{A}/tickets/{t['id']}/handover",
        headers=bot,
        json={"summary": "Wants 499 back", "reason": "Needs a person"},
    )
    assert handed.status_code == 204, handed.text
    after = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))
    assert after["assignee_id"] is None
    notes = [m["body"] for m in after["messages"] if m["kind"] == "note"]
    assert notes and notes[-1].startswith("Handed over by Support bot: Needs a person")
    entries = ok(await client.get("/api/v1/audit", headers=w["h"], params={"area": "ai_agent"}))
    actions = {e["action"] for e in entries["entries"]}
    assert {"approval_requested", "handed_over"} <= actions
    assert all("Wants 499" not in str(e["detail"]) for e in entries["entries"])


async def test_undecided_proposals_expire_after_a_day(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(client, w, "A")
    made = ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "note", "body": {"text": "x"}},
        ),
        201,
    )
    later = datetime.now(UTC) + timedelta(hours=25)
    assert await agent.expire_workspace(app_sessionmaker, w["ws"], later) == 1
    assert await agent.expire_workspace(app_sessionmaker, w["ws"], later) == 0
    late = await client.post(f"/api/v1/proposals/{made['id']}/approve", headers=w["h"])
    assert late.status_code == 409


async def test_erasing_the_customer_blanks_proposals(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(client, w, "A")
    ok(
        await client.post(
            f"{A}/tickets/{t['id']}/proposals",
            headers=bot,
            json={"kind": "reply", "body": {"text": "Hello Priya"}},
        ),
        201,
    )
    contact = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["contact"]["id"]
    ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["h"],
            json={"contact_id": contact, "confirm_email": "priya@example.com"},
        ),
        201,
    )
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        body = await s.scalar(
            text("SELECT body FROM hd_ai_proposal WHERE ticket_id = :t"), {"t": UUID(t["id"])}
        )
    assert "Priya" not in str(body)


async def test_an_agent_never_reads_a_password(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    bot = await agent_key(client, w)
    t = await ticket(
        client, w, "My password is Blue-Tree-42", description="It is Blue-Tree-42, I checked."
    )
    found = ok(await client.get(f"{A}/tickets/{t['id']}", headers=bot))
    assert "Blue-Tree-42" not in str(found)
    listed = ok(await client.get(f"{A}/tickets", headers=bot))
    assert "Blue-Tree-42" not in str(listed)


async def test_a_retried_proposal_is_made_once(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    bot, second_bot = await agent_key(client, w), await agent_key(client, w)
    t = await ticket(client, w, "Refund please")
    url = f"{A}/tickets/{t['id']}/proposals"
    body = {"kind": "reply", "body": {"text": "On its way."}}
    once = {"Idempotency-Key": "try-1"}

    first = await client.post(url, headers=bot | once, json=body)
    again = await client.post(url, headers=bot | once, json=body)
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json()
    assert "Idempotent-Replayed" not in first.headers
    assert again.headers["Idempotent-Replayed"] == "true"
    different = {"kind": "reply", "body": {"text": "Something else"}}
    assert (await client.post(url, headers=bot | once, json=different)).status_code == 422
    # Another agent's key made by the same Admin never meets the first one's.
    other = await client.post(url, headers=second_bot | once, json=body)
    assert other.status_code == 201 and other.json()["id"] != first.json()["id"]
    assert len(ok(await client.get(f"{T}/{t['id']}/proposals", headers=w["h"]))) == 2

    ask_url = f"{A}/tickets/{t['id']}/action-requests"
    ask = {"what": "Refund the order"}
    asked = await client.post(ask_url, headers=bot | {"Idempotency-Key": "ask-1"}, json=ask)
    repeat = await client.post(ask_url, headers=bot | {"Idempotency-Key": "ask-1"}, json=ask)
    assert asked.status_code == repeat.status_code == 201 and asked.json() == repeat.json()
    assert repeat.headers["Idempotent-Replayed"] == "true"
