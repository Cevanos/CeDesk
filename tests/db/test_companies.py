"""Companies (whitespace item 20) with RLS on: members, ticket counts and lists held to the
caller's team, a company given with a new ticket, merge and erase, rights, and another
workspace seeing none."""

from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient

from tests.db.helpers import PASSWORD, Sm, bearer, ok, sign_in  # noqa: F401
from tests.db.inbox_helpers import as_, audit, desk, sql
from tests.db.test_contacts import C, customer
from tests.db.test_reports import T

pytestmark = pytest.mark.db

K = "/api/v1/companies"


async def company(client: AsyncClient, w: dict[str, Any], name: str) -> str:
    return str(ok(await client.post(K, headers=w["h"], json={"name": name}), 201)["id"])


async def get_contact(client: AsyncClient, w: dict[str, Any], contact_id: str) -> dict[str, Any]:
    found: dict[str, Any] = ok(await client.get(f"{C}/{contact_id}", headers=w["h"]))
    return found


async def test_crud_rights_names_paging_and_audit(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, meena = await as_(client, w, "Neha"), await as_(client, w, "Meena")
    made = ok(await client.post(K, headers=w["h"], json={"name": "  Acme Ltd "}), 201)
    assert made["name"] == "Acme Ltd" and made["member_count"] == 0
    assert (await client.post(K, headers=meena, json={"name": "X"})).status_code == 403
    assert (await client.post(K, headers=w["h"], json={"name": "ACME ltd"})).status_code == 409
    for bad in ({"name": ""}, {"name": "x" * 201}, {}):
        assert (await client.post(K, headers=w["h"], json=bad)).status_code == 422
    await company(client, w, "Beta")
    # An agent creates companies; only an admin renames or deletes them.
    ok(await client.post(K, headers=neha, json={"name": "Gamma"}), 201)
    # Everyone who can read tickets reads companies; the list is paged and searchable.
    first = ok(await client.get(K, headers=neha, params={"limit": 2}))
    assert [c["name"] for c in first["items"]] == ["Acme Ltd", "Beta"] and first["next_cursor"]
    rest = ok(await client.get(K, headers=neha, params={"cursor": first["next_cursor"]}))
    assert [c["name"] for c in rest["items"]] == ["Gamma"] and rest["next_cursor"] is None
    found = ok(await client.get(K, headers=neha, params={"q": "eta"}))
    assert [c["name"] for c in found["items"]] == ["Beta"]
    one = f"{K}/{made['id']}"
    assert (await client.patch(one, headers=neha, json={"name": "Nope"})).status_code == 403
    assert (await client.patch(one, headers=w["h"], json={"name": "gamma"})).status_code == 409
    renamed = ok(await client.patch(one, headers=w["h"], json={"name": "Acme Group"}))
    assert renamed["name"] == "Acme Group"
    assert (await client.get(f"{K}/{uuid4()}", headers=w["h"])).status_code == 404
    assert (await client.delete(one, headers=neha)).status_code == 403
    assert (await client.delete(one, headers=w["h"])).status_code == 204
    assert (await client.get(one, headers=w["h"])).status_code == 404
    actions = {e["action"] for e in await audit(client, w, "companies")}
    assert {"created", "renamed", "deleted"} <= actions


async def test_agents_link_and_unlink_members(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    neha, meena = await as_(client, w, "Neha"), await as_(client, w, "Meena")
    ana, _ = await customer(client, w, "Ana", "ana@a.test")
    bo, _ = await customer(client, w, "Bo", "bo@a.test")
    cy, _ = await customer(client, w, "Cy", "cy@a.test")
    co = await company(client, w, "Acme")
    members = f"{K}/{co}/members"
    both = {"contact_ids": [ana, bo]}
    assert (await client.post(members, headers=meena, json=both)).status_code == 403
    assert ok(await client.post(members, headers=neha, json=both)) == {"linked": 2}
    assert (await get_contact(client, w, ana))["company"] == {"id": co, "name": "Acme"}
    ok(await client.patch(f"{K}/{co}", headers=w["h"], json={"name": "Acme Group"}))
    hits = ok(await client.get(C, headers=w["h"], params={"q": "Acme Group"}))["contacts"]
    assert {c["id"] for c in hits} == {ana, bo}
    page = ok(await client.get(members, headers=w["h"], params={"limit": 1}))
    rest = ok(await client.get(members, headers=w["h"], params={"cursor": page["next_cursor"]}))
    assert {m["id"] for m in page["members"] + rest["members"]} == {ana, bo}
    # A contact is linked through its own profile too, and unlinked with null.
    ok(await client.patch(f"{C}/{cy}/profile", headers=neha, json={"company_id": co}))
    assert (await get_contact(client, w, cy))["company"]["name"] == "Acme Group"
    ok(await client.patch(f"{C}/{cy}/profile", headers=neha, json={"company_id": None}))
    assert (await get_contact(client, w, cy))["company"] is None
    assert (await client.delete(f"{members}/{bo}", headers=neha)).status_code == 204
    assert (await get_contact(client, w, bo))["company"] is None
    # Erased contacts are not members and can't be linked.
    await sql(
        app_sessionmaker, w["ws"], "UPDATE hd_contact SET erased_at = now() WHERE id = :c", c=cy
    )
    erased = await client.post(members, headers=w["h"], json={"contact_ids": [cy]})
    assert erased.status_code == 409
    missing = await client.post(members, headers=w["h"], json={"contact_ids": [str(uuid4())]})
    assert missing.status_code == 404
    assert ok(await client.get(f"{K}/{co}", headers=w["h"]))["member_count"] == 1
    assert (await client.delete(f"{K}/{co}", headers=w["h"])).status_code == 204
    assert (await get_contact(client, w, ana))["company"] is None


async def test_a_new_ticket_links_a_customer_who_has_no_company(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = await as_(client, w, "Neha")
    acme, beta = await company(client, w, "Acme"), await company(client, w, "Beta")

    def body(company_id: str) -> dict[str, Any]:
        contact = {"email": "ana@t.test", "name": "Ana", "company_id": company_id}
        return {"subject": "Help", "contact": contact}

    assert (await client.post(T, headers=neha, json=body(str(uuid4())))).status_code == 404
    first = ok(await client.post(T, headers=neha, json=body(acme)), 201)
    ana = first["contact"]["id"]
    assert (await get_contact(client, w, ana))["company"]["id"] == acme
    ok(await client.post(T, headers=neha, json=body(beta)), 201)
    assert (await get_contact(client, w, ana))["company"]["id"] == acme
    added = [e for e in await audit(client, w, "companies") if e["action"] == "members_added"]
    assert len(added) == 1


async def test_counts_lists_and_the_ticket_panel_follow_the_callers_team(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ana, ana_t = await customer(client, w, "Ana", "ana@c.test")
    bo, bo_t = await customer(client, w, "Bo", "bo@c.test")
    co = await company(client, w, "Acme")
    ok(await client.post(f"{K}/{co}/members", headers=w["h"], json={"contact_ids": [ana, bo]}))
    for ticket, team in ((ana_t, "Billing"), (bo_t, "Shipping")):
        await sql(
            app_sessionmaker,
            w["ws"],
            "UPDATE hd_ticket SET team_id = :team WHERE id = :t",
            team=w["teams"][team],
            t=ticket,
        )
    role = ok(
        await client.post(
            "/api/v1/roles",
            headers=w["h"],
            json={"name": "Shipping only", "scope": "team_only", "team_id": w["teams"]["Shipping"]},
        ),
        201,
    )
    ok(
        await client.patch(
            f"/api/v1/members/{w['ids']['Ravi']}",
            headers=w["h"],
            json={"role": "custom", "role_id": role["id"]},
        )
    )
    ravi = bearer(await sign_in(client, w["slug"], "ravi@example.com"))
    everyone = ok(await client.get(f"{K}/{co}", headers=w["h"]))
    mine = ok(await client.get(f"{K}/{co}", headers=ravi))
    assert (everyone["total_tickets"], everyone["open_tickets"]) == (2, 2)
    assert (mine["total_tickets"], mine["open_tickets"], mine["member_count"]) == (1, 1, 2)
    listed = ok(await client.get(f"{K}/{co}/tickets", headers=w["h"]))
    assert {t["id"] for t in listed["tickets"]} == {ana_t, bo_t}
    only = ok(await client.get(f"{K}/{co}/tickets", headers=ravi))
    assert [t["id"] for t in only["tickets"]] == [bo_t]
    # The ticket list can be filtered by company, and the same scope applies.
    assert len(ok(await client.get(T, headers=w["h"], params={"company_id": co}))["tickets"]) == 2
    scoped = ok(await client.get(T, headers=ravi, params={"company_id": co}))["tickets"]
    assert [t["id"] for t in scoped] == [bo_t]
    # The panel on a ticket: the company with counts the caller may see.
    panel = ok(await client.get(f"{T}/{bo_t}", headers=ravi))["company"]
    assert panel["id"] == co and panel["total_tickets"] == 1 and panel["member_count"] == 2
    assert ok(await client.get(f"{T}/{bo_t}", headers=w["h"]))["company"]["total_tickets"] == 2
    # Writes answer with the same panel, held to the same scope.
    changed = ok(await client.patch(f"{T}/{bo_t}", headers=ravi, json={"priority": "high"}))
    assert changed["company"]["total_tickets"] == 1
    # The members list counts only the tickets the caller may see.
    seen = {
        m["id"]: m["ticket_count"]
        for m in ok(await client.get(f"{K}/{co}/members", headers=ravi))["members"]
    }
    assert seen == {ana: 0, bo: 1}
    everyone_seen = ok(await client.get(f"{K}/{co}/members", headers=w["h"]))["members"]
    assert {m["id"]: m["ticket_count"] for m in everyone_seen} == {ana: 1, bo: 1}
    _lone, lone_t = await customer(client, w, "Cy", "cy@c.test")
    assert ok(await client.get(f"{T}/{lone_t}", headers=w["h"]))["company"] is None


async def test_merge_takes_the_duplicates_company_and_erase_clears_it(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    keep, _ = await customer(client, w, "Keep", "keep@d.test")
    dup, _ = await customer(client, w, "Dup", "dup@d.test")
    co = await company(client, w, "Acme")
    ok(await client.post(f"{K}/{co}/members", headers=w["h"], json={"contact_ids": [dup]}))
    ok(
        await client.post(
            f"{C}/{keep}/merge", headers=w["h"], json={"duplicate_id": dup, "confirm": True}
        )
    )
    merged = await get_contact(client, w, keep)
    assert merged["company"] == {"id": co, "name": "Acme"}
    ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["h"],
            json={"contact_id": keep, "confirm_email": "keep@d.test"},
        ),
        201,
    )
    [row] = await sql(
        app_sessionmaker, w["ws"], "SELECT company_id FROM hd_contact WHERE id = :c", c=keep
    )
    assert row[0] is None
    assert ok(await client.get(f"{K}/{co}", headers=w["h"]))["member_count"] == 0


async def test_another_workspace_sees_no_companies(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    one = await desk(client, app_sessionmaker)
    two = await desk(client, app_sessionmaker)
    co = await company(client, one, "Acme")
    assert ok(await client.get(K, headers=two["h"]))["items"] == []
    assert (await client.get(f"{K}/{co}", headers=two["h"])).status_code == 404
    assert (await client.delete(f"{K}/{co}", headers=two["h"])).status_code == 404
