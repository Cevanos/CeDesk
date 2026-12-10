"""Portal ticket sharing through the real API, with RLS enabled."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import CursorResult

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ticket_share as share_rules
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import PASSWORD, Sm, add, bearer, new_workspace, ok, sign_in

pytestmark = pytest.mark.db

P = "/api/v1/portal"
T = "/api/v1/tickets"
SHARE_FIELDS = {"id", "email", "role", "created_at"}


@pytest.fixture
async def client(app_sessionmaker: Sm, tmp_path: Path) -> AsyncIterator[AsyncClient]:
    settings = Settings(sign_in_limit=100_000, storage_local_path=str(tmp_path / "files"))
    app = create_app(settings)
    app.state.sessionmaker = app_sessionmaker
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def desk(client: AsyncClient, sm: Sm) -> dict[str, Any]:
    slug = await new_workspace(sm)
    token = await sign_in(client, slug, "admin@example.com")
    admin = bearer(token)
    body = {"address": f"support@{slug}.test", "name": "Acme Support"}
    ok(await client.post("/api/v1/email-addresses", headers=admin, json=body), 201)
    neha = await add(client, token, "neha@example.com", "agent", "Neha")
    light = await add(client, token, "light@example.com", "light_agent", "Light")
    return {
        "slug": slug,
        "admin": admin,
        "agent": bearer(await sign_in(client, slug, "neha@example.com")),
        "light": bearer(await sign_in(client, slug, "light@example.com")),
        "member_ids": {"neha": neha, "light": light},
        "workspace_id": UUID(token.split(".")[0]),
    }


async def customer(client: AsyncClient, sm: Sm, w: dict[str, Any], email: str) -> dict[str, str]:
    response = await client.post(f"{P}/{w['slug']}/code", json={"email": email})
    assert response.status_code == 202, response.text
    async with workspace_session(sm, w["workspace_id"]) as session:
        body = (
            await session.execute(
                text(
                    "SELECT body_text FROM hd_email_out WHERE to_addresses = ARRAY[:to] "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"to": email},
            )
        ).scalar_one()
    code = re.search(r"\b(\d{6})\b", body)
    assert code
    response = await client.post(f"{P}/{w['slug']}/session", json={"email": email, "code": code[1]})
    return bearer(ok(response)["token"])


async def sql(sm: Sm, w: dict[str, Any], query: str, **params: Any) -> list[Any]:
    async with workspace_session(sm, w["workspace_id"]) as session:
        result = await session.execute(text(query), params)
        cursor = cast("CursorResult[Any]", result)
        return list(result.mappings().all()) if cursor.returns_rows else []


async def open_ticket(
    client: AsyncClient, headers: dict[str, str], message: str = "Secret <script> request"
) -> dict[str, Any]:
    found: dict[str, Any] = ok(
        await client.post(f"{P}/tickets", headers=headers, json={"message": message}), 201
    )
    return found


async def invite(
    client: AsyncClient,
    requester: dict[str, str],
    ticket_id: str,
    email: str,
    role: str = "view",
    status: int = 201,
) -> dict[str, Any]:
    found: dict[str, Any] = ok(
        await client.post(
            f"{P}/tickets/{ticket_id}/shares",
            headers=requester,
            json={"email": email, "role": role},
        ),
        status,
    )
    return found


async def contact_id(sm: Sm, w: dict[str, Any], email: str) -> str:
    [row] = await sql(sm, w, "SELECT id FROM hd_contact WHERE email = :email", email=email)
    return str(row["id"])


async def test_view_share_can_read_ticket_and_file_but_not_act_or_see_csat(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    colleague = await customer(client, app_sessionmaker, w, "ravi@example.org")
    ticket = await open_ticket(client, priya)
    file_id = ok(
        await client.post(
            f"{T}/{ticket['id']}/attachments",
            params={"name": "answer.txt"},
            content=b"answer",
            headers={**w["agent"], "Content-Type": "text/plain"},
        ),
        201,
    )["id"]
    ok(
        await client.post(
            f"{T}/{ticket['id']}/messages",
            headers=w["agent"],
            json={"kind": "reply", "body": "Attached", "attachment_ids": [file_id]},
        ),
        201,
    )
    ok(await client.post(f"{T}/{ticket['id']}/resolve", headers=w["admin"]))
    ok(
        await client.post(
            f"{P}/tickets/{ticket['id']}/csat",
            headers=priya,
            json={"score": 5, "comment": "Typed by Priya"},
        )
    )
    await invite(client, priya, ticket["id"], "ravi@example.org")

    listed = ok(await client.get(f"{P}/tickets", headers=colleague))["tickets"]
    assert [(row["id"], row["shared"], row["shared_by"], row["can_reply"]) for row in listed] == [
        (ticket["id"], True, "Priya", False)
    ]
    detail = ok(await client.get(f"{P}/tickets/{ticket['id']}", headers=colleague))
    assert detail["shared"] is True and detail["can_reply"] is False
    assert detail["csat"] is None
    download = ok(await client.get(f"{P}/attachments/{file_id}", headers=colleague))
    assert download["file"]["id"] == file_id
    assert (
        await client.post(
            f"{P}/tickets/{ticket['id']}/messages", headers=colleague, json={"body": "No"}
        )
    ).status_code == 403
    assert (
        await client.post(f"{P}/tickets/{ticket['id']}/csat", headers=colleague, json={"score": 1})
    ).status_code == 404
    assert (
        await client.post(
            f"{P}/tickets/{ticket['id']}/shares",
            headers=colleague,
            json={"email": "other@example.org", "role": "view"},
        )
    ).status_code == 403


async def test_reply_share_records_the_colleague_as_customer_author(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi.kumar@example.org")
    ticket = await open_ticket(client, priya, "Need help")
    await invite(client, priya, ticket["id"], "ravi.kumar@example.org", "reply")
    reply = ok(
        await client.post(
            f"{P}/tickets/{ticket['id']}/messages",
            headers=ravi,
            json={"body": "I can confirm this"},
        ),
        201,
    )
    assert reply["messages"][-1]["author"] == "You"
    requester_view = ok(await client.get(f"{P}/tickets/{ticket['id']}", headers=priya))
    assert requester_view["messages"][-1]["author"] == "Ravi Kumar"
    agent_view = ok(await client.get(f"{T}/{ticket['id']}", headers=w["admin"]))
    message = next(m for m in agent_view["messages"] if m["body"] == "I can confirm this")
    assert message["kind"] == "customer" and message["author_name"] == "Ravi Kumar"


async def test_reinvite_changes_one_grant_and_both_kinds_of_revoke_are_immediate(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi@example.org")
    anu = await customer(client, app_sessionmaker, w, "anu@example.org")
    ticket = await open_ticket(client, priya)
    first = await invite(client, priya, ticket["id"], "ravi@example.org")
    changed = await invite(client, priya, ticket["id"], "ravi@example.org", "reply")
    assert changed["id"] == first["id"] and changed["role"] == "reply"
    [listed] = ok(await client.get(f"{P}/tickets/{ticket['id']}/shares", headers=priya))
    assert listed["id"] == first["id"] and listed["role"] == "reply"

    other = await invite(client, priya, ticket["id"], "anu@example.org")
    own = ok(await client.get(f"{P}/tickets/{ticket['id']}/shares", headers=ravi))
    assert [row["id"] for row in own] == [first["id"]]
    assert (
        await client.delete(f"{P}/tickets/{ticket['id']}/shares/{other['id']}", headers=ravi)
    ).status_code == 403
    assert (
        await client.delete(f"{P}/tickets/{ticket['id']}/shares/{first['id']}", headers=ravi)
    ).status_code == 204
    assert (await client.get(f"{P}/tickets/{ticket['id']}", headers=ravi)).status_code == 404
    requester_list = ok(await client.get(f"{P}/tickets/{ticket['id']}/shares", headers=priya))
    assert [row["id"] for row in requester_list] == [other["id"]]
    assert (
        await client.delete(f"{P}/tickets/{ticket['id']}/shares/{other['id']}", headers=priya)
    ).status_code == 204
    assert (await client.get(f"{P}/tickets/{ticket['id']}", headers=anu)).status_code == 404
    assert ok(await client.get(f"{P}/tickets/{ticket['id']}/shares", headers=priya)) == []


async def test_invite_refusals_for_ticket_and_address_rules(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    stranger = await customer(client, app_sessionmaker, w, "stranger@example.org")
    ticket = await open_ticket(client, priya)
    url = f"{P}/tickets/{ticket['id']}/shares"
    body = {"email": "ravi@example.org", "role": "view"}
    assert (await client.post(url, headers=stranger, json=body)).status_code == 404
    assert (
        await client.post(url, headers=priya, json={"email": "priya@example.org", "role": "view"})
    ).status_code == 422
    assert (
        await client.post(url, headers=priya, json={"email": "not-an-email", "role": "view"})
    ).status_code == 422
    ok(
        await client.put(
            "/api/v1/portal-settings", headers=w["admin"], json={"allowed_domains": ["example.org"]}
        )
    )
    assert (
        await client.post(url, headers=priya, json={"email": "ravi@outside.test", "role": "view"})
    ).status_code == 422

    for column, value in (("source", "demo"), ("merged_into_id", str(uuid4()))):
        if column == "merged_into_id":
            target = await open_ticket(client, priya, "Merge target")
            value = target["id"]
        await sql(
            app_sessionmaker,
            w,
            f"UPDATE hd_ticket SET {column} = :value WHERE id = :id",  # noqa: S608
            value=value,
            id=ticket["id"],
        )
        assert (await client.post(url, headers=priya, json=body)).status_code == 409
        await sql(
            app_sessionmaker,
            w,
            f"UPDATE hd_ticket SET {column} = NULL WHERE id = :id",  # noqa: S608
            id=ticket["id"],
        )
    requester = await contact_id(app_sessionmaker, w, "priya@example.org")
    await sql(
        app_sessionmaker,
        w,
        "UPDATE hd_contact SET erased_at = now() WHERE id = :id",
        id=requester,
    )
    assert (await client.post(url, headers=priya, json=body)).status_code == 409


async def test_active_hourly_and_workspace_daily_caps(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ticket = await open_ticket(client, priya)
    monkeypatch.setattr(share_rules, "INVITES_PER_HOUR", 100)
    monkeypatch.setattr(share_rules, "INVITES_PER_DAY_WORKSPACE", 100)
    for number in range(20):
        await invite(client, priya, ticket["id"], f"person{number}@example.org")
    assert (
        await client.post(
            f"{P}/tickets/{ticket['id']}/shares",
            headers=priya,
            json={"email": "person20@example.org", "role": "view"},
        )
    ).status_code == 409

    hourly_workspace = await desk(client, app_sessionmaker)
    hourly_priya = await customer(client, app_sessionmaker, hourly_workspace, "priya@example.org")
    hourly_ticket = await open_ticket(client, hourly_priya)
    monkeypatch.setattr(share_rules, "INVITES_PER_HOUR", 2)
    await invite(client, hourly_priya, hourly_ticket["id"], "one@example.org")
    await invite(client, hourly_priya, hourly_ticket["id"], "two@example.org")
    hourly = await client.post(
        f"{P}/tickets/{hourly_ticket['id']}/shares",
        headers=hourly_priya,
        json={"email": "three@example.org", "role": "view"},
    )
    assert hourly.status_code == 429

    daily_workspace = await desk(client, app_sessionmaker)
    daily_priya = await customer(client, app_sessionmaker, daily_workspace, "priya@example.org")
    daily_ticket = await open_ticket(client, daily_priya)
    monkeypatch.setattr(share_rules, "INVITES_PER_HOUR", 100)
    monkeypatch.setattr(share_rules, "INVITES_PER_DAY_WORKSPACE", 1)
    await invite(client, daily_priya, daily_ticket["id"], "one@example.org")
    daily = await client.post(
        f"{P}/tickets/{daily_ticket['id']}/shares",
        headers=daily_priya,
        json={"email": "two@example.org", "role": "view"},
    )
    assert daily.status_code == 429


async def test_response_shape_email_dedupe_existing_contact_and_missing_sender(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    await customer(client, app_sessionmaker, w, "known@example.org")
    ticket = await open_ticket(client, priya, "Secret <script> and private words")
    known = await invite(client, priya, ticket["id"], "known@example.org")
    new = await invite(client, priya, ticket["id"], "new@example.org")
    assert set(known) == SHARE_FIELDS and set(new) == SHARE_FIELDS
    listed = ok(await client.get(f"{P}/tickets/{ticket['id']}/shares", headers=priya))
    assert all(set(row) == SHARE_FIELDS for row in listed)
    mail = await sql(
        app_sessionmaker,
        w,
        "SELECT to_addresses, subject, body_text FROM hd_email_out "
        "WHERE header_message_id LIKE '<ticket-share-%' ORDER BY created_at",
    )
    assert len(mail) == 2
    for row in mail:
        copy = f"{row['subject']} {row['body_text']}"
        assert ticket["label"] in copy and f"/{w['slug']}/tickets/{ticket['id']}" in copy
        assert "Secret" not in copy and "private words" not in copy
    await invite(client, priya, ticket["id"], "known@example.org", "reply")
    assert (
        len(
            await sql(
                app_sessionmaker,
                w,
                "SELECT id FROM hd_email_out WHERE header_message_id LIKE '<ticket-share-%'",
            )
        )
        == 2
    )

    no_sender_ticket = await open_ticket(client, priya, "Still shareable")
    await sql(app_sessionmaker, w, "DELETE FROM hd_email_address")
    grant = await invite(client, priya, no_sender_ticket["id"], "silent@example.org")
    assert set(grant) == SHARE_FIELDS
    assert not await sql(
        app_sessionmaker,
        w,
        "SELECT id FROM hd_email_out WHERE ticket_id = :ticket_id "
        "AND header_message_id LIKE '<ticket-share-%'",
        ticket_id=no_sender_ticket["id"],
    )


async def test_alias_and_two_simultaneous_invites_make_one_contact_and_grant(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    await customer(client, app_sessionmaker, w, "survivor@example.org")
    survivor = await contact_id(app_sessionmaker, w, "survivor@example.org")
    await sql(
        app_sessionmaker,
        w,
        "INSERT INTO hd_contact_alias (workspace_id, email, contact_id) "
        "VALUES (:workspace_id, :email, :contact_id)",
        workspace_id=w["workspace_id"],
        email="old@example.org",
        contact_id=survivor,
    )
    ticket = await open_ticket(client, priya)
    await invite(client, priya, ticket["id"], "old@example.org")
    assert not await sql(
        app_sessionmaker,
        w,
        "SELECT id FROM hd_contact WHERE email = :email",
        email="old@example.org",
    )
    [alias_share] = await sql(
        app_sessionmaker,
        w,
        "SELECT contact_id FROM hd_ticket_share "
        "WHERE ticket_id = :ticket_id AND revoked_at IS NULL",
        ticket_id=ticket["id"],
    )
    assert str(alias_share["contact_id"]) == survivor

    concurrent = await open_ticket(client, priya, "Concurrent")
    responses = await asyncio.gather(
        *[
            client.post(
                f"{P}/tickets/{concurrent['id']}/shares",
                headers=priya,
                json={"email": "same@example.org", "role": "reply"},
            )
            for _ in range(2)
        ]
    )
    assert [response.status_code for response in responses] == [201, 201]
    [count] = await sql(
        app_sessionmaker,
        w,
        "SELECT count(*) AS count FROM hd_ticket_share WHERE ticket_id = :ticket_id "
        "AND revoked_at IS NULL",
        ticket_id=concurrent["id"],
    )
    assert count["count"] == 1


async def test_erasure_revokes_colleague_and_requester_shares_and_erases_reply_name(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi@example.org")
    ticket = await open_ticket(client, priya)
    await invite(client, priya, ticket["id"], "ravi@example.org", "reply")
    ok(
        await client.post(
            f"{P}/tickets/{ticket['id']}/messages", headers=ravi, json={"body": "Ravi typed"}
        ),
        201,
    )
    ravi_id = await contact_id(app_sessionmaker, w, "ravi@example.org")
    erased = ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["admin"],
            json={"contact_id": ravi_id, "confirm_email": "ravi@example.org"},
        ),
        201,
    )
    assert erased["counts"].get("ticket_shares") == 1
    [grant] = await sql(
        app_sessionmaker,
        w,
        "SELECT revoked_by FROM hd_ticket_share WHERE ticket_id = :ticket_id",
        ticket_id=ticket["id"],
    )
    assert grant["revoked_by"] == "erased"
    [reply] = await sql(
        app_sessionmaker,
        w,
        "SELECT author_name FROM hd_message WHERE ticket_id = :ticket_id AND body = 'Ravi typed'",
        ticket_id=ticket["id"],
    )
    assert reply["author_name"] == "(erased)"

    anu = await customer(client, app_sessionmaker, w, "anu@example.org")
    requester_ticket = await open_ticket(client, priya, "Another")
    await invite(client, priya, requester_ticket["id"], "anu@example.org")
    priya_id = await contact_id(app_sessionmaker, w, "priya@example.org")
    requester_erased = ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["admin"],
            json={"contact_id": priya_id, "confirm_email": "priya@example.org"},
        ),
        201,
    )
    assert requester_erased["counts"].get("ticket_shares", 0) >= 1
    response = await client.get(f"{P}/tickets/{requester_ticket['id']}", headers=anu)
    assert response.status_code == 404


async def test_erasure_finds_a_colleagues_replies_by_contact_not_by_name(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    namesake = await customer(client, app_sessionmaker, w, "priya@other.test")  # also "Priya"
    ticket = await open_ticket(client, priya, "Requester typed")
    await invite(client, priya, ticket["id"], "priya@other.test", "reply")
    ok(
        await client.post(
            f"{P}/tickets/{ticket['id']}/messages",
            headers=namesake,
            json={"body": "Namesake typed"},
        ),
        201,
    )
    namesake_id = await contact_id(app_sessionmaker, w, "priya@other.test")
    ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["admin"],
            json={"contact_id": namesake_id, "confirm_email": "priya@other.test"},
        ),
        201,
    )
    rows = await sql(
        app_sessionmaker,
        w,
        "SELECT body, author_name FROM hd_message WHERE ticket_id = :ticket_id "
        "AND kind = 'customer'",
        ticket_id=ticket["id"],
    )
    names = {row["body"]: row["author_name"] for row in rows}
    assert names["Namesake typed"] == "(erased)"
    assert names["Requester typed"] == "Priya"


async def test_erasure_after_a_merge_still_finds_the_replies_and_frees_the_old_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    await customer(client, app_sessionmaker, w, "sam@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi@example.org")
    ticket = await open_ticket(client, priya)
    await invite(client, priya, ticket["id"], "ravi@example.org", "reply")
    ok(
        await client.post(
            f"{P}/tickets/{ticket['id']}/messages", headers=ravi, json={"body": "Ravi typed"}
        ),
        201,
    )
    survivor_id = await contact_id(app_sessionmaker, w, "sam@example.org")
    duplicate_id = await contact_id(app_sessionmaker, w, "ravi@example.org")
    ok(
        await client.post(
            f"/api/v1/contacts/{survivor_id}/merge",
            headers=w["admin"],
            json={"duplicate_id": duplicate_id, "confirm": True},
        )
    )
    [moved] = await sql(
        app_sessionmaker,
        w,
        "SELECT author_contact_id FROM hd_message WHERE body = 'Ravi typed'",
    )
    assert str(moved["author_contact_id"]) == survivor_id
    erased = ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["admin"],
            json={"contact_id": survivor_id, "confirm_email": "sam@example.org"},
        ),
        201,
    )
    assert erased["counts"].get("shared_replies") == 1
    [reply] = await sql(
        app_sessionmaker, w, "SELECT author_name FROM hd_message WHERE body = 'Ravi typed'"
    )
    assert reply["author_name"] == "(erased)"
    # The old address is a stranger again: inviting it works like any other address.
    again = await invite(client, priya, ticket["id"], "ravi@example.org", "view")
    assert again["email"] == "ravi@example.org"


async def test_contact_merge_reconciles_roles_self_grants_and_inviter(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    survivor_headers = await customer(client, app_sessionmaker, w, "survivor@example.org")
    duplicate_headers = await customer(client, app_sessionmaker, w, "duplicate@example.org")
    shared = await open_ticket(client, priya)
    await invite(client, priya, shared["id"], "survivor@example.org", "view")
    await invite(client, priya, shared["id"], "duplicate@example.org", "reply")

    survivor_ticket = await open_ticket(client, survivor_headers, "Survivor's own")
    await invite(client, survivor_headers, survivor_ticket["id"], "duplicate@example.org")
    duplicate_ticket = await open_ticket(client, duplicate_headers, "Invited by duplicate")
    invited = await invite(client, duplicate_headers, duplicate_ticket["id"], "third@example.org")
    survivor_id = await contact_id(app_sessionmaker, w, "survivor@example.org")
    duplicate_id = await contact_id(app_sessionmaker, w, "duplicate@example.org")
    ok(
        await client.post(
            f"/api/v1/contacts/{survivor_id}/merge",
            headers=w["admin"],
            json={"duplicate_id": duplicate_id, "confirm": True},
        )
    )
    active = await sql(
        app_sessionmaker,
        w,
        "SELECT ticket_id, contact_id, role, invited_by_contact_id FROM hd_ticket_share "
        "WHERE revoked_at IS NULL ORDER BY ticket_id",
    )
    shared_rows = [row for row in active if str(row["ticket_id"]) == shared["id"]]
    assert len(shared_rows) == 1
    assert str(shared_rows[0]["contact_id"]) == survivor_id and shared_rows[0]["role"] == "reply"
    assert not [row for row in active if str(row["ticket_id"]) == survivor_ticket["id"]]
    [third] = [row for row in active if str(row["ticket_id"]) == duplicate_ticket["id"]]
    assert str(third["invited_by_contact_id"]) == survivor_id
    assert str(third["contact_id"]) != survivor_id and invited["email"] == "third@example.org"


async def test_merge_block_split_drops_shares_and_agent_side_rights_and_audit(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    colleague = await customer(client, app_sessionmaker, w, "ravi@example.org")
    source = await open_ticket(client, priya, "First customer line")
    ok(
        await client.post(
            f"{P}/tickets/{source['id']}/messages",
            headers=priya,
            json={"body": "Second customer line"},
        ),
        201,
    )
    target = await open_ticket(client, priya, "Target")
    grant = await invite(client, priya, source["id"], "ravi@example.org")
    assert (
        await client.post(
            f"{T}/{source['id']}/merge", headers=w["admin"], json={"into": target["id"]}
        )
    ).status_code == 409

    agent_list = ok(await client.get(f"{T}/{source['id']}/shares", headers=w["light"]))
    assert [row["id"] for row in agent_list] == [grant["id"]]
    assert (
        await client.delete(f"{T}/{source['id']}/shares/{grant['id']}", headers=w["light"])
    ).status_code == 403
    assert (
        await client.delete(f"{T}/{source['id']}/shares/{grant['id']}", headers=w["admin"])
    ).status_code == 204
    assert (await client.get(f"{P}/tickets/{source['id']}", headers=colleague)).status_code == 404
    merged = ok(
        await client.post(
            f"{T}/{source['id']}/merge", headers=w["admin"], json={"into": target["id"]}
        )
    )
    assert merged["id"] == target["id"]

    split_source = await open_ticket(client, priya, "Split first line")
    split_detail = ok(
        await client.post(
            f"{P}/tickets/{split_source['id']}/messages",
            headers=priya,
            json={"body": "Split second line"},
        ),
        201,
    )
    split_grant = await invite(client, priya, split_source["id"], "ravi@example.org")
    assert (
        await client.delete(
            f"{P}/tickets/{split_source['id']}/shares/{split_grant['id']}", headers=priya
        )
    ).status_code == 204
    customer_messages = [m for m in split_detail["messages"] if m["from_customer"]]
    split = ok(
        await client.post(
            f"{T}/{split_source['id']}/split",
            headers=w["agent"],
            json={"message_ids": [customer_messages[-1]["id"]]},
        ),
        201,
    )
    assert ok(await client.get(f"{T}/{split['ticket_id']}/shares", headers=w["admin"])) == []
    rows = await sql(
        app_sessionmaker,
        w,
        "SELECT action, actor_name, detail FROM hd_audit "
        "WHERE area = 'tickets' AND action LIKE 'ticket_share_%' ORDER BY seq",
    )
    assert {row["action"] for row in rows} >= {"ticket_shared", "ticket_share_revoked"}
    assert "agent" in {row["detail"].get("by") for row in rows}


async def test_customer_audit_contains_ids_and_roles_but_no_identity(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ticket = await open_ticket(client, priya)
    made = await invite(client, priya, ticket["id"], "ravi@example.org")
    await invite(client, priya, ticket["id"], "ravi@example.org", "reply")
    assert (
        await client.delete(f"{P}/tickets/{ticket['id']}/shares/{made['id']}", headers=priya)
    ).status_code == 204
    rows = await sql(
        app_sessionmaker,
        w,
        "SELECT action, actor_name, detail FROM hd_audit "
        "WHERE area = 'tickets' AND action LIKE 'ticket_share_%' ORDER BY seq",
    )
    assert [row["action"] for row in rows] == [
        "ticket_shared",
        "ticket_share_changed",
        "ticket_share_revoked",
    ]
    assert {row["actor_name"] for row in rows} == {"Portal customer"}
    for row in rows:
        encoded = json.dumps(row["detail"])
        assert row["detail"]["ticket_id"] == ticket["id"]
        assert row["detail"]["contact_id"]
        assert row["detail"]["role"] in {"view", "reply"}
        assert "@" not in encoded and "Priya" not in encoded and "Ravi" not in encoded


async def test_portal_paginates_own_and_shared_tickets_together(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi@example.org")
    expected: list[str] = []
    for number in range(5):
        expected.append((await open_ticket(client, ravi, f"Own {number}"))["id"])
    for number in range(4):
        ticket = await open_ticket(client, priya, f"Shared {number}")
        await invite(client, priya, ticket["id"], "ravi@example.org")
        expected.append(ticket["id"])

    found: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"limit": 3}
        if cursor is not None:
            params["cursor"] = cursor
        page = ok(await client.get(f"{P}/tickets", headers=ravi, params=params))
        found.extend(row["id"] for row in page["tickets"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(found) == len(set(found)) == 9
    assert set(found) == set(expected)
    created = await sql(
        app_sessionmaker,
        w,
        "SELECT id FROM hd_ticket WHERE id = ANY(CAST(:ids AS uuid[])) "
        "ORDER BY created_at DESC, id DESC",
        ids=found,
    )
    assert found == [str(row["id"]) for row in created]


async def test_tenant_isolation_for_view_and_revoke(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ticket = await open_ticket(client, priya)
    grant = await invite(client, priya, ticket["id"], "ravi@example.org")
    other = await desk(client, app_sessionmaker)
    other_ravi = await customer(client, app_sessionmaker, other, "ravi@example.org")
    assert (await client.get(f"{P}/tickets/{ticket['id']}", headers=other_ravi)).status_code == 404
    assert (
        await client.get(f"{P}/tickets/{ticket['id']}/shares", headers=other_ravi)
    ).status_code == 404
    assert (
        await client.delete(f"{P}/tickets/{ticket['id']}/shares/{grant['id']}", headers=other_ravi)
    ).status_code == 404


async def test_team_edit_agent_of_another_team_reads_but_cannot_revoke(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    billing = ok(
        await client.post("/api/v1/teams", headers=w["admin"], json={"name": "Billing"}), 201
    )["id"]
    shipping = ok(
        await client.post("/api/v1/teams", headers=w["admin"], json={"name": "Shipping"}), 201
    )["id"]
    role = ok(
        await client.post(
            "/api/v1/roles",
            headers=w["admin"],
            json={"name": "Shipping only", "scope": "team_edit", "team_id": shipping},
        ),
        201,
    )
    ok(
        await client.post(
            "/api/v1/members",
            headers=w["admin"],
            json={
                "email": "sam@example.com",
                "name": "Sam",
                "role": "custom",
                "role_id": role["id"],
                "password": PASSWORD,
            },
        ),
        201,
    )
    sam = bearer(await sign_in(client, w["slug"], "sam@example.com"))
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ticket = await open_ticket(client, priya)
    ok(await client.patch(f"{T}/{ticket['id']}", headers=w["admin"], json={"team_id": billing}))
    grant = await invite(client, priya, ticket["id"], "ravi@example.org")
    # A team_edit role sees other teams' tickets read-only: it may list, not remove.
    assert (await client.get(f"{T}/{ticket['id']}/shares", headers=sam)).status_code == 200
    assert (
        await client.delete(f"{T}/{ticket['id']}/shares/{grant['id']}", headers=sam)
    ).status_code == 403
