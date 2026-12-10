"""Undo a bulk edit (whitespace task 4) with RLS on: each ticket goes back through the
single-edit path, a ticket changed since is skipped, once per edit, within 24 hours, by its
author or an Admin."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service import bulk
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, as_, audit, desk, lines, soon, sql, ticket

pytestmark = pytest.mark.db

B = f"{T}/bulk"
IST = timezone(timedelta(hours=5, minutes=30))


async def run(client: AsyncClient, h: dict[str, str], ids: list[str], **body: Any) -> Any:
    return ok(await client.post(B, headers=h, json={"ticket_ids": ids, **body}))


async def undo(client: AsyncClient, h: dict[str, str], batch: str) -> Any:
    return await client.post(f"{B}/{batch}/undo", headers=h)


async def get(client: AsyncClient, w: dict[str, Any], t: str) -> Any:
    return ok(await client.get(f"{T}/{t}", headers=w["h"]))


async def test_priority_undo_skips_a_ticket_changed_since(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ids = [await ticket(client, w, f"P{n}", "Billing", "Neha") for n in range(3)]
    done = await run(client, w["h"], ids, action="set_priority", priority="high")
    assert done["batch_id"] and done["undo_until"]
    ok(await client.patch(f"{T}/{ids[2]}", headers=w["h"], json={"priority": "urgent"}))
    got = ok(await undo(client, w["h"], done["batch_id"]))
    assert (got["restored"], got["skipped"], got["failed"]) == (2, 1, 0)
    by_id = {r["ticket_id"]: r for r in got["results"]}
    assert by_id[ids[2]]["outcome"] == "skipped"
    assert by_id[ids[2]]["reason"] == "Changed since the bulk edit."
    assert [(await get(client, w, t))["priority"] for t in ids] == ["medium", "medium", "urgent"]
    assert "Priority set to Medium by Admin" in await lines(client, w, ids[0])
    entry = (await audit(client, w, "tickets"))[0]
    assert entry["action"] == "bulk_undone"
    assert (entry["detail"]["restored"], entry["detail"]["skipped"]) == (2, 1)


async def test_team_undo_puts_back_the_assignee_routing_replaced(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Move", "Billing", "Neha")
    done = await run(client, w["h"], [t], action="set_team", team_id=w["teams"]["Shipping"])
    moved = await get(client, w, t)
    assert moved["team_id"] == w["teams"]["Shipping"]
    assert moved["assignee_id"] != w["ids"]["Neha"]
    assert ok(await undo(client, w["h"], done["batch_id"]))["restored"] == 1
    back = await get(client, w, t)
    assert (back["team_id"], back["assignee_id"]) == (w["teams"]["Billing"], w["ids"]["Neha"])


async def test_tags_undo_removes_only_the_tags_it_added(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    had = await ticket(client, w, "Had", "Billing", "Neha")
    new = await ticket(client, w, "New", "Billing", "Neha")
    ok(await client.patch(f"{T}/{had}", headers=w["h"], json={"add_tags": ["vip"]}))
    done = await run(client, w["h"], [had, new], action="add_tags", tags=["vip", "late"])
    ok(await undo(client, w["h"], done["batch_id"]))
    assert (await get(client, w, had))["tags"] == ["vip"]
    assert (await get(client, w, new))["tags"] == []
    # Remove-tags undo puts back only the tags it took away.
    done = await run(client, w["h"], [had, new], action="remove_tags", tags=["vip"])
    got = ok(await undo(client, w["h"], done["batch_id"]))
    assert got["restored"] == 1 and len(got["results"]) == 1  # `new` never had it
    assert (await get(client, w, had))["tags"] == ["vip"]


async def test_resolve_and_snooze_undo(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Done", "Billing", "Neha")
    done = await run(client, w["h"], [t], action="set_status", status="resolved")
    ok(await undo(client, w["h"], done["batch_id"]))
    assert (await get(client, w, t))["status"] == "open"
    # Snooze: an open ticket goes back to open, a waiting one stays waiting.
    waiting = await ticket(client, w, "Waiting", "Billing", "Neha")
    ok(await client.patch(f"{T}/{waiting}", headers=w["h"], json={"status": "pending"}))
    until = (datetime.now(UTC) + timedelta(hours=3)).astimezone(IST).isoformat()  # not UTC
    done = await run(client, w["h"], [t, waiting], action="snooze", until=until)
    assert ok(await undo(client, w["h"], done["batch_id"]))["restored"] == 2
    a, b = await get(client, w, t), await get(client, w, waiting)
    assert (a["status"], a["snoozed_until"]) == ("open", None)
    assert (b["status"], b["snoozed_until"]) == ("pending", None)


async def test_who_and_when(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "One", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    done = await run(client, w["h"], [t], action="set_priority", priority="low")
    assert (await undo(client, neha, done["batch_id"])).status_code == 403  # not the author
    assert (await undo(client, w["h"], str(uuid4()))).status_code == 404
    # The author can; an Admin can undo someone else's.
    mine = await run(client, neha, [t], action="set_priority", priority="high")
    assert (await undo(client, w["h"], mine["batch_id"])).status_code == 200
    assert (await undo(client, neha, mine["batch_id"])).status_code == 409  # once
    # Older than 24 hours.
    old = await run(client, w["h"], [t], action="set_priority", priority="urgent")
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_bulk_batch SET created_at = now() - interval '25 hours' "
              "WHERE id = :id", id=old["batch_id"])  # fmt: skip
    r = await undo(client, w["h"], old["batch_id"])
    assert r.status_code == 409 and "24 hours" in r.text
    # Nothing changed: no batch to undo.
    again = await run(client, w["h"], [t], action="set_priority", priority="urgent")
    assert again["batch_id"] is None and again["undo_until"] is None
    assert again["succeeded"] == 1  # it went through; there was just nothing to undo
    # Kept 7 days, then pruned.
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_bulk_batch SET created_at = now() - interval '8 days' "
              "WHERE id = :id", id=old["batch_id"])  # fmt: skip
    assert await bulk.prune_everywhere(app_sessionmaker) >= 1
    query = "SELECT count(*) FROM hd_bulk_batch WHERE id = :id"
    left = await sql(app_sessionmaker, w["ws"], query, id=old["batch_id"])
    assert left[0][0] == 0


async def test_unsnooze_undo_snoozes_again(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Later", "Billing", "Neha")
    ok(await client.post(f"{T}/{t}/snooze", headers=w["h"], json={"until": soon(hours=5)}))
    done = await run(client, w["h"], [t], action="unsnooze")
    assert (await get(client, w, t))["status"] == "open"
    assert ok(await undo(client, w["h"], done["batch_id"]))["restored"] == 1
    back = await get(client, w, t)
    assert back["status"] == "pending" and back["snoozed_until"] is not None


async def test_a_refused_step_is_failed_and_the_rest_restored(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    parent = await ticket(client, w, "Parent", "Billing", "Neha")
    other = await ticket(client, w, "Other", "Billing", "Neha")
    for t in (parent, other):
        ok(await client.post(f"{T}/{t}/resolve", headers=w["h"]))
    done = await run(client, w["h"], [parent, other], action="set_status", status="open")
    # An open child ticket now: resolving the parent again is refused.
    child = await ticket(client, w, "Child", "Billing", "Neha")
    await sql(app_sessionmaker, w["ws"], "UPDATE hd_ticket SET parent_id = :p WHERE id = :c",
              p=UUID(parent), c=UUID(child))  # fmt: skip
    got = ok(await undo(client, w["h"], done["batch_id"]))
    assert (got["restored"], got["skipped"], got["failed"]) == (1, 0, 1)
    by_id = {r["ticket_id"]: r for r in got["results"]}
    assert by_id[parent]["outcome"] == "failed" and by_id[parent]["reason"]
    assert (await get(client, w, other))["status"] == "resolved"


async def test_one_undo_at_a_time_and_a_stopped_one_can_run_again(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ids = [await ticket(client, w, f"U{n}", "Billing", "Neha") for n in range(2)]
    done = await run(client, w["h"], ids, action="set_priority", priority="high")
    batch = UUID(done["batch_id"])
    # Another undo is running: refused.
    running = "UPDATE hd_bulk_batch SET undo_started_at = now() WHERE id = :id"
    await sql(app_sessionmaker, w["ws"], running, id=batch)
    r = await undo(client, w["h"], done["batch_id"])
    assert r.status_code == 409 and "being undone" in r.text
    # It stopped half-way 11 minutes ago, after putting back the first ticket.
    ok(await client.patch(f"{T}/{ids[0]}", headers=w["h"], json={"priority": "medium"}))
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_bulk_batch SET undo_started_at = now() - interval '11 minutes' "
              "WHERE id = :id", id=batch)  # fmt: skip
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_bulk_item SET undone_at = now() WHERE batch_id = :b AND ticket_id = :t",
              b=batch, t=UUID(ids[0]))  # fmt: skip
    got = ok(await undo(client, w["h"], done["batch_id"]))
    assert [r["ticket_id"] for r in got["results"]] == [ids[1]]  # the first is skipped
    assert [(await get(client, w, t))["priority"] for t in ids] == ["medium", "medium"]
    assert (await undo(client, w["h"], done["batch_id"])).status_code == 409  # done now
