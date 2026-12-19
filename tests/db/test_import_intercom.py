"""An Intercom import end to end (Intercom plan, Phase I-1), with RLS on: the real API
connector against the unit tests' recorded-shape Intercom (`tests/unit/test_import_intercom.py`'s
`Mock` and fixtures), through the API and the worker, into the database.

This is the regression baseline for moving Intercom's mapping to `intercom_parse.py`. It pins
what the importer *persists today*: tickets (subject, status, priority, channel, tags, custom
fields, dates, assignee, team, requester, source id), messages (customer, agent, note, their
authors and source part ids, dates), files, the rating, contacts, articles and saved replies;
that a second run makes nothing twice; and that a sync look adds only what is new.

`intercom_baseline.json` is the whole persisted picture. Phase I-1 took it from the importer
before the refactor; Phases I-2/I-4 changed it on purpose, and only in these ways (the I-1
file and the diff are in the Intercom plan's I-1/I-2 notes): contacts keep their custom
attributes and Intercom role (field plan), c1 is linked to its company, the company "Acme &
Co" is imported with its metadata, and the dry run lists the contact and company fields.
Nothing else in tickets, messages, files, ratings, articles or replies changed.
Regenerate it with `CEDESK_WRITE_INTERCOM_BASELINE=1` (the test then fails, so it is never
written silently).
"""

import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from httpx import AsyncClient

from cedesk.helpdesk.service.imports import framework, intercom
from tests.db.helpers import Sm, add, ok
from tests.db.test_imports import SETTINGS, I, desk, im, run_state, sql, work
from tests.unit.test_import_intercom import TOKEN, Mock, allow, fx

__all__ = ["im"]  # the fixture, used by name

FIXTURES = Path(__file__).parent.parent / "fixtures" / "imports" / "intercom"
BASELINE = FIXTURES / "intercom_baseline.json"
CREDENTIALS = {"token": TOKEN}
FILE = b"PNG-bytes-of-the-screenshot"
ALL_KINDS = ["contacts", "tickets", "articles", "replies"]


class Intercom(Mock):
    """The unit tests' Intercom, listing conversation 503 too (it carries files) and serving
    the files' signed links (another host: no credentials sent). With `new_reply`, reading
    conversation 501 again shows one more customer reply (what a sync look must bring)."""

    new_reply = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "downloads.intercomcdn.com":
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=FILE, headers={"Content-Type": "image/png"})
        if request.url.path == "/conversations" and request.method == "GET":
            self.requests.append(request)
            listing = {
                "type": "conversation.list",
                "total_count": 3,
                "conversations": [{"type": "conversation", "id": i} for i in ("501", "502", "503")],
                "pages": {"type": "pages", "page": 1, "per_page": 100, "total_pages": 1},
            }
            return httpx.Response(200, json=listing)
        if request.url.path == "/conversations/501" and self.new_reply:
            self.requests.append(request)
            data = fx("conversation_501")
            data["updated_at"], data["state"] = 1740900000, "open"  # a reply reopens it
            data["conversation_parts"]["conversation_parts"].append({
                "type": "conversation_part", "id": "p99", "part_type": "comment",
                "body": "<p>Still waiting, any news?</p>", "created_at": 1740899000,
                "author": {"type": "user", "id": "c1", "name": "Ann Customer",
                           "email": "ann@example.org"},
                "attachments": [],
            })  # fmt: skip
            return httpx.Response(200, json=data)
        return super().__call__(request)


def use_fake_intercom(c: AsyncClient) -> Intercom:
    mock = Intercom()

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Any:
        assert name == "intercom" and secret is not None and TOKEN in secret
        return intercom.make(
            dict(settings), CREDENTIALS, transport=httpx.MockTransport(mock), guard=allow
        )

    app = c.desk_app  # type: ignore[attr-defined]
    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    return mock


async def intercom_desk(c: AsyncClient, sm: Sm) -> dict[str, Any]:
    """A workspace whose agent Sam is Intercom admin 9 (matched by email); Intercom admin 10
    (Kim) and Fin are not members."""
    w = await desk(c, sm)
    token = w["admin"]["Authorization"].removeprefix("Bearer ")
    await add(c, token, "sam@example.com", "agent", "Sam Agent")
    return w


async def connect(c: AsyncClient, w: dict[str, Any]) -> dict[str, Any]:
    r = await c.post(
        f"{I}/connections",
        headers=w["admin"],
        json={"source": "intercom", "settings": {"region": "us"}, "credentials": CREDENTIALS},
    )
    assert TOKEN not in r.text  # the token is never sent back
    return ok(r, 201)  # type: ignore[no-any-return]


async def start(c: AsyncClient, w: dict[str, Any], conn: dict[str, Any], **body: Any) -> str:
    sent = {"team_map": {"700": w["team"], "701": w["team"]}, **body}
    r = await c.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"], json=sent)
    return ok(r, 202)["id"]  # type: ignore[no-any-return]


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        raise AssertionError("ids differ run to run: compare something stable")
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


async def persisted(sm: Sm, ws: UUID) -> dict[str, Any]:
    """What an Intercom import left in the workspace, in a stable, comparable shape (no
    generated ids: members and teams as an email or a yes/no)."""
    tickets = await sql(
        sm, ws,
        "SELECT t.source_id, t.subject, t.status, t.priority, t.channel, t.tags, t.fields, "
        "t.created_at, t.resolved_at, t.team_id IS NOT NULL AS has_team, "
        "m.email AS assignee, c.email AS requester "
        "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
        "LEFT JOIN member m ON m.id = t.assignee_id "
        "WHERE t.source = 'intercom' ORDER BY t.source_id",
    )  # fmt: skip
    messages = await sql(
        sm, ws,
        "SELECT t.source_id, m.kind, m.body, m.author_name, "
        "m.author_member_id IS NOT NULL AS by_member, m.channel_message_id, m.created_at "
        "FROM hd_message m JOIN hd_ticket t ON t.id = m.ticket_id "
        "WHERE t.source = 'intercom' AND m.kind <> 'system' "
        "ORDER BY t.source_id, m.created_at, m.channel_message_id",
    )  # fmt: skip
    files = await sql(
        sm, ws,
        "SELECT t.source_id, a.name, a.size, a.mime, a.message_id IS NOT NULL AS on_message "
        "FROM hd_attachment a JOIN hd_ticket t ON t.id = a.ticket_id ORDER BY a.name",
    )  # fmt: skip
    csat = await sql(
        sm, ws,
        "SELECT t.source_id, r.score, r.comment, r.source FROM hd_csat r "
        "JOIN hd_ticket t ON t.id = r.ticket_id ORDER BY t.source_id",
    )  # fmt: skip
    contacts = await sql(
        sm, ws,
        "SELECT m.external_id, c.email, c.name, c.phone, c.attributes, "
        "c.company_id IS NOT NULL AS has_company "
        "FROM hd_import_map m JOIN hd_contact c ON c.id = m.local_id "
        "WHERE m.source = 'intercom' AND m.kind = 'contact' ORDER BY m.external_id",
    )  # fmt: skip
    companies = await sql(
        sm, ws,
        "SELECT name, domains, description, attributes FROM hd_company ORDER BY name",
    )  # fmt: skip
    articles = await sql(sm, ws, "SELECT title, status, body FROM hd_article ORDER BY title")
    replies = await sql(sm, ws, "SELECT shortcut, body FROM hd_saved_reply ORDER BY shortcut")
    return _plain({  # type: ignore[no-any-return]
        "tickets": [dict(r) for r in tickets],
        "messages": [dict(r) for r in messages],
        "files": [dict(r) for r in files],
        "csat": [dict(r) for r in csat],
        "contacts": [dict(r) for r in contacts],
        "companies": [dict(r) for r in companies],
        "articles": [dict(r) for r in articles],
        "replies": [dict(r) for r in replies],
    })  # fmt: skip


async def test_an_intercom_import_end_to_end(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    use_fake_intercom(im)
    w = await intercom_desk(im, sm)
    conn = await connect(im, w)
    assert conn["label"] == "Acme Inc"
    dry = ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"], json={}))
    assert dry["will_create"] == {"contacts": 3, "tickets": 5, "articles": 2, "replies": 2}
    # Phase I-4: Intercom's own contact fields, its custom data attributes (archived ones
    # left out) and its company attributes, each one in the plan.
    assert sorted(f["ref"] for f in dry["fields"]) == sorted([
        "company:tier", "contact:intercom_created_at", "contact:intercom_external_id",
        "contact:intercom_last_seen_at", "contact:intercom_location", "contact:intercom_role",
        "contact:intercom_signed_up_at", "contact:plan", "contact:seats",
    ])  # fmt: skip
    assert {f["ref"]: f["status"] for f in dry["fields"]}["contact:plan"] == "exact"

    run_id = await start(im, w, conn, kinds=ALL_KINDS)
    await work(im, sm)
    run = await run_state(im, w, run_id)
    # c1's nested custom attribute can't be a CeDesk field value: counted, so the run says so
    # (Phase I-4; before, it was dropped silently and the run said "complete").
    assert run["state"] == "done" and run["outcome"] == "complete_with_exceptions", run
    assert run["counts"]["losses"] == {"field_value_unsupported": 1}
    assert run["counts"]["tickets"]["created"] == 5 and run["counts"]["tickets"]["files"] == 2
    assert run["counts"]["tickets"]["unknown_agent_messages"] == 1  # Fin
    got = await persisted(sm, w["ws"])

    if os.environ.get("CEDESK_WRITE_INTERCOM_BASELINE") == "1":
        BASELINE.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", "utf-8")
        raise AssertionError(f"baseline written to {BASELINE}; run again without the variable")
    assert got == json.loads(BASELINE.read_text("utf-8"))

    # The same, spelled out for a reader (all of it is in the baseline too).
    t501 = next(t for t in got["tickets"] if t["source_id"] == "501")
    assert t501["subject"] == "Refund & returns" and t501["status"] == "resolved"
    assert t501["priority"] == "high" and t501["channel"] == "email"
    assert t501["tags"] == ["imported-intercom", "vip", "refund"]
    assert t501["assignee"] == "sam@example.com" and t501["has_team"] is True
    assert t501["requester"] == "ann@example.org"
    assert t501["created_at"] == "2025-03-01T10:00:00+00:00"
    assert t501["resolved_at"] == "2025-03-01T11:58:20+00:00"
    assert t501["fields"]["order_id"] == "1042"
    on_501 = [
        (m["channel_message_id"], m["kind"], m["author_name"], m["by_member"])
        for m in got["messages"] if m["source_id"] == "501"
    ]  # fmt: skip
    assert on_501[:4] == [
        ("s1", "customer", "Ann Customer", False),
        ("p5", "agent", "Fin (Intercom, not in CeDesk)", False),
        ("p2", "agent", "Sam Agent", True),  # an Intercom admin matched to a member by email
        ("p3", "note", "Kim Note (Intercom, not in CeDesk)", False),  # internal note
    ]
    assert got["csat"] == [{"comment": "Thanks!", "score": 5, "source": "intercom",
                            "source_id": "501"}]  # fmt: skip
    assert [(f["source_id"], f["name"], f["size"]) for f in got["files"]] == [
        ("503", "invoice.pdf", len(FILE)), ("503", "screen.png", len(FILE))]  # fmt: skip
    by_contact = {c["external_id"]: c for c in got["contacts"]}
    assert by_contact["c1"]["attributes"] == {"intercom_role": "user", "plan": "pro", "seats": 12}
    assert by_contact["c1"]["has_company"] is True
    assert by_contact["c2"]["attributes"] == {"intercom_role": "lead"}  # a lead, kept as one
    assert [(c["name"], c["domains"], c["attributes"]) for c in got["companies"]] == [
        ("Acme & Co", ["acme.example"], {"tier": "A"})]  # fmt: skip
    assert "Plan: Gold" in got["companies"][0]["description"]
    assert "Not imported (objects or lists): meta" in got["companies"][0]["description"]
    assert [r["shortcut"] for r in got["replies"]] == ["macro-m2", "refund-how-long"]

    # A finished run closes the connection (its token is deleted): connect again. A second
    # run of the same account makes nothing twice.
    again = await start(im, w, await connect(im, w), kinds=ALL_KINDS)
    await work(im, sm)
    second = await run_state(im, w, again)
    assert second["state"] == "done", second
    assert second["counts"]["tickets"]["created"] == 0
    assert second["counts"]["contacts"]["created"] == 0
    assert await persisted(sm, w["ws"]) == got


async def test_an_intercom_sync_look_adds_only_what_is_new(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    mock = use_fake_intercom(im)
    w = await intercom_desk(im, sm)
    run_id = await start(im, w, await connect(im, w), kinds=["contacts", "tickets"], sync=True)
    await work(im, sm)
    assert (await run_state(im, w, run_id))["sync_on"] is True
    before = await persisted(sm, w["ws"])

    mock.new_reply = True  # conversation 501 got a customer reply in Intercom
    ok(await im.post(f"{I}/runs/{run_id}/sync-now", headers=w["admin"]), 202)
    await work(im, sm)
    searched = [r for r in mock.requests if r.url.path == "/conversations/search"]
    assert searched, "the look asks Intercom what changed"
    after = await persisted(sm, w["ws"])

    added = [m for m in after["messages"] if m not in before["messages"]]
    assert [(m["source_id"], m["channel_message_id"], m["kind"], m["body"]) for m in added] == [
        ("501", "p99", "customer", "Still waiting, any news?")]  # fmt: skip
    assert len(after["messages"]) == len(before["messages"]) + 1
    assert [t["source_id"] for t in after["tickets"]] == [t["source_id"] for t in before["tickets"]]
    assert after["files"] == before["files"] and after["contacts"] == before["contacts"]
    # The CeDesk ticket follows the source's state on a look (closed -> open in Intercom).
    status = {t["source_id"]: t["status"] for t in after["tickets"]}
    assert status["501"] == "open", status
    ok(await im.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"]))
