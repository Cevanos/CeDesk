"""Uploaded export files imported end to end (import plan Phase 1), RLS on.

The test-only format `test-fixture-v1` runs through the real framework and writer, as an API
source does: contacts, tickets with their messages and a file kept inside the ZIP. Then:
stopped after every page (a new worker each time) it resumes at the saved offset with no
duplicates; a crash between writing a page and saving its cursor loses nothing and makes
nothing twice; running the same files again creates nothing; sync is refused; the parts
are deleted when the run ends or the connection is closed, and a run whose parts are gone
can't be resumed.
"""

from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework
from tests.db.helpers import Sm, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_uploads import importers_of, store_of, up, uploaded
from tests.db.test_imports import I, desk, end_runs, sql, start
from tests.support.fixture_format import fixture_format, fixture_zip

pytestmark = pytest.mark.db

__all__ = ["fixture_format", "up"]  # the fixtures, shared

NOTE = b"the attached file's bytes"


async def until_done(c: AsyncClient, sm: Sm, ws: Any, run_id: str, passes: int = 200) -> int:
    """Worker passes until the run ends; how many it took."""
    for n in range(1, passes + 1):
        await sql(sm, ws, "UPDATE hd_import_run SET next_run_at = now() WHERE state <> 'failed'")
        await framework.run_due(sm, importers_of(c))
        row = await run_row(sm, ws, run_id)
        if row["state"] in ("done", "failed"):
            return n
    raise AssertionError("the run never ended")


async def imported(sm: Sm, ws: Any) -> dict[str, Any]:
    tickets = await sql(sm, ws, "SELECT source_id FROM hd_ticket WHERE source = 'csv'")
    messages = await sql(
        sm, ws, "SELECT m.channel_message_id FROM hd_message m JOIN hd_ticket t "
        "ON t.id = m.ticket_id WHERE t.source = 'csv' AND m.channel_message_id IS NOT NULL",
    )  # fmt: skip
    contacts = await sql(sm, ws, "SELECT external_id FROM hd_import_map WHERE kind = 'contact'")
    return {
        "tickets": [t["source_id"] for t in tickets],
        "messages": [m["channel_message_id"] for m in messages],
        "contacts": [c["external_id"] for c in contacts],
    }


class OnePagePerPass:
    """`time` for the framework: the clock stands still until a page is saved, then jumps
    past any budget, so a worker pass writes exactly one page and gives the run back (other
    workspaces in the shared test database cost nothing). Every pass builds a new connector,
    so each page is read from the saved cursor, as after a worker restart."""

    def __init__(self) -> None:
        self.saved = False

    def monotonic(self) -> float:
        return 1e9 if self.saved else 0.0


async def test_an_upload_is_imported_through_the_real_writer(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    done = await uploaded(up, w, {"export.zip": fixture_zip(12, 9, attachment=NOTE)})
    run_id = await start(up, w, done["connection"])
    await until_done(up, sm, w["ws"], run_id)

    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "done", row["last_error"]
    assert row["counts"]["contacts"]["created"] == 12
    assert row["counts"]["tickets"]["created"] == 9
    got = await imported(sm, w["ws"])
    assert sorted(got["tickets"]) == sorted(f"t{i}" for i in range(9))
    assert len(got["messages"]) == len(set(got["messages"])) == 18
    assert len(got["contacts"]) == 12

    # The ZIP member became a real attachment of the first message of each ticket.
    files = await sql(sm, w["ws"], "SELECT object_key, name, size FROM hd_attachment")
    assert len(files) == 9 and {f["name"] for f in files} == {"note.txt"}
    assert all(store_of(up).objects[f["object_key"]] == NOTE for f in files)

    # The run ended: the parts are deleted and the connection closed, its history kept.
    assert store_of(up).parts(done["id"]) == []
    conn = await sql(sm, w["ws"], "SELECT state, settings FROM hd_import_connection "
                     "WHERE id = :c", c=done["id"])  # fmt: skip
    assert conn[0]["state"] == "closed" and conn[0]["settings"]["files"]
    kinds = [e["kind"] for e in await sql(sm, w["ws"], "SELECT kind FROM hd_import_event "
                                          "WHERE connection_id = :c ORDER BY created_at",
                                          c=done["id"])]  # fmt: skip
    assert kinds == ["connected", "started", "finished", "credentials_deleted"]
    await end_runs(sm, w["ws"])


async def test_stopped_after_every_page_it_resumes_with_no_duplicates(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    monkeypatch.setattr(rules, "PAGE_MAX", 4)
    done = await uploaded(up, w, {"export.zip": fixture_zip(10, 13, attachment=NOTE)})
    run_id = await start(up, w, done["connection"])

    clock = OnePagePerPass()
    monkeypatch.setattr(framework, "time", clock)
    real: Callable[..., Any] = repo.save_progress

    async def save_then_stop(*args: Any, **kw: Any) -> None:
        await real(*args, **kw)
        clock.saved = True

    monkeypatch.setattr(repo, "save_progress", save_then_stop)
    cursors = []
    for _ in range(40):
        clock.saved = False
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await framework.run_due(sm, importers_of(up), budget=20)
        row = await run_row(sm, w["ws"], run_id)
        cursors.append(dict(row["cursor"]))
        if row["state"] == "done":
            break
    assert row["state"] == "done", row["last_error"]
    # One page per pass: contacts 4 + 4 (+2 on the last page, which ends the kind), tickets
    # 4 + 4 + 4 (+1): the saved offsets move forward page by page.
    pages = [c["page"] for c in cursors if "page" in c]
    assert len(pages) == 5 and all({"offset", "line"} <= set(p) for p in pages)
    assert [p["line"] for p in pages] == [4, 8, 4, 8, 12]
    assert len(cursors) >= 7

    got = await imported(sm, w["ws"])
    assert sorted(got["tickets"]) == sorted(f"t{i}" for i in range(13))
    assert len(got["messages"]) == len(set(got["messages"])) == 26
    # 10 contacts, and the requesters of tickets 10-12 (contacts c10-c12), each once.
    assert sorted(got["contacts"]) == sorted(f"c{i}" for i in range(13))
    assert len(await sql(sm, w["ws"], "SELECT id FROM hd_attachment")) == 13
    await end_runs(sm, w["ws"])


async def test_a_crash_between_writing_a_page_and_saving_its_cursor_loses_nothing(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    monkeypatch.setattr(rules, "PAGE_MAX", 5)
    done = await uploaded(up, w, {"export.zip": fixture_zip(6, 17)})
    run_id = await start(up, w, done["connection"], kinds=["tickets"])

    real: Callable[..., Any] = repo.save_progress
    saved = {"n": 0}

    async def crash_on_the_third_page(*args: Any, **kw: Any) -> None:
        saved["n"] += 1
        if saved["n"] == 3:
            raise RuntimeError("worker killed")  # the page's transaction rolls back
        await real(*args, **kw)

    monkeypatch.setattr(repo, "save_progress", crash_on_the_third_page)
    await until_done(up, sm, w["ws"], run_id)
    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "failed" and row["cursor"]["page"]["offset"] > 0
    assert len((await imported(sm, w["ws"]))["tickets"]) == 10  # two pages saved, one lost

    monkeypatch.setattr(repo, "save_progress", real)
    ok(await up.post(f"{I}/runs/{run_id}/resume", headers=w["admin"]), 202)
    await until_done(up, sm, w["ws"], run_id)
    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "done", row["last_error"]
    got = await imported(sm, w["ws"])
    assert sorted(got["tickets"]) == sorted(f"t{i}" for i in range(17))
    assert len(got["messages"]) == len(set(got["messages"])) == 34
    await end_runs(sm, w["ws"])


async def test_the_same_files_again_create_nothing(up: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    data = fixture_zip(5, 7)
    first = await uploaded(up, w, {"export.zip": data})
    await until_done(up, sm, w["ws"], await start(up, w, first["connection"]))
    before = await imported(sm, w["ws"])

    again = await uploaded(up, w, {"export.zip": data})
    preview = ok(await up.post(f"{I}/connections/{again['id']}/dry-run", headers=w["admin"],
                               json={}))  # fmt: skip
    assert preview["will_create"]["tickets"] == 0
    run_id = await start(up, w, again["connection"])
    await until_done(up, sm, w["ws"], run_id)
    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "done"
    assert row["counts"]["tickets"].get("created", 0) == 0
    assert row["counts"]["contacts"].get("created", 0) == 0
    assert await imported(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_sync_is_refused_for_uploaded_files(up: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    done = await uploaded(up, w, {"export.zip": fixture_zip(1, 1)})
    r = await up.post(f"{I}/connections/{done['id']}/run", headers=w["admin"],
                      json={"sync": True})  # fmt: skip
    assert r.status_code == 422 and "can't keep syncing" in r.json()["error"]["message"]
    assert await sql(sm, w["ws"], "SELECT id FROM hd_import_run") == []
    connector = await framework.open_connector(importers_of(up), w["ws"], await _conn(sm, w, done))
    with pytest.raises(rules.SourceError, match="can't keep syncing"):
        await connector.changed_tickets(None, None)  # type: ignore[attr-defined, arg-type]


async def _conn(sm: Sm, w: dict[str, Any], done: dict[str, Any]) -> Any:
    rows = await sql(sm, w["ws"], "SELECT * FROM hd_import_connection WHERE id = :c",
                     c=done["id"])  # fmt: skip
    return rows[0]


async def test_closing_deletes_the_parts_and_a_run_without_them_cant_resume(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    closed = await uploaded(up, w, {"export.zip": fixture_zip(2, 2)})
    assert store_of(up).parts(closed["id"])
    r = await up.post(f"{I}/connections/{closed['id']}/close", headers=w["admin"])
    assert r.status_code == 204
    assert store_of(up).parts(closed["id"]) == []

    # A failed run whose parts storage lost: resume is refused before anything is queued.
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    failed = await uploaded(up, w, {"export.zip": fixture_zip(0, 3)})
    run_id = await start(up, w, failed["connection"], kinds=["tickets"])
    await sql(sm, w["ws"], "UPDATE hd_import_run SET state = 'failed' WHERE id = :r", r=run_id)
    for key in store_of(up).parts(failed["id"]):
        del store_of(up).objects[key]
    r = await up.post(f"{I}/runs/{run_id}/resume", headers=w["admin"])
    assert r.status_code == 409 and "no longer stored" in r.json()["error"]["message"]
    assert (await run_row(sm, w["ws"], run_id))["state"] == "failed"
    await end_runs(sm, w["ws"])


async def test_a_part_lost_mid_run_fails_the_run_with_a_clear_message(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    done = await uploaded(up, w, {"export.zip": fixture_zip(1, 2)})
    run_id = await start(up, w, done["connection"])
    for key in store_of(up).parts(done["id"]):
        del store_of(up).objects[key]
    await until_done(up, sm, w["ws"], run_id)
    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "failed" and "no longer stored" in row["last_error"]
    await end_runs(sm, w["ws"])
