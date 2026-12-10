"""Email providers (email provider plan, phases 1 and 2) through the real API with RLS on:
Admins add, change, test and delete a workspace's own provider; secrets never come back;
replies are queued for the provider their address sends through; the worker sends them
through that provider only (never another sender, even when it fails); the id the
provider gave a reply threads the customer's answer; SES email in and delivery events come
in through a checked SNS message and stay in the provider's own workspace.

The providers here are fakes (no network). They prove CeDesk's side; they are not proof
that Amazon SES or a real SMTP server accept the email: that is the provider contract
test's job (tests/providers, run by hand with real accounts)."""

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, ClassVar
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from cedesk.crypto import Sealer
from cedesk.db import workspace_session
from cedesk.email_providers import sns
from cedesk.email_providers.base import Opened, TestResult
from cedesk.email_providers.imap import Cursor, Fetched
from cedesk.helpdesk.service import email_providers as service
from cedesk.helpdesk.service.email import send_due
from cedesk.mail import OutgoingEmail, SendError, SendReceipt
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, bearer, new_workspace, ok, sign_in
from tests.db.test_email_in import email as raw_email
from tests.db.test_email_out import FakeMailer, email_ticket, make_due, queued, reply, ticket

pytestmark = pytest.mark.db

P = "/api/v1/email-providers"
A = "/api/v1/email-addresses"
SETTINGS = Settings(sign_in_limit=100_000, email_providers_enabled=True, api_url="https://api.test")
SEALER = Sealer(SETTINGS.secret_key.get_secret_value())
OPTIONS = service.Options()
TOPIC = "arn:aws:sns:ap-south-1:123456789012:cedesk-in"
EVENTS = "arn:aws:sns:ap-south-1:123456789012:cedesk-events"
SMTP = {"kind": "smtp", "name": "Our Gmail",
        "config": {"host": "smtp.gmail.com", "port": 465, "username": "help@acme.test"},
        "secret": "abcd efgh ijkl mnop"}  # fmt: skip


class FakeVerifier(sns.Verifier):
    """Believes any message from a listed topic (the real check: tests/unit)."""

    def __init__(self) -> None:
        super().__init__(self._no_fetch)

    @staticmethod
    async def _no_fetch(url: str) -> bytes:
        raise AssertionError("no certificate is fetched in these tests")

    async def verify(self, message: Mapping[str, Any], *, topics: set[str]) -> None:
        if message.get("TopicArn") not in topics:
            raise sns.Rejected("unknown topic")


class FakeSes:
    """An SES provider's S3 fetch: the email the receipt rule stored."""

    stored: ClassVar[dict[str, bytes]] = {}

    def __init__(self, opened: Opened) -> None:
        self.opened = opened

    async def fetch(self, bucket: str, key: str, max_bytes: int) -> bytes | None:
        return self.stored.get(key)


class FakeProvider:
    """Sends for one provider: records, or fails as told; answers like SES (its own id)."""

    def __init__(self, fail: SendError | None = None) -> None:
        self.fail = fail
        self.sent: list[OutgoingEmail] = []

    async def send(self, email: OutgoingEmail) -> SendReceipt | None:
        if self.fail is not None:
            raise self.fail
        self.sent.append(email)
        n = len(self.sent)
        return SendReceipt(f"ses-{n}-{uuid4()}", (f"<ses-{n}@email.amazonses.com>",))


@pytest.fixture
async def pc(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    app.state.email_provider_inbound = service.Inbound(
        sealer=SEALER, verifier=FakeVerifier(), get=_no_get, store=None, file_max_bytes=0,
        max_email_bytes=10_000_000, ses_factory=FakeSes,  # type: ignore[arg-type]
    )  # fmt: skip
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _no_get(url: str) -> bytes:
    return b""


async def desk(c: AsyncClient, sm: Sm) -> dict[str, Any]:
    slug = await new_workspace(sm)
    token = await sign_in(c, slug, "admin@example.com")
    neha = await add(c, token, "neha@example.com", "agent", "Neha")
    h = bearer(token)
    domain = f"{slug}.test"
    support = ok(await c.post(A, headers=h, json={"address": f"support@{domain}",
                                                  "name": "Acme"}), 201)  # fmt: skip
    return {"h": h, "agent": bearer(await sign_in(c, slug, "neha@example.com")), "neha": neha,
            "ws": UUID(token.split(".")[0]), "domain": domain, "support": support}  # fmt: skip


async def provider(c: AsyncClient, w: dict[str, Any], **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = ok(await c.post(P, headers=w["h"], json={**SMTP, **extra}), 201)
    return result


async def ses(c: AsyncClient, w: dict[str, Any], **extra: Any) -> dict[str, Any]:
    body = {
        "kind": "ses",
        "name": "SES",
        "config": {"region": "ap-south-1", "auth": "keys", "access_key_id": "AKIAABCDEFGHIJKLMNOP"},
        "secret": "s" * 40,
        "inbound_mode": "webhook",
        "inbound_config": {"topic_arn": TOPIC, "events_topic_arn": EVENTS},
        **extra,
    }
    result: dict[str, Any] = ok(await c.post(P, headers=w["h"], json=body), 201)
    return result


def senders(sm: Sm, fake: FakeProvider) -> service.ProviderSenders:
    return service.ProviderSenders(sm, SEALER, OPTIONS, build=lambda o: fake)


# Admins: the providers


async def test_providers_answer_404_unless_the_server_turns_them_on(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    assert (await client.get(P, headers=w["h"])).status_code == 404
    assert (await client.post(P, headers=w["h"], json=SMTP)).status_code == 404


async def test_an_admin_adds_a_provider_and_its_secret_never_comes_back(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w, is_default=True)
    assert found["kind"] == "smtp" and found["is_default"] is True
    assert found["status"] == "unverified"
    assert found["secret_hint"] == "mnop"
    assert "secret" not in found and "abcd" not in json.dumps(found)
    assert found["config"] == {"host": "smtp.gmail.com", "port": 465, "security": "ssl",
                               "username": "help@acme.test"}  # fmt: skip
    assert ok(await pc.get(P, headers=w["h"]))[0]["id"] == found["id"]
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        row = (await s.execute(text("SELECT * FROM hd_email_provider"))).mappings().one()
        assert b"abcd efgh" not in bytes(row["secret_sealed"])
        log = (await s.execute(text(
            "SELECT action, detail::text AS d FROM hd_audit WHERE area = 'email' "
            "AND action LIKE 'provider%'"))).mappings().all()  # fmt: skip
    assert [r["action"] for r in log] == ["provider_added"]
    assert "abcd" not in log[0]["d"]
    # Agents can't see or change providers.
    assert (await pc.get(P, headers=w["agent"])).status_code == 403
    assert (await pc.post(P, headers=w["agent"], json=SMTP)).status_code == 403


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"config": {"host": "smtp.office365.com", "port": 587, "username": "a"}},
         "Microsoft 365"),
        ({"config": {"host": "10.0.0.5", "port": 587, "username": "a"}}, "server's name"),
        ({"config": {"host": "smtp.example.com", "port": 25, "username": "a"}}, "port"),
        ({"config": {"host": "smtp.example.com", "port": 587, "security": "none",
                     "username": "a"}}, "encrypted"),
        ({"secret": None}, "password"),
        ({"kind": "zeptomail"}, "not valid"),  # not a kind CeDesk offers
        ({"inbound_mode": "imap", "inbound_config": {"host": "imap.gmail.com"}}, "username"),
    ],
)  # fmt: skip
async def test_what_an_admin_enters_is_checked(
    pc: AsyncClient, app_sessionmaker: Sm, change: dict[str, Any], says: str
) -> None:
    w = await desk(pc, app_sessionmaker)
    r = await pc.post(P, headers=w["h"], json={**SMTP, **change})
    assert r.status_code == 422, r.text
    assert says in r.json()["error"]["message"]


async def test_ses_settings_are_checked_and_a_role_gets_its_own_external_id(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    base = {"kind": "ses", "name": "SES"}
    bad = [
        {"config": {"region": "mars-1", "auth": "role", "role_arn": "x"}},
        {"config": {"region": "ap-south-1", "auth": "role", "role_arn": "arn:aws:s3:::b"}},
        {"config": {"region": "ap-south-1", "auth": "keys", "access_key_id": "nope"}},
        {"config": {"region": "ap-south-1", "auth": "role",
                    "role_arn": "arn:aws:iam::123456789012:role/CeDesk"},
         "inbound_mode": "webhook"},  # no topic
    ]  # fmt: skip
    for body in bad:
        assert (await pc.post(P, headers=w["h"], json={**base, **body})).status_code == 422
    role = {"region": "ap-south-1", "auth": "role",
            "role_arn": "arn:aws:iam::123456789012:role/CeDesk"}  # fmt: skip
    one = ok(await pc.post(P, headers=w["h"], json={**base, "config": role}), 201)
    two = ok(await pc.post(P, headers=w["h"], json={**base, "config": role}), 201)
    assert one["config"]["external_id"].startswith("cedesk-")
    assert one["config"]["external_id"] != two["config"]["external_id"]
    assert one["secret_hint"] is None
    assert one["webhook_url"] == f"https://api.test/api/v1/inbound/providers/{one['id']}/sns"
    # A change keeps the external id (the customer's role trusts it).
    changed = ok(await pc.patch(f"{P}/{one['id']}", headers=w["h"],
                                json={"config": {"configuration_set": "cedesk"}}))  # fmt: skip
    assert changed["config"]["external_id"] == one["config"]["external_id"]


async def test_another_workspace_never_sees_a_provider(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, other = await desk(pc, app_sessionmaker), await desk(pc, app_sessionmaker)
    found = await provider(pc, w)
    assert ok(await pc.get(P, headers=other["h"])) == []
    assert (await pc.get(f"{P}/{found['id']}", headers=other["h"])).status_code == 404
    assert (await pc.delete(f"{P}/{found['id']}", headers=other["h"])).status_code == 404
    r = await pc.put(f"{A}/{other['support']['id']}/provider", headers=other["h"],
                     json={"provider_id": found["id"]})  # fmt: skip
    assert r.status_code == 404


async def test_a_new_secret_or_connection_makes_it_unverified_again(
    pc: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w)

    async def works(o: Opened, domains: tuple[str, ...], options: service.Options) -> TestResult:
        assert o.secret == "abcd efgh ijkl mnop"  # opened only for the test
        return TestResult(ok=True)

    monkeypatch.setattr(service, "_test", works)
    tested = ok(await pc.post(f"{P}/{found['id']}/test", headers=w["h"]))
    assert tested["ok"] is True and tested["provider"]["status"] == "active"
    # Too soon for another test.
    assert (await pc.post(f"{P}/{found['id']}/test", headers=w["h"])).status_code == 409
    renamed = ok(await pc.patch(f"{P}/{found['id']}", headers=w["h"], json={"name": "Gmail"}))
    assert renamed["status"] == "active"
    rekeyed = ok(await pc.patch(f"{P}/{found['id']}", headers=w["h"],
                                json={"secret": "zzzz yyyy xxxx wwww"}))  # fmt: skip
    assert rekeyed["status"] == "unverified" and rekeyed["secret_hint"] == "wwww"


async def test_a_failed_test_says_what_to_do(
    pc: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w)

    async def refused(o: Opened, d: tuple[str, ...], options: service.Options) -> TestResult:
        return TestResult(ok=False, code=service.ErrorCode.auth_failed)

    monkeypatch.setattr(service, "_test", refused)
    tested = ok(await pc.post(f"{P}/{found['id']}/test", headers=w["h"]))
    assert tested["ok"] is False and tested["code"] == "auth_failed"
    assert "refused the sign-in" in tested["message"]
    assert tested["provider"]["status"] == "error"


# Routing


async def test_replies_go_through_the_default_provider_or_the_address_own(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Before any provider.")
    first = await provider(pc, w, is_default=True)
    await reply(pc, w["h"], t["id"], "Through the default.")
    second = await provider(pc, w, name="Billing SMTP")
    r = await pc.put(f"{A}/{w['support']['id']}/provider", headers=w["h"],
                     json={"provider_id": second["id"]})  # fmt: skip
    assert r.status_code == 204
    await reply(pc, w["h"], t["id"], "Through its own.")
    rows = await queued(app_sessionmaker, w["ws"])
    assert [(r["via"], r["provider_id"]) for r in rows] == [
        ("smtp", None), ("provider", UUID(first["id"])), ("provider", UUID(second["id"])),
    ]  # fmt: skip
    address = ok(await pc.get(A, headers=w["h"]))[0]
    assert address["sends_through"] == "provider"
    assert address["effective_provider_id"] == second["id"]


async def test_a_campaign_cant_use_a_provider_address(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    await provider(pc, w, is_default=True)
    from cedesk.helpdesk.service import campaigns

    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        found = await campaigns._problems(
            s,
            {"from_address_id": UUID(w["support"]["id"])},
            None,  # type: ignore[arg-type]
        )
    assert found == [campaigns.PROVIDER_ADDRESS]


# The worker


async def test_the_worker_sends_through_the_provider_only(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Your replacement is on its way.")
    server, fake = FakeMailer(w["domain"]), FakeProvider()
    result = await send_due(app_sessionmaker, server, providers=senders(app_sessionmaker, fake))
    assert result.sent >= 1
    assert server.sent == []  # never the server's own sender
    ours = [e for e in fake.sent if e.from_address.endswith("@" + w["domain"])]
    assert [e.subject for e in ours] == [f"Re: Damaged T-shirt [T-{t['number']}]"]
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["status"] == "sent" and row["provider_message_id"].startswith("ses-")
    n = row["provider_message_id"].split("-")[1]
    assert row["delivered_message_ids"] == [f"<ses-{n}@email.amazonses.com>"]
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        stored = (
            await s.execute(
                text("SELECT email->'delivered_ids' FROM hd_message WHERE id = :id"),
                {"id": row["message_id"]},
            )
        ).scalar_one()
    assert stored == [f"<ses-{n}@email.amazonses.com>"]
    assert ok(await pc.get(f"{P}/{found['id']}", headers=w["h"]))["last_sent_at"] is not None


async def test_when_the_provider_fails_nothing_else_sends_it(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    server = FakeMailer(w["domain"])
    refused = FakeProvider(SendError("auth_failed", permanent=True, code="auth_failed"))
    await send_due(app_sessionmaker, server, providers=senders(app_sessionmaker, refused))
    assert server.sent == []
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["status"] == "failed" and row["error_code"] == "auth_failed"
    assert "refused the sign-in" in row["last_error"]
    lines = [m["body"] for m in (await ticket(pc, w["h"], t["id"]))["messages"]
             if m["kind"] == "system" and "could not be sent" in m["body"]]  # fmt: skip
    assert len(lines) == 1 and "refused the sign-in" in lines[0]
    shown = ok(await pc.get(f"{P}/{found['id']}", headers=w["h"]))
    assert shown["status"] == "error" and shown["status_code"] == "auth_failed"


async def test_a_slow_down_waits_at_least_as_long_as_the_provider_asked(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    slow = FakeProvider(SendError("rate_limited", code="rate_limited", retry_after=3000))
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, slow))  # fmt: skip
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        wait = (await s.execute(text(
            "SELECT extract(epoch FROM next_attempt_at - now()) FROM hd_email_out"
        ))).scalar_one()  # fmt: skip
    assert 2900 < float(wait) <= 3000
    # Only the Admin can fix some failures; a slow-down isn't one of them.
    assert ok(await pc.get(f"{P}/{found['id']}", headers=w["h"]))["status"] == "unverified"


async def test_with_providers_off_it_fails_at_once_and_a_provider_off_makes_it_wait(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    server, fake = FakeMailer(w["domain"]), FakeProvider()
    await send_due(app_sessionmaker, server)  # the worker has providers off
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["status"] == "failed" and row["error_code"] == "providers_off"
    assert "turned off on this server" in row["last_error"]
    # Sent again from Failed emails: still only through the provider.
    assert (await pc.post(f"/api/v1/email/{row['id']}/retry", headers=w["h"])).status_code == 204
    ok(await pc.patch(f"{P}/{found['id']}", headers=w["h"], json={"name": "Renamed"}))
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_email_provider SET enabled = false"))
    await make_due(app_sessionmaker, w["ws"])
    await send_due(app_sessionmaker, server, providers=senders(app_sessionmaker, fake))
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["status"] == "pending" and row["error_code"] == "provider_disabled"
    assert server.sent == [] and fake.sent == []


async def test_leaving_the_default_needs_a_yes_never_a_silent_switch(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w, is_default=True)
    url = f"{P}/{found['id']}"
    for change in ({"enabled": False}, {"is_default": False}):
        r = await pc.patch(url, headers=w["h"], json=change)
        assert r.status_code == 409 and "server's own sender" in r.json()["error"]["message"]
    r = await pc.delete(url, headers=w["h"])
    assert r.status_code == 409 and "move_to_server" in r.json()["error"]["message"]
    off = ok(await pc.patch(url, headers=w["h"], json={"enabled": False, "move_to_server": True}))
    assert off["enabled"] is False and off["is_default"] is False
    address = ok(await pc.get(A, headers=w["h"]))[0]
    assert address["sends_through"] == "server"
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        detail = (await s.execute(text(
            "SELECT detail FROM hd_audit WHERE action = 'provider_changed' ORDER BY seq DESC "
            "LIMIT 1"))).scalar_one()  # fmt: skip
    assert detail["addresses_to_server_sender"] == 1
    # Another provider as the default: an explicit choice, no yes needed.
    other = await provider(pc, w, name="Second", is_default=True)
    second = await provider(pc, w, name="Third")
    ok(await pc.patch(f"{P}/{second['id']}", headers=w["h"], json={"is_default": True}))
    assert ok(await pc.get(f"{P}/{other['id']}", headers=w["h"]))["is_default"] is False
    r = await pc.delete(f"{P}/{second['id']}", headers=w["h"], params={"move_to_server": True})
    assert r.status_code == 204


async def test_a_microsoft_address_and_a_provider_dont_mix(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w)
    address_id = w["support"]["id"]
    r = await pc.put(f"{A}/{address_id}/provider", headers=w["h"],
                     json={"provider_id": found["id"]})  # fmt: skip
    assert r.status_code == 204
    from cedesk.helpdesk.service import email_microsoft
    from cedesk.helpdesk.service.errors import Conflict

    with pytest.raises(Conflict, match="email provider"):
        await email_microsoft.connect(app_sessionmaker, await _caller(app_sessionmaker, w),
                                      UUID(address_id), settings=_ms_settings(),
                                      microsoft=object())  # type: ignore[arg-type]  # fmt: skip
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text(
            "INSERT INTO hd_email_connection (workspace_id, address_id, provider, tenant_id, "
            "mailbox, status, connected_since) VALUES (:ws, :a, 'microsoft', 't', :m, "
            "'connected', now())"), {"ws": w["ws"], "a": address_id,
                                     "m": f"support@{w['domain']}"})  # fmt: skip
    r = await pc.put(f"{A}/{address_id}/provider", headers=w["h"],
                     json={"provider_id": found["id"]})  # fmt: skip
    assert r.status_code == 409 and "Microsoft 365" in r.json()["error"]["message"]
    shown = ok(await pc.get(A, headers=w["h"]))[0]
    assert shown["sends_through"] == "microsoft" and shown["effective_provider_id"] is None


async def _caller(sm: Sm, w: dict[str, Any]) -> Any:
    from cedesk.helpdesk.service import auth

    return await auth.resolve(sm, w["h"]["Authorization"].split()[1], "")


def _ms_settings() -> Settings:
    from pydantic import SecretStr

    from cedesk.settings import MailBackend

    return Settings(microsoft_client_id="app", microsoft_client_secret=SecretStr("shh"),
                    api_url="https://api.test", app_url="https://app.test",
                    mail_backend=MailBackend.smtp, smtp_host="localhost",
                    mail_from_address="noreply@cedesk.test")  # fmt: skip


async def test_a_sending_campaign_pauses_when_its_address_takes_a_provider(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    from cedesk.helpdesk.service import campaigns
    from tests.db.test_campaigns import CONFIG, K, camp_desk, draft
    from tests.db.test_campaigns import FakeMailer as CampaignMailer

    w = await camp_desk(pc, app_sessionmaker)
    c = await draft(pc, w)
    started = ok(await pc.post(f"{K}/{c['id']}/send", headers=w["h"], json={"confirm": True}))
    assert started["state"] == "sending"
    await provider(pc, w, is_default=True)
    mailer = CampaignMailer(w["domain"])
    await campaigns.run_due(app_sessionmaker, mailer, CONFIG)
    assert mailer.sent == []
    assert ok(await pc.get(f"{K}/{c['id']}", headers=w["h"]))["state"] == "paused"
    r = await pc.post(f"{K}/{c['id']}/resume", headers=w["h"])
    assert r.status_code == 409 and "email provider" in r.json()["error"]["message"]


async def test_a_bounce_naming_only_the_provider_id_finds_the_reply(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    from cedesk.helpdesk.domain import bounces
    from cedesk.helpdesk.service import reply_bounces

    w = await desk(pc, app_sessionmaker)
    await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    report = bounces.Report(kind=bounces.Kind.hard, recipients=("priya@example.com",),
                            message_ids=tuple(row["delivered_message_ids"]))  # fmt: skip
    assert await reply_bounces.handle(app_sessionmaker, w["ws"], report) is True
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["bounced_address"] == "priya@example.com"


async def test_the_answer_to_the_id_the_provider_gave_joins_the_ticket(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    await provider(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Can you send a photo?")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    from cedesk.helpdesk.service.email_in import receive

    [row] = await queued(app_sessionmaker, w["ws"])
    [delivered] = row["delivered_message_ids"]
    assert delivered != row["header_message_id"]
    answer = raw_email(to=f"support@{w['domain']}", subject="Re: Damaged T-shirt",
                       body="Here it is.", in_reply_to=delivered)  # fmt: skip
    got = await receive(app_sessionmaker, answer)
    assert got.outcome.value == "added" and str(got.ticket_id) == t["id"]


async def test_a_provider_in_use_cant_be_deleted(pc: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await provider(pc, w)
    r = await pc.put(f"{A}/{w['support']['id']}/provider", headers=w["h"],
                     json={"provider_id": found["id"]})  # fmt: skip
    assert r.status_code == 204
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    r = await pc.delete(f"{P}/{found['id']}", headers=w["h"])
    assert r.status_code == 409 and "addresses" in r.json()["error"]["message"]
    r = await pc.put(f"{A}/{w['support']['id']}/provider", headers=w["h"],
                     json={"provider_id": None})  # fmt: skip
    assert r.status_code == 204
    r = await pc.delete(f"{P}/{found['id']}", headers=w["h"])
    assert r.status_code == 409 and "waiting" in r.json()["error"]["message"]
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_email_out SET status = 'sent'"))
    assert (await pc.delete(f"{P}/{found['id']}", headers=w["h"])).status_code == 204
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["via"] == "provider" and row["provider_id"] is None
    async with app_sessionmaker() as s:
        gone = await s.execute(text("SELECT 1 FROM email_provider_directory WHERE "
                                    "provider_id = :p"), {"p": found["id"]})  # fmt: skip
        assert gone.first() is None


# Amazon SES email in and delivery events (SNS)


def notification(topic: str, message: Mapping[str, Any]) -> dict[str, Any]:
    return {"Type": "Notification", "MessageId": str(uuid4()), "TopicArn": topic,
            "Message": json.dumps(message), "Timestamp": "2026-12-03T10:00:00.000Z",
            "SignatureVersion": "2", "Signature": "x",
            "SigningCertURL": "https://sns.ap-south-1.amazonaws.com/x.pem"}  # fmt: skip


def received(key: str, to: str) -> dict[str, Any]:
    return {
        "notificationType": "Received",
        "mail": {"destination": [to]},
        "receipt": {
            "recipients": [to],
            "virusVerdict": {"status": "PASS"},
            "action": {"type": "S3", "bucketName": "mail", "objectKey": key},
        },
    }


async def test_ses_email_in_becomes_a_ticket_in_the_provider_workspace_only(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, other = await desk(pc, app_sessionmaker), await desk(pc, app_sessionmaker)
    found = await ses(pc, w)
    url = f"/api/v1/inbound/providers/{found['id']}/sns"
    key = str(uuid4())
    FakeSes.stored[key] = raw_email(to=f"support@{w['domain']}", subject="Where is my order?")
    r = await pc.post(url, content=json.dumps(notification(TOPIC, received(key, "x"))))
    assert ok(r)["outcome"] == "email"
    tickets = ok(await pc.get("/api/v1/tickets", headers=w["h"]))
    assert [x["subject"] for x in tickets["tickets"]] == ["Where is my order?"]
    # Through this workspace's provider, an email to another workspace lands nowhere.
    key = str(uuid4())
    FakeSes.stored[key] = raw_email(to=f"support@{other['domain']}", subject="Not yours")
    r = await pc.post(url, content=json.dumps(notification(TOPIC, received(key, "x"))))
    assert ok(r)["outcome"] == "email"
    assert ok(await pc.get("/api/v1/tickets", headers=other["h"]))["tickets"] == []
    assert ok(await pc.get(f"{P}/{found['id']}", headers=w["h"]))["last_received_at"]


async def test_sns_from_an_unknown_topic_or_provider_is_refused(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await ses(pc, w)
    wrong = notification("arn:aws:sns:ap-south-1:999999999999:theirs", received("k", "x"))
    r = await pc.post(f"/api/v1/inbound/providers/{found['id']}/sns", content=json.dumps(wrong))
    assert r.status_code == 403
    r = await pc.post(f"/api/v1/inbound/providers/{uuid4()}/sns",
                      content=json.dumps(notification(TOPIC, received("k", "x"))))  # fmt: skip
    assert r.status_code == 404
    r = await pc.post(f"/api/v1/inbound/providers/{found['id']}/sns", content=b"not json")
    assert r.status_code == 403


async def test_a_hard_bounce_event_reaches_the_ticket_once(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(pc, app_sessionmaker)
    found = await ses(pc, w, is_default=True)
    t = await email_ticket(pc, w)
    await reply(pc, w["h"], t["id"], "Hello")
    await send_due(app_sessionmaker, FakeMailer(w["domain"]),
                   providers=senders(app_sessionmaker, FakeProvider()))  # fmt: skip
    [row] = await queued(app_sessionmaker, w["ws"])
    event = {
        "eventType": "Bounce",
        "mail": {"messageId": row["provider_message_id"]},
        "bounce": {
            "bounceType": "Permanent",
            "timestamp": "2026-12-03T10:00:00Z",
            "bouncedRecipients": [
                {
                    "emailAddress": "priya@example.com",
                    "status": "5.1.1",
                    "diagnosticCode": "smtp; 550 no such user",
                }
            ],
        },
    }
    message = notification(EVENTS, event)
    url = f"/api/v1/inbound/providers/{found['id']}/sns"
    assert ok(await pc.post(url, content=json.dumps(message)))["outcome"] == "events"
    assert ok(await pc.post(url, content=json.dumps(message)))["outcome"] == "events"
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        events = (await s.execute(text("SELECT kind, recipient_hash, email_out_id "
                                       "FROM hd_email_event"))).mappings().all()  # fmt: skip
    assert len(events) == 1 and events[0]["kind"] == "bounced"
    assert events[0]["email_out_id"] == row["id"]
    assert "priya" not in str(events[0]["recipient_hash"])
    bodies = [m["body"] for m in (await ticket(pc, w["h"], t["id"]))["messages"]]
    assert sum("didn't reach priya@example.com" in b or "bounced" in b.lower()
               for b in bodies) == 1  # fmt: skip


# IMAP


class FakeMailbox:
    def __init__(self, emails: list[tuple[int, bytes]]) -> None:
        self.emails = emails
        self.cursors: list[Cursor | None] = []

    async def fetch(self, cursor: Cursor | None, max_bytes: int) -> Fetched:
        self.cursors.append(cursor)
        if cursor is None:
            return Fetched(Cursor(7, 100))
        new = [(u, r) for u, r in self.emails if u > cursor.last_uid]
        return Fetched(Cursor(7, new[-1][0] if new else cursor.last_uid), new)


async def test_an_imap_mailbox_is_read_from_where_it_was_connected(
    pc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, other = await desk(pc, app_sessionmaker), await desk(pc, app_sessionmaker)
    found = await provider(pc, w, inbound_mode="imap", inbound_secret="imap-password-1",
                           inbound_config={"host": "imap.gmail.com",
                                           "username": "help@acme.test"})  # fmt: skip
    assert found["inbound_secret_hint"] == "rd-1"
    box = FakeMailbox(
        [
            (101, raw_email(to=f"support@{w['domain']}", subject="New one")),
            (102, raw_email(to=f"support@{other['domain']}", subject="Not ours")),
        ]
    )

    async def poll() -> service.PollResult:
        async with workspace_session(app_sessionmaker, w["ws"]) as s:
            await s.execute(text("UPDATE hd_email_provider SET next_poll_at = now()"))
        return await service.poll_mailboxes(
            app_sessionmaker,
            SEALER,
            OPTIONS,
            every_seconds=60,
            max_bytes=10_000_000,
            reader=lambda o: box,
        )  # type: ignore[arg-type,return-value]

    await poll()  # first pass: learns where the mailbox is, reads nothing
    assert ok(await pc.get("/api/v1/tickets", headers=w["h"]))["tickets"] == []
    read = await poll()
    assert read.received == 2
    assert box.cursors == [None, Cursor(7, 100)]
    assert [t["subject"] for t in ok(await pc.get("/api/v1/tickets", headers=w["h"]))["tickets"]] \
        == ["New one"]  # fmt: skip
    assert ok(await pc.get("/api/v1/tickets", headers=other["h"]))["tickets"] == []
    await poll()
    assert box.cursors[-1] == Cursor(7, 102)
