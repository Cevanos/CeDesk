"""The smart agent workspace (differentiator plan #2) through the real API with RLS on:
"customer waiting on us" kept by the database for every way a message comes and goes, the
list filter (and a saved view of it), and the ticket's context card."""

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service import customer_replies
from tests.db.helpers import Sm, ok
from tests.db.test_ticket_tools import desk, ticket

pytestmark = pytest.mark.db

T = "/api/v1/tickets"


async def waiting_ids(client: AsyncClient, h: dict[str, str], value: bool = True) -> list[str]:
    page = ok(await client.get(T, headers=h, params={"waiting": str(value).lower()}))
    return [t["id"] for t in page["tickets"]]


async def reply(client: AsyncClient, h: dict[str, str], ticket_id: str, kind: str) -> None:
    ok(await client.post(f"{T}/{ticket_id}/messages", headers=h,
                         json={"kind": kind, "body": f"a {kind}"}), 201)  # fmt: skip


async def test_waiting_follows_who_wrote_last(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    h = w["h"]
    t = await ticket(client, w, "Where is my order?")
    assert ok(await client.get(f"{T}/{t['id']}", headers=h))["waiting_since"] is not None
    assert t["id"] in await waiting_ids(client, h)

    await reply(client, h, t["id"], "note")  # a note is not an answer
    assert t["id"] in await waiting_ids(client, h)
    await reply(client, h, t["id"], "reply")
    assert t["id"] not in await waiting_ids(client, h)
    assert t["id"] in await waiting_ids(client, h, False)

    await customer_replies.customer_reply(app_sessionmaker, w["ws"], UUID(t["id"]), "Any news?")
    found = ok(await client.get(f"{T}/{t['id']}", headers=h))
    assert found["waiting_since"] is not None
    assert t["id"] in await waiting_ids(client, h)

    ok(await client.patch(f"{T}/{t['id']}", headers=h, json={"status": "resolved"}))
    assert t["id"] not in await waiting_ids(client, h)  # resolved: nobody waits


async def sorted_by_waiting(
    client: AsyncClient, h: dict[str, str], ids: list[str], size: int = 50
) -> list[str]:
    """Our tickets in `sort=waiting` order, walking every page of `size`."""
    seen: list[str] = []
    params: dict[str, Any] = {"sort": "waiting", "limit": size}
    for _ in range(50):
        page = ok(await client.get(T, headers=h, params=params))
        seen += [t["id"] for t in page["tickets"]]
        if page["next_cursor"] is None:
            return [i for i in seen if i in ids]
        params["cursor"] = page["next_cursor"]
    raise AssertionError("paging never ended")


async def test_longest_waiting_first(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    h = w["h"]
    one, two, three = [(await ticket(client, w, f"Waiting {n}"))["id"] for n in (1, 2, 3)]
    ids = [one, two, three]
    assert await sorted_by_waiting(client, h, ids) == [one, two, three]

    # Answered, then the customer writes again: now the one who waited least.
    await reply(client, h, two, "reply")
    assert await sorted_by_waiting(client, h, ids) == [one, three, two]  # two isn't waiting
    await customer_replies.customer_reply(app_sessionmaker, w["ws"], UUID(two), "Hello?")
    assert await sorted_by_waiting(client, h, ids) == [one, three, two]

    # Answered tickets go after every waiting one, most recently updated first.
    await reply(client, h, one, "reply")
    await reply(client, h, three, "reply")
    assert await sorted_by_waiting(client, h, ids) == [two, three, one]
    # Pages of one walk the same order, each ticket once.
    assert await sorted_by_waiting(client, h, ids, size=1) == [two, three, one]


async def test_a_saved_view_of_waiting_tickets(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    view = ok(await client.post("/api/v1/views", headers=w["h"], json={
        "name": "Waiting on us", "filters": {"waiting": True, "scope": "mine"}}), 201)  # fmt: skip
    assert view["filters"]["waiting"] is True
    bad = await client.post("/api/v1/views", headers=w["h"],
                            json={"name": "x", "filters": {"waiting": "yes"}})  # fmt: skip
    assert bad.status_code == 422


async def test_the_context_card(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    neha = w["who"]["neha"]
    t = await ticket(client, w, "Refund for order 8392", description="Refund order 8392")
    other = await ticket(client, w, "Refund order 8392 by phone", channel="phone",
                         description="Refund order 8392")  # fmt: skip
    ok(await client.post(f"{T}/{t['id']}/tasks", headers=neha,
                         json={"text": "Call the bank"}), 201)  # fmt: skip
    ask = {"approver_id": w["ids"]["adarsh"], "what": "Refund 499"}
    ok(await client.post(f"{T}/{t['id']}/approvals", headers=neha, json=ask), 201)

    card: dict[str, Any] = ok(await client.get(f"{T}/{t['id']}/context", headers=neha))
    assert card["customer"]["name"] == "Priya Sharma" and card["customer"]["tickets"] == 2
    assert [x["id"] for x in card["other_open_tickets"]] == [other["id"]]
    assert card["waiting_since"] is not None
    assert (card["open_tasks"], card["waiting_approvals"]) == (1, 1)
    assert card["possible_duplicates"] == 1
    assert card["needs"] == [
        "The customer is waiting for an answer.",
        "1 approval is waiting.",
        "1 task is open.",
        "1 other ticket looks like the same issue.",
    ]
    lata = w["who"]["lata"]  # a light agent reads it too
    assert ok(await client.get(f"{T}/{t['id']}/context", headers=lata))["ticket_id"] == t["id"]
    other_ws = await desk(client, app_sessionmaker)
    assert (await client.get(f"{T}/{t['id']}/context", headers=other_ws["h"])).status_code == 404
