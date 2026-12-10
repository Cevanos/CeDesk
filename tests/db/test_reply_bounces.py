"""Bounced ticket replies (whitespace batch 3, PDF item 13) with RLS on: a hard bounce of a
reply marks it bounced with the reason, reopens the ticket when the customer's address
bounced, tells the assignee, happens once; anything that isn't clearly ours is ignored as
before; an agent can send the reply again."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.service.email_in import Outcome, receive
from tests.db.helpers import Sm, ok
from tests.db.test_email_in import T, desk, email, ticket

pytestmark = pytest.mark.db

PRIYA = "priya@example.com"


def dsn(to: str, about: str, original_id: str, *, status: str = "5.1.1") -> bytes:
    action = "failed" if status.startswith(("4", "5")) else "delivered"
    return (
        f"From: Mail Delivery System <MAILER-DAEMON@mx.test>\r\nTo: {to}\r\n"
        f"Subject: Undelivered Mail Returned to Sender\r\nMessage-ID: <{uuid4()}@mx.test>\r\n"
        "MIME-Version: 1.0\r\nAuto-Submitted: auto-replied\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="B"\r\n\r\n'
        "--B\r\nContent-Type: text/plain\r\n\r\nYour message could not be delivered.\r\n"
        "--B\r\nContent-Type: message/delivery-status\r\n\r\n"
        "Reporting-MTA: dns; mx.test\r\n\r\n"
        f"Final-Recipient: rfc822; {about}\r\nAction: {action}\r\nStatus: {status}\r\n"
        f"Diagnostic-Code: smtp; 550 {status} <{about}>: Recipient address rejected\r\n\r\n"
        "--B\r\nContent-Type: text/rfc822-headers\r\n\r\n"
        f"From: support@x.test\r\nTo: {about}\r\nMessage-ID: {original_id}\r\n\r\n--B--\r\n"
    ).encode()


async def replied(client: AsyncClient, w: dict[str, Any], *, cc: str | None = None) -> Any:
    """A ticket from Priya (to billing@, so Neha has it) with Neha's reply on it."""
    got = await receive(client_sm(client), email(to=w["billing"], cc=cc))
    sent = ok(await client.post(f"{T}/{got.ticket_id}/messages", headers=w["agent"],
                                json={"kind": "reply", "body": "Which order?"}), 201)  # fmt: skip
    return got.ticket_id, sent


_SM: dict[int, Sm] = {}


def client_sm(client: AsyncClient) -> Sm:
    return _SM[id(client)]


def lines(t: dict[str, Any]) -> list[str]:
    return [m["body"] for m in t["messages"] if m["kind"] == "system"]


def reply(t: dict[str, Any], message_id: str) -> dict[str, Any]:
    return next(m for m in t["messages"] if m["id"] == message_id)


async def notified(client: AsyncClient, h: dict[str, str], kind: str) -> list[str]:
    found = ok(await client.get("/api/v1/notifications", headers=h))["notifications"]
    return [n["text"] for n in found if n["kind"] == kind]


@pytest.fixture(autouse=True)
def _remember(client: AsyncClient, app_sessionmaker: Sm) -> None:
    _SM[id(client)] = app_sessionmaker


async def test_a_bounced_reply_reopens_and_tells_the_assignee_once(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w)
    ok(await client.post(f"{T}/{ticket_id}/resolve", headers=w["h"]))
    # The returned Message-ID is matched whatever its case.
    bounce = dsn(w["billing"], PRIYA, sent["email"]["message_id"].upper())
    got = await receive(app_sessionmaker, bounce)
    assert got.outcome is Outcome.bounce
    t = await ticket(client, w["h"], ticket_id)
    assert t["status"] == "open"
    assert any(x.startswith(f"Reply to {PRIYA} bounced: 5.1.1") for x in lines(t))
    mine = reply(t, sent["id"])
    assert mine["delivery"] == "bounced"
    assert "Recipient address rejected" in mine["delivery_reason"]
    assert len(await notified(client, w["agent"], "reply_bounced")) == 1
    # The same bounce again changes nothing.
    assert (await receive(app_sessionmaker, bounce)).outcome is Outcome.bounce
    again = await ticket(client, w["h"], ticket_id)
    assert len(lines(again)) == len(lines(t))
    assert len(await notified(client, w["agent"], "reply_bounced")) == 1


async def test_a_cc_bounce_is_noted_but_does_not_reopen(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w, cc="Raj <raj@example.com>")
    assert "raj@example.com" in sent["email"]["cc"]
    ok(await client.patch(f"{T}/{ticket_id}", headers=w["h"], json={"status": "pending"}))
    got = await receive(app_sessionmaker, dsn(w["billing"], "raj@example.com",
                                              sent["email"]["message_id"]))  # fmt: skip
    assert got.outcome is Outcome.bounce
    t = await ticket(client, w["h"], ticket_id)
    assert t["status"] == "pending"
    assert any(x.startswith("Reply to raj@example.com bounced") for x in lines(t))


async def test_what_is_not_clearly_ours_is_ignored(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w)
    mid = sent["email"]["message_id"]
    for raw in (
        dsn(w["billing"], PRIYA, "<made-up@x.test>"),  # not a reply we sent
        dsn(w["billing"], "someone@else.test", mid),  # not an address it went to
        dsn(w["billing"], PRIYA, mid, status="4.2.2"),  # soft: the server keeps trying
    ):
        assert (await receive(app_sessionmaker, raw)).outcome is Outcome.automatic
    t = await ticket(client, w["h"], ticket_id)
    assert reply(t, sent["id"])["delivery"] != "bounced"
    assert not any("bounced" in x for x in lines(t))


async def test_a_merged_tickets_bounce_goes_to_the_ticket_it_was_merged_into(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old_id, sent = await replied(client, w)
    new = await receive(app_sessionmaker, email(to=w["billing"]))
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ticket SET merged_into_id = :n WHERE id = :o"),
                        {"n": new.ticket_id, "o": old_id})  # fmt: skip
    await receive(app_sessionmaker, dsn(w["billing"], PRIYA, sent["email"]["message_id"]))
    t = await ticket(client, w["h"], new.ticket_id)
    assert any(x.startswith(f"Reply to {PRIYA} bounced") for x in lines(t))


async def test_send_a_bounced_reply_again(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w)
    resend = f"{T}/{ticket_id}/messages/{sent['id']}/resend"
    # Not bounced yet: nothing to send again.
    assert (await client.post(resend, headers=w["agent"], json={})).status_code == 409
    await receive(app_sessionmaker, dsn(w["billing"], PRIYA, sent["email"]["message_id"]))
    got = ok(await client.post(resend, headers=w["agent"], json={"to": "Priya.S@Example.com"}),
             202)  # fmt: skip
    assert got["to"] == ["priya.s@example.com"]
    t = await ticket(client, w["h"], ticket_id)
    mine = reply(t, sent["id"])
    assert mine["delivery"] == "pending"
    assert mine["email"]["to"] == ["priya.s@example.com"]
    assert mine["email"]["message_id"] != sent["email"]["message_id"]
    assert "Reply sent again to priya.s@example.com by Neha" in lines(t)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        rows = (await s.execute(text(
            "SELECT status, to_addresses FROM hd_email_out WHERE message_id = :m "
            "ORDER BY created_at"), {"m": UUID(sent["id"])})).all()  # fmt: skip
    assert [r[0] for r in rows] == ["bounced", "pending"]
    assert rows[1][1] == ["priya.s@example.com"]
    # The customer's saved address is unchanged.
    assert t["contact"]["email"] == PRIYA
    # Another workspace can't.
    them = await desk(client, app_sessionmaker)
    assert (await client.post(resend, headers=them["h"], json={})).status_code == 404


async def outgoing(sm: Sm, ws: UUID, message_id: str) -> list[Any]:
    query = (
        "SELECT status, to_addresses, cc_addresses FROM hd_email_out "
        "WHERE message_id = :m ORDER BY created_at"
    )
    async with workspace_session(sm, ws) as s:
        return list((await s.execute(text(query), {"m": UUID(message_id)})).all())


async def test_a_cc_bounce_is_resent_only_to_that_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w, cc="Raj <raj@example.com>")
    resend = f"{T}/{ticket_id}/messages/{sent['id']}/resend"
    await receive(app_sessionmaker, dsn(w["billing"], "raj@example.com",
                                        sent["email"]["message_id"]))  # fmt: skip
    # Corrected: only the new address gets it; Priya (To) already has it.
    got = ok(await client.post(resend, headers=w["agent"], json={"to": "raj.k@example.com"}), 202)
    assert got["to"] == ["raj.k@example.com"]
    rows = await outgoing(app_sessionmaker, w["ws"], sent["id"])
    assert (rows[-1][1], rows[-1][2]) == (["raj.k@example.com"], [])
    t = await ticket(client, w["h"], ticket_id)
    assert "Reply sent again to raj.k@example.com by Neha" in lines(t)
    # Priya's answer to the original still threads: the reply's headers are unchanged.
    assert reply(t, sent["id"])["email"]["message_id"] == sent["email"]["message_id"]
    # Once more is refused while that copy waits to go out.
    assert (await client.post(resend, headers=w["agent"], json={})).status_code == 409


async def test_a_cc_bounce_resent_without_a_new_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w, cc="Raj <raj@example.com>")
    await receive(app_sessionmaker, dsn(w["billing"], "raj@example.com",
                                        sent["email"]["message_id"]))  # fmt: skip
    resend = f"{T}/{ticket_id}/messages/{sent['id']}/resend"
    got = ok(await client.post(resend, headers=w["agent"]), 202)
    assert got["to"] == ["raj@example.com"]
    rows = await outgoing(app_sessionmaker, w["ws"], sent["id"])
    assert (rows[-1][1], rows[-1][2]) == (["raj@example.com"], [])


async def test_one_of_two_to_addresses_bounced(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text(
            "UPDATE hd_email_out SET to_addresses = :to WHERE message_id = :m"),
            {"to": [PRIYA, "ops@example.com"], "m": UUID(sent["id"])})  # fmt: skip
    await receive(app_sessionmaker, dsn(w["billing"], "ops@example.com",
                                        sent["email"]["message_id"]))  # fmt: skip
    resend = f"{T}/{ticket_id}/messages/{sent['id']}/resend"
    got = ok(await client.post(resend, headers=w["agent"], json={}), 202)
    assert got["to"] == ["ops@example.com"]  # not Priya again


async def test_a_failed_reply_is_resent_to_everyone_it_was_for(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    ticket_id, sent = await replied(client, w, cc="Raj <raj@example.com>")
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_email_out SET status = 'failed' WHERE message_id = :m"),
                        {"m": UUID(sent["id"])})  # fmt: skip
    resend = f"{T}/{ticket_id}/messages/{sent['id']}/resend"
    got = ok(await client.post(resend, headers=w["agent"], json={"to": "priya.s@example.com"}),
             202)  # fmt: skip
    assert got["to"] == ["priya.s@example.com", "raj@example.com"]
    rows = await outgoing(app_sessionmaker, w["ws"], sent["id"])
    assert (rows[-1][1], rows[-1][2]) == (["priya.s@example.com"], ["raj@example.com"])
    # Nobody got the original: the reply's headers now name the new copy.
    t = await ticket(client, w["h"], ticket_id)
    assert reply(t, sent["id"])["email"]["message_id"] != sent["email"]["message_id"]
