"""A support address connected to Microsoft 365 (Microsoft 365 plan, step A) with RLS on.
Nothing connects an address yet, so the tests write the connection row directly: a reply
and the test email are queued `via=microsoft` from the address, the forwarding check is not
offered, and a normal address queues exactly as before."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import email as email_repo
from cedesk.helpdesk.service.email import send_due
from cedesk.helpdesk.service.email_in import receive
from cedesk.helpdesk.service.microsoft_mail import poll_microsoft
from cedesk.mail import OutgoingEmail
from cedesk.microsoft_client import GRAPH, HttpMicrosoft
from cedesk.settings import Settings
from cedesk.storage.local import LocalStore
from tests.db.helpers import Sm, ok
from tests.db.test_email_in import email
from tests.db.test_email_out import (
    A,
    FakeMailer,
    address,
    desk,
    email_ticket,
    queued,
    reply,
)

pytestmark = pytest.mark.db


async def connect(
    sm: Sm, ws: UUID, address_id: str, mailbox: str, status: str = "connected"
) -> None:
    async with workspace_session(sm, ws) as s:
        await s.execute(
            text(
                "INSERT INTO hd_email_connection (workspace_id, address_id, provider, "
                "tenant_id, mailbox, status, connected_since) VALUES (:ws, :a, 'microsoft', "
                ":tenant, :mailbox, :status, now())"
            ),
            {
                "ws": ws,
                "a": UUID(address_id),
                "mailbox": mailbox,
                "status": status,
                "tenant": f"tenant-{ws}",
            },
        )


async def test_a_normal_address_queues_by_smtp_without_reply_to(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w: dict[str, Any] = await desk(client, app_sessionmaker)
    await address(client, w, "support")
    t = await email_ticket(client, w)
    await reply(client, w["h"], t["id"], "Sorry about that.")
    [row] = await queued(app_sessionmaker, w["ws"])
    assert (row["via"], row["reply_to"]) == ("smtp", None)
    assert row["from_address"] == f"support@{w['domain']}"


@pytest.mark.parametrize("status", ["connected", "needs_reconnect"])
async def test_a_reply_from_a_microsoft_address_is_queued_via_microsoft(
    client: AsyncClient, app_sessionmaker: Sm, status: str
) -> None:
    w: dict[str, Any] = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"], status)
    t = await email_ticket(client, w)
    await reply(client, w["h"], t["id"], "Sorry about that.")
    [row] = await queued(app_sessionmaker, w["ws"])
    assert (row["via"], row["reply_to"]) == ("microsoft", None)
    assert row["from_address"] == support["address"]


async def test_the_test_email_from_a_microsoft_address_goes_via_microsoft(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w: dict[str, Any] = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    ok(await client.post(f"{A}/{support['id']}/test", headers=w["h"]), 202)
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["via"] == "microsoft" and row["from_address"] == support["address"]


async def test_the_forwarding_check_is_not_offered_for_a_microsoft_address(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w: dict[str, Any] = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    r = await client.post(f"{A}/{support['id']}/forwarding-check", headers=w["h"])
    assert r.status_code == 409
    assert await queued(app_sessionmaker, w["ws"]) == []


async def test_a_microsoft_email_is_never_sent_by_the_smtp_mailer(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    """Without a Microsoft client, a Microsoft-routed email waits and is retried."""
    w: dict[str, Any] = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    t = await email_ticket(client, w)
    await reply(client, w["h"], t["id"], "Sorry about that.")
    mailer = FakeMailer(w["domain"])
    result = await send_due(app_sessionmaker, mailer)
    assert mailer.sent == [] and result.retrying >= 1
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["status"] == "pending" and "Microsoft" in row["last_error"]


async def test_microsoft_delivery_stores_the_provider_message_id(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    t = await email_ticket(client, w)
    await reply(client, w["h"], t["id"], "Sorry about that.")

    async def send(workspace: UUID, outgoing: OutgoingEmail) -> str:
        assert workspace == w["ws"] and outgoing.from_address == support["address"]
        return "<sent-by-graph@acme.in>"

    mailer = FakeMailer(w["domain"])
    result = await send_due(app_sessionmaker, mailer, microsoft_send=send)
    assert result.sent >= 1 and mailer.sent == []
    [row] = await queued(app_sessionmaker, w["ws"])
    assert (row["status"], row["header_message_id"]) == ("sent", "<sent-by-graph@acme.in>")
    got = await receive(
        app_sessionmaker,
        email(to=support["address"], in_reply_to=row["header_message_id"]),
        connected_mailbox=(w["ws"], support["address"]),
    )
    assert got.ticket_id == UUID(t["id"])


async def test_a_pass_gives_back_the_microsoft_emails_it_has_no_time_to_send(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    """With no time budget a pass sends one Microsoft email and gives the rest back untried:
    they are due again at once and the try they were claimed with is not counted."""
    w = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    t = await email_ticket(client, w)
    await reply(client, w["h"], t["id"], "First.")
    await reply(client, w["h"], t["id"], "Second.")
    calls: list[UUID] = []

    async def send(workspace: UUID, outgoing: OutgoingEmail) -> str:
        calls.append(workspace)
        return f"<sent-{len(calls)}@acme.in>"

    async with app_sessionmaker() as s, s.begin():
        limit = 3 * len(await auth_repo.all_workspace_ids(s))  # room for leftovers of other tests
    passes = 0
    start = 0
    while passes < limit and any(
        r["status"] != "sent" for r in await queued(app_sessionmaker, w["ws"])
    ):
        before = len(calls)
        result = await send_due(
            app_sessionmaker,
            FakeMailer(w["domain"]),
            microsoft_send=send,
            microsoft_budget=0,
            start=start,
        )
        start = result.next_start
        assert len(calls) - before == 1  # one Microsoft email per pass; the others wait
        passes += 1
    rows = await queued(app_sessionmaker, w["ws"])
    assert [r["status"] for r in rows] == ["sent", "sent"]
    assert [r["attempts"] for r in rows] == [1, 1]  # being given back used up no attempt
    assert passes >= 2


class ExplodingMailer(FakeMailer):
    """Fails in a way the sender does not expect (not a SendError) for this workspace's mail."""

    async def send(self, email: OutgoingEmail) -> None:
        if email.from_address.endswith("@" + self.domain):
            raise RuntimeError("boom")


async def test_emails_given_back_are_released_even_when_the_pass_stops_early(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    t = await email_ticket(client, w)
    for text_ in ("First.", "Second.", "Third."):
        await reply(client, w["h"], t["id"], text_)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        # The third goes by SMTP, where the mailer fails unexpectedly after the second was
        # given back for lack of Microsoft send time.
        await s.execute(
            text(
                "UPDATE hd_email_out SET via = 'smtp' WHERE id = "
                "(SELECT id FROM hd_email_out ORDER BY created_at DESC LIMIT 1)"
            )
        )
    real = email_repo.claim_due

    async def in_order(*args: Any, **kwargs: Any) -> Any:
        return sorted(await real(*args, **kwargs), key=lambda r: r["created_at"])

    monkeypatch.setattr(email_repo, "claim_due", in_order)

    async def send(workspace: UUID, outgoing: OutgoingEmail) -> str:
        return "<sent-by-graph@acme.in>"

    async with app_sessionmaker() as s, s.begin():
        order = sorted(await auth_repo.all_workspace_ids(s))
    await send_due(
        app_sessionmaker,
        ExplodingMailer(w["domain"]),
        microsoft_send=send,
        microsoft_budget=0,
        start=order.index(w["ws"]),  # this workspace first, so it gets the one Microsoft send
    )
    first, second, third = await queued(app_sessionmaker, w["ws"])
    assert first["status"] == "sent"
    assert second["status"] == "pending" and second["attempts"] == 0  # released, not stranded
    assert second["next_attempt_at"] <= datetime.now(UTC)
    assert third["status"] == "pending"


async def test_the_next_pass_starts_with_a_workspace_left_without_a_microsoft_send(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    """The time budget is shared by the pass, so the workspace that got none of it goes first in
    the next pass (`next_start`): a busy one in front can't keep the others waiting every time."""
    waiting: list[Any] = []
    for _ in range(2):
        w = await desk(client, app_sessionmaker)
        support = await address(client, w, "support")
        await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
        t = await email_ticket(client, w)
        await reply(client, w["h"], t["id"], "First.")
        await reply(client, w["h"], t["id"], "Second.")
        waiting.append(w)
    calls: list[UUID] = []

    async def send(workspace: UUID, outgoing: OutgoingEmail) -> str:
        calls.append(workspace)
        return f"<sent-{len(calls)}@acme.in>"

    mailer = FakeMailer(waiting[-1]["domain"])
    async with app_sessionmaker() as s, s.begin():
        order = sorted(await auth_repo.all_workspace_ids(s))
    first = await send_due(app_sessionmaker, mailer, microsoft_send=send, microsoft_budget=0)
    assert first.deferred >= 1
    target = order[first.next_start]
    async with workspace_session(app_sessionmaker, target) as s:
        assert await email_repo.count_due_microsoft(s, 10) > 0  # it still has mail waiting
    before = len(calls)
    await send_due(
        app_sessionmaker,
        mailer,
        microsoft_send=send,
        microsoft_budget=0,
        start=first.next_start,
    )
    assert calls[before] == target


async def test_microsoft_emails_are_left_unclaimed_and_a_stale_release_changes_nothing(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    t = await email_ticket(client, w)
    await reply(client, w["h"], t["id"], "Sorry about that.")
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        assert await email_repo.claim_due(s, 20, 300, microsoft=False) == []
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["attempts"] == 0  # not claimed, so not counted
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        [claimed] = await email_repo.claim_due(s, 20, 300)
    assert claimed["attempts"] == 1
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await email_repo.release_claims(s, [{**claimed, "attempts": 5}])  # someone else's claim
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["attempts"] == 1 and row["next_attempt_at"] > datetime.now(UTC)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await email_repo.release_claims(s, [claimed])
    [row] = await queued(app_sessionmaker, w["ws"])
    assert row["attempts"] == 0 and row["next_attempt_at"] <= datetime.now(UTC)


async def _poll_once(
    sm: Sm, tmp_path: Path, ws: UUID, mailbox: str, body: bytes, settings: Settings
) -> str:
    cursor = f"{GRAPH}/users/{mailbox}/mailFolders/inbox/messages/delta?cursor=2"

    def graph(request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": "test-token"})
        if request.url.path.endswith("/delta"):
            return httpx.Response(
                200, json={"value": [{"id": "message"}], "@odata.deltaLink": cursor}
            )
        return httpx.Response(200, content=body)

    async with workspace_session(sm, ws) as s:
        await s.execute(text("UPDATE hd_email_connection SET tenant_id = :t"), {"t": str(ws)})
    microsoft = HttpMicrosoft(settings, transport=httpx.MockTransport(graph))
    await poll_microsoft(sm, microsoft, LocalStore(tmp_path, b"test"), settings)
    return cursor


async def test_a_pass_handles_its_start_and_hands_on_the_next_position(
    client: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    """With no time to spare a pass handles one workspace (the one at `start`) and returns
    the position after it, so passing that on reads every workspace in turn and a busy one in
    front can't keep the others unread."""
    connected: list[UUID] = []
    for _ in range(2):
        w = await desk(client, app_sessionmaker)
        support = await address(client, w, "support")
        await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
        async with workspace_session(app_sessionmaker, w["ws"]) as s:
            await s.execute(
                text("UPDATE hd_email_connection SET tenant_id = :t"), {"t": str(w["ws"])}
            )
        connected.append(w["ws"])

    def graph(request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": "test-token"})
        link = f"{GRAPH}/users/any/mailFolders/inbox/messages/delta?cursor=1"
        return httpx.Response(200, json={"value": [], "@odata.deltaLink": link})

    async def polled(ws: UUID) -> bool:
        async with workspace_session(app_sessionmaker, ws) as s:
            return bool(
                await s.scalar(text("SELECT last_polled_at IS NOT NULL FROM hd_email_connection"))
            )

    settings = Settings()
    microsoft = HttpMicrosoft(settings, transport=httpx.MockTransport(graph))
    store = LocalStore(tmp_path, b"test")
    async with app_sessionmaker() as s, s.begin():
        order = sorted(await auth_repo.all_workspace_ids(s))
    first, second = connected
    at = order.index(first)
    nxt = await poll_microsoft(app_sessionmaker, microsoft, store, settings, start=at, budget=0)
    assert nxt == (at + 1) % len(order)
    assert await polled(first)
    assert not await polled(second)  # only the workspace at `start` was handled
    last = len(order) - 1
    assert (
        await poll_microsoft(app_sessionmaker, microsoft, store, settings, start=last, budget=0)
        == 0
    )  # and the list wraps round


async def test_an_oversized_graph_email_is_skipped_with_an_admin_alert(
    client: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    w = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    count = "SELECT count(*) FROM hd_outbox WHERE event = 'security.alert'"
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        before = await s.scalar(text(count))  # setting the desk up already raises alerts
    cursor = await _poll_once(
        app_sessionmaker,
        tmp_path,
        w["ws"],
        support["address"],
        b"x" * 2048,
        Settings(inbound_email_max_bytes=1024),
    )
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        assert await s.scalar(text("SELECT count(*) FROM hd_ticket")) == 0
        assert await s.scalar(text("SELECT delta_link FROM hd_email_connection")) == cursor
        assert await s.scalar(text(count)) == before + 1


async def test_an_email_that_cannot_be_handled_counts_as_a_poll_failure(
    client: AsyncClient,
    app_sessionmaker: Sm,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cedesk.helpdesk.service import email_in

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise ValueError("bad mime")

    monkeypatch.setattr(email_in, "receive", broken)
    w = await desk(client, app_sessionmaker)
    support = await address(client, w, "support")
    await connect(app_sessionmaker, w["ws"], support["id"], support["address"])
    await _poll_once(
        app_sessionmaker,
        tmp_path,
        w["ws"],
        support["address"],
        email(to=support["address"], message_id="<bad@acme.in>"),
        Settings(),
    )
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        row = (
            (
                await s.execute(
                    text(
                        "SELECT poll_failures, next_poll_at > now() AS later "
                        "FROM hd_email_connection"
                    )
                )
            )
            .mappings()
            .one()
        )
    assert row["poll_failures"] == 1 and row["later"]


async def test_graph_mail_uses_the_connected_workspace_even_with_another_support_header(
    client: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    first = await desk(client, app_sessionmaker)
    second = await desk(client, app_sessionmaker)
    connected = await address(client, first, "support")
    other = await address(client, second, "support")
    await connect(app_sessionmaker, first["ws"], connected["id"], connected["address"])
    cursor = f"{GRAPH}/users/{connected['address']}/mailFolders/inbox/messages/delta?cursor=2"

    def graph(request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": "test-token"})
        if request.url.path.endswith("/delta"):
            return httpx.Response(
                200, json={"value": [{"id": "message"}], "@odata.deltaLink": cursor}
            )
        assert request.url.path.endswith("/messages/message/$value")
        return httpx.Response(
            200, content=email(to=other["address"], message_id="<graph-in@acme.in>")
        )

    async with workspace_session(app_sessionmaker, first["ws"]) as s:
        await s.execute(
            text("UPDATE hd_email_connection SET tenant_id = :tenant"),
            {"tenant": str(first["ws"])},
        )
    settings = Settings()
    microsoft = HttpMicrosoft(settings, transport=httpx.MockTransport(graph))
    await poll_microsoft(app_sessionmaker, microsoft, LocalStore(tmp_path, b"test"), settings)
    for workspace in (first, second):
        async with workspace_session(app_sessionmaker, workspace["ws"]) as s:
            count = await s.scalar(
                text("SELECT count(*) FROM hd_ticket WHERE source_id = '<graph-in@acme.in>'")
            )
            assert count == int(workspace is first)
            if workspace is first:
                assert await s.scalar(text("SELECT delta_link FROM hd_email_connection")) == cursor
