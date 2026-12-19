"""Changing a customer's email, with RLS on: the old address is kept or dropped, the portal
access it gave ends, an unsubscribe follows, another customer's address is refused, only
Admins and Supervisors may, and the audit log holds no address."""

import json
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.campaigns import email_hash
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import as_, audit, desk, sql
from tests.db.test_contacts import C, customer

pytestmark = pytest.mark.db

OLD = "ana@shop.test"
NEW = "ana@new.test"


async def change(
    client: AsyncClient, headers: dict[str, str], contact: str, email: str, keep: bool
) -> Any:
    body = {"email": email, "keep_old_address": keep}
    return await client.put(f"{C}/{contact}/email", headers=headers, json=body)


async def aliases(sm: Sm, w: dict[str, Any], contact: str) -> list[str]:
    rows = await sql(
        sm,
        w["ws"],
        "SELECT email FROM hd_contact_alias WHERE contact_id = :c ORDER BY email",
        c=contact,
    )
    return [r[0] for r in rows]


async def test_a_wrong_address_is_replaced_and_its_access_ends(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ana, _ = await customer(client, w, "Ana", OLD)
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_portal_session (workspace_id, contact_id, token_hash, expires_at) "
        "VALUES (:w, :c, sha256('s'), now() + interval '1 day')",
        w=w["ws"],
        c=ana,
    )
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_portal_code (workspace_id, email, code_hash, expires_at) "
        "VALUES (:w, :e, sha256('c'), now() + interval '10 min')",
        w=w["ws"],
        e=OLD,
    )
    for reason, address in (("unsubscribed", OLD),):
        await sql(
            app_sessionmaker,
            w["ws"],
            "INSERT INTO hd_suppression (workspace_id, email_hash, email, reason, source) "
            "VALUES (:w, :h, :e, :r, 'link')",
            w=w["ws"],
            h=email_hash(w["ws"], address),
            e=address,
            r=reason,
        )

    got = ok(await change(client, w["h"], ana, f"  {NEW.upper()} ", keep=False))
    assert got["email"] == NEW
    assert await aliases(app_sessionmaker, w, ana) == []
    [(revoked,)] = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT revoked_at IS NOT NULL FROM hd_portal_session WHERE contact_id = :c",
        c=ana,
    )
    [(used,)] = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT used_at IS NOT NULL FROM hd_portal_code WHERE email = :e",
        e=OLD,
    )
    assert revoked and used
    [(reason,)] = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT reason FROM hd_suppression WHERE email_hash = :h",
        h=email_hash(w["ws"], NEW),
    )
    assert reason == "unsubscribed"
    entry = (await audit(client, w, "contacts"))[0]
    assert entry["action"] == "email_changed" and entry["detail"] == {"kept_old": False}
    assert OLD not in json.dumps(entry) and NEW not in json.dumps(entry)


async def test_a_moved_customer_keeps_the_old_address_and_can_swap_back(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ana, _ = await customer(client, w, "Ana", OLD)
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_suppression (workspace_id, email_hash, email, reason, source) "
        "VALUES (:w, :h, :e, 'hard_bounce', 'bounce')",
        w=w["ws"],
        h=email_hash(w["ws"], OLD),
        e=OLD,
    )
    ok(await change(client, w["h"], ana, NEW, keep=True))
    assert await aliases(app_sessionmaker, w, ana) == [OLD]
    # A bounce is about the old address only.
    rows = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT 1 FROM hd_suppression WHERE email_hash = :h",
        h=email_hash(w["ws"], NEW),
    )
    assert rows == []
    got = ok(await change(client, w["h"], ana, OLD, keep=True))
    assert got["email"] == OLD and await aliases(app_sessionmaker, w, ana) == [NEW]
    same = ok(await change(client, w["h"], ana, OLD, keep=False))  # nothing changes
    assert same["email"] == OLD and await aliases(app_sessionmaker, w, ana) == [NEW]


async def test_what_is_refused(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    ana, _ = await customer(client, w, "Ana", OLD)
    bo, _ = await customer(client, w, "Bo", "bo@shop.test")
    r = await change(client, w["h"], ana, "bo@shop.test", keep=False)
    assert r.status_code == 409, r.text
    assert r.json()["error"]["details"][0]["contact_id"] == bo
    assert (await change(client, w["h"], ana, "not-an-address", keep=False)).status_code == 422
    missing = await client.put(f"{C}/{ana}/email", headers=w["h"], json={"email": NEW})
    assert missing.status_code == 422  # the choice about the old address is required
    agent = await as_(client, w, "Neha")
    assert (await change(client, agent, ana, NEW, keep=False)).status_code == 403
    await sql(app_sessionmaker, w["ws"], "UPDATE hd_contact SET erased_at = now() WHERE id = :c",
              c=ana)  # fmt: skip
    assert (await change(client, w["h"], ana, NEW, keep=False)).status_code == 422


async def test_campaigns_links_and_another_customers_extra_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ana, ticket = await customer(client, w, "Ana", OLD)
    bo, _ = await customer(client, w, "Bo", "bo@shop.test")
    ws = w["ws"]
    await sql(app_sessionmaker, ws, "INSERT INTO hd_contact_alias (workspace_id, email, "
              "contact_id) VALUES (:w, 'bo@old.test', :c)", w=ws, c=bo)  # fmt: skip
    assert (await change(client, w["h"], ana, "bo@old.test", keep=False)).status_code == 409
    await sql(app_sessionmaker, ws, "INSERT INTO hd_csat_link (workspace_id, ticket_id, "
              "token_hash, effect_key, expires_at) VALUES (:w, :t, sha256('l'), 'k', "
              "now() + interval '1 day')", w=ws, t=ticket)  # fmt: skip
    [(campaign,)] = await sql(app_sessionmaker, ws, "INSERT INTO hd_campaign (workspace_id, "
                              "name) VALUES (:w, 'News') RETURNING id", w=ws)  # fmt: skip
    await sql(app_sessionmaker, ws, "INSERT INTO hd_campaign_recipient (workspace_id, "
              "campaign_id, contact_id, email, name) VALUES (:w, :k, :c, :e, 'Ana')",
              w=ws, k=campaign, c=ana, e=OLD)  # fmt: skip
    ok(await change(client, w["h"], ana, NEW, keep=False))
    [(status,)] = await sql(app_sessionmaker, ws, "SELECT status FROM hd_campaign_recipient")
    [(live,)] = await sql(app_sessionmaker, ws, "SELECT expires_at > now() FROM hd_csat_link")
    assert (status, live) == ("skipped", False)


async def test_a_team_limited_role_cannot_change_it(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ana, _ = await customer(client, w, "Ana", OLD)
    team = ok(await client.post("/api/v1/teams", headers=w["h"], json={"name": "Returns"}), 201)
    for scope in ("team_only", "team_edit"):
        role = ok(
            await client.post(
                "/api/v1/roles",
                headers=w["h"],
                json={"name": scope, "settings": True, "scope": scope, "team_id": team["id"]},
            ),
            201,
        )
        await sql(
            app_sessionmaker,
            w["ws"],
            "UPDATE member SET role = 'custom', role_id = :r WHERE email = 'neha@example.com'",
            r=role["id"],
        )
        neha = await as_(client, w, "Neha")
        r = await change(client, neha, ana, NEW, keep=False)
        assert r.status_code == 403 and "limited to one team" in r.json()["error"]["message"]


async def test_emails_still_waiting_do_not_go_to_a_wrong_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ws = w["ws"]
    ana, ticket = await customer(client, w, "Ana", OLD)
    for subject, ticket_id, status, sensitive in (
        ("reply", ticket, "pending", False),
        ("failed", ticket, "failed", False),
        ("survey", ticket, "pending", True),
        ("sent", ticket, "sent", False),
        ("no ticket", None, "pending", False),
    ):
        await sql(
            app_sessionmaker,
            ws,
            "INSERT INTO hd_email_out (workspace_id, ticket_id, from_address, from_name, "
            "to_addresses, cc_addresses, subject, body_text, status, sensitive) VALUES "
            "(:w, :t, 's@x.test', 'A', ARRAY[:e], ARRAY['cc@x.test'], :s, 'secret', :st, :se)",
            w=ws,
            t=ticket_id,
            e=OLD,
            s=subject,
            st=status,
            se=sensitive,
        )
    ok(await change(client, w["h"], ana, NEW, keep=False))
    rows = await sql(
        app_sessionmaker,
        ws,
        "SELECT subject, to_addresses, cc_addresses, status, body_text FROM hd_email_out "
        "WHERE from_address = 's@x.test'",
    )
    got = {r[0]: (r[1], r[3], r[4]) for r in rows}
    assert got == {
        "reply": ([NEW], "pending", "secret"),
        "failed": ([NEW], "failed", "secret"),
        "survey": ([OLD], "failed", "(removed after sending)"),
        "sent": ([OLD], "sent", "secret"),
        "no ticket": ([OLD], "pending", "secret"),
    }
    assert {tuple(r[2]) for r in rows} == {("cc@x.test",)}
