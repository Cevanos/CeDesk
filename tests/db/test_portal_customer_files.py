"""Customers attach files in the portal (a reply or a new ticket), with RLS on: the files
land on the customer's message like an email's, are checked before anything is saved, are
limited per message and per hour, can be turned off, and only their owner can open them."""

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.helpdesk.domain import limits as plan_rules
from cedesk.helpdesk.domain import portal as rules
from cedesk.helpdesk.domain.attachments import ReceivedFile
from cedesk.helpdesk.service import customer_replies, limits
from cedesk.helpdesk.service.attachments import IncomingFiles
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, bearer, ok
from tests.db.test_portal_tickets import customer, desk

pytestmark = pytest.mark.db

P = "/api/v1/portal"
T = "/api/v1/tickets"
PNG = b"\x89PNG\r\n\x1a\n\x00\xff\xfe binary \r\n bytes"


def one(name: str, data: bytes, mime: str = "image/png") -> tuple[str, tuple[str, bytes, str]]:
    return ("files", (name, data, mime))


@pytest.fixture
async def client(app_sessionmaker: Sm, tmp_path: Path) -> AsyncIterator[AsyncClient]:
    settings = Settings(sign_in_limit=100_000, storage_local_path=str(tmp_path / "files"))
    app = create_app(settings)
    app.state.sessionmaker = app_sessionmaker
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


@pytest.fixture
def tiny_plans() -> Iterator[None]:
    tiny = plan_rules.Plan("tiny", agents=5, tickets_month=100, storage_bytes=20)
    limits.configure(cloud=True, plans={"tiny": tiny, **plan_rules.DEFAULT_PLANS})
    yield
    limits.configure(cloud=True, plans=dict(plan_rules.DEFAULT_PLANS))


async def thread(client: AsyncClient, who: dict[str, str], ticket_id: str) -> list[Any]:
    messages: list[Any] = ok(await client.get(f"{P}/tickets/{ticket_id}", headers=who))["messages"]
    return messages


async def test_a_reply_with_files_reaches_the_ticket_like_an_emailed_one(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Broken"}), 201)

    sent = await client.post(
        f"{P}/tickets/{t['id']}/messages/with-files", headers=priya, data={"body": "See photos"},
        files=[one("front.png", PNG), one("back.png", b"second", "image/jpeg")],
    )  # fmt: skip
    mine = ok(sent, 201)["messages"][-1]
    assert mine["body"] == "See photos"
    assert [(f["name"], f["size"]) for f in mine["attachments"]] == [
        ("front.png", len(PNG)), ("back.png", 6)]  # fmt: skip

    agent = ok(await client.get(f"{T}/{t['id']}/attachments", headers=w["neha"]))["attachments"]
    assert sorted(f["name"] for f in agent) == ["back.png", "front.png"]
    assert all(f["uploaded_by"] is None and f["message_id"] for f in agent)

    file_id = mine["attachments"][0]["id"]
    link = ok(await client.get(f"{P}/attachments/{file_id}", headers=priya))
    got = await client.get(link["url"])
    assert (got.status_code, got.content) == (200, PNG)  # binary bytes come back unchanged
    assert (await client.get(f"{P}/attachments/{file_id}", headers=ravi)).status_code == 404


async def test_a_new_ticket_with_files_and_its_type_fields(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    form = {"message": "Refund please", "type_id": w["refund"],
            "fields": json.dumps({"order_id": "A-1", "reason": "Damaged"})}  # fmt: skip
    r = await client.post(f"{P}/tickets/with-files", headers=priya, data=form,
                          files=[one("receipt.pdf", b"%PDF-1.4", "application/pdf")])  # fmt: skip
    made = ok(r, 201)
    assert made["type_name"] == "Refund" and made["fields"]["order_id"] == "A-1"
    assert [f["name"] for f in made["messages"][0]["attachments"]] == ["receipt.pdf"]
    agent = ok(await client.get(f"{T}/{made['id']}/attachments", headers=w["neha"]))
    assert len(agent["attachments"]) == 1


async def test_refused_files_save_nothing(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Hi"}), 201)
    url = f"{P}/tickets/{t['id']}/messages/with-files"
    big = b"x" * (rules.FILE_MAX_BYTES + 1)
    third = b"y" * 7_000_000  # three of them pass the form cap but not the 20 MB total
    cases = [
        ([one(f"{n}.png", b"a") for n in range(6)], 422, "at most 5"),
        ([one("empty.png", b"")], 422, "empty.png is empty"),
        ([one("setup.EXE", b"MZ")], 422, "isn't allowed"),
        ([one("huge.png", big)], 422, "larger than 10 MB"),
        ([one(f"{n}.bin", third) for n in range(3)], 422, "20 MB together"),
        ([one(f"{n}.bin", b"z" * 8 * 1024 * 1024) for n in range(3)], 413, "too much"),
    ]
    for files, status, words in cases:
        r = await client.post(url, headers=priya, data={"body": "With files"}, files=files)
        assert r.status_code == status, (words, r.text)
        assert words in r.json()["error"]["message"]
    assert [m["body"] for m in await thread(client, priya, t["id"])] == ["Hi"]
    listed = ok(await client.get(f"{T}/{t['id']}/attachments", headers=w["neha"]))
    assert listed["attachments"] == []

    bad_form = await client.post(url, headers=priya, json={"body": "not a form"})
    assert bad_form.status_code == 422
    no_text = await client.post(url, headers=priya, data={"body": " "}, files=[one("a.png", b"a")])
    assert no_text.status_code == 422


async def test_the_workspace_can_turn_customer_files_off(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Hi"}), 201)
    me = ok(await client.get(f"{P}/me", headers=priya))
    assert me["files"] == {"enabled": True, "max_files": 5, "max_file_bytes": 10 * 1024 * 1024,
                           "max_total_bytes": 20 * 1024 * 1024,
                           "blocked_extensions": list(rules.BLOCKED_EXTENSIONS)}  # fmt: skip
    settings = "/api/v1/portal-settings"
    assert ok(await client.get(settings, headers=w["admin"]))["customer_files"] is True

    off = {"allowed_domains": [], "customer_files": False}
    assert ok(await client.put(settings, headers=w["admin"], json=off))["customer_files"] is False
    kept = ok(await client.put(settings, headers=w["admin"], json={"allowed_domains": []}))
    assert kept["customer_files"] is False  # an older client that doesn't send it changes nothing
    assert ok(await client.get(f"{P}/me", headers=priya))["files"]["enabled"] is False

    r = await client.post(f"{P}/tickets/{t['id']}/messages/with-files", headers=priya,
                          data={"body": "Photo"}, files=[one("a.png", b"a")])  # fmt: skip
    assert r.status_code == 403
    r = await client.post(f"{P}/tickets/with-files", headers=priya, data={"message": "New"},
                          files=[one("a.png", b"a")])  # fmt: skip
    assert r.status_code == 403
    plain = await client.post(f"{P}/tickets/{t['id']}/messages", headers=priya,
                              json={"body": "Still works"})  # fmt: skip
    assert plain.status_code == 201
    # A form with no files is not a file upload, so the switch does not matter to it.
    nofiles = await client.post(f"{P}/tickets/{t['id']}/messages/with-files", headers=priya,
                                files=[("body", (None, "No files"))])  # fmt: skip
    assert nofiles.status_code == 201


async def test_at_most_thirty_files_an_hour_counted_per_customer(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rules, "FILES_PER_HOUR", 3)
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    ravi = await customer(client, app_sessionmaker, w, "ravi@example.org")
    first = ok(await client.post(f"{P}/tickets/with-files", headers=priya, data={"message": "A"},
                                 files=[one("1.png", b"1"), one("2.png", b"2")]), 201)  # fmt: skip
    url = f"{P}/tickets/{first['id']}/messages/with-files"
    two = [one("3.png", b"3"), one("4.png", b"4")]
    over = await client.post(url, headers=priya, data={"body": "More"}, files=two)
    assert over.status_code == 429 and over.headers["retry-after"] == "3600"
    one_more = await client.post(
        url, headers=priya, data={"body": "One"}, files=[one("3.png", b"3")]
    )
    assert one_more.status_code == 201  # the new ticket's first message counted: 2 + 1 = 3
    # Another customer has their own count.
    other = ok(await client.post(f"{P}/tickets/with-files", headers=ravi, data={"message": "B"},
                                 files=[one("r.png", b"r")]), 201)  # fmt: skip
    assert other["id"] != first["id"]


async def test_a_thank_you_with_a_file_reopens_a_resolved_ticket(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Broken"}), 201)
    ok(await client.post(f"{T}/{t['id']}/resolve", headers=w["admin"]))
    r = await client.post(
        f"{P}/tickets/{t['id']}/messages/with-files",
        headers=priya,
        data={"body": "Thanks"},
        files=[one("broken.png", PNG)],
    )
    assert ok(r, 201)["status"] == "open"
    assert ok(await client.get(f"{T}/{t['id']}", headers=w["admin"]))["reopen_count"] == 1


async def test_a_plan_with_no_room_refuses_files_without_naming_the_plan(
    client: AsyncClient, app_sessionmaker: Sm, tiny_plans: None
) -> None:
    w = await desk(client, app_sessionmaker)
    await limits.set_plan(app_sessionmaker, w["slug"], "tiny")
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Hi"}), 201)
    r = await client.post(f"{P}/tickets/{t['id']}/messages/with-files", headers=priya,
                          data={"body": "Big"}, files=[one("a.bin", b"x" * 30)])  # fmt: skip
    assert r.status_code == 422
    assert "right now" in r.json()["error"]["message"] and "tiny" not in r.text.lower()
    small = await client.post(f"{P}/tickets/{t['id']}/messages/with-files", headers=priya,
                              data={"body": "Small"}, files=[one("b.bin", b"x" * 5)])  # fmt: skip
    assert small.status_code == 201


async def test_a_storage_failure_leaves_no_message(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Hi"}), 201)
    store = client._transport.app.state.store  # type: ignore[attr-defined]

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "put", broken)
    with pytest.raises(OSError):
        await client.post(f"{P}/tickets/{t['id']}/messages/with-files", headers=priya,
                          data={"body": "Lost?"}, files=[one("a.png", b"a")])  # fmt: skip
    assert [m["body"] for m in await thread(client, priya, t["id"])] == ["Hi"]


async def test_the_other_routes_need_a_customer_token(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    r = await client.post(f"{P}/tickets/with-files", headers=bearer("nope"), data={"message": "x"})
    assert r.status_code == 401
    r = await client.post(f"{P}/tickets/with-files", headers=w["neha"], data={"message": "x"})
    assert r.status_code == 401  # an agent token is refused on portal routes


async def test_an_emailed_thank_you_with_a_signature_image_stays_resolved(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    priya = await customer(client, app_sessionmaker, w, "priya@example.org")
    t = ok(await client.post(f"{P}/tickets", headers=priya, json={"message": "Broken"}), 201)
    ok(await client.post(f"{T}/{t['id']}/resolve", headers=w["admin"]))
    store = client._transport.app.state.store  # type: ignore[attr-defined]
    logo = IncomingFiles(store, [ReceivedFile("logo.png", "image/png", PNG)], 1024)
    got = await customer_replies.customer_reply(
        app_sessionmaker, w["ws"], UUID(t["id"]), "Thanks!", files=logo
    )
    assert got.outcome == customer_replies.Outcome.thanked
    assert ok(await client.get(f"{T}/{t['id']}", headers=w["admin"]))["status"] == "resolved"
