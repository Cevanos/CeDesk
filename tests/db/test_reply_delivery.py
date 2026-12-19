"""Which tickets an agent's reply is emailed on (`email.reply_delivery`): imported tickets of
every source, and tickets split from them or from a web form ticket."""

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.service.email_in import receive
from tests.db.helpers import Sm, ok
from tests.db.test_email_in import desk, email, ticket
from tests.db.test_email_in_imported import PRIYA, answer, imported, lines
from tests.db.test_imports import sql

pytestmark = pytest.mark.db


async def change(sm: Sm, w: dict[str, Any], ticket_id: Any, **columns: str | None) -> None:
    for column, value in columns.items():
        await sql(sm, w["ws"], f"UPDATE hd_ticket SET {column} = :v WHERE id = :t",  # noqa: S608
                  v=value, t=ticket_id)  # fmt: skip


async def reply(client: AsyncClient, w: dict[str, Any], ticket_id: Any) -> Any:
    body = {"kind": "reply", "body": "Shipped today."}
    path = f"/api/v1/tickets/{ticket_id}/messages"
    return ok(await client.post(path, headers=w["agent"], json=body), 201)


async def split_second_message(
    client: AsyncClient, sm: Sm, w: dict[str, Any], ticket_id: Any
) -> str:
    await receive(sm, answer(w, "Re: Where is my order"))
    t = await ticket(client, w["h"], ticket_id)
    second = [m["id"] for m in t["messages"] if m["kind"] == "customer"][-1]
    out = ok(await client.post(f"/api/v1/tickets/{ticket_id}/split", headers=w["h"],
                               json={"message_ids": [second]}), 201)  # fmt: skip
    return str(out["ticket_id"])


@pytest.mark.parametrize("channel", ["web", "phone", "api", "portal", "chat"])
@pytest.mark.parametrize("source", IMPORT_SOURCES)
async def test_a_reply_on_an_imported_ticket_is_emailed(
    client: AsyncClient, app_sessionmaker: Sm, source: str, channel: str
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, source, "Where is my order")
    await change(app_sessionmaker, w, old, channel=channel)
    sent = await reply(client, w, old)
    assert sent["email"] is not None


async def test_an_agents_own_web_ticket_is_still_not_emailed(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    got = await receive(app_sessionmaker, email(to=w["support"], sender=PRIYA))
    await change(app_sessionmaker, w, got.ticket_id, channel="web")
    assert (await reply(client, w, got.ticket_id))["email"] is None


@pytest.mark.parametrize("gone", ["no address", "erased"])
async def test_a_customer_who_cannot_be_emailed_leaves_a_line(
    client: AsyncClient, app_sessionmaker: Sm, gone: str
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zendesk", "Where is my order")
    await change(app_sessionmaker, w, old, channel="web")
    query = (
        "UPDATE hd_contact SET email = 'zendesk-7@zendesk.invalid'"
        if gone == "no address"
        else "UPDATE hd_contact SET erased_at = now()"
    )
    await sql(app_sessionmaker, w["ws"],
              query + " WHERE id = (SELECT contact_id FROM hd_ticket WHERE id = :t)",  # noqa: S608
              t=old)  # fmt: skip
    assert (await reply(client, w, old))["email"] is None
    assert "Not emailed: this customer has no email address." in lines(
        await ticket(client, w["h"], old)
    )


async def test_an_intercom_ticket_the_customer_never_wrote_on_is_not_emailed(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "intercom", "Restock the warehouse")
    await change(app_sessionmaker, w, old, channel="web")
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_message SET kind = 'note' WHERE ticket_id = :t", t=old)  # fmt: skip
    assert (await reply(client, w, old))["email"] is None
    assert any(x.startswith("Not emailed: this Intercom") for x in lines(
        await ticket(client, w["h"], old)))  # fmt: skip


@pytest.mark.parametrize(
    ("source", "emailed"), [("zendesk", True), ("web_form", True), (None, False)]
)
async def test_a_split_ticket_follows_the_ticket_it_was_split_from(
    client: AsyncClient, app_sessionmaker: Sm, source: str | None, emailed: bool
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zendesk", "Where is my order")
    new = await split_second_message(client, app_sessionmaker, w, old)
    if source is None:  # a ticket with a source id must have a source
        await change(app_sessionmaker, w, old, source_id=None)
    await change(app_sessionmaker, w, old, source=source)
    await change(app_sessionmaker, w, UUID(new), channel="web")
    assert ((await reply(client, w, new))["email"] is not None) is emailed


async def test_an_erased_customers_split_web_form_ticket_is_not_emailed(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zendesk", "Where is my order")
    new = await split_second_message(client, app_sessionmaker, w, old)
    await change(app_sessionmaker, w, old, source="web_form")
    await change(app_sessionmaker, w, UUID(new), channel="web")
    await sql(app_sessionmaker, w["ws"], "UPDATE hd_contact SET erased_at = now()")
    assert (await reply(client, w, new))["email"] is None
    assert "Not emailed: this customer has no email address." in lines(
        await ticket(client, w["h"], new)
    )


async def test_an_answer_keeps_to_the_ticket_with_its_order_number(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    first = await imported(app_sessionmaker, w, "zendesk", "Question (#1001)")
    await imported(app_sessionmaker, w, "zendesk", "Question (#2002)")
    got = await receive(app_sessionmaker, answer(w, "Re: Question (#1001)"))
    assert got.ticket_id == first
    ack = await imported(app_sessionmaker, w, "zendesk", "Broken lamp")
    got = await receive(app_sessionmaker, answer(w, "Re: Ticket Received - Broken lamp"))
    assert got.ticket_id == ack
