"""One customer, one issue (differentiator plan #1) through the real API with RLS on:
possible duplicates, "not a duplicate", undoing a merge, and the issue view."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from tests.db.helpers import PASSWORD, Sm, bearer, ok, sign_in
from tests.db.test_ticket_tools import desk, lines, ticket

pytestmark = pytest.mark.db

T = "/api/v1/tickets"


async def team_only(
    client: AsyncClient, w: dict[str, Any], team: str, email: str
) -> dict[str, str]:
    """A custom role that sees only `team`'s tickets, and a member with it."""
    only = {"name": f"{team} only", "scope": "team_only", "team_id": w["teams"][team]}
    role = ok(await client.post("/api/v1/roles", headers=w["h"], json=only), 201)
    ok(await client.post("/api/v1/members", headers=w["h"], json={
        "email": email, "name": "Sam", "role": "custom", "role_id": role["id"],
        "password": PASSWORD}), 201)  # fmt: skip
    return bearer(await sign_in(client, w["slug"], email))


async def suggestions(client: AsyncClient, h: dict[str, str], ticket_id: str) -> list[Any]:
    found = ok(await client.get(f"{T}/{ticket_id}/possible-duplicates", headers=h))
    return found["suggestions"]  # type: ignore[no-any-return]


# --- Possible duplicates ---


async def test_an_email_and_a_call_about_one_order_are_suggested_together(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = w["who"]["neha"]
    email = await ticket(client, w, "Refund for order 8392", channel="email",
                         description="I want my refund for order #8392")  # fmt: skip
    call = await ticket(client, w, "Where is my refund?", channel="phone",
                        description="Called about the refund, order 8392")  # fmt: skip
    await ticket(client, w, "App login broken", channel="email", description="The app crashes")

    found = await suggestions(client, neha, email["id"])
    assert [s["id"] for s in found] == [call["id"]]
    assert found[0]["label"] == call["label"]
    assert found[0]["score"] >= 3
    assert "same order #8392" in found[0]["reasons"]
    assert "also wrote by phone" in found[0]["reasons"]
    window = ok(await client.get(f"{T}/{email['id']}/possible-duplicates", headers=neha))
    assert window["window_days"] == 7


async def test_suggestions_leave_out_what_they_should(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = w["who"]["neha"]
    base = await ticket(client, w, "Refund for order 8392", description="Refund order 8392")

    def same(subject: str, **extra: Any) -> Any:
        return ticket(client, w, subject, description="Refund order 8392", **extra)

    linked = await same("Refund order 8392 again")
    ok(await client.post(f"{T}/{base['id']}/links", headers=neha,
                         json={"ticket_id": linked["id"]}), 201)  # fmt: skip
    resolved = await same("Refund order 8392 once more")
    ok(await client.patch(f"{T}/{resolved['id']}", headers=neha, json={"status": "resolved"}))
    other_customer = await same(
        "Refund order 8392", contact={"email": "ravi@example.com", "name": "Ravi"}
    )
    old = await same("Refund order 8392, old one")
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(
            text("UPDATE hd_ticket SET created_at = now() - interval '8 days' WHERE id = :id"),
            {"id": UUID(old["id"])},
        )
    child = ok(await client.post(f"{T}/{base['id']}/children", headers=neha,
                                 json={"team_id": w["teams"]["Billing"]}), 201)  # fmt: skip
    kept = await same("Refund order 8392 by phone", channel="phone")

    ids = [s["id"] for s in await suggestions(client, neha, base["id"])]
    assert ids == [kept["id"]]
    for gone in (linked, resolved, other_customer, old, child):
        assert gone["id"] not in ids

    # A longer window (Admin setting) brings the old one back.
    settings = ok(await client.get("/api/v1/triage-settings", headers=w["h"]))
    assert settings["duplicate_window_days"] == 7
    saved = ok(await client.put("/api/v1/triage-settings", headers=w["h"],
                                json={"topics": None, "duplicate_window_days": 10}))  # fmt: skip
    assert saved["duplicate_window_days"] == 10
    assert old["id"] in [s["id"] for s in await suggestions(client, neha, base["id"])]
    # Saving the other settings without it keeps it.
    kept_window = ok(await client.put("/api/v1/triage-settings", headers=w["h"],
                                      json={"topics": None, "redact_cards": False}))  # fmt: skip
    assert kept_window["duplicate_window_days"] == 10
    bad = await client.put("/api/v1/triage-settings", headers=w["h"],
                           json={"topics": None, "duplicate_window_days": 31})  # fmt: skip
    assert bad.status_code == 422


async def test_not_a_duplicate_is_remembered_both_ways(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, lata = w["who"]["neha"], w["who"]["lata"]
    a = await ticket(client, w, "Refund order 8392", description="Refund order 8392")
    b = await ticket(client, w, "Refund order 8392", channel="phone",
                     description="Refund order 8392")  # fmt: skip
    assert [s["id"] for s in await suggestions(client, neha, a["id"])] == [b["id"]]

    url = f"{T}/{a['id']}/possible-duplicates/{b['id']}/dismiss"
    assert (await client.post(url, headers=lata)).status_code == 403  # light agent
    assert (await client.post(url, headers=neha)).status_code == 204
    assert (await client.post(url, headers=neha)).status_code == 204  # again: no change
    assert await suggestions(client, neha, a["id"]) == []
    assert await suggestions(client, neha, b["id"]) == []

    self_url = f"{T}/{a['id']}/possible-duplicates/{a['id']}/dismiss"
    assert (await client.post(self_url, headers=neha)).status_code == 422
    missing = f"{T}/{a['id']}/possible-duplicates/{uuid4()}/dismiss"
    assert (await client.post(missing, headers=neha)).status_code == 422
    unknown = f"{T}/{uuid4()}/possible-duplicates"
    assert (await client.get(unknown, headers=neha)).status_code == 404


async def test_a_team_only_role_is_never_shown_another_teams_ticket(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    # "Damaged box" names no rule's words, so the teams stay as set (the seeded rules
    # send "refund" to Billing).
    shipping = await ticket(client, w, "Damaged box, order 8392", description="Order 8392",
                            team_id=w["teams"]["Shipping"], assignee_id=None)  # fmt: skip
    billing = await ticket(client, w, "Damaged box, order 8392", channel="phone",
                           description="Order 8392",
                           team_id=w["teams"]["Billing"])  # fmt: skip
    # Everyone else sees the pair.
    assert [s["id"] for s in await suggestions(client, w["h"], shipping["id"])] == [billing["id"]]
    sam = await team_only(client, w, "Shipping", "sam@example.com")
    assert await suggestions(client, sam, shipping["id"]) == []
    hidden = await client.get(f"{T}/{billing['id']}/possible-duplicates", headers=sam)
    assert hidden.status_code == 404
    # Nor is its existence given away by the issue view.
    ok(await client.post(f"{T}/{shipping['id']}/links", headers=w["h"],
                         json={"ticket_id": billing["id"]}), 201)  # fmt: skip
    found = ok(await client.get(f"{T}/{shipping['id']}/issue", headers=sam))
    assert [t["id"] for t in found["tickets"]] == [shipping["id"]]
    assert {m["ticket_id"] for m in found["messages"]} == {shipping["id"]}


# --- Undoing a merge ---


async def test_a_merge_undone_puts_everything_back(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = w["who"]["neha"]
    keep = await ticket(client, w, "Torn T-shirt")
    dup = await ticket(client, w, "Torn T-shirt again")
    note = {"kind": "note", "body": "Same order as the other one"}
    ok(await client.post(f"{T}/{dup['id']}/messages", headers=neha, json=note), 201)
    task = ok(await client.post(f"{T}/{dup['id']}/tasks", headers=neha,
                                json={"text": "Call the courier"}), 201)  # fmt: skip
    approval = ok(await client.post(f"{T}/{dup['id']}/approvals", headers=neha, json={
        "approver_id": w["ids"]["adarsh"], "what": "Refund 499"}), 201)  # fmt: skip
    ok(await client.post(f"{T}/{dup['id']}/merge", headers=neha, json={"into": keep["id"]}))
    merged = ok(await client.get(f"{T}/{keep['id']}", headers=neha))
    assert len([m for m in merged["messages"] if m["kind"] != "system"]) == 3

    back = ok(await client.post(f"{T}/{dup['id']}/unmerge", headers=neha))
    assert back["id"] == dup["id"]
    assert back["status"] == "open"
    assert back["merged_into_id"] is None
    assert lines(back)[-1] == f"Merge into {keep['label']} undone by Neha"
    assert [(m["kind"], m["body"]) for m in back["messages"] if m["kind"] != "system"] == [
        ("customer", "Customer: Torn T-shirt again"),
        ("note", "Same order as the other one"),
    ]
    target = ok(await client.get(f"{T}/{keep['id']}", headers=neha))
    assert [m["body"] for m in target["messages"] if m["kind"] != "system"] == [
        "Customer: Torn T-shirt"
    ]
    assert lines(target)[-1] == (
        f"{dup['label']} taken out of this ticket by Neha · 2 copied messages removed"
    )
    tasks = ok(await client.get(f"{T}/{dup['id']}/tasks", headers=neha))
    assert [t["id"] for t in tasks] == [task["id"]]
    approvals = ok(await client.get(f"{T}/{dup['id']}/approvals", headers=neha))
    assert [a["id"] for a in approvals] == [approval["id"]]
    related = ok(await client.get(f"{T}/{keep['id']}/related", headers=neha))
    assert related["merged_from"] == []

    # Undone once: there is nothing left to undo, and it can be merged again.
    again = await client.post(f"{T}/{dup['id']}/unmerge", headers=neha)
    assert again.status_code == 409
    ok(await client.post(f"{T}/{dup['id']}/merge", headers=neha, json={"into": keep["id"]}))
    ok(await client.post(f"{T}/{dup['id']}/unmerge", headers=neha))

    audit = ok(await client.get("/api/v1/audit", headers=w["h"], params={"area": "tickets"}))
    entries = [e for e in audit["entries"] if e["action"] == "unmerged"]
    assert entries and entries[0]["target"] == dup["label"]
    assert "Torn" not in str(entries[0]["detail"])  # ids and counts only


async def test_a_resolved_ticket_merged_comes_back_resolved(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = w["who"]["neha"]
    keep = await ticket(client, w, "A")
    dup = await ticket(client, w, "B")
    ok(await client.patch(f"{T}/{dup['id']}", headers=neha, json={"status": "pending"}))
    ok(await client.post(f"{T}/{dup['id']}/merge", headers=neha, json={"into": keep["id"]}))
    back = ok(await client.post(f"{T}/{dup['id']}/unmerge", headers=neha))
    assert back["status"] == "pending"


async def test_unmerge_refuses_what_it_should(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    neha, lata = w["who"]["neha"], w["who"]["lata"]
    a = await ticket(client, w, "A")
    b = await ticket(client, w, "B")
    c = await ticket(client, w, "C")

    async def message(ticket_id: str, who: dict[str, str] = neha) -> tuple[int, str]:
        r = await client.post(f"{T}/{ticket_id}/unmerge", headers=who)
        return r.status_code, r.json()["error"]["message"] if r.status_code >= 400 else ""

    assert (await message(a["id"]))[0] == 409  # not merged
    ok(await client.post(f"{T}/{a['id']}/merge", headers=neha, json={"into": b["id"]}))
    assert (await message(a["id"], lata))[0] == 403  # a light agent can't merge either

    # Older than 30 days.
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(
            text(
                "UPDATE hd_merge SET merged_at = now() - interval '31 days' WHERE source_id = :id"
            ),
            {"id": UUID(a["id"])},
        )
    assert await message(a["id"]) == (409, "A merge can be undone for 30 days. This one is older.")

    # A merge from before undo existed has no record.
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("DELETE FROM hd_merge WHERE source_id = :id"), {"id": UUID(a["id"])})
    assert await message(a["id"]) == (
        409,
        "This merge was made before undo existed and can't be undone.",
    )

    # The ticket it went into was merged on: undo that one first.
    ok(await client.post(f"{T}/{c['id']}/merge", headers=neha, json={"into": b["id"]}))
    d = await ticket(client, w, "D")
    ok(await client.post(f"{T}/{b['id']}/merge", headers=neha, json={"into": d["id"]}))
    assert await message(c["id"]) == (
        409,
        "The ticket it went into was merged too. Undo that merge first.",
    )
    ok(await client.post(f"{T}/{b['id']}/unmerge", headers=neha))
    ok(await client.post(f"{T}/{c['id']}/unmerge", headers=neha))
    assert (await client.post(f"{T}/{uuid4()}/unmerge", headers=neha)).status_code == 404


# --- The issue view ---


async def test_the_issue_view_has_one_owner_one_status_and_one_timeline(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, chetan = w["who"]["neha"], w["who"]["chetan"]
    email = await ticket(client, w, "Refund for order 8392", channel="email",
                         description="Email about order 8392")  # fmt: skip
    call = await ticket(client, w, "Refund call", channel="phone",
                        description="Call about order 8392",
                        assignee_id=w["ids"]["chetan"])  # fmt: skip
    ok(await client.post(f"{T}/{email['id']}/links", headers=neha,
                         json={"ticket_id": call["id"]}), 201)  # fmt: skip
    dup = await ticket(client, w, "Same again", description="Chat duplicate")
    ok(await client.post(f"{T}/{dup['id']}/merge", headers=neha, json={"into": email["id"]}))

    found = ok(await client.get(f"{T}/{call['id']}/issue", headers=chetan))
    assert found["status"] == "open"
    # The oldest open ticket's assignee owns the issue.
    assert found["owner"] == {"id": w["ids"]["neha"], "name": "Neha"}
    assert {t["id"]: t["relation"] for t in found["tickets"]} == {
        call["id"]: "this",
        email["id"]: "linked",
    }
    bodies = [(m["ticket_label"], m["channel"], m["body"]) for m in found["messages"]]
    assert bodies == [
        (email["label"], "email", "Chat duplicate"),  # copied in by the merge, once
        (call["label"], "phone", "Call about order 8392"),
        (email["label"], "email", "Email about order 8392"),
    ]
    from_email = ok(await client.get(f"{T}/{email['id']}/issue", headers=neha))
    assert {t["relation"] for t in from_email["tickets"]} == {"this", "linked", "merged"}
    assert len(from_email["messages"]) == 3  # the merged ticket's messages aren't counted twice

    # Paged, newest first.
    page = ok(await client.get(f"{T}/{call['id']}/issue", headers=chetan, params={"limit": 2}))
    assert len(page["messages"]) == 2 and page["next_cursor"]
    rest = ok(await client.get(f"{T}/{call['id']}/issue", headers=chetan,
                               params={"limit": 2, "cursor": page["next_cursor"]}))  # fmt: skip
    assert [m["body"] for m in rest["messages"]] == ["Email about order 8392"]
    assert rest["next_cursor"] is None
    bad = await client.get(f"{T}/{call['id']}/issue", headers=chetan, params={"cursor": "x"})
    assert bad.status_code == 422

    # Resolved one by one, the issue is resolved.
    for t in (email, call):
        ok(await client.patch(f"{T}/{t['id']}", headers=w["h"], json={"status": "resolved"}))
    assert ok(await client.get(f"{T}/{call['id']}/issue", headers=neha))["status"] == "resolved"


async def test_one_owner_for_every_open_ticket_of_the_issue(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, adarsh = w["who"]["neha"], w["who"]["adarsh"]
    a = await ticket(client, w, "A")
    b = await ticket(client, w, "B", assignee_id=w["ids"]["chetan"])
    done = await ticket(client, w, "C")
    for other in (b, done):
        ok(await client.post(f"{T}/{a['id']}/links", headers=neha,
                             json={"ticket_id": other["id"]}), 201)  # fmt: skip
    ok(await client.patch(f"{T}/{done['id']}", headers=neha, json={"status": "resolved"}))

    # An agent can't take Chetan's ticket: nothing changes.
    url = f"{T}/{a['id']}/issue/owner"
    refused = await client.put(url, headers=neha, json={"assignee_id": w["ids"]["neha"]})
    assert refused.status_code == 403
    assert (
        ok(await client.get(f"{T}/{b['id']}", headers=neha))["assignee_id"] == (w["ids"]["chetan"])
    )

    found = ok(await client.put(url, headers=adarsh, json={"assignee_id": w["ids"]["neha"]}))
    assert found["owner"]["id"] == w["ids"]["neha"]
    assert ok(await client.get(f"{T}/{b['id']}", headers=neha))["assignee_id"] == w["ids"]["neha"]
    # The resolved ticket keeps its assignee.
    assert (
        ok(await client.get(f"{T}/{done['id']}", headers=neha))["assignee_id"] == (w["ids"]["neha"])
    )
    bad = await client.put(url, headers=adarsh, json={"assignee_id": w["ids"]["lata"]})
    assert bad.status_code == 422  # a light agent can't be assigned tickets


async def test_another_workspace_sees_none_of_it(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    other = await desk(client, app_sessionmaker)
    a = await ticket(client, w, "Refund order 8392", description="Refund order 8392")
    for url in (f"{T}/{a['id']}/possible-duplicates", f"{T}/{a['id']}/issue"):
        assert (await client.get(url, headers=other["h"])).status_code == 404
    assert (await client.post(f"{T}/{a['id']}/unmerge", headers=other["h"])).status_code == 404
