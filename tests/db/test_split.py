"""Split a ticket (whitespace item 18) through the real API with RLS on: chosen messages
move with their ids, both tickets' clocks and links are right, an email replying to a moved
message lands on the new ticket, every refusal, rights, replay and the plan limit."""

from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import limits as rules
from cedesk.helpdesk.domain.limits import Plan
from cedesk.helpdesk.service import limits
from cedesk.helpdesk.service.email_in import Outcome, receive
from tests.db.helpers import Sm, add, bearer, new_workspace, ok, sign_in
from tests.db.test_email_in import email

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
TINY = Plan("tiny", agents=5, tickets_month=2, storage_bytes=10**9, history_days=60)


async def desk(client: AsyncClient, sm: Sm, *, seed: bool = True) -> dict[str, Any]:
    slug = await new_workspace(sm, seed=seed)
    token = await sign_in(client, slug, "admin@example.com")
    h = bearer(token)
    address = {"address": f"support@{slug}.test", "name": "Acme"}
    ok(await client.post("/api/v1/email-addresses", headers=h, json=address), 201)
    ids = {
        "neha": await add(client, token, "neha@example.com", "agent", "Neha"),
        "lata": await add(client, token, "lata@example.com", "light_agent", "Lata"),
    }
    return {
        "slug": slug,
        "h": h,
        "ids": ids,
        "neha": bearer(await sign_in(client, slug, "neha@example.com")),
        "lata": bearer(await sign_in(client, slug, "lata@example.com")),
        "ws": UUID(token.split(".")[0]),
        "support": f"support@{slug}.test",
    }


async def sql(sm: Sm, ws: UUID, query: str, **params: Any) -> list[Any]:
    async with workspace_session(sm, ws) as s:
        result = await s.execute(text(query), params)
        return list(result.mappings().all()) if result.returns_rows else []


async def get(client: AsyncClient, w: dict[str, Any], ticket_id: Any) -> Any:
    return ok(await client.get(f"{T}/{ticket_id}", headers=w["h"]))


def of_kind(t: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [m for m in t["messages"] if m["kind"] == kind]


async def conversation(
    client: AsyncClient, sm: Sm, w: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    """c1 (email), an agent reply r1, c2 (email answering r1), a note n1."""
    first = await receive(sm, email(to=w["support"], message_id="<c1@x.com>", body="Broken"))
    tid = str(first.ticket_id)
    ok(await client.patch(f"{T}/{tid}", headers=w["h"], json={"assignee_id": w["ids"]["neha"]}))
    sent = ok(await client.post(f"{T}/{tid}/messages", headers=w["neha"],
                                json={"kind": "reply", "body": "Which order?"}), 201)  # fmt: skip
    await receive(sm, email(to=w["support"], message_id="<c2@x.com>", body="Order 7 also",
                            in_reply_to=sent["email"]["message_id"]))  # fmt: skip
    ok(await client.post(f"{T}/{tid}/messages", headers=w["neha"],
                         json={"kind": "note", "body": "Second order"}), 201)  # fmt: skip
    t = await get(client, w, tid)
    by_body = {m["body"]: m["id"] for m in t["messages"] if m["kind"] != "system"}
    return tid, by_body


async def test_the_chosen_messages_move_and_both_tickets_are_right(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    tid, m = await conversation(client, sm, w)
    before = await get(client, w, tid)
    r = await client.post(f"{T}/{tid}/split", headers=w["neha"],
                          json={"message_ids": [m["Order 7 also"], m["Second order"]]})  # fmt: skip
    out = ok(r, 201)
    assert out["moved"] == 2
    src, new = await get(client, w, tid), await get(client, w, out["ticket_id"])

    # Exactly the chosen messages moved, with their ids.
    assert {x["id"] for x in new["messages"] if x["kind"] != "system"} == {
        m["Order 7 also"], m["Second order"]}  # fmt: skip
    assert {x["id"] for x in src["messages"] if x["kind"] != "system"} == {
        m["Broken"], m["Which order?"]}  # fmt: skip
    # The reply's outgoing email stays with the ticket it was sent from.
    rows = await sql(sm, w["ws"], "SELECT ticket_id FROM hd_email_out")
    assert {str(row["ticket_id"]) for row in rows} == {tid}

    # The new ticket is the same customer, starts at its earliest moved message, and the
    # source keeps its first reply.
    moved = {x["body"]: x for x in new["messages"]}
    assert new["subject"] == f"Split from {before['label']}: {before['subject']}"
    assert new["contact"]["email"] == before["contact"]["email"]
    assert (new["team_id"], new["type_id"]) == (before["team_id"], before["type_id"])
    assert datetime.fromisoformat(new["created_at"]) == datetime.fromisoformat(
        moved["Order 7 also"]["created_at"]
    )
    assert new["waiting_since"] is not None  # the customer is waiting on the new ticket
    assert src["first_reply_at"] is not None and new["first_reply_at"] is None
    assert src["waiting_since"] is None  # the source ends on our reply

    # Two system lines, a link both ways, the split record and the audit entry.
    assert any(f"moved to {new['label']} by" in x["body"] for x in of_kind(src, "system"))
    assert any(f"Split from {src['label']} by" in x["body"] for x in of_kind(new, "system"))
    related = ok(await client.get(f"{T}/{tid}/related", headers=w["h"]))
    assert [t["label"] for t in related["links"]] == [new["label"]]
    split = (await sql(sm, w["ws"], "SELECT * FROM hd_split"))[0]
    assert (str(split["source_ticket_id"]), str(split["new_ticket_id"])) == (tid, new["id"])
    assert len(split["message_ids"]) == 2
    audit = ok(await client.get("/api/v1/audit", headers=w["h"], params={"area": "tickets"}))
    assert any(e["action"] == "split" for e in audit["entries"])

    # No automation rule and no email on the new ticket.
    assert not any("Rule applied" in x["body"] for x in of_kind(new, "system"))
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_email_out WHERE ticket_id = :t",
                     t=UUID(new["id"])) == []  # fmt: skip


async def test_an_email_replying_to_a_moved_message_lands_on_the_new_ticket(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    tid, m = await conversation(client, sm, w)
    out = ok(await client.post(f"{T}/{tid}/split", headers=w["neha"],
                               json={"message_ids": [m["Order 7 also"]]}), 201)  # fmt: skip
    to_new = await receive(sm, email(to=w["support"], body="About order 7",
                                     in_reply_to="<c2@x.com>"))  # fmt: skip
    assert (to_new.outcome, str(to_new.ticket_id)) == (Outcome.added, out["ticket_id"])
    to_old = await receive(sm, email(to=w["support"], body="About the first",
                                     in_reply_to="<c1@x.com>"))  # fmt: skip
    assert (to_old.outcome, str(to_old.ticket_id)) == (Outcome.added, tid)


async def test_refusals(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    tid, m = await conversation(client, sm, w)
    url = f"{T}/{tid}/split"

    async def post(ids: list[str]) -> int:
        r = await client.post(url, headers=w["neha"], json={"message_ids": ids})
        return int(r.status_code)

    system = (await sql(sm, w["ws"], "SELECT id FROM hd_message WHERE kind = 'system' LIMIT 1"))[0]
    assert await post([str(system["id"]), m["Broken"]]) == 422  # a system line
    assert await post([m["Which order?"]]) == 422  # nothing from the customer
    assert await post([m["Broken"], m["Order 7 also"]]) == 422  # the source keeps none
    assert await post([str(UUID(int=1))]) == 422  # not on this ticket
    other = await receive(sm, email(to=w["support"], sender="x@y.com", message_id="<o@x.com>"))
    # A copy made by a merge belongs to that merge.
    await sql(sm, w["ws"], "INSERT INTO hd_merge (workspace_id, source_id, target_id, "
              "source_status, source_message_ids, copied_message_ids) "
              "VALUES (:wsid, :o, :t, 'open', ARRAY[CAST(:m AS uuid)], ARRAY[CAST(:m AS uuid)])",
              wsid=w["ws"], o=other.ticket_id, t=UUID(tid), m=m["Order 7 also"])  # fmt: skip
    assert await post([m["Order 7 also"]]) == 422

    mid = (await sql(sm, w["ws"], "SELECT id FROM hd_message WHERE ticket_id = :t "
                     "AND kind = 'customer'", t=other.ticket_id))[0]["id"]  # fmt: skip
    for query in (
        "UPDATE hd_ticket SET merged_into_id = :v WHERE id = :t",
        "UPDATE hd_ticket SET merged_into_id = NULL, source = :v WHERE id = :t",
    ):
        await sql(sm, w["ws"], query, v=UUID(tid) if "merged_into_id = :v" in query else "demo",
                  t=other.ticket_id)  # fmt: skip
        r = await client.post(f"{T}/{other.ticket_id}/split", headers=w["neha"],
                              json={"message_ids": [str(mid)]})  # fmt: skip
        assert r.status_code == 409


async def test_rights_and_replay(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    tid, m = await conversation(client, sm, w)
    url = f"{T}/{tid}/split"
    body = {"message_ids": [m["Order 7 also"]]}
    assert (await client.post(url, headers=w["lata"], json=body)).status_code == 403
    assert (await client.post(f"{T}/{UUID(int=5)}/split", headers=w["neha"],
                              json=body)).status_code == 404  # fmt: skip
    other = await desk(client, sm)
    assert (await client.post(url, headers=other["h"], json=body)).status_code == 404

    key = w["neha"] | {"Idempotency-Key": "click-1"}
    first = ok(await client.post(url, headers=key, json=body), 201)
    again = ok(await client.post(url, headers=key, json=body), 201)
    assert again["ticket_id"] == first["ticket_id"]
    count = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_split")
    assert count[0]["n"] == 1


@pytest.fixture
def tiny_plan() -> Iterator[None]:
    limits.configure(cloud=True, plans={"tiny": TINY, **rules.DEFAULT_PLANS})
    yield
    limits.configure(cloud=True, plans=dict(rules.DEFAULT_PLANS))


async def test_a_split_does_not_count_against_the_plan(
    client: AsyncClient, app_sessionmaker: Sm, tiny_plan: None
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    await limits.set_plan(sm, w["slug"], "tiny")
    tid, m = await conversation(client, sm, w)  # from email: never refused
    ok(await client.post(f"{T}/{tid}/split", headers=w["neha"],
                         json={"message_ids": [m["Order 7 also"]]}), 201)  # fmt: skip
    usage = ok(await client.get("/api/v1/usage", headers=w["h"]))
    assert usage["tickets_this_month"] == 1


async def test_deleting_the_source_keeps_the_split_record(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    tid, m = await conversation(client, sm, w)
    out = ok(await client.post(f"{T}/{tid}/split", headers=w["neha"],
                               json={"message_ids": [m["Order 7 also"]]}), 201)  # fmt: skip
    await sql(sm, w["ws"], "DELETE FROM hd_ticket WHERE id = :t", t=UUID(tid))
    row = (await sql(sm, w["ws"], "SELECT source_ticket_id FROM hd_split"))[0]
    assert row["source_ticket_id"] is None
    assert (await client.get(f"{T}/{out['ticket_id']}", headers=w["h"])).status_code == 200


async def test_a_split_moves_what_time_passed_rules_count_from(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    """Messages move by UPDATE, which the anchor trigger doesn't see: the split refreshes
    both tickets (migration 0128)."""
    sm = app_sessionmaker
    w = await desk(client, sm)
    tid, m = await conversation(client, sm, w)
    q = ("SELECT awaiting_customer_since IS NOT NULL AS waiting, unanswered_since IS NOT NULL "
         "AS unanswered, "
         "last_reply_id FROM hd_ticket WHERE id = :t")  # fmt: skip
    assert await sql(sm, w["ws"], q, t=tid) == [
        {"waiting": False, "unanswered": True, "last_reply_id": UUID(m["Which order?"])}
    ]
    out = ok(await client.post(f"{T}/{tid}/split", headers=w["neha"],
                               json={"message_ids": [m["Order 7 also"]]}), 201)  # fmt: skip
    # The source now ends with our reply; the new ticket is an unanswered customer message.
    assert await sql(sm, w["ws"], q, t=tid) == [
        {"waiting": True, "unanswered": False, "last_reply_id": UUID(m["Which order?"])}
    ]
    assert await sql(sm, w["ws"], q, t=out["ticket_id"]) == [
        {"waiting": False, "unanswered": True, "last_reply_id": None}
    ]
