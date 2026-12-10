"""Zoho Mail, SendGrid and Mailgun (email provider plan, phases 3 and 4) through the real API
with RLS on: what an Admin enters for each; Zoho's one password reads the mailbox; signed
email in (SendGrid Inbound Parse, Mailgun Route) becomes a ticket in the provider's own
workspace only; signed delivery events are recorded once and a hard bounce reaches the
reply's ticket; anything unsigned, or signed with another key, is refused.

The signatures are real (an ECDSA key, an HMAC key made here). The providers' own behaviour
(what they post, which ids their events carry) is assumed from their documentation: the
provider contract test, with real accounts, is what proves it."""

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.email_providers.base import TestResult
from cedesk.helpdesk.repo import email_providers as provider_repo
from cedesk.helpdesk.service import email_providers as service
from cedesk.helpdesk.service.email import send_due
from cedesk.main import create_app
from tests.db.helpers import Sm, ok
from tests.db.test_email_in import email as raw_email
from tests.db.test_email_out import FakeMailer, email_ticket, queued, reply, ticket
from tests.db.test_email_providers import (
    OPTIONS,
    SEALER,
    SETTINGS,
    FakeProvider,
    FakeSes,
    FakeVerifier,
    P,
    desk,
    senders,
)

pytestmark = pytest.mark.db

KEY = ec.generate_private_key(ec.SECP256R1())
PUBLIC = base64.b64encode(
    KEY.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
).decode()
SG_SECRET = "SG." + "a" * 22 + "." + "b" * 43
MG_SIGNING = "mailgun-signing-key-1"


@pytest.fixture
async def pc(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    app.state.email_provider_inbound = service.Inbound(
        sealer=SEALER, verifier=FakeVerifier(), get=_no_get, store=None, file_max_bytes=0,
        max_email_bytes=10_000_000, hash_key=b"k", ses_factory=FakeSes,  # type: ignore[arg-type]
    )  # fmt: skip
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _no_get(url: str) -> bytes:
    return b""


def sg_headers(body: bytes, key: ec.EllipticCurvePrivateKey = KEY) -> dict[str, str]:
    stamp = str(int(time.time()))
    signature = key.sign(stamp.encode() + body, ec.ECDSA(hashes.SHA256()))
    return {"X-Twilio-Email-Event-Webhook-Signature": base64.b64encode(signature).decode(),
            "X-Twilio-Email-Event-Webhook-Timestamp": stamp}  # fmt: skip


def mg_signature(key: str = MG_SIGNING) -> dict[str, str]:
    stamp, token = str(int(time.time())), uuid4().hex
    digest = hmac.new(key.encode(), (stamp + token).encode(), hashlib.sha256).hexdigest()
    return {"timestamp": stamp, "token": token, "signature": digest}


def parse_form(raw: bytes, to: str) -> tuple[bytes, str]:
    """SendGrid Inbound Parse, raw mode: multipart with `email` and `envelope`."""
    envelope = json.dumps({"to": [to], "from": "priya@example.com"}).encode()
    body = (b'--b1\r\nContent-Disposition: form-data; name="envelope"\r\n\r\n' + envelope
            + b'\r\n--b1\r\nContent-Disposition: form-data; name="email"\r\n\r\n' + raw
            + b"\r\n--b1--\r\n")  # fmt: skip
    return body, "multipart/form-data; boundary=b1"


def route_form(raw: bytes, to: str, key: str = MG_SIGNING) -> bytes:
    """A Mailgun Route forwarding to a URL ending in mime: urlencoded, `body-mime`, signed."""
    fields = {"recipient": to, "body-mime": raw, **mg_signature(key)}
    return urllib.parse.urlencode(fields).encode()


async def make(c: AsyncClient, w: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = ok(await c.post(P, headers=w["h"], json=body), 201)
    return result


async def sendgrid(c: AsyncClient, w: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return await make(c, w, {
        "kind": "sendgrid", "name": "SendGrid", "config": {}, "secret": SG_SECRET,
        "inbound_mode": "webhook",
        "inbound_config": {"parse_key": PUBLIC, "events_key": PUBLIC}, **extra,
    })  # fmt: skip


async def mailgun(c: AsyncClient, w: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return await make(c, w, {
        "kind": "mailgun", "name": "Mailgun", "config": {"domain": f"mg.{w['domain']}"},
        "secret": "key-" + "c" * 32, "inbound_mode": "webhook", "inbound_secret": MG_SIGNING,
        **extra,
    })  # fmt: skip


async def subjects(c: AsyncClient, w: dict[str, Any]) -> list[str]:
    return [t["subject"] for t in ok(await c.get("/api/v1/tickets", headers=w["h"]))["tickets"]]


# Zoho


async def test_zoho_uses_one_password_and_lists_the_addresses_to_alias(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await make(pc, w, {
        "kind": "zoho", "name": "Zoho", "secret": "zoho-app-password-1",
        "config": {"mailbox": f"help@{w['domain']}", "account": "organization",
                   "data_centre": "in"},
        "inbound_mode": "imap", "is_default": True,
    })  # fmt: skip
    assert found["config"]["host"] == "smtppro.zoho.in"
    assert found["inbound_config"]["host"] == "imappro.zoho.in"
    assert found["secret_hint"] == "rd-1" and found["inbound_secret_hint"] is None
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        row = await provider_repo.get_provider(s, found["id"])
    assert row is not None
    o = service.opened(SEALER, row)
    assert o.inbound_secret == o.secret == "zoho-app-password-1"  # the same one reads mail

    async def tester(o: Any, domains: tuple[str, ...]) -> TestResult:
        return TestResult(ok=True, capabilities={"imap": True})

    tested = await service.test_provider(app_sessionmaker, await _caller(app_sessionmaker, w),
                                         SEALER, OPTIONS, found["id"], tester=tester)  # fmt: skip
    # support@ isn't the mailbox: Zoho only sends it as an alias.
    assert tested.row["capabilities"]["aliases_needed"] == [f"support@{w['domain']}"]
    r = await pc.post(P, headers=w["h"], json={"kind": "zoho", "name": "Z", "secret": "x" * 12,
                                               "config": {"mailbox": "a@b.test",
                                                          "host": "smtp.evil.test"}})  # fmt: skip
    assert r.status_code == 422 and "Zoho's SMTP" in r.json()["error"]["message"]
    async with workspace_session(app_sessionmaker, w["ws"]) as s:  # no mailbox left to read
        await s.execute(text("UPDATE hd_email_provider SET enabled = false"))


async def _caller(sm: Sm, w: dict[str, Any]) -> Any:
    from cedesk.helpdesk.service import auth

    return await auth.resolve(sm, w["h"]["Authorization"].split()[1], "")


# SendGrid


async def test_sendgrid_settings_are_checked_and_its_addresses_shown(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    assert found["config"] == {"host": "smtp.sendgrid.net", "port": 587, "security": "starttls",
                               "username": "apikey"}  # fmt: skip
    base = f"https://api.test/api/v1/inbound/providers/{found['id']}"
    assert (found["webhook_url"], found["events_url"]) == (f"{base}/mime", f"{base}/events")
    for change, says in [
        ({"secret": "not-a-key"}, "starts with SG"),
        ({"inbound_config": {}}, "security policy"),
        ({"inbound_config": {"parse_key": "A" * 124}}, "isn't a verification key"),
    ]:
        body = {
            "kind": "sendgrid",
            "name": "S",
            "config": {},
            "secret": SG_SECRET,
            "inbound_mode": "webhook",
            "inbound_config": {"parse_key": PUBLIC},
            **change,
        }
        r = await pc.post(P, headers=w["h"], json=body)
        assert r.status_code == 422 and says in r.json()["error"]["message"], r.text


async def test_sendgrid_email_in_lands_in_the_provider_workspace_only(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, other = await desk(pc, app_sessionmaker), await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    url = f"/api/v1/inbound/providers/{found['id']}/mime"
    to = f"support@{w['domain']}"
    body, kind = parse_form(raw_email(to=to, subject="Where is my order?"), to)
    r = await pc.post(url, content=body, headers={"Content-Type": kind, **sg_headers(body)})
    assert ok(r)["outcome"] == "created"
    assert await subjects(pc, w) == ["Where is my order?"]
    # The same post again (a retry): received once.
    r = await pc.post(url, content=body, headers={"Content-Type": kind, **sg_headers(body)})
    assert ok(r)["outcome"] == "duplicate"
    # Addressed to another workspace: lands nowhere.
    theirs = f"support@{other['domain']}"
    body, kind = parse_form(raw_email(to=theirs, subject="Not yours"), theirs)
    ok(await pc.post(url, content=body, headers={"Content-Type": kind, **sg_headers(body)}))
    assert await subjects(pc, other) == []
    # Unsigned, signed by another key, or changed after signing: refused, nothing kept.
    body, kind = parse_form(raw_email(to=to, subject="Forged"), to)
    stranger = ec.generate_private_key(ec.SECP256R1())
    for headers in ({}, sg_headers(body, stranger), sg_headers(body + b"x")):
        r = await pc.post(url, content=body, headers={"Content-Type": kind, **headers})
        assert r.status_code == 403
    assert await subjects(pc, w) == ["Where is my order?"]
    r = await pc.post(f"/api/v1/inbound/providers/{uuid4()}/mime", content=body,
                      headers={"Content-Type": kind, **sg_headers(body)})  # fmt: skip
    assert r.status_code == 404


async def test_sendgrid_events_are_recorded_once_and_a_bounce_reaches_the_ticket(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    sg_id = f"{row['provider_message_id']}.filter0001.16648.5515E0B88.0"
    events = [
        {"event": "delivered", "email": "ravi@example.com", "timestamp": int(time.time()),
         "sg_event_id": uuid4().hex, "sg_message_id": sg_id},
        {"event": "bounce", "type": "bounce", "email": "priya@example.com",
         "timestamp": int(time.time()), "sg_event_id": uuid4().hex, "sg_message_id": sg_id,
         "status": "5.1.1", "reason": "550 no such user"},
        {"event": "open", "email": "ravi@example.com", "sg_event_id": uuid4().hex},
    ]  # fmt: skip
    body = json.dumps(events).encode()
    url = f"/api/v1/inbound/providers/{found['id']}/events"
    assert ok(await pc.post(url, content=body, headers=sg_headers(body)))["events"] == 2
    assert ok(await pc.post(url, content=body, headers=sg_headers(body)))["events"] == 0
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        kinds = (await s.execute(text("SELECT kind, email_out_id FROM hd_email_event "
                                      "ORDER BY kind"))).all()  # fmt: skip
    assert [(k, e) for k, e in kinds] == [("bounced", row["id"]), ("delivered", row["id"])]
    bodies = [m["body"] for m in (await ticket(pc, w["h"], t["id"]))["messages"]]
    assert sum("priya@example.com" in b and "bounced" in b.lower() for b in bodies) <= 1
    assert any("priya@example.com" in b for b in bodies)
    r = await pc.post(url, content=body, headers=sg_headers(body, ec.generate_private_key(
        ec.SECP256R1())))  # fmt: skip
    assert r.status_code == 403


# Mailgun


async def test_mailgun_needs_its_signing_key_to_take_email_in(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    r = await pc.post(P, headers=w["h"], json={
        "kind": "mailgun", "name": "M", "config": {"domain": f"mg.{w['domain']}"},
        "secret": "key-" + "c" * 32, "inbound_mode": "webhook",
    })  # fmt: skip
    assert r.status_code == 422 and "signing key" in r.json()["error"]["message"]
    # Sending only, with the key kept for delivery events.
    found = await mailgun(pc, w, inbound_mode="none")
    assert found["inbound_secret_hint"] == "ey-1"
    assert found["config"] == {"domain": f"mg.{w['domain']}", "region": "us"}


async def test_a_mailgun_route_email_lands_in_the_provider_workspace_only(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, other = await desk(pc, app_sessionmaker), await desk(pc, app_sessionmaker)
    found = await mailgun(pc, w)
    url = f"/api/v1/inbound/providers/{found['id']}/mime"
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    to = f"support@{w['domain']}"
    r = await pc.post(url, content=route_form(raw_email(to=to, subject="Refund?"), to),
                      headers=form)  # fmt: skip
    assert ok(r)["outcome"] == "created"
    theirs = f"support@{other['domain']}"
    ok(await pc.post(url, content=route_form(raw_email(to=theirs, subject="No"), theirs),
                     headers=form))  # fmt: skip
    assert await subjects(pc, other) == []
    r = await pc.post(url, content=route_form(raw_email(to=to, subject="Forged"), to,
                                              key="someone-elses-key"), headers=form)  # fmt: skip
    assert r.status_code == 403
    # Signed, but not the raw email (a Route URL not ending in mime): said so, not dropped.
    plain = urllib.parse.urlencode({"recipient": to, "body-plain": "hi", **mg_signature()})
    r = await pc.post(url, content=plain.encode(), headers=form)
    assert ok(r)["outcome"] == "not_raw"  # answered: retrying can't fix it
    shown = ok(await pc.get(f"{P}/{found['id']}", headers=w["h"]))
    assert shown["status"] == "error" and "mime" in shown["status_message"]
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        assert (
            await s.execute(
                text("SELECT count(*) FROM hd_audit WHERE action = 'provider_email_not_raw'")
            )
        ).scalar_one() == 1
    assert await subjects(pc, w) == ["Refund?"]


async def test_a_mailgun_failure_event_reaches_the_ticket_once(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await mailgun(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    # Mailgun names the email by its Message-ID, without the brackets.
    event = {
        "id": "G9Bn5sl1TC6QWm4ldqQUGg", "event": "failed", "severity": "permanent",
        "timestamp": time.time(), "recipient": "priya@example.com",
        "message": {"headers": {"message-id": row["header_message_id"].strip("<>")}},
        "delivery-status": {"code": 550, "message": "No such user"},
    }  # fmt: skip
    url = f"/api/v1/inbound/providers/{found['id']}/events"
    body = json.dumps({"signature": mg_signature(), "event-data": event}).encode()
    assert ok(await pc.post(url, content=body))["events"] == 1
    again = json.dumps({"signature": mg_signature(), "event-data": event}).encode()
    assert ok(await pc.post(url, content=again))["events"] == 0
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        [(kind, email_id)] = (await s.execute(text(
            "SELECT kind, email_out_id FROM hd_email_event"))).all()  # fmt: skip
    assert (kind, email_id) == ("bounced", row["id"])
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["bounced_address"] == "priya@example.com"
    forged = json.dumps({"signature": mg_signature("wrong"), "event-data": event}).encode()
    assert (await pc.post(url, content=forged)).status_code == 403


# Fixes after review


async def test_changing_zohos_data_centre_or_account_picks_its_server(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await make(pc, w, {"kind": "zoho", "name": "Z", "secret": "zoho-app-password-1",
                               "config": {"mailbox": f"help@{w['domain']}"}})  # fmt: skip
    url = f"{P}/{found['id']}"
    assert found["config"]["host"] == "smtppro.zoho.com"
    moved = ok(await pc.patch(url, headers=w["h"], json={"config": {"data_centre": "eu"}}))
    assert moved["config"]["host"] == "smtppro.zoho.eu"
    free = ok(await pc.patch(url, headers=w["h"], json={"config": {"account": "personal"}}))
    assert free["config"]["host"] == "smtp.zoho.eu"
    # A typed name stays through other changes, until it is cleared.
    typed = ok(await pc.patch(url, headers=w["h"],
                              json={"config": {"host": "smtppro.zohocloud.ca"}}))  # fmt: skip
    assert typed["config"]["host"] == "smtppro.zohocloud.ca"
    port = ok(await pc.patch(url, headers=w["h"], json={"config": {"port": 587}}))
    assert (port["config"]["host"], port["config"]["port"]) == ("smtppro.zohocloud.ca", 587)
    cleared = ok(await pc.patch(url, headers=w["h"], json={"config": {"host": ""}}))
    assert cleared["config"]["host"] == "smtp.zoho.eu"


async def test_a_reply_the_provider_dropped_is_not_left_looking_sent(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    dropped = [{"event": "dropped", "email": "priya@example.com", "timestamp": int(time.time()),
                "sg_event_id": uuid4().hex, "reason": "Bounced Address",
                "sg_message_id": f"{row['provider_message_id']}.filter0001.1.2.0"}]  # fmt: skip
    body = json.dumps(dropped).encode()
    url = f"/api/v1/inbound/providers/{found['id']}/events"
    assert ok(await pc.post(url, content=body, headers=sg_headers(body)))["events"] == 1
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["bounced_address"] == "priya@example.com"


async def test_a_provider_turned_off_still_receives(pc: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    ok(await pc.patch(f"{P}/{found['id']}", headers=w["h"], json={"enabled": False}))
    to = f"support@{w['domain']}"
    body, kind = parse_form(raw_email(to=to, subject="Still here?"), to)
    r = await pc.post(f"/api/v1/inbound/providers/{found['id']}/mime", content=body,
                      headers={"Content-Type": kind, **sg_headers(body)})  # fmt: skip
    assert ok(r)["outcome"] == "created"
    assert await subjects(pc, w) == ["Still here?"]


async def test_an_email_too_large_is_answered_and_noted_not_retried(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    to = f"support@{w['domain']}"
    big = raw_email(to=to, subject="Huge", body="x" * 10_100_000)
    body, kind = parse_form(big, to)
    r = await pc.post(f"/api/v1/inbound/providers/{found['id']}/mime", content=body,
                      headers={"Content-Type": kind, **sg_headers(body)})  # fmt: skip
    assert ok(r)["outcome"] == "too_large"
    assert await subjects(pc, w) == []
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        detail = (await s.execute(text(
            "SELECT detail FROM hd_audit WHERE action = 'provider_email_too_large'"
        ))).scalar_one()  # fmt: skip
    assert detail["limit"] == 10_000_000 and detail["bytes"] > 10_000_000


# Postmark (phase 5)

PM_TOKEN = "1a2b3c4d-1a2b-1a2b-1a2b-1a2b3c4d5e6f"
PM_PASSWORD = "postmark-hook-pw-1"


def pm_auth(password: str = PM_PASSWORD) -> dict[str, str]:
    value = base64.b64encode(f"postmark:{password}".encode()).decode()
    return {"Authorization": f"Basic {value}"}


async def postmark(c: AsyncClient, w: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return await make(c, w, {
        "kind": "postmark", "name": "Postmark", "config": {}, "secret": PM_TOKEN,
        "inbound_mode": "webhook", "inbound_secret": PM_PASSWORD, **extra,
    })  # fmt: skip


async def test_postmark_settings_are_checked(pc: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await postmark(pc, w)
    assert found["config"]["message_stream"] == "outbound"
    assert found["webhook_url"].endswith("/mime") and found["events_url"].endswith("/events")
    for change, says in [({"secret": "not-a-server-token"}, "Server API token"),
                         ({"inbound_secret": "short"}, "at least 16"),
                         ({"inbound_secret": None}, "webhook password")]:  # fmt: skip
        body = {
            "kind": "postmark",
            "name": "P",
            "config": {},
            "secret": PM_TOKEN,
            "inbound_mode": "webhook",
            "inbound_secret": PM_PASSWORD,
            **change,
        }
        r = await pc.post(P, headers=w["h"], json=body)
        assert r.status_code == 422 and says in r.json()["error"]["message"], r.text


async def test_postmark_email_in_needs_its_password(pc: AsyncClient, app_sessionmaker: Sm) -> None:
    w, other = await desk(pc, app_sessionmaker), await desk(pc, app_sessionmaker)
    found = await postmark(pc, w)
    url = f"/api/v1/inbound/providers/{found['id']}/mime"
    to = f"support@{w['domain']}"
    posted = {"RawEmail": raw_email(to=to, subject="Lost parcel").decode(),
              "OriginalRecipient": to, "ToFull": [{"Email": to}]}  # fmt: skip
    assert ok(await pc.post(url, json=posted, headers=pm_auth()))["outcome"] == "created"
    # A wrong password: 401, so Postmark keeps retrying (403 would make it give up).
    assert (await pc.post(url, json=posted, headers=pm_auth("wrong-password-xx"))).status_code \
        == 401  # fmt: skip
    assert (await pc.post(url, json=posted)).status_code == 401
    theirs = f"support@{other['domain']}"
    ok(await pc.post(url, json={"RawEmail": raw_email(to=theirs, subject="No").decode(),
                                "OriginalRecipient": theirs}, headers=pm_auth()))  # fmt: skip
    assert await subjects(pc, other) == []
    # Raw content not turned on: answered, and the Admin told.
    r = await pc.post(url, json={"TextBody": "hi", "OriginalRecipient": to}, headers=pm_auth())
    assert ok(r)["outcome"] == "not_raw"
    assert await subjects(pc, w) == ["Lost parcel"]


async def test_a_postmark_bounce_finds_the_reply_by_our_message_id(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await postmark(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    bounce = {"RecordType": "Bounce", "ID": 4323372036854775807, "Type": "HardBounce",
              "Email": "priya@example.com", "BouncedAt": "2026-12-03T10:00:00Z",
              "MessageID": str(uuid4()), "Description": "The server was unable to deliver",
              "Metadata": {"cedesk-message-id": row["header_message_id"]}}  # fmt: skip
    url = f"/api/v1/inbound/providers/{found['id']}/events"
    assert ok(await pc.post(url, json=bounce, headers=pm_auth()))["events"] == 1
    assert ok(await pc.post(url, json=bounce, headers=pm_auth()))["events"] == 0
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["bounced_address"] == "priya@example.com"
    assert (await pc.post(url, json=bounce)).status_code == 401


async def test_a_very_long_provider_id_never_makes_it_send_twice(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    from cedesk.mail import OutgoingEmail, SendReceipt

    class LongIds(FakeProvider):
        async def send(self, email: OutgoingEmail) -> SendReceipt | None:
            self.sent.append(email)
            return SendReceipt("x" * 400, tuple(f"<{i}-{'y' * 1200}@z>" for i in range(6)))

    w = await desk(pc, app_sessionmaker)
    await mailgun(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    fake = LongIds()
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, fake))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["status"] == "sent" and len(fake.sent) == 1
    assert len(row["provider_message_id"]) == 250 and len(row["delivered_message_ids"]) == 4
