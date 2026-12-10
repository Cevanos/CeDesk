"""Email providers, hardening (email provider plan, phase 7), through the real API with RLS
on: an Admin sends a provider's failed emails again (or through the provider their address
uses now); a provider that says "too many" is not tried again at once; a refused From
address leaves the provider's status alone; refused webhooks have a budget, checked before
any body is read; old delivery events are pruned; nothing a webhook posts is logged."""

import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.email_providers import ErrorCode
from cedesk.helpdesk.service import email_providers as service
from cedesk.helpdesk.service.email import send_due
from cedesk.mail import OutgoingEmail, SendError, SendReceipt
from cedesk.main import create_app
from tests.db.helpers import Sm, ok
from tests.db.test_email_in import email as raw_email
from tests.db.test_email_out import FakeMailer, email_ticket, queued, reply
from tests.db.test_email_providers import (
    SEALER,
    SETTINGS,
    FakeProvider,
    FakeSes,
    FakeVerifier,
    P,
    desk,
    provider,
    senders,
)
from tests.db.test_email_providers_zoho_sendgrid_mailgun import (
    PUBLIC,
    parse_form,
    sendgrid,
    sg_headers,
    subjects,
)

pytestmark = pytest.mark.db
RETRY = "/api/v1/email/failed/retry"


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


async def two_failed(pc: AsyncClient, sm: Sm, w: dict[str, Any], code: ErrorCode) -> str:
    """A default provider and two replies it failed to send (permanently)."""
    found = await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "One")
    await reply(pc, w["h"], t["id"], "Two")
    fail = FakeProvider(SendError(code.value, permanent=True, code=code))
    await send_due(sm, FakeMailer(w["domain"]), providers=senders(sm, fail))
    assert [r["status"] for r in await queued(sm, w["ws"])] == ["failed", "failed"]
    return str(found["id"])


async def test_an_admin_sends_a_providers_failed_emails_again(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    pid = await two_failed(pc, app_sessionmaker, w, ErrorCode.auth_failed)
    listed = ok(await pc.get("/api/v1/email/failed", headers=w["h"]))["emails"]
    assert {(e["via"], e["provider_id"], e["error_code"]) for e in listed} \
        == {("provider", pid, "auth_failed")}  # fmt: skip
    assert (await pc.post(RETRY, headers=w["agent"], json={"provider_id": pid})).status_code \
        == 403  # fmt: skip
    done = ok(await pc.post(RETRY, headers=w["h"], json={"provider_id": pid}))
    assert done == {"count": 2, "rerouted": 0, "more": False}
    rows = await queued(app_sessionmaker, w["ws"])
    assert {(r["status"], r["attempts"], r["error_code"]) for r in rows} == {("pending", 0, None)}
    assert ok(await pc.post(RETRY, headers=w["h"], json={"provider_id": pid}))["count"] == 0
    # Fixed: they go.
    fake = FakeProvider()
    await send_due(
        app_sessionmaker, FakeMailer(w["domain"]), providers=senders(app_sessionmaker, fake)
    )
    assert [e.from_address for e in fake.sent].count(f"support@{w['domain']}") == 2
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        found = await s.execute(
            text("SELECT detail FROM hd_audit WHERE action = 'email_provider_failed_retried'")
        )
        detail = found.scalar_one()
    assert detail == {"count": 2, "rerouted": 0}


async def test_failed_emails_can_go_through_the_provider_their_address_uses_now(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    old = await two_failed(pc, app_sessionmaker, w, ErrorCode.account_paused)
    new = ok(await pc.post(P, headers=w["h"], json={
        "kind": "smtp", "name": "New", "is_default": True, "secret": "abcd efgh ijkl mnop",
        "config": {"host": "smtp.gmail.com", "port": 465, "username": "help@acme.test"},
    }), 201)  # fmt: skip
    done = ok(await pc.post(RETRY, headers=w["h"], json={"provider_id": old, "reroute": True}))
    assert done == {"count": 2, "rerouted": 2, "more": False}
    rows = await queued(app_sessionmaker, w["ws"])
    assert {(r["status"], str(r["provider_id"])) for r in rows} == {("pending", new["id"])}


async def test_a_provider_that_says_too_many_is_not_tried_again_at_once(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    class Busy(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.calls: list[str] = []

        async def send(self, email: OutgoingEmail) -> SendReceipt | None:
            self.calls.append(email.from_address)
            raise SendError("rate_limited", code=ErrorCode.rate_limited, retry_after=120)

    w = await desk(pc, app_sessionmaker)
    await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    for text_ in ["One", "Two", "Three"]:
        await reply(pc, w["h"], t["id"], text_)
    busy = Busy()
    result = await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                            providers=senders(app_sessionmaker, busy))  # fmt: skip
    # One tried; the other two waited without being sent (other tests' emails may be due
    # too, through their own providers).
    assert busy.calls.count(f"support@{w['domain']}") == 1
    assert result.by_provider.get("rate_limited", 0) >= 3
    rows = await queued(app_sessionmaker, w["ws"])
    assert {(r["status"], r["error_code"]) for r in rows} == {("pending", "rate_limited")}
    soonest = min(r["next_attempt_at"] for r in rows)
    assert soonest > datetime.now(UTC) + timedelta(seconds=100)


async def test_a_refused_from_address_leaves_the_providers_status_alone(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    pid = await two_failed(pc, app_sessionmaker, w, ErrorCode.sender_not_verified)
    shown = ok(await pc.get(f"{P}/{pid}", headers=w["h"]))
    assert shown["status"] == "unverified"  # as it was: the address is the problem
    rows = await queued(app_sessionmaker, w["ws"])
    assert {r["error_code"] for r in rows} == {"sender_not_verified"}
    w2 = await desk(pc, app_sessionmaker)
    pid2 = await two_failed(pc, app_sessionmaker, w2, ErrorCode.auth_failed)
    assert ok(await pc.get(f"{P}/{pid2}", headers=w2["h"]))["status"] == "error"


async def test_refused_webhooks_have_a_budget_checked_before_the_body_is_read(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    other = await sendgrid(pc, w, name="Other")
    url = f"/api/v1/inbound/providers/{found['id']}/events"
    body = b"[]"
    wrong = {**sg_headers(body), "X-Twilio-Email-Event-Webhook-Signature": "AAAA"}
    for _ in range(30):
        assert (await pc.post(url, content=body, headers=wrong)).status_code == 403
    # Now even a signed one waits (429, which SendGrid retries): nothing is read or kept.
    r = await pc.post(url, content=body, headers=sg_headers(body))
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    # Another provider from the same address is not held up.
    other_url = f"/api/v1/inbound/providers/{other['id']}/events"
    assert ok(await pc.post(other_url, content=body, headers=sg_headers(body)))["events"] == 0
    # Made-up ids: 404 without reading the body; then 429 for that address.
    for _ in range(30):
        r = await pc.post(f"/api/v1/inbound/providers/{uuid4()}/mime", content=b"x" * 100)
        assert r.status_code == 404
    assert (await pc.post(f"/api/v1/inbound/providers/{uuid4()}/sns", content=b"{}")).status_code \
        == 429  # fmt: skip


async def test_old_delivery_events_are_pruned(pc: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    events = [{"event": "delivered", "email": "p@example.com", "timestamp": 1764700000,
               "sg_event_id": uuid4().hex, "sg_message_id": "nothing.filter1"}]  # fmt: skip
    body = json.dumps(events).encode()
    url = f"/api/v1/inbound/providers/{found['id']}/events"
    assert ok(await pc.post(url, content=body, headers=sg_headers(body)))["events"] == 1
    await service.prune_events_everywhere(app_sessionmaker)  # recent: kept
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        assert (await s.execute(text("SELECT count(*) FROM hd_email_event"))).scalar_one() == 1
    later = datetime.now(UTC) + timedelta(days=91)
    assert await service.prune_events_everywhere(app_sessionmaker, now=later) >= 1
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        assert (await s.execute(text("SELECT count(*) FROM hd_email_event"))).scalar_one() == 0


async def test_nothing_a_webhook_posts_is_logged(
    pc: AsyncClient, app_sessionmaker: Sm, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    w = await desk(pc, app_sessionmaker)
    found = await sendgrid(pc, w)
    url = f"/api/v1/inbound/providers/{found['id']}/mime"
    to = f"support@{w['domain']}"
    for subject, size in [("Secret refund 4711", 0), ("Huge secret 4712", 10_100_000)]:
        body, kind = parse_form(raw_email(to=to, subject=subject, body="x" * size or "hi"), to)
        r = await pc.post(url, content=body, headers={"Content-Type": kind, **sg_headers(body)})
        assert r.status_code == 200
    assert await subjects(pc, w) == ["Secret refund 4711"]
    text_ = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for secret in ["Secret refund", "Huge secret", "priya@example.com", PUBLIC[:40], to]:
        assert secret not in text_
