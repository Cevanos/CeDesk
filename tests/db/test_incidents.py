"""Incidents (differentiator plan #6) through the real API with RLS on: detection by the
worker, managing an incident, one update to every customer, and resolving."""

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import incidents as incident_rules
from cedesk.helpdesk.service import incidents
from tests.db.helpers import Sm, ok
from tests.db.test_ticket_tools import desk, lines, ticket

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
INC = "/api/v1/incidents"


async def spike(
    client: AsyncClient, w: dict[str, Any], count: int, tag: str = "payment-failed"
) -> list[dict[str, Any]]:
    """`count` tickets from different customers, each tagged `tag`."""
    return [
        await ticket(
            client,
            w,
            f"Checkout stuck {n}",
            tags=[tag],
            assignee_id=None,
            contact={"email": f"buyer{n}@example.com", "name": f"Buyer {n}"},
            description="The checkout page keeps spinning",
        )
        for n in range(count)
    ]


async def events_of(sm: Sm, ws: UUID, name: str) -> list[dict[str, Any]]:
    async with workspace_session(sm, ws) as s:
        rows = await s.execute(
            text("SELECT payload FROM hd_outbox WHERE event = :e ORDER BY occurred_at"),
            {"e": name},
        )
        return [r[0] for r in rows.all()]


async def test_twelve_payment_failures_become_one_suggested_incident(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await spike(client, w, 12)
    assert await incidents.detect_workspace(app_sessionmaker, w["ws"]) == 1
    assert await incidents.detect_workspace(app_sessionmaker, w["ws"]) == 0  # never twice

    page = ok(await client.get(INC, headers=w["h"]))
    [found] = [i for i in page["incidents"] if i["kind"] == "tag"]
    assert found["state"] == "suggested"
    assert found["label"] == "INC-1"
    assert found["value"] == "payment-failed"
    assert found["ticket_count"] == 12
    assert found["created_by_name"] is None
    one = ok(await client.get(f"{T}/{made[0]['id']}", headers=w["h"]))
    assert "Part of INC-1" in lines(one)

    # The Supervisor and the Admin hear of it; agents don't.
    adarsh = ok(await client.get("/api/v1/notifications", headers=w["who"]["adarsh"]))
    assert [n["kind"] for n in adarsh["notifications"]].count("incident") == 1
    neha = ok(await client.get("/api/v1/notifications", headers=w["who"]["neha"]))
    assert "incident" not in [n["kind"] for n in neha["notifications"]]
    [created] = await events_of(app_sessionmaker, w["ws"], "incident.created")
    assert created["incident"]["label"] == "INC-1"

    # A new ticket with the tag joins it on the next pass.
    late = (await spike(client, w, 1))[0]
    await incidents.detect_workspace(app_sessionmaker, w["ws"])
    detail = ok(await client.get(f"{INC}/{found['id']}", headers=w["h"]))
    assert detail["ticket_count"] == 13
    assert late["id"] in [t["id"] for t in detail["tickets"]]
    on_ticket = ok(await client.get(f"{T}/{late['id']}/incident", headers=w["who"]["neha"]))
    assert on_ticket["incident"]["name"] == "INC-1"


async def test_below_the_threshold_or_outside_the_window_nothing_is_suggested(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    await spike(client, w, 9)
    assert await incidents.detect_workspace(app_sessionmaker, w["ws"]) == 0
    old = await spike(client, w, 1)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(
            text("UPDATE hd_ticket SET created_at = now() - interval '2 hours' WHERE id = :id"),
            {"id": UUID(old[0]["id"])},
        )
    assert await incidents.detect_workspace(app_sessionmaker, w["ws"]) == 0
    # A lower threshold (Admin) finds it.
    url = "/api/v1/incident-settings"
    assert ok(await client.get(url, headers=w["h"])) == {"threshold": 10, "window_minutes": 60}
    ok(await client.put(url, headers=w["h"], json={"threshold": 5, "window_minutes": 30}))
    assert await incidents.detect_workspace(app_sessionmaker, w["ws"]) == 1
    bad = await client.put(url, headers=w["h"], json={"threshold": 2, "window_minutes": 30})
    assert bad.status_code == 422
    assert (await client.get(url, headers=w["who"]["adarsh"])).status_code == 403


async def test_who_may_manage_incidents(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    a = await ticket(client, w, "A")
    for who in ("neha", "lata"):
        assert (await client.get(INC, headers=w["who"][who])).status_code == 403
        r = await client.post(INC, headers=w["who"][who], json={"title": "X"})
        assert r.status_code == 403
    made = ok(
        await client.post(
            INC,
            headers=w["who"]["adarsh"],
            json={
                "title": "Checkout down",
                "ticket_ids": [a["id"]],
                "kind": "tag",
                "value": "checkout",
            },
        ),
        201,
    )
    assert made["state"] == "open" and made["created_by_name"] == "Adarsh"
    assert made["label"] == "INC-1"
    other = await desk(client, app_sessionmaker)
    assert (await client.get(f"{INC}/{made['id']}", headers=other["h"])).status_code == 404
    bad = await client.post(INC, headers=w["h"], json={"title": " "})
    assert bad.status_code == 422


async def test_tickets_join_once_and_can_leave(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    a, b = await ticket(client, w, "A"), await ticket(client, w, "B")
    one = ok(
        await client.post(INC, headers=w["h"], json={"title": "One", "ticket_ids": [a["id"]]}), 201
    )
    two = ok(await client.post(INC, headers=w["h"], json={"title": "Two"}), 201)
    # A ticket is in one active incident at a time.
    taken = await client.post(
        f"{INC}/{two['id']}/tickets", headers=w["h"], json={"ticket_ids": [a["id"]]}
    )
    assert taken.status_code == 422
    ok(
        await client.post(
            f"{INC}/{two['id']}/tickets", headers=w["h"], json={"ticket_ids": [b["id"]]}
        )
    )
    left = ok(await client.delete(f"{INC}/{one['id']}/tickets/{a['id']}", headers=w["h"]))
    assert left["ticket_count"] == 0
    assert "Taken out of INC-1" in lines(ok(await client.get(f"{T}/{a['id']}", headers=w["h"])))
    gone = await client.delete(f"{INC}/{one['id']}/tickets/{a['id']}", headers=w["h"])
    assert gone.status_code == 404
    # Dismissed, it frees its tickets and takes no more.
    ok(await client.patch(f"{INC}/{two['id']}", headers=w["h"], json={"state": "dismissed"}))
    ok(
        await client.post(
            f"{INC}/{one['id']}/tickets", headers=w["h"], json={"ticket_ids": [b["id"]]}
        )
    )
    closed = await client.post(
        f"{INC}/{two['id']}/tickets", headers=w["h"], json={"ticket_ids": [a["id"]]}
    )
    assert closed.status_code == 422
    resolve_by_patch = await client.patch(
        f"{INC}/{one['id']}", headers=w["h"], json={"state": "resolved"}
    )
    assert resolve_by_patch.status_code == 422


async def test_one_update_reaches_every_customer_once(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await spike(client, w, 3)
    inc = ok(
        await client.post(
            INC,
            headers=w["who"]["adarsh"],
            json={"title": "Payments", "ticket_ids": [t["id"] for t in made]},
        ),
        201,
    )
    # An erased customer is skipped.
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(
            text(
                "UPDATE hd_contact SET erased_at = now() WHERE id = "
                "(SELECT contact_id FROM hd_ticket WHERE id = :id)"
            ),
            {"id": UUID(made[2]["id"])},
        )
    url = f"{INC}/{inc['id']}/update"
    text_ = "Payments work again. Please retry your order."
    count = ok(await client.post(url, headers=w["who"]["adarsh"], json={"text": text_}))
    assert count == {"customers": 2, "sent": 0, "skipped": 0, "failed": []}
    sent = ok(
        await client.post(url, headers=w["who"]["adarsh"], json={"text": text_, "confirm": True})
    )
    assert sent["sent"] == 2 and sent["skipped"] == 1 and sent["failed"] == []
    for t, expected in ((made[0], 1), (made[1], 1), (made[2], 0)):
        msgs = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["messages"]
        assert [m["body"] for m in msgs if m["kind"] == "agent"].count(text_) == expected
    detail = ok(await client.get(f"{INC}/{inc['id']}", headers=w["h"]))
    assert detail["customer_update"] == text_ and detail["updates_sent"] == 2
    assert (
        await client.post(url, headers=w["who"]["neha"], json={"text": text_})
    ).status_code == 403


async def test_resolving_resolves_every_ticket(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    made = await spike(client, w, 3)
    inc = ok(
        await client.post(
            INC, headers=w["h"], json={"title": "Payments", "ticket_ids": [t["id"] for t in made]}
        ),
        201,
    )
    done = ok(
        await client.post(
            f"{INC}/{inc['id']}/resolve",
            headers=w["h"],
            json={"resolve_tickets": True, "final_update": "Fixed."},
        )
    )
    assert done["tickets_resolved"] == 3 and done["failed"] == []
    assert done["update"]["sent"] == 3
    assert done["incident"]["state"] == "resolved"
    for t in made:
        assert ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["status"] == "resolved"
    [resolved] = await events_of(app_sessionmaker, w["ws"], "incident.resolved")
    assert resolved["tickets_resolved"] == 3
    again = await client.post(
        f"{INC}/{inc['id']}/resolve", headers=w["h"], json={"resolve_tickets": False}
    )
    assert again.status_code == 422


async def test_resolving_refuses_tickets_that_need_a_receipt(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await spike(client, w, 2)
    inc = ok(
        await client.post(
            INC, headers=w["h"], json={"title": "Payments", "ticket_ids": [t["id"] for t in made]}
        ),
        201,
    )
    ok(
        await client.put(
            "/api/v1/resolution-receipts",
            headers=w["h"],
            json={"mode": "required", "required_teams": []},
        )
    )
    r = await client.post(
        f"{INC}/{inc['id']}/resolve", headers=w["h"], json={"resolve_tickets": True}
    )
    assert r.status_code == 422
    assert r.json()["error"]["message"].startswith("2 tickets need a resolution receipt.")
    for t in made:
        assert ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["status"] == "open"
    # Without its tickets, the incident resolves.
    done = ok(
        await client.post(
            f"{INC}/{inc['id']}/resolve", headers=w["h"], json={"resolve_tickets": False}
        )
    )
    assert done["incident"]["state"] == "resolved" and done["tickets_resolved"] == 0


async def test_an_update_reaches_at_most_the_cap(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await spike(client, w, 3)
    inc = ok(
        await client.post(
            INC, headers=w["h"], json={"title": "Payments", "ticket_ids": [t["id"] for t in made]}
        ),
        201,
    )
    monkeypatch.setattr(incident_rules, "TICKETS_MAX", 2)
    r = await client.post(
        f"{INC}/{inc['id']}/update", headers=w["h"], json={"text": "Hi", "confirm": True}
    )
    assert r.status_code == 422
    for t in made:  # nothing was sent
        msgs = ok(await client.get(f"{T}/{t['id']}", headers=w["h"]))["messages"]
        assert [m for m in msgs if m["kind"] == "agent"] == []
