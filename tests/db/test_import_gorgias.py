"""A Gorgias API import end to end (Gorgias plan, Phase G-1), with RLS on: the real API
connector (`gorgias.make`) against the unit tests' recorded-shape Gorgias
(`tests/unit/test_import_gorgias.py`'s fixtures), through the API and the worker, into the
database.

This is the regression baseline for every later Gorgias phase (the account guard, the move of
the mapping to `gorgias_parse.py`, file mode). It pins what the importer *persists*:
- tickets: subject, status, priority, channel, tags, custom fields, dates, assignee, team,
  requester, source id;
- messages: customer, agent and internal note kinds, authors, source message ids, dates,
  recipients;
- files: the private-file placeholder refused and kept as a link, a non-https file kept as a
  link;
- the satisfaction rating;
- contacts with phone and other emails (aliases);
- macros as saved replies.

It also checks that a second run makes nothing twice, and that a sync look adds only the new
message and the new status.

`gorgias_baseline.json` is the whole persisted picture, taken from the importer *before*
Phase G-2/G-3 changed any code. Regenerate it only on purpose, with
`CEDESK_WRITE_GORGIAS_BASELINE=1` (the test then fails, so it is never written silently).
"""

import asyncio
import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service.imports import framework, gorgias, gorgias_account
from tests.db.helpers import Sm, add, ok
from tests.db.test_imports import SETTINGS, I, desk, im, run_state, sql, work
from tests.unit.test_import_gorgias import KEY, allow, fixture, route

__all__ = ["im"]  # the fixture, used by name

FIXTURES = Path(__file__).parent.parent / "fixtures" / "imports" / "gorgias"
BASELINE = FIXTURES / "gorgias_baseline.json"
CREDENTIALS = {"email": "me@acme.com", "api_key": KEY}
PHOTO = b"\x89PNG\r\n\x1a\n" + b"p" * 2040  # declared 2,048 bytes: a real image
PDF = b"%PDF-1.7 the receipt"
ALL_KINDS = ["contacts", "tickets", "articles", "replies"]


class Gorgias:
    """The unit tests' Gorgias, with ticket 101 carrying the attachment messages, a file host
    (a real image, a PDF answered with Gorgias's private-file placeholder) and, with
    `changed`, ticket 100 closed with one more customer reply (what a sync look must bring)."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.changed = False
        self.renamed: str | None = None  # the domain `GET /api/account` answers, when renamed
        self.messages: dict[str, Any] = {}  # a ticket id's messages, replacing the fixture's

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, query = request.url.path, request.url.params
        if request.url.host == "files.example.com":
            assert "Authorization" not in request.headers
            if path.endswith("photo.png"):
                return httpx.Response(200, content=PHOTO, headers={"content-type": "image/png"})
            if path.endswith("doc.pdf"):  # Gorgias's private-file placeholder for a PDF
                placeholder = b"\x89PNG\r\n\x1a\n" + b"\x00" * (gorgias.PLACEHOLDER_SIZE - 8)
                return httpx.Response(200, content=placeholder)
            return httpx.Response(200, content=PDF)  # "bare": no name, no declared type
        if path == "/api/account":  # each account answers its own domain
            host = request.url.host.split(".")[0]
            return httpx.Response(200, json={"domain": self.renamed or host, "name": host})
        if path == "/api/tickets" and query.get("order_by") == "updated_datetime:desc":
            rows = []
            if self.changed:
                t100 = fixture("tickets_1")["data"][0]
                t100.update(status="closed", updated_datetime="2099-01-01T00:00:00+00:00",
                            closed_datetime="2099-01-01T00:00:00+00:00")  # fmt: skip
                rows = [t100]
            return httpx.Response(200, json={"data": rows, "meta": {"next_cursor": None}})
        if path == "/api/messages":
            tid = query.get("ticket_id", "")
            if tid in self.messages:
                return httpx.Response(200, json=self.messages[tid])
            if tid == "101":
                return httpx.Response(200, json=fixture("messages_attach"))
            if tid == "100" and self.changed:
                data = fixture("messages_100")
                data["data"].append({
                    "id": 5, "ticket_id": 100, "public": True, "from_agent": False,
                    "channel": "email", "body_text": "Any news on my refund?",
                    "sender": {"name": "Ann Lee", "email": "ann@example.com"},
                    "created_datetime": "2098-12-31T00:00:00+00:00", "attachments": [],
                })  # fmt: skip
                return httpx.Response(200, json=data)
        return route(request)


def use_fake_gorgias(c: AsyncClient) -> Gorgias:
    mock = Gorgias()

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Any:
        assert name == "gorgias" and secret is not None and KEY in secret
        return gorgias.make(
            dict(settings), CREDENTIALS, transport=httpx.MockTransport(mock), guard=allow
        )

    app = c.desk_app  # type: ignore[attr-defined]
    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    return mock


async def gorgias_desk(c: AsyncClient, sm: Sm) -> dict[str, Any]:
    """A workspace whose agent is Gorgias's agent@acme.com (matched by email)."""
    w = await desk(c, sm)
    token = w["admin"]["Authorization"].removeprefix("Bearer ")
    await add(c, token, "agent@acme.com", "agent", "Gorgias Agent")
    return w


async def connecting(c: AsyncClient, w: dict[str, Any], domain: str = "acme") -> httpx.Response:
    r = await c.post(
        f"{I}/connections",
        headers=w["admin"],
        json={"source": "gorgias", "settings": {"domain": domain}, "credentials": CREDENTIALS},
    )
    assert KEY not in r.text  # the key is never sent back
    return r


async def connect(c: AsyncClient, w: dict[str, Any], domain: str = "acme") -> dict[str, Any]:
    return ok(await connecting(c, w, domain), 201)  # type: ignore[no-any-return]


async def starting(
    c: AsyncClient, w: dict[str, Any], conn: dict[str, Any], **body: Any
) -> httpx.Response:
    sent = {"team_map": {"10": w["team"], "11": w["team"]}, **body}
    return await c.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"], json=sent)


async def start(c: AsyncClient, w: dict[str, Any], conn: dict[str, Any], **body: Any) -> str:
    return ok(await starting(c, w, conn, **body), 202)["id"]  # type: ignore[no-any-return]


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
    """What a Gorgias import left in the workspace, in a stable, comparable shape."""
    tickets = await sql(
        sm, ws,
        "SELECT t.source_id, t.subject, t.status, t.priority, t.channel, t.tags, t.fields, "
        "t.created_at, t.resolved_at, t.team_id IS NOT NULL AS has_team, "
        "m.email AS assignee, c.email AS requester, c.name AS requester_name "
        "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
        "LEFT JOIN member m ON m.id = t.assignee_id "
        "WHERE t.source = 'gorgias' ORDER BY t.source_id",
    )  # fmt: skip
    messages = await sql(
        sm, ws,
        "SELECT t.source_id, m.kind, m.body, m.author_name, "
        "m.author_member_id IS NOT NULL AS by_member, m.channel_message_id, m.created_at, "
        "m.recipients "
        "FROM hd_message m JOIN hd_ticket t ON t.id = m.ticket_id "
        "WHERE t.source = 'gorgias' "
        "ORDER BY t.source_id, m.created_at, m.kind, m.channel_message_id, m.body",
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
        "c.company_id IS NOT NULL AS has_company, "
        "(SELECT array_agg(a.email ORDER BY a.email) FROM hd_contact_alias a "
        " WHERE a.contact_id = c.id) AS aliases "
        "FROM hd_import_map m JOIN hd_contact c ON c.id = m.local_id "
        "WHERE m.source = 'gorgias' AND m.kind = 'contact' ORDER BY m.external_id",
    )  # fmt: skip
    replies = await sql(sm, ws, "SELECT shortcut, body FROM hd_saved_reply ORDER BY shortcut")
    return _plain({  # type: ignore[no-any-return]
        "tickets": [dict(r) for r in tickets],
        "messages": [dict(r) for r in messages],
        "files": [dict(r) for r in files],
        "csat": [dict(r) for r in csat],
        "contacts": [dict(r) for r in contacts],
        "replies": [dict(r) for r in replies],
    })  # fmt: skip


async def test_a_gorgias_import_end_to_end(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    conn = await connect(im, w)
    assert conn["label"] == "acme.gorgias.com"
    dry = ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"], json={}))
    assert dry["will_create"]["tickets"] == 5 and dry["fields"] == []

    run_id = await start(im, w, conn, kinds=ALL_KINDS)
    await work(im, sm)
    run = await run_state(im, w, run_id)
    assert run["state"] == "done", run
    got = await persisted(sm, w["ws"])

    if os.environ.get("CEDESK_WRITE_GORGIAS_BASELINE") == "1":
        BASELINE.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", "utf-8")
        raise AssertionError(f"baseline written to {BASELINE}; run again without the variable")
    assert got == json.loads(BASELINE.read_text("utf-8"))

    # The same, spelled out for a reader (all of it is in the baseline too).
    t100 = next(t for t in got["tickets"] if t["source_id"] == "100")
    assert t100["status"] == "open" and t100["priority"] == "high" and t100["channel"] == "email"
    assert t100["assignee"] == "agent@acme.com" and t100["has_team"] is True
    assert t100["requester"] == "ann@example.com"
    assert t100["fields"]["order_number"] == "A-1"
    assert [t["source_id"] for t in got["tickets"]] == ["100", "101", "104"]  # spam, trashed out
    mine = [m for m in got["messages"] if m["source_id"] == "100" and m["kind"] != "system"]
    kinds = [(m["channel_message_id"], m["kind"], m["by_member"]) for m in mine]
    assert kinds == [("1", "customer", False), ("2", "agent", True), ("3", "note", True)]
    assert got["csat"] == [{"comment": "Good", "score": 4, "source": "gorgias",
                            "source_id": "100"}]  # fmt: skip
    # The placeholder sent for doc.pdf is refused (a link line); the unnamed file is kept.
    assert [f["name"] for f in got["files"]] == ["file", "photo.png"]
    by_contact = {c["external_id"]: c for c in got["contacts"]}
    assert by_contact["1"]["phone"] == "+14155550123"
    assert by_contact["1"]["aliases"] == ["ann.lee@work.example"]

    # A second run of the same account makes nothing twice.
    again = await start(im, w, await connect(im, w), kinds=ALL_KINDS)
    await work(im, sm)
    second = await run_state(im, w, again)
    assert second["state"] == "done", second
    assert second["counts"]["tickets"]["created"] == 0
    assert second["counts"]["contacts"]["created"] == 0
    assert await persisted(sm, w["ws"]) == got


async def test_a_gorgias_sync_look_adds_only_what_is_new(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    mock = use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    run_id = await start(im, w, await connect(im, w), kinds=["contacts", "tickets"], sync=True)
    await work(im, sm)
    assert (await run_state(im, w, run_id))["sync_on"] is True
    before = await persisted(sm, w["ws"])

    mock.changed = True  # ticket 100 got a reply and was closed in Gorgias
    ok(await im.post(f"{I}/runs/{run_id}/sync-now", headers=w["admin"]), 202)
    await work(im, sm)
    asked = [r for r in mock.requests if r.url.params.get("order_by") == "updated_datetime:desc"]
    assert asked, "the look asks Gorgias what changed"
    after = await persisted(sm, w["ws"])
    added = [m for m in after["messages"] if m not in before["messages"]]
    new = [(m["source_id"], m["channel_message_id"], m["kind"], m["body"]) for m in added
           if m["kind"] != "system"]  # fmt: skip
    assert new == [("100", "5", "customer", "Any news on my refund?")]
    status = {t["source_id"]: t["status"] for t in after["tickets"]}
    assert status["100"] == "resolved", status
    assert after["files"] == before["files"] and after["contacts"] == before["contacts"]
    ok(await im.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"]))


# Phase G-2: one Gorgias account per CeDesk workspace


async def imported(
    c: AsyncClient, sm: Sm, w: dict[str, Any], domain: str = "acme"
) -> dict[str, Any]:
    conn = await connect(c, w, domain)
    run_id = await start(c, w, conn, kinds=["contacts", "tickets"])
    await work(c, sm)
    assert (await run_state(c, w, run_id))["state"] == "done"
    return conn


async def set_domain(sm: Sm, ws: UUID, conn: dict[str, Any], domain: str) -> None:
    """What a workspace looks like when two accounts were imported before the guard."""
    await sql(sm, ws, "UPDATE hd_import_connection SET settings = jsonb_set(settings, "
              "'{domain}', to_jsonb(CAST(:d AS text))) WHERE id = :c",
              d=domain, c=conn["id"])  # fmt: skip


def refused(r: httpx.Response, *words: str) -> None:
    assert r.status_code == 409, r.text
    message = r.json()["error"]["message"]
    assert all(w in message for w in words), message


async def test_another_gorgias_account_is_refused_and_the_same_one_allowed(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    await imported(im, sm, w)
    before = await persisted(sm, w["ws"])
    refused(await connecting(im, w, "beta"), "acme", "beta", "one Gorgias account per CeDesk")
    assert (await connecting(im, w, "ACME.gorgias.com")).status_code == 201  # same account
    assert await persisted(sm, w["ws"]) == before


async def test_a_closed_connection_still_guards_its_records(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    """Disconnecting deletes the key, not the protection: the records are still here."""
    sm = app_sessionmaker
    use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    conn = await imported(im, sm, w)
    r = await im.post(f"{I}/connections/{conn['id']}/close", headers=w["admin"])
    assert r.status_code == 204, r.text
    [row] = await sql(sm, w["ws"], "SELECT state, credentials_sealed FROM hd_import_connection "
                      "WHERE id = :c", c=conn["id"])  # fmt: skip
    assert row["state"] == "closed" and row["credentials_sealed"] is None, row
    refused(await connecting(im, w, "beta"), "acme")
    await connect(im, w, "acme")


async def test_a_new_key_for_the_same_account_is_allowed_a_renamed_one_is_not(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    mock = use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    await imported(im, sm, w)
    conn = await connect(im, w)  # an open connection (a finished run closes its own)
    url = f"{I}/connections/{conn['id']}/credentials"
    rotated = {"credentials": {"email": "me@acme.com", "api_key": KEY + "-2"}}
    r = await im.post(url, headers=w["admin"], json=rotated)
    assert r.status_code == 200, r.text
    assert KEY not in r.text
    mock.renamed = "acme-new"  # Gorgias now answers for another domain
    r = await im.post(url, headers=w["admin"], json=rotated)
    assert r.status_code == 409 and "acme-new" in r.text
    refused(await connecting(im, w, "acme"), "acme-new", "renamed")  # at connect too


async def test_a_workspace_that_already_mixed_two_accounts_takes_no_more(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    await imported(im, sm, w)
    second = await imported(im, sm, w)
    third = await connect(im, w)  # an open acme connection, made before the mix was found
    await set_domain(sm, w["ws"], second, "beta")  # as if imported before the guard
    before = await persisted(sm, w["ws"])
    refused(await connecting(im, w, "acme"), "more than one Gorgias account", "acme, beta")
    refused(await starting(im, w, third, kinds=["contacts"]), "administrator")
    assert await persisted(sm, w["ws"]) == before


async def test_two_accounts_starting_at_once_cannot_both_pass(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    a, b = await connect(im, w, "acme"), await connect(im, w, "beta")  # nothing imported yet
    answers = await asyncio.gather(
        starting(im, w, a, kinds=["contacts"]), starting(im, w, b, kinds=["contacts"])
    )
    assert sorted(r.status_code for r in answers) == [202, 409], [r.text for r in answers]
    await work(im, sm)


async def test_the_worker_stops_a_run_that_raced_another_account_before_writing(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two runs that got past the start (made before the guards existed): the worker checks
    again before the first page, and neither writes."""
    sm = app_sessionmaker

    async def idle(*_: Any) -> None:
        return None

    monkeypatch.setattr(gorgias_account, "check_idle", idle)  # as before one-run-at-a-time
    monkeypatch.setattr(framework, "_account_idle", idle)
    use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    a, b = await connect(im, w, "acme"), await connect(im, w, "acme")
    run_a = await start(im, w, a, kinds=["contacts", "tickets"])
    run_b = await start(im, w, b, kinds=["contacts", "tickets"])
    await set_domain(sm, w["ws"], b, "beta")
    await work(im, sm)
    for run_id in (run_a, run_b):
        state = await run_state(im, w, run_id)
        assert state["state"] == "failed" and "Gorgias account" in str(state["last_error"]), state
    assert await sql(sm, w["ws"], "SELECT id FROM hd_ticket WHERE source = 'gorgias'") == []


async def test_a_sync_look_stops_when_another_account_is_found_beside_it(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker

    async def idle(*_: Any) -> None:
        return None

    monkeypatch.setattr(framework, "_account_idle", idle)  # made before one-run-at-a-time
    mock = use_fake_gorgias(im)
    w = await gorgias_desk(im, sm)
    conn = await connect(im, w)
    run_id = await start(im, w, conn, kinds=["contacts", "tickets"], sync=True)
    await work(im, sm)
    other = await imported(im, sm, w)
    await set_domain(sm, w["ws"], other, "beta")
    before = await persisted(sm, w["ws"])
    mock.changed = True
    ok(await im.post(f"{I}/runs/{run_id}/sync-now", headers=w["admin"]), 202)
    await work(im, sm)
    assert await persisted(sm, w["ws"]) == before  # the new reply is not brought
    state = await run_state(im, w, run_id)
    assert "one Gorgias account per CeDesk" in str(state["last_error"]), state
