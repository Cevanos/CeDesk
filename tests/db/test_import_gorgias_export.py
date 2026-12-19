"""Gorgias export files end to end (Gorgias plan G-4 to G-9), with RLS on: uploaded through
the API, checked, imported by the worker through the shared writer; with the API importer
(`test_import_gorgias.py`'s mock Gorgias) on the same workspace for the cross-mode cases.

The export files are SYNTHETIC (`fixtures/imports/gorgias/export/SYNTHETIC/`, see its
README): built from Gorgias's documented column lists, not real exports.
"""

import io
import zipfile
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.helpdesk.domain import import_files as file_rules
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.domain.imports import SourceConnector
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework, gorgias, gorgias_export
from cedesk.helpdesk.service.imports import gorgias_parse as parse
from cedesk.helpdesk.service.imports.file_source import open_file_source
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_file_source import OnePagePerPass
from tests.db.test_import_gorgias import CREDENTIALS, KEY, Gorgias, persisted
from tests.db.test_import_uploads import PART, UP, MemoryStore, complete, send
from tests.db.test_imports import I, desk, end_runs, sql
from tests.unit.test_import_gorgias import allow
from tests.unit.test_import_gorgias_export import fixture

pytestmark = pytest.mark.db

ON = Settings(sign_in_limit=100_000, import_file_uploads=True, import_gorgias_export=True)
OFF = Settings(sign_in_limit=100_000, import_file_uploads=True)
TEAMS = ("10", "11")
API_KINDS = ["contacts", "tickets", "replies"]


def make_client(sm: Sm, settings: Settings) -> AsyncClient:
    app = create_app(settings)
    app.state.sessionmaker = sm
    store = MemoryStore()
    limits = Limits(part_bytes=PART * 64)
    api = Gorgias()  # the API's mock; file mode must never reach it (asserted)
    outbound: list[httpx.Request] = []

    async def build(source: str, conn: Mapping[str, Any], secret: str | None) -> SourceConnector:
        if file_rules.is_file_mode(conn):
            found = await open_file_source(store, conn, limits, source)
            found.http_transport = httpx.MockTransport(
                lambda r: outbound.append(r) or httpx.Response(500))  # fmt: skip
            return found
        assert source == "gorgias" and secret is not None and KEY in secret
        return gorgias.make(dict(conn), CREDENTIALS, transport=httpx.MockTransport(api),
                            guard=allow)  # fmt: skip

    app.state.importers = framework.make_importers(
        settings.secret_key.get_secret_value(), store, build=build, limits=limits,
        gorgias_export=settings.import_gorgias_export,
    )  # fmt: skip
    c = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    c.desk_app = app  # type: ignore[attr-defined]
    c.api = api  # type: ignore[attr-defined]
    c.outbound = outbound  # type: ignore[attr-defined]
    return c


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gorgias_export, "index_dir", lambda: tmp_path / "index")


@pytest.fixture
async def gx(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    async with make_client(app_sessionmaker, ON) as c:
        yield c


def api_of(c: AsyncClient) -> Gorgias:
    found: Gorgias = c.api  # type: ignore[attr-defined]
    return found


def importers_of(c: AsyncClient) -> framework.Importers:
    found: framework.Importers = c.desk_app.state.importers  # type: ignore[attr-defined]
    return found


async def workspace(c: AsyncClient, sm: Sm) -> dict[str, Any]:
    """Agent agent@acme.com is a member; old.agent@acme.com (in the export) is not."""
    w = await desk(c, sm)
    await add(c, w["admin"]["Authorization"].removeprefix("Bearer "), "agent@acme.com",
              "agent", "Gorgias Agent")  # fmt: skip
    return w


def both() -> dict[str, bytes]:
    return {"view.csv": fixture("view.csv"), "drilldown.csv": fixture("drilldown.csv")}


async def begin(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes],
                account: str | None = None) -> Any:  # fmt: skip
    listed = [{"name": n, "size": len(d)} for n, d in files.items()]
    body: dict[str, Any] = {"source": "gorgias", "format": gorgias_export.FORMAT_ID,
                            "files": listed}  # fmt: skip
    if account:
        body["account"] = account
    return await c.post(UP, headers=w["admin"], json=body)


async def uploaded(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes],
                   account: str | None = None) -> Any:  # fmt: skip
    upload = ok(await begin(c, w, files, account), 201)
    await send(c, w, upload, list(files.values()))
    return upload, await complete(c, w["admin"], upload["id"])


async def ready(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes]) -> dict[str, Any]:
    _, r = await uploaded(c, w, files)
    return ok(r)  # type: ignore[no-any-return]


async def start(c: AsyncClient, w: dict[str, Any], conn_id: str, **body: Any) -> Any:
    sent = {"team_map": {t: w["team"] for t in TEAMS}, **body}
    return await c.post(f"{I}/connections/{conn_id}/run", headers=w["admin"], json=sent)


async def until_done(c: AsyncClient, sm: Sm, ws: Any, run_id: str) -> Mapping[str, Any]:
    for _ in range(200):
        await sql(sm, ws, "UPDATE hd_import_run SET next_run_at = now() WHERE state <> 'failed'")
        await framework.run_due(sm, importers_of(c))
        row = await run_row(sm, ws, run_id)
        if row["state"] in ("done", "failed"):
            return row
    raise AssertionError("the run never ended")


async def run(c: AsyncClient, sm: Sm, w: dict[str, Any], conn_id: str,
              **body: Any) -> Mapping[str, Any]:  # fmt: skip
    row = await until_done(c, sm, w["ws"], ok(await start(c, w, conn_id, **body), 202)["id"])
    assert row["state"] == "done", row["last_error"]
    return row


async def by_file(c: AsyncClient, sm: Sm, w: dict[str, Any],
                  files: Mapping[str, bytes] | None = None) -> Mapping[str, Any]:  # fmt: skip
    done = await ready(c, w, files or both())
    return await run(c, sm, w, done["connection"]["id"])


async def by_api(c: AsyncClient, sm: Sm, w: dict[str, Any], **body: Any) -> Mapping[str, Any]:
    made = {"source": "gorgias", "settings": {"domain": "acme"}, "credentials": CREDENTIALS}
    r = await c.post(f"{I}/connections", headers=w["admin"], json=made)
    return await run(c, sm, w, ok(r, 201)["id"], kinds=API_KINDS, **body)


async def report(c: AsyncClient, w: dict[str, Any], run_id: Any) -> dict[str, Any]:
    return ok(await c.get(f"{I}/runs/{run_id}", headers=w["admin"]))  # type: ignore[no-any-return]


async def failures(sm: Sm, ws: UUID, run_id: Any) -> dict[str, str]:
    rows = await sql(sm, ws, "SELECT external_id, last_error AS error FROM hd_import_failure "
                     "WHERE run_id = :r",
                     r=run_id)  # fmt: skip
    return {r["external_id"]: r["error"] for r in rows}


def of(got: dict[str, Any], tid: str, key: str = "messages") -> list[dict[str, Any]]:
    return [m for m in got[key] if m["source_id"] == tid]


async def synthetic_history(sm: Sm, ws: UUID, tid: str) -> None:
    """A ticket whose history came from an export without message ids (what a supported
    message-bearing export would write: `gx:` ids). No documented export brings messages
    yet, so the state is set up directly."""
    [t] = await sql(sm, ws, "SELECT id FROM hd_ticket WHERE source = 'gorgias' AND "
                    "source_id = :s", s=tid)  # fmt: skip
    at = datetime(2025, 3, 1, 10, 30, tzinfo=UTC)
    [gid] = parse.synthetic_ids(tid, [(None, "customer", "public", "Where is it?")])
    await sql(sm, ws, "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, "
              "channel_message_id, created_at) VALUES (:wsid, :t, 'customer', 'Where is it?', "
              ":g, :at)", wsid=ws, t=t["id"], g=gid, at=at)  # fmt: skip


# The file import itself (G-4, G-5, G-6, G-8)


async def test_a_file_import_brings_ticket_details_and_says_it_is_not_a_full_history(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    done = await ready(gx, w, both())
    assert done["report"]["coverage"] == "metadata_only"
    assert done["warnings"][0] == gorgias_export.METADATA_ONLY
    row = await run(gx, sm, w, done["connection"]["id"])
    view = await report(gx, w, row["id"])
    assert view["outcome"] == "complete_with_exceptions", view
    losses = row["counts"]["losses"]
    assert losses["messages_not_in_export"] == 5 and losses["status_inferred"] == 5
    assert losses["message_direction_unknown"] == 3
    got = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in got["tickets"]] == ["100", "104", "300", "301", "302"]
    kinds = {m["kind"] for m in got["messages"]}
    assert kinds == {"system"}, kinds  # no customer, agent or note text was invented
    firsts = [m["body"] for m in got["messages"]]
    assert all("full history" not in b for b in firsts)
    assert any("without its messages" in b for b in firsts)
    for secret in ("I need a return label", "Here it is", "Hello?"):
        assert all(secret not in b for b in firsts)
    t = {x["source_id"]: x for x in got["tickets"]}
    assert t["100"]["assignee"] == "agent@acme.com"
    assert t["100"]["tags"][-2:] == ["vip-order", "refund"]
    assert t["104"]["status"] == "resolved" and t["100"]["status"] == "open"
    assert t["300"]["assignee"] is None
    assert t["300"]["fields"]["source_assignee"] == "Old Agent <old.agent@acme.com>"
    assert t["300"]["fields"]["order_number"] == "B-7"  # a "Ticket and customer fields" column
    assert t["300"]["fields"]["last_used_integration_name"] == "Chat"
    assert t["301"]["requester"].endswith("@gorgias.invalid")  # a placeholder, as the API's
    assert got["csat"] == [{"comment": None, "score": 4, "source": "gorgias", "source_id": "300"}]
    assert got["files"] == [] and got["replies"] == []
    members = await sql(sm, w["ws"], "SELECT email FROM member ORDER BY email")
    assert "old.agent@acme.com" not in [m["email"] for m in members]  # never a seat
    assert set(await failures(sm, w["ws"], row["id"])) == {"100", "104", "300", "301", "302"}
    assert gx.outbound == []  # type: ignore[attr-defined]
    assert api_of(gx).requests == []  # no Gorgias host, nor any other, was asked anything
    [conn] = await sql(sm, w["ws"], "SELECT credentials_sealed, settings FROM "
                       "hd_import_connection WHERE id = :c",
                       c=done["connection"]["id"])  # fmt: skip
    assert conn["credentials_sealed"] is None and KEY not in str(conn["settings"])
    await end_runs(sm, w["ws"])


async def test_the_format_is_refused_while_the_flag_is_off(app_sessionmaker: Sm) -> None:
    async with make_client(app_sessionmaker, OFF) as c:
        w = await desk(c, app_sessionmaker)
        r = await begin(c, w, both())
        assert r.status_code == 422 and "isn't available" in r.text


async def test_an_upload_of_another_account_is_refused(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)
    other = fixture("view.csv").replace(b"acme.gorgias.com", b"beta.gorgias.com")
    _, r = await uploaded(gx, w, {"view.csv": other})
    assert r.status_code == 422 and "one Gorgias account per CeDesk" in r.text
    _, r = await uploaded(gx, w, {"view.csv": fixture("view.csv")}, account="beta")
    assert r.status_code == 422 and "not beta" in r.text
    await end_runs(sm, w["ws"])


# Across modes (G-8): never merged by text or time, nothing lost, nothing twice


def without_enrichment(got: dict[str, Any], tid: str) -> list[dict[str, Any]]:
    return [m for m in of(got, tid) if not m["body"].startswith(ENRICHED)]


ENRICHED = "Added from a Gorgias export (nothing here was changed): "


async def test_api_then_an_overlapping_file_changes_nothing_and_adds_only_missing_fields(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)
    before = await persisted(sm, w["ws"])
    row = await by_file(gx, sm, w)
    after = await persisted(sm, w["ws"])
    for tid in ("100", "104"):  # in both: every message and value as it was
        assert without_enrichment(after, tid) == of(before, tid)
        [old], [new] = of(before, tid, "tickets"), of(after, tid, "tickets")
        assert {k: v for k, v in new.items() if k != "fields"} == {
            k: v for k, v in old.items() if k != "fields"}  # fmt: skip
        assert {k: new["fields"][k] for k in old["fields"]} == old["fields"]
        lines = [m["body"] for m in of(after, tid) if m["body"].startswith(ENRICHED)]
        assert len(lines) == 1 and "fields" in lines[0], lines  # what was added is said
    assert of(after, "100", "tickets")[0]["fields"]["last_used_integration_name"] == "Acme Mail"
    assert of(after, "100", "csat") == of(before, "100", "csat")
    assert [t["source_id"] for t in after["tickets"]] == ["100", "101", "104", "300", "301", "302"]
    assert row["counts"]["tickets"]["created"] == 3
    await end_runs(sm, w["ws"])


async def test_file_then_api_brings_every_message_older_notes_included(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w)
    await by_api(gx, sm, w)
    got = await persisted(sm, w["ws"])
    kinds = [(m["channel_message_id"], m["kind"]) for m in of(got, "100") if m["kind"] != "system"]
    assert kinds == [("1", "customer"), ("2", "agent"), ("3", "note")]  # nothing older is lost
    assert [t["source_id"] for t in got["tickets"]] == ["100", "101", "104", "300", "301", "302"]
    await end_runs(sm, w["ws"])


async def test_the_same_files_twice_create_nothing_and_say_so(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w)
    before = await persisted(sm, w["ws"])
    done = await ready(gx, w, both())
    assert any("imported before" in x for x in done["warnings"])
    row = await run(gx, sm, w, done["connection"]["id"])
    assert row["counts"]["tickets"]["created"] == 0 and row["counts"]["contacts"]["created"] == 0
    assert await persisted(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_a_partial_export_then_a_larger_one(gx: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    lines = fixture("view.csv").split(b"\r\n")
    await by_file(gx, sm, w, {"view.csv": b"\r\n".join(lines[:3]) + b"\r\n"})  # 100, 104
    first = await persisted(sm, w["ws"])
    row = await by_file(gx, sm, w)
    assert row["counts"]["tickets"]["created"] == 3
    got = await persisted(sm, w["ws"])
    for tid in ("100", "104"):
        assert of(got, tid) == of(first, tid)
    await end_runs(sm, w["ws"])


async def test_identical_bodies_and_times_with_different_ids_are_all_kept(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    same = {"public": True, "from_agent": False, "body_text": "Thanks!",
            "sender": {"email": "bo@example.com"},
            "created_datetime": "2025-03-07T11:00:00+00:00", "attachments": []}  # fmt: skip
    api_of(gx).messages["104"] = {"data": [{"id": 41, **same}, {"id": 42, **same}],
                                  "meta": {"next_cursor": None}}  # fmt: skip
    await by_api(gx, sm, w)
    await by_api(gx, sm, w)  # and again: still two
    got = await persisted(sm, w["ws"])
    ids = [m["channel_message_id"] for m in of(got, "104") if m["kind"] == "customer"]
    assert ids == ["41", "42"]
    await end_runs(sm, w["ws"])


async def test_api_import_onto_unreconciled_synthetic_history_is_blocked_before_writing(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w)
    await synthetic_history(sm, w["ws"], "100")
    before = await persisted(sm, w["ws"])
    row = await by_api(gx, sm, w)
    got = await persisted(sm, w["ws"])
    assert of(got, "100") == of(before, "100")  # no API message mixed in, nothing removed
    assert of(got, "100", "tickets") == of(before, "100", "tickets")
    assert row["counts"]["losses"]["cross_mode_conflict"] == 1
    noted = await failures(sm, w["ws"], row["id"])
    assert noted["100"] == parse.CROSS_MODE_CONFLICT
    assert (await report(gx, w, row["id"]))["outcome"] == "complete_with_exceptions"
    # The other tickets imported normally (104 had no messages from the file).
    assert [m["kind"] for m in of(got, "104") if m["kind"] != "system"] == []
    assert [t["source_id"] for t in got["tickets"]] == ["100", "101", "104", "300", "301", "302"]
    await end_runs(sm, w["ws"])


async def test_a_sync_look_never_merges_into_unreconciled_synthetic_history(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w, {"view.csv": b"\r\n".join(
        fixture("view.csv").split(b"\r\n")[:2]) + b"\r\n"})  # ticket 100 only  # fmt: skip
    await synthetic_history(sm, w["ws"], "100")
    row = await by_api(gx, sm, w, sync=True)
    before = await persisted(sm, w["ws"])
    api_of(gx).changed = True  # ticket 100 got a reply in Gorgias
    ok(await gx.post(f"{I}/runs/{row['id']}/sync-now", headers=w["admin"]), 202)
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await framework.run_due(sm, importers_of(gx))
    after = await persisted(sm, w["ws"])
    assert of(after, "100") == of(before, "100")
    noted = await failures(sm, w["ws"], row["id"])
    assert noted.get("100") == parse.CROSS_MODE_CONFLICT
    ok(await gx.post(f"{I}/runs/{row['id']}/sync-stop", headers=w["admin"]))
    await end_runs(sm, w["ws"])


async def test_stopped_after_every_page_it_resumes_with_no_duplicates(
    gx: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    done = await ready(gx, w, both())
    run_id = ok(await start(gx, w, done["connection"]["id"]), 202)["id"]
    clock = OnePagePerPass()
    monkeypatch.setattr(framework, "time", clock)
    real: Callable[..., Any] = repo.save_progress

    async def save_then_stop(*args: Any, **kw: Any) -> None:
        await real(*args, **kw)
        clock.saved = True

    monkeypatch.setattr(repo, "save_progress", save_then_stop)
    passes = 0
    for passes in range(1, 80):  # noqa: B007
        clock.saved = False
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await framework.run_due(sm, importers_of(gx), budget=20)
        row = await run_row(sm, w["ws"], run_id)
        if row["state"] == "done":
            break
    assert row["state"] == "done", row["last_error"]
    assert passes >= 9  # one record per pass: 4 contacts, 5 tickets
    got = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in got["tickets"]] == ["100", "104", "300", "301", "302"]
    firsts = [m for m in got["messages"] if m["kind"] == "system"]
    assert len(firsts) == 5  # one history line each, never twice
    await end_runs(sm, w["ws"])


async def test_an_abandoned_upload_and_a_finished_run_leave_no_index(
    gx: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    done = await ready(gx, w, both())
    await run(gx, sm, w, done["connection"]["id"])
    assert list((tmp_path / "index").glob("gx-*")) == []
    upload, _ = await uploaded(gx, w, {"view.csv": fixture("view.csv")})
    r = await gx.delete(f"{UP}/{upload['id']}", headers=w["admin"])
    assert r.status_code in (200, 204), r.text
    assert list((tmp_path / "index").glob("gx-*")) == []
    await end_runs(sm, w["ws"])


# Duplicate prevention, dataset by dataset (Gorgias plan G-10): the same records again, in
# any packaging, never make a second copy


def zipped(members: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


async def totals(sm: Sm, ws: UUID) -> dict[str, int]:
    [row] = await sql(sm, ws, "SELECT "
                      "(SELECT count(*) FROM hd_ticket WHERE source = 'gorgias') AS tickets, "
                      "(SELECT count(*) FROM hd_contact) AS contacts, "
                      "(SELECT count(*) FROM hd_message) AS messages, "
                      "(SELECT count(*) FROM hd_attachment) AS files, "
                      "(SELECT count(*) FROM hd_csat) AS csat, "
                      "(SELECT count(*) FROM hd_saved_reply) AS replies, "
                      "(SELECT count(*) FROM member) AS members")  # fmt: skip
    return dict(row)


async def shortcuts(sm: Sm, ws: UUID) -> list[str]:
    rows = await sql(sm, ws, "SELECT shortcut FROM hd_saved_reply ORDER BY shortcut")
    return [r["shortcut"] for r in rows]


def macros() -> dict[str, bytes]:
    return {"macros.csv": fixture("macros.csv")}


async def by_macro_file(c: AsyncClient, sm: Sm, w: dict[str, Any],
                        files: Mapping[str, bytes]) -> Mapping[str, Any]:  # fmt: skip
    _, r = await uploaded(c, w, files, account="acme")
    return await run(c, sm, w, ok(r)["connection"]["id"])


async def test_the_same_tickets_three_times_renamed_and_rezipped_add_nothing(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w)
    first = await totals(sm, w["ws"])
    before = await persisted(sm, w["ws"])
    again = [
        both(),  # twice
        both(),  # three times
        {"renamed-view.csv": fixture("view.csv"), "other.csv": fixture("drilldown.csv")},
        {"bundle.zip": zipped({"a/view.csv": fixture("view.csv")})},
        {"another.zip": zipped({"x.csv": fixture("drilldown.csv"), "y.csv": fixture("view.csv")})},
    ]
    for files in again:
        row = await by_file(gx, sm, w, files)
        assert row["counts"]["tickets"]["created"] == 0, files.keys()
        assert row["counts"]["contacts"]["created"] == 0, files.keys()
    assert await totals(sm, w["ws"]) == first
    assert await persisted(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_an_updated_export_adds_only_the_new_ticket(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w)
    before = await persisted(sm, w["ws"])
    view = fixture("view.csv")
    last = view.rstrip(b"\r\n").split(b"\r\n")[-1]
    extra = last.replace(b"/ticket/301", b"/ticket/399").replace(b"301,", b"399,", 1)
    row = await by_file(gx, sm, w, {"view.csv": view.rstrip(b"\r\n") + b"\r\n" + extra + b"\r\n"})
    assert row["counts"]["tickets"]["created"] == 1
    after = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in after["tickets"]] == ["100", "104", "300", "301", "302", "399"]
    for tid in ("100", "104", "300", "301", "302"):
        assert of(after, tid, "tickets") == of(before, tid, "tickets")
    await end_runs(sm, w["ws"])


async def test_a_second_gorgias_run_waits_for_the_first(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    one = await ready(gx, w, both())
    two = await ready(gx, w, {"other.csv": fixture("view.csv")})
    first = ok(await start(gx, w, one["connection"]["id"]), 202)
    r = await start(gx, w, two["connection"]["id"])
    assert r.status_code == 409 and "in progress" in r.text
    made = {"source": "gorgias", "settings": {"domain": "acme"}, "credentials": CREDENTIALS}
    api = ok(await gx.post(f"{I}/connections", headers=w["admin"], json=made), 201)
    r = await start(gx, w, api["id"], kinds=API_KINDS)
    assert r.status_code == 409  # nor the API, while the export is being written
    await until_done(gx, sm, w["ws"], first["id"])
    row = await run(gx, sm, w, two["connection"]["id"])  # once it has finished: allowed
    assert row["counts"]["tickets"]["created"] == 0
    await end_runs(sm, w["ws"])


async def test_two_workspaces_with_the_same_gorgias_ids_stay_apart(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    a = await workspace(gx, sm)
    b = await workspace(gx, sm)
    await by_file(gx, sm, a)
    other = fixture("view.csv").replace(b"acme.gorgias.com", b"beta.gorgias.com")
    await by_file(gx, sm, b, {"view.csv": other})
    got_a, got_b = await persisted(sm, a["ws"]), await persisted(sm, b["ws"])
    assert [t["source_id"] for t in got_a["tickets"]] == ["100", "104", "300", "301", "302"]
    assert [t["source_id"] for t in got_b["tickets"]] == ["100", "104", "300", "301"]
    assert len(got_a["contacts"]) >= len(got_b["contacts"])  # each its own, none shared
    await end_runs(sm, a["ws"])
    await end_runs(sm, b["ws"])


async def test_macros_become_saved_replies_once_in_any_packaging(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    before = await totals(sm, w["ws"])
    row = await by_macro_file(gx, sm, w, macros())
    assert row["counts"]["replies"]["created"] == 4
    assert await shortcuts(sm, w["ws"]) == ["refund-policy", "same-words", "same-words-again",
                                            "shipping-times"]  # fmt: skip
    for files in (macros(), macros(), {"renamed.csv": fixture("macros.csv")},
                  {"m.zip": zipped({"exports/macros.csv": fixture("macros.csv")})}):  # fmt: skip
        row = await by_macro_file(gx, sm, w, files)
        assert row["counts"]["replies"]["created"] == 0
    after = await totals(sm, w["ws"])
    assert after["replies"] == before["replies"] + 4
    assert after["tickets"] == 0 and after["members"] == before["members"]
    assert gx.outbound == []  # type: ignore[attr-defined]
    await end_runs(sm, w["ws"])


async def test_api_macros_then_the_macro_export_meet_on_the_same_id(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)
    api = await shortcuts(sm, w["ws"])
    assert "refund-policy" in api and len(api) == 5
    row = await by_macro_file(gx, sm, w, macros())
    assert row["counts"]["replies"]["created"] == 3  # 13, 15, 16; 7 came from the API
    added = ["same-words", "same-words-again", "shipping-times"]
    assert await shortcuts(sm, w["ws"]) == sorted([*api, *added])
    await end_runs(sm, w["ws"])


async def test_the_macro_export_then_api_macros_add_only_the_others(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_macro_file(gx, sm, w, macros())
    await by_api(gx, sm, w)
    got = await shortcuts(sm, w["ws"])
    assert got.count("refund-policy") == 1 and "refund-policy-2" not in got
    assert len(got) == 8  # 4 from the file, 4 more from the API (7 is the same macro)
    await end_runs(sm, w["ws"])


# Enrichment of tickets already here (Gorgias plan §23): only what is missing is added


def drilldown() -> dict[str, bytes]:
    return {"drilldown.csv": fixture("drilldown.csv")}


def enrichment_lines(got: dict[str, Any], tid: str) -> list[str]:
    return [m["body"] for m in of(got, tid) if m["body"].startswith(ENRICHED)]


async def doubled_emails(sm: Sm, ws: UUID) -> list[Any]:
    return await sql(sm, ws, "SELECT lower(email) AS e FROM hd_contact GROUP BY lower(email) "
                             "HAVING count(*) > 1")  # fmt: skip


async def test_analytics_then_view_fills_gaps_and_keeps_every_local_change(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w, drilldown())  # 300 and 302, fewer columns
    [t] = await sql(sm, w["ws"], "SELECT id FROM hd_ticket WHERE source_id = '300'")
    # Two CeDesk changes and a local note, which the next import must keep:
    await sql(sm, w["ws"], "UPDATE hd_ticket SET priority = 'urgent', fields = fields || "
              "'{\"last_used_integration_name\": \"Edited here\"}'::jsonb WHERE id = :t",
              t=t["id"])  # fmt: skip
    await sql(sm, w["ws"], "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, "
              "created_at) VALUES (:wsid, :t, 'note', 'Local note', now())",
              wsid=w["ws"], t=t["id"])  # fmt: skip
    before = await persisted(sm, w["ws"])
    row = await by_file(gx, sm, w, {"view.csv": fixture("view.csv")})
    assert row["counts"]["tickets"]["created"] == 3  # 100, 104, 301; 300 is reused
    got = await persisted(sm, w["ws"])
    [old], [new] = of(before, "300", "tickets"), of(got, "300", "tickets")
    assert new["priority"] == "urgent" and new["tags"] == old["tags"]  # not the view's
    assert new["fields"]["last_used_integration_name"] == "Edited here"
    assert new["fields"]["order_number"] == "B-7"  # missing here: added
    assert [m["body"] for m in of(got, "300") if m["kind"] == "note"] == ["Local note"]
    assert len(enrichment_lines(got, "300")) == 1
    await by_file(gx, sm, w, {"view.csv": fixture("view.csv")})  # again: nothing more
    assert await persisted(sm, w["ws"]) == got
    await end_runs(sm, w["ws"])


async def test_a_missing_rating_is_added_once_and_an_existing_one_is_never_replaced(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w)
    await sql(sm, w["ws"], "DELETE FROM hd_csat WHERE ticket_id = "
              "(SELECT id FROM hd_ticket WHERE source_id = '300')")  # fmt: skip
    await by_file(gx, sm, w, {"view.csv": fixture("view.csv")})
    await by_file(gx, sm, w, {"renamed.csv": fixture("view.csv")})
    got = await persisted(sm, w["ws"])
    assert [c["score"] for c in of(got, "300", "csat")] == [4]
    assert ["satisfaction rating" in x for x in enrichment_lines(got, "300")] == [True]
    await sql(sm, w["ws"], "UPDATE hd_csat SET score = 1 WHERE ticket_id = "
              "(SELECT id FROM hd_ticket WHERE source_id = '300')")  # fmt: skip
    await by_file(gx, sm, w, both())
    assert [c["score"] for c in of(await persisted(sm, w["ws"]), "300", "csat")] == [1]
    await end_runs(sm, w["ws"])


async def test_view_then_overlapping_analytics_exports_add_no_ticket_and_no_message(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w, {"view.csv": fixture("view.csv")})
    row = await by_file(gx, sm, w, drilldown())
    assert row["counts"]["tickets"]["created"] == 1  # 302 only
    first = await totals(sm, w["ws"])
    lines = fixture("drilldown.csv").split(b"\r\n")
    overlap = b"\r\n".join([lines[0], lines[2], lines[3]]) + b"\r\n"  # 300 again, 302 again
    for files in ({"march.csv": overlap}, {"april.csv": fixture("drilldown.csv")}):
        row = await by_file(gx, sm, w, files)
        assert row["counts"]["tickets"]["created"] == 0
        assert row["counts"]["losses"]["message_direction_unknown"] >= 1
    assert await totals(sm, w["ws"]) == first
    got = await persisted(sm, w["ws"])
    assert {m["kind"] for m in got["messages"]} == {"system"}  # no text ever shown
    await end_runs(sm, w["ws"])


async def test_customers_stay_one_per_email_across_both_modes(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)
    await by_file(gx, sm, w)
    await by_api(gx, sm, w)
    await by_file(gx, sm, w, {"again.csv": fixture("view.csv")})
    assert await doubled_emails(sm, w["ws"]) == []
    v = await persisted(sm, w["ws"])
    other = await workspace(gx, sm)
    await by_file(gx, sm, other)
    await by_api(gx, sm, other)
    assert await doubled_emails(sm, other["ws"]) == []
    assert len((await persisted(sm, other["ws"]))["contacts"]) == len(v["contacts"])
    await end_runs(sm, w["ws"])
    await end_runs(sm, other["ws"])
