"""Adding a customer by hand, without a ticket (POST /contacts) with RLS on: the email is
the key (an address in use, also merged into another customer, is a 409 naming that
customer); a later ticket from that address lands on the same customer; Light agents
can't add; the audit holds no values; another workspace may use the same address."""

from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.repo import contacts as contact_repo
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, as_, audit, desk, sql

pytestmark = pytest.mark.db

C = "/api/v1/contacts"
F = "/api/v1/contact-fields"


async def test_a_customer_is_added_with_only_an_email(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = await as_(client, w, "Neha")  # an agent may add customers
    made = ok(await client.post(C, headers=neha, json={"email": "  Ana.Silva@Shop.TEST "}), 201)
    assert (made["email"], made["name"], made["vip"]) == ("ana.silva@shop.test", "ana.silva", False)
    assert (made["phone"], made["company"], made["ticket_count"]) == (None, None, 0)
    assert made["notes"] == [] and made["attributes"] == {}
    # It is in the list, and a ticket from that address later lands on the same customer.
    listed = ok(await client.get(C, headers=w["h"], params={"q": "ana.silva"}))["contacts"]
    assert [c["id"] for c in listed] == [made["id"]]
    body = {"subject": "Help", "contact": {"email": "ana.silva@shop.test", "name": "Ana"}}
    t = ok(await client.post(T, headers=w["h"], json=body), 201)
    assert t["contact"]["id"] == made["id"]


async def test_a_customer_is_added_with_every_field_and_a_note(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    field = {"key": "plan", "label": "Plan", "kind": "select", "options": ["free", "pro"]}
    ok(await client.post(F, headers=w["h"], json=field), 201)
    body = {
        "email": "bo@corp.test",
        "name": "  Bo   Chen ",
        "phone": " +91 98450 11111 ",
        "vip": True,
        "attributes": {"plan": "pro"},
        "note": "Met at the trade show",
    }
    made = ok(await client.post(C, headers=w["h"], json=body), 201)
    assert (made["name"], made["phone"]) == ("Bo Chen", "+91 98450 11111")
    assert made["vip"] is True and made["attributes"] == {"plan": "pro"}
    assert [n["body"] for n in made["notes"]] == ["Met at the trade show"]
    assert made["note_count"] == 1
    entry = [e for e in await audit(client, w, "contacts") if e["action"] == "created"][-1]
    assert entry["detail"] == {
        "vip": True,
        "phone": True,
        "company_id": None,
        "fields": ["plan"],
        "note": True,
    }
    # Ids only: no address, name, value or note text in the log.
    for secret in ("bo@corp.test", "Bo Chen", "pro", "trade show", "98450"):
        assert secret not in str(entry)


async def test_an_address_in_use_names_the_customer_who_has_it(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = {"subject": "Help", "contact": {"email": "ana@shop.test", "name": "Ana"}}
    ana = ok(await client.post(T, headers=w["h"], json=t), 201)["contact"]["id"]
    r = await client.post(C, headers=w["h"], json={"email": "ANA@shop.test"})
    assert r.status_code == 409
    error = r.json()["error"]
    assert error["details"] == [
        {
            "field": "email",
            "message": "A customer with this email already exists.",
            "contact_id": ana,
        }
    ]
    # An address merged into another customer names the one it now belongs to.
    t2 = {"subject": "Again", "contact": {"email": "ana.old@shop.test", "name": "Ana"}}
    dup = ok(await client.post(T, headers=w["h"], json=t2), 201)["contact"]["id"]
    merge = {"duplicate_id": dup, "confirm": True}
    ok(await client.post(f"{C}/{ana}/merge", headers=w["h"], json=merge))
    r = await client.post(C, headers=w["h"], json={"email": "ana.old@shop.test"})
    assert r.status_code == 409
    assert r.json()["error"]["details"][0]["contact_id"] == ana


async def test_bad_input_is_refused_and_saves_nothing(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ok(
        await client.post(
            F, headers=w["h"], json={"key": "seats", "label": "Seats", "kind": "number"}
        ),
        201,
    )
    for body in (
        {"email": "not-an-email"},
        {"email": "erased-1@erased.invalid"},
        {"email": "a@b.test", "attributes": {"seats": "many"}},
        {"email": "a@b.test", "attributes": {"nope": "x"}},
        {"email": "a@b.test", "phone": "1" * 51},
        {"email": "a@b.test", "note": "x" * 5001},
        {"email": "a@b.test", "colour": "red"},  # unknown property
    ):
        r = await client.post(C, headers=w["h"], json=body)
        assert r.status_code == 422, body
    assert ok(await client.get(C, headers=w["h"]))["contacts"] == []


async def test_a_light_agent_cant_add_a_customer(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    meena = await as_(client, w, "Meena")
    r = await client.post(C, headers=meena, json={"email": "cy@shop.test"})
    assert r.status_code == 403
    assert ok(await client.get(C, headers=w["h"]))["contacts"] == []


async def test_another_workspace_may_add_the_same_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    them = await desk(client, app_sessionmaker)
    ours = ok(await client.post(C, headers=w["h"], json={"email": "dee@shop.test"}), 201)
    theirs = ok(await client.post(C, headers=them["h"], json={"email": "dee@shop.test"}), 201)
    assert ours["id"] != theirs["id"]
    assert [c["id"] for c in ok(await client.get(C, headers=them["h"]))["contacts"]] == [
        theirs["id"]
    ]
    rows = await sql(
        app_sessionmaker, w["ws"], "SELECT count(*) FROM hd_contact WHERE email = 'dee@shop.test'"
    )
    assert rows[0][0] == 1  # RLS: each workspace sees only its own


async def test_a_customer_made_meanwhile_by_an_email_is_a_409_not_a_duplicate(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The address gets a contact between the check and the insert (an inbound email or
    ticket): the insert does nothing and the answer names that contact."""
    w = await desk(client, app_sessionmaker)
    t = {"subject": "Help", "contact": {"email": "eve@shop.test", "name": "Eve"}}
    eve = ok(await client.post(T, headers=w["h"], json=t), 201)["contact"]["id"]
    real = contact_repo.by_emails
    calls = {"n": 0}

    async def first_misses(session: Any, emails: Any) -> Any:
        calls["n"] += 1
        return {} if calls["n"] == 1 else await real(session, emails)

    monkeypatch.setattr(contact_repo, "by_emails", first_misses)
    r = await client.post(C, headers=w["h"], json={"email": "eve@shop.test", "note": "x"})
    assert r.status_code == 409
    assert r.json()["error"]["details"][0]["contact_id"] == eve
    monkeypatch.undo()
    rows = await sql(
        app_sessionmaker, w["ws"], "SELECT count(*) FROM hd_contact WHERE email = 'eve@shop.test'"
    )
    assert rows[0][0] == 1
    detail = ok(await client.get(f"{C}/{eve}", headers=w["h"]))
    assert detail["note_count"] == 0  # nothing of the refused request was saved
