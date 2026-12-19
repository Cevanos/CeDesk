"""The Zendesk export importer end to end (import plan Phase 3), through the real API and
writer with RLS on. The export fixtures are `fixtures/imports/zendesk/export/` (the API
fixtures written as Zendesk's full JSON export).

- a full run: tickets, messages, private comments as notes, contacts (end-users only), no
  member made from a Zendesk agent; the ticket without comments is noted incomplete and
  sign-off needs it accepted with a note;
- the dry run shows the export's report; a run stopped after every page resumes with no
  duplicates; the same files again create nothing;
- the same account by API then by export: matched, no duplicates;
- one Zendesk account per workspace (the temporary guard): a different account is refused
  before anything is written, at upload and at run; a first account is allowed;
- a file that needs sign-in is kept as a link and its ticket noted incomplete;
- the format is refused while `CEDESK_IMPORT_ZENDESK_EXPORT` is off.
"""

import re
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.helpdesk.domain import import_files as file_rules
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.domain.imports import SourceConnector
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework, zendesk_export
from cedesk.helpdesk.service.imports.connectors import build_connector
from cedesk.helpdesk.service.imports.file_source import open_file_source
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_file_source import OnePagePerPass
from tests.db.test_import_uploads import PART, UP, MemoryStore, complete, send
from tests.db.test_imports import I, desk, end_runs, sql
from tests.db.test_imports import start as start_run
from tests.unit.test_import_zendesk import Desk

pytestmark = pytest.mark.db

# The fixtures' checkbox and multi-select ticket fields, and the API fixture's regexp user
# field, need the Admin's answer since Phase 5 (field plan): "text" keeps their values as
# the importer stored them before.
PLAN = {"ticket:opted_in": "text", "ticket:products": "text", "contact:account_code": "text"}


async def start(c: AsyncClient, w: dict[str, Any], conn: dict[str, Any], **options: Any) -> str:
    options.setdefault("field_plan", PLAN)
    return await start_run(c, w, conn, **options)


EXPORT = Path(__file__).parent.parent / "fixtures" / "imports" / "zendesk" / "export"
NAMES = ("tickets.ndjson", "users.ndjson", "organizations.ndjson", "groups.json",
         "ticket_fields.json")  # fmt: skip
ON = Settings(sign_in_limit=100_000, import_file_uploads=True, import_zendesk_export=True)


async def no_guard(host: str) -> None:
    return None


class Files:
    """What the attachment hosts answer (all of them fake)."""

    def __init__(self) -> None:
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda r: httpx.Response(
            200, content=b"%PDF-1.7 refund proof"
        )

    def __call__(self, r: httpx.Request) -> httpx.Response:
        return self.answer(r)


def make_client(sm: Sm, settings: Settings, files: Files) -> AsyncClient:
    app = create_app(settings)
    app.state.sessionmaker = sm
    store = MemoryStore()
    limits = Limits(part_bytes=PART)
    desk_api = httpx.MockTransport(Desk())

    async def build(source: str, conn: Mapping[str, Any], secret: str | None) -> SourceConnector:
        if file_rules.is_file_mode(conn):
            found = await open_file_source(store, conn, limits, source)
            found.http_transport = httpx.MockTransport(files)
            if isinstance(found, zendesk_export.ZendeskExportConnector):
                found.http_guard = no_guard
            return found
        return await build_connector(source, conn, secret, transport=desk_api, guard=no_guard)

    app.state.importers = framework.make_importers(
        settings.secret_key.get_secret_value(), store, build=build, limits=limits,
        zendesk_export=settings.import_zendesk_export,
    )  # fmt: skip
    c = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    c.desk_app = app  # type: ignore[attr-defined]
    c.store = store  # type: ignore[attr-defined]
    c.files = files  # type: ignore[attr-defined]
    return c


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zendesk_export, "index_dir", lambda: tmp_path / "index")


@pytest.fixture
async def zd(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    async with make_client(app_sessionmaker, ON, Files()) as c:
        yield c


def importers_of(c: AsyncClient) -> framework.Importers:
    found: framework.Importers = c.desk_app.state.importers  # type: ignore[attr-defined]
    return found


def export_files(**changes: bytes) -> dict[str, bytes]:
    files = {n: (EXPORT / n).read_bytes() for n in NAMES}
    files.update(changes)
    return files


def other_account(data: bytes) -> bytes:
    return data.replace(b"https://acme.zendesk.com/", b"https://globex.zendesk.com/")


async def begin(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes]) -> Any:
    body = {"source": "zendesk", "format": zendesk_export.FORMAT_ID,
            "files": [{"name": n, "size": len(d)} for n, d in files.items()]}  # fmt: skip
    return await c.post(UP, headers=w["admin"], json=body)


async def uploaded(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes]) -> Any:
    upload = ok(await begin(c, w, files), 201)
    await send(c, w, upload, list(files.values()))
    return upload, await complete(c, w["admin"], upload["id"])


async def ready(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes]) -> dict[str, Any]:
    _, r = await uploaded(c, w, files)
    return ok(r)  # type: ignore[no-any-return]


async def until_done(c: AsyncClient, sm: Sm, ws: Any, run_id: str) -> Mapping[str, Any]:
    for _ in range(200):
        await sql(sm, ws, "UPDATE hd_import_run SET next_run_at = now() WHERE state <> 'failed'")
        await framework.run_due(sm, importers_of(c))
        row = await run_row(sm, ws, run_id)
        if row["state"] in ("done", "failed"):
            return row
    raise AssertionError("the run never ended")


async def imported(sm: Sm, ws: Any) -> dict[str, Any]:
    tickets = await sql(sm, ws, "SELECT source_id FROM hd_ticket WHERE source = 'zendesk' "
                        "ORDER BY source_id")  # fmt: skip
    messages = await sql(
        sm, ws, "SELECT m.channel_message_id, m.kind, left(m.body, 60) AS body FROM hd_message m "
        "JOIN hd_ticket t "
        "ON t.id = m.ticket_id WHERE t.source = 'zendesk' ORDER BY m.channel_message_id",
    )  # fmt: skip
    contacts = await sql(sm, ws, "SELECT external_id FROM hd_import_map WHERE kind = 'contact' "
                         "AND source = 'zendesk' ORDER BY external_id")  # fmt: skip
    return {
        "tickets": [t["source_id"] for t in tickets],
        "messages": [(m["channel_message_id"], m["kind"]) for m in messages],
        "bodies": [(m["channel_message_id"], m["kind"], m["body"]) for m in messages],
        "contacts": [c["external_id"] for c in contacts],
    }


async def members(sm: Sm, ws: Any) -> list[str]:
    return [r["email"] for r in await sql(sm, ws, "SELECT email FROM member ORDER BY email")]


# The full run


async def test_an_export_is_imported_through_the_real_writer(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    before = await members(sm, w["ws"])
    done = await ready(zd, w, export_files())
    assert done["state"] == "complete" and done["counts"]["tickets"] == 3
    assert any("no comments in the export" in x for x in done["warnings"])

    preview = ok(await zd.post(f"{I}/connections/{done['id']}/dry-run", headers=w["admin"],
                               json={}))  # fmt: skip
    assert preview["will_create"]["tickets"] == 3 and preview["will_create"]["contacts"] == 3
    assert any("no comments in the export" in x for x in preview["warnings"])
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_ticket WHERE source = 'zendesk'") == []

    run_id = await start(zd, w, done["connection"])
    row = await until_done(zd, sm, w["ws"], run_id)
    assert row["state"] == "done", row["last_error"]
    got = await imported(sm, w["ws"])
    assert got["tickets"] == ["101", "103", "104"]  # 102 is deleted in Zendesk
    assert got["contacts"] == ["1", "2", "3"]  # end-users only
    kinds = dict(got["messages"])
    assert kinds["1002"] == "note"  # a private comment: an internal note, never public
    assert all(k != "note" for m, k in got["messages"] if m != "1002")
    assert "1007" not in kinds  # neither text nor a file: counted, not imported

    # Zendesk agents and admins are never made CeDesk members (D-7).
    assert await members(sm, w["ws"]) == before

    # The ticket without comments is an open failure: noted, counted, never "complete".
    failures = await sql(sm, w["ws"], "SELECT external_id, category, last_error FROM "
                         "hd_import_failure WHERE run_id = :r", r=run_id)  # fmt: skip
    assert [(f["external_id"], f["category"]) for f in failures] == [("103", "incomplete")]
    assert "Comments absent from the Zendesk export" in failures[0]["last_error"]
    assert row["counts"]["losses"]["comments_absent"] == 1

    # Sign-off needs the incomplete ticket accepted, with a note.
    url = f"{I}/runs/{run_id}/sign-off"
    assert (await zd.post(url, headers=w["admin"], json={})).status_code == 409
    signed = ok(await zd.post(url, headers=w["admin"], json={
        "accept_exceptions": True, "note": "Ticket 103 was over 1 MB in Zendesk."}))  # fmt: skip
    assert signed["signed_off_at"]
    await end_runs(sm, w["ws"])


async def test_stopped_after_every_page_it_resumes_with_no_duplicates(
    zd: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    done = await ready(zd, w, export_files())
    run_id = await start(zd, w, done["connection"])
    clock = OnePagePerPass()
    monkeypatch.setattr(framework, "time", clock)
    real: Callable[..., Any] = repo.save_progress

    async def save_then_stop(*args: Any, **kw: Any) -> None:
        await real(*args, **kw)
        clock.saved = True

    monkeypatch.setattr(repo, "save_progress", save_then_stop)
    passes = 0
    for passes in range(1, 60):  # noqa: B007
        clock.saved = False
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await framework.run_due(sm, importers_of(zd), budget=20)
        row = await run_row(sm, w["ws"], run_id)
        if row["state"] == "done":
            break
    assert row["state"] == "done", row["last_error"]
    assert passes >= 6  # one page (one record) per pass, a new connector each time
    got = await imported(sm, w["ws"])
    assert got["tickets"] == ["101", "103", "104"] and got["contacts"] == ["1", "2", "3"]
    ids = [m for m, _ in got["messages"] if m]
    assert len(ids) == len(set(ids)) == 7
    await end_runs(sm, w["ws"])


async def test_the_same_export_again_creates_nothing(zd: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    first = await ready(zd, w, export_files())
    await until_done(zd, sm, w["ws"], await start(zd, w, first["connection"]))
    before = await imported(sm, w["ws"])

    again = await ready(zd, w, export_files())
    preview = ok(await zd.post(f"{I}/connections/{again['id']}/dry-run", headers=w["admin"],
                               json={}))  # fmt: skip
    assert preview["will_create"]["tickets"] == 0 and preview["will_create"]["contacts"] == 0
    row = await until_done(zd, sm, w["ws"], await start(zd, w, again["connection"]))
    assert row["state"] == "done", row["last_error"]
    assert row["counts"]["tickets"].get("created", 0) == 0
    assert row["counts"]["contacts"].get("created", 0) == 0
    assert await imported(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


# The same account by API then by export


async def api_connection(c: AsyncClient, w: dict[str, Any], subdomain: str = "acme") -> Any:
    return ok(await c.post(f"{I}/connections", headers=w["admin"], json={
        "source": "zendesk", "settings": {"subdomain": subdomain},
        "credentials": {"email": "sam@acme.test", "token": "T-1234"}}), 201)  # fmt: skip


async def test_the_same_account_by_api_then_by_export_is_matched_not_duplicated(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    conn = await api_connection(zd, w)
    row = await until_done(zd, sm, w["ws"], await start(zd, w, conn, kinds=["contacts", "tickets"]))
    assert row["state"] == "done", row["last_error"]
    by_api = await imported(sm, w["ws"])
    assert by_api["tickets"] == ["101", "103", "104"]

    done = await ready(zd, w, export_files())  # the same account: allowed
    preview = ok(await zd.post(f"{I}/connections/{done['id']}/dry-run", headers=w["admin"],
                               json={}))  # fmt: skip
    assert preview["will_create"]["tickets"] == 0
    row = await until_done(zd, sm, w["ws"], await start(zd, w, done["connection"]))
    assert row["state"] == "done", row["last_error"]
    assert row["counts"]["tickets"].get("created", 0) == 0
    after = await imported(sm, w["ws"])
    assert after["tickets"] == by_api["tickets"]
    # No message twice. One note is new, on purpose: the export keeps a custom field the
    # account no longer defines (under its id), which the API importer leaves out.
    added = [b for b in after["bodies"] if b not in by_api["bodies"]]
    assert [(k, body) for _, k, body in added] == [
        ("system", "Updated from Zendesk: fields: zendesk_field_599"),
    ]  # fmt: skip
    assert [m for m in after["messages"] if m[0]] == [m for m in by_api["messages"] if m[0]]
    await end_runs(sm, w["ws"])


# One Zendesk account per workspace (temporary, until Phase 5)


async def test_a_different_account_is_refused_at_upload_before_anything_is_written(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    first = await ready(zd, w, export_files())
    await until_done(zd, sm, w["ws"], await start(zd, w, first["connection"]))
    before = await imported(sm, w["ws"])

    files = {n: other_account(d) for n, d in export_files().items()}
    upload, r = await uploaded(zd, w, files)
    assert r.status_code == 422
    said = r.json()["error"]["message"]
    assert "globex.zendesk.com" in said and "acme.zendesk.com" in said
    assert "isn't supported yet" in said
    state = ok(await zd.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "receiving" and state["problems"]
    r = await zd.post(f"{I}/connections/{upload['id']}/run", headers=w["admin"], json={})
    assert r.status_code in (409, 422)
    assert await imported(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_a_different_account_is_refused_at_run_when_its_data_came_later(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    """An export of acme is uploaded (nothing imported yet), then globex is imported by API:
    the acme export can no longer start."""
    sm = app_sessionmaker
    w = await desk(zd, sm)
    done = await ready(zd, w, export_files())
    conn = await api_connection(zd, w, "globex")
    row = await until_done(zd, sm, w["ws"], await start(zd, w, conn, kinds=["contacts"]))
    assert row["state"] == "done", row["last_error"]
    before = await imported(sm, w["ws"])
    r = await zd.post(f"{I}/connections/{done['id']}/run", headers=w["admin"], json={})
    assert r.status_code == 409
    assert "more than one Zendesk account" in r.json()["error"]["message"]
    runs = await sql(sm, w["ws"], "SELECT id FROM hd_import_run WHERE connection_id = :c",
                     c=done["id"])  # fmt: skip
    assert runs == [] and await imported(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_an_api_import_of_another_account_is_refused_after_an_export(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    first = await ready(zd, w, export_files())
    await until_done(zd, sm, w["ws"], await start(zd, w, first["connection"]))
    conn = await api_connection(zd, w, "globex")
    r = await zd.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"], json={})
    assert r.status_code == 409 and "acme.zendesk.com" in r.json()["error"]["message"]
    await end_runs(sm, w["ws"])


async def test_a_second_api_account_is_refused_and_the_same_account_again_is_allowed(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    first = await api_connection(zd, w, "acme")
    row = await until_done(
        zd, sm, w["ws"], await start(zd, w, first, kinds=["contacts", "tickets"])
    )
    assert row["state"] == "done", row["last_error"]
    before = await imported(sm, w["ws"])

    other = await api_connection(zd, w, "globex")
    r = await zd.post(f"{I}/connections/{other['id']}/run", headers=w["admin"], json={})
    assert r.status_code == 409
    said = r.json()["error"]["message"]
    assert "acme.zendesk.com" in said and "globex.zendesk.com" in said
    runs = await sql(sm, w["ws"], "SELECT id FROM hd_import_run WHERE connection_id = :c",
                     c=other["id"])  # fmt: skip
    assert runs == [] and await imported(sm, w["ws"]) == before

    again = await api_connection(zd, w, "acme")  # the same account: allowed, no duplicates
    row = await until_done(
        zd, sm, w["ws"], await start(zd, w, again, kinds=["contacts", "tickets"])
    )
    assert row["state"] == "done", row["last_error"]
    assert (await imported(sm, w["ws"]))["tickets"] == before["tickets"]
    await end_runs(sm, w["ws"])


async def test_a_workspace_with_no_zendesk_account_yet_is_allowed(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    files = {n: other_account(d) for n, d in export_files().items()}
    done = await ready(zd, w, files)
    row = await until_done(zd, sm, w["ws"], await start(zd, w, done["connection"]))
    assert row["state"] == "done", row["last_error"]
    assert (await imported(sm, w["ws"]))["tickets"] == ["101", "103", "104"]
    await end_runs(sm, w["ws"])


# Attachments


async def test_a_file_that_needs_sign_in_is_a_link_and_its_ticket_incomplete(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    zd.files.answer = lambda r: httpx.Response(403)  # type: ignore[attr-defined]
    done = await ready(zd, w, export_files())
    row = await until_done(zd, sm, w["ws"], await start(zd, w, done["connection"]))
    assert row["state"] == "done", row["last_error"]
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_attachment") == []
    links = await sql(sm, w["ws"], "SELECT m.body FROM hd_message m JOIN hd_ticket t ON "
                      "t.id = m.ticket_id WHERE t.source_id = '101' AND m.kind = 'system' "
                      "AND m.body LIKE '%refund-proof.png%'")  # fmt: skip
    assert len(links) == 1 and "can't be read by the importer" in links[0]["body"]
    failures = await sql(sm, w["ws"], "SELECT external_id, last_error FROM hd_import_failure "
                         "WHERE run_id = :r ORDER BY external_id", r=run_id_of(row))  # fmt: skip
    assert [f["external_id"] for f in failures] == ["101", "103"]
    assert "Files kept as links" in failures[0]["last_error"]
    assert row["counts"]["losses"]["file_no_access"] >= 1
    await end_runs(sm, w["ws"])


def run_id_of(row: Mapping[str, Any]) -> Any:
    return row["id"]


async def test_files_are_copied_when_zendesk_serves_them(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    done = await ready(zd, w, export_files())
    row = await until_done(zd, sm, w["ws"], await start(zd, w, done["connection"]))
    assert row["state"] == "done", row["last_error"]
    files = await sql(sm, w["ws"], "SELECT name, size FROM hd_attachment ORDER BY name")
    assert [f["name"] for f in files] == ["refund-proof.png"]
    await end_runs(sm, w["ws"])


# Behind its flag; the API importer untouched


async def test_the_format_is_refused_while_the_flag_is_off(app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    off = Settings(sign_in_limit=100_000, import_file_uploads=True)
    async with make_client(sm, off, Files()) as c:
        w = await desk(c, sm)
        r = await begin(c, w, export_files())
        assert r.status_code == 422 and "isn't available" in r.json()["error"]["message"]
        assert await sql(sm, w["ws"], "SELECT 1 FROM hd_import_connection") == []
        # The API importer is not behind this flag.
        conn = await api_connection(c, w)
        row = await until_done(c, sm, w["ws"], await start(c, w, conn, kinds=["tickets"]))
        assert row["state"] == "done", row["last_error"]
        await end_runs(sm, w["ws"])


async def test_the_lookup_cache_is_removed_with_the_files(
    zd: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    done = await ready(zd, w, export_files())
    assert list((tmp_path / "index").glob("*.sqlite"))  # built by the check
    row = await until_done(zd, sm, w["ws"], await start(zd, w, done["connection"]))
    assert row["state"] == "done", row["last_error"]
    assert list((tmp_path / "index").glob("*.sqlite")) == []  # the run ended: files deleted
    await end_runs(sm, w["ws"])


# A link that isn't a web address: the Admin decides


def bad_link_files() -> dict[str, bytes]:
    data = (EXPORT / "tickets.ndjson").read_bytes()
    found = re.search(rb'"content_url": ?"([^"]*)"', data)
    assert found is not None
    return export_files(**{"tickets.ndjson": data.replace(found.group(1), b"https://[bad-url")})


async def test_a_bad_link_is_the_admins_choice_and_the_ticket_keeps_it(
    zd: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(zd, sm)
    upload, refused = await uploaded(zd, w, bad_link_files())
    assert refused.status_code == 422 and "valid web addresses" in refused.text
    state = ok(await zd.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "receiving"
    [problem] = state["problems"]
    assert problem["code"] == "bad_attachment_links" and problem["acceptable"] is True
    nope = await zd.post(f"{UP}/{upload['id']}/complete", headers=w["admin"],
                         json={"accept": ["no_such_problem"]})  # fmt: skip
    assert nope.status_code == 422
    done = ok(await zd.post(f"{UP}/{upload['id']}/complete", headers=w["admin"],
                            json={"accept": ["bad_attachment_links"]}))  # fmt: skip
    assert done["state"] == "complete" and not done["problems"]
    assert any("valid web addresses" in x for x in done["warnings"])
    row = await until_done(zd, sm, w["ws"], await start(zd, w, done["connection"]))
    assert row["state"] == "done", row["last_error"]
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_attachment") == []
    links = await sql(sm, w["ws"], "SELECT m.body FROM hd_message m JOIN hd_ticket t ON "
                      "t.id = m.ticket_id WHERE t.source_id = '101' AND m.kind = 'system' "
                      "AND m.body LIKE '%refund-proof.png%'")  # fmt: skip
    assert len(links) == 1
    await end_runs(sm, w["ws"])
