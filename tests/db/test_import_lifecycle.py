"""The import lifecycle sweep (import plan Phase 2). Real PostgreSQL with RLS on.

- report mode (the default) deletes nothing: it audits what it would close, once a day;
- enforce mode closes due connections: credentials and stored files deleted, a
  `credentials_deleted` event with the reason, an audit entry by the server;
- a run in progress, waiting or leased is never touched; a connection or run someone else
  holds locked (a sync-stop, a worker) is skipped until the next pass;
- a sync stale for 7 days is stopped; an Admin can extend a sync 30 days (audited);
- `GET /imports/connections/{id}` shows until when; another workspace sees nothing.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.import_lifecycle import Mode, Policy
from cedesk.helpdesk.service.imports import framework
from cedesk.helpdesk.service.imports.lifecycle import sweep
from cedesk.storage import ObjectMissing
from tests.db.helpers import Sm, ok
from tests.db.test_import_credentials import Keyed, keyed_importers
from tests.db.test_import_failures import im, pass_, run_row
from tests.db.test_import_uploads import begin_upload, importers_of, put, sha, split, up
from tests.db.test_imports import I, desk, end_runs, sql, start, upload
from tests.support.fixture_format import fixture_format

pytestmark = pytest.mark.db

__all__ = ["fixture_format", "im", "up"]  # the fixtures, shared

DAY = timedelta(days=1)
P = Policy()


async def connected(im: AsyncClient, sm: Sm) -> tuple[Keyed, framework.Importers, Any, Any]:
    src = Keyed(tickets=3)
    importers = keyed_importers(im, src)
    w = await desk(im, sm)
    conn = ok(await im.post(f"{I}/connections", headers=w["admin"], json={
        "source": "zendesk", "settings": {"subdomain": "acme"},
        "credentials": {"token": "key-1234"}}), 201)  # fmt: skip
    return src, importers, w, conn


async def conn_row(sm: Sm, ws: Any, conn_id: str) -> Mapping[str, Any]:
    return (await sql(sm, ws, "SELECT * FROM hd_import_connection WHERE id = :i", i=conn_id))[0]


async def events(sm: Sm, ws: Any, kind: str) -> list[Mapping[str, Any]]:
    return await sql(
        sm, ws, "SELECT * FROM hd_import_event WHERE kind = :k ORDER BY created_at", k=kind
    )


async def audits(sm: Sm, ws: Any, action: str) -> list[Mapping[str, Any]]:
    return await sql(sm, ws, "SELECT * FROM hd_audit WHERE action = :a ORDER BY seq", a=action)


async def run_once(
    sm: Sm, importers: framework.Importers, ws: Any, mode: Mode, now: datetime | None = None
) -> Any:
    return await sweep(sm, importers.store, P, mode, now=now, workspace_ids=[ws])


async def failed_run(im: AsyncClient, sm: Sm) -> tuple[Any, ...]:
    """A connection whose run failed (its key was revoked mid-run)."""
    src = Keyed(tickets=12)
    importers = keyed_importers(im, src)
    w = await desk(im, sm)
    conn = ok(await im.post(f"{I}/connections", headers=w["admin"], json={
        "source": "zendesk", "settings": {"subdomain": "acme"},
        "credentials": {"token": "old-key-1111"}}), 201)  # fmt: skip
    run_id = await start(im, w, conn, kinds=["tickets"])
    src.revoked = {"old-key-1111"}
    await pass_(sm, importers, w["ws"])
    assert (await run_row(sm, w["ws"], run_id))["state"] == "failed"
    return importers, w, conn, run_id


# Report mode (the default)


async def test_report_mode_deletes_nothing_and_audits_once_a_day(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    _, importers, w, conn = await connected(im, sm)
    await sql(sm, w["ws"], "UPDATE hd_import_connection SET updated_at = now() - interval '8 days'")

    first = await run_once(sm, importers, w["ws"], Mode.report)
    again = await run_once(sm, importers, w["ws"], Mode.report)

    assert [(f.action, f.reason, f.done) for f in first.findings] == [("close", "unused", False)]
    assert len(again.findings) == 1 and again.closed == 0
    row = await conn_row(sm, w["ws"], conn["id"])
    assert row["state"] == "connected" and row["credentials_sealed"] is not None
    assert await events(sm, w["ws"], "credentials_deleted") == []
    [said] = await audits(sm, w["ws"], "lifecycle_due")  # one entry, not one per pass
    assert said["actor_name"] != "" and said["detail"]["reason"] == "unused"
    assert said["detail"]["connection_id"] == conn["id"]


async def test_off_does_nothing(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    _, importers, w, _ = await connected(im, sm)
    out = await run_once(sm, importers, w["ws"], Mode.off, now=datetime.now(UTC) + 99 * DAY)
    assert out.findings == [] and out.checked == 0
    assert await audits(sm, w["ws"], "lifecycle_due") == []


# Enforce


async def test_enforce_closes_an_unused_connection_with_its_reason(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    _, importers, w, conn = await connected(im, sm)
    soon = datetime.now(UTC) + 6 * DAY
    assert (await run_once(sm, importers, w["ws"], Mode.enforce, now=soon)).findings == []

    later = datetime.now(UTC) + 8 * DAY
    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=later)

    assert [(f.reason, f.done) for f in out.findings] == [("unused", True)]
    row = await conn_row(sm, w["ws"], conn["id"])
    assert row["state"] == "closed"
    assert row["credentials_sealed"] is None and row["credentials_hint"] is None
    [event] = await events(sm, w["ws"], "credentials_deleted")
    assert event["detail"] == {"reason": "unused"} and event["member_id"] is None
    [said] = await audits(sm, w["ws"], "auto_closed")
    assert said["detail"]["reason"] == "unused"
    assert (await run_once(sm, importers, w["ws"], Mode.enforce, now=later)).findings == []


async def test_a_failed_run_is_kept_fourteen_days_then_closed(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    importers, w, conn, run_id = await failed_run(im, sm)
    now = datetime.now(UTC)
    kept = await run_once(sm, importers, w["ws"], Mode.enforce, now=now + 13 * DAY)
    assert kept.findings == []
    shown = ok(await im.get(f"{I}/connections/{conn['id']}", headers=w["admin"]))
    assert shown["credentials_stored"] is True
    until = datetime.fromisoformat(shown["credentials_until"])
    assert now + 13 * DAY < until < now + 15 * DAY

    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=now + 15 * DAY)
    assert [f.reason for f in out.findings] == ["failed_expired"]
    [event] = await events(sm, w["ws"], "credentials_deleted")
    assert event["detail"] == {"reason": "failed_expired"} and str(event["run_id"]) == run_id
    r = await im.post(f"{I}/runs/{run_id}/resume", headers=w["admin"])
    assert r.status_code == 409 and "credentials deleted" in r.json()["error"]["message"]


async def test_a_csv_file_is_deleted_from_storage(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    importers = keyed_importers(im, Keyed())
    w = await desk(im, sm)
    conn = await upload(im, w)
    key = (await conn_row(sm, w["ws"], conn["id"]))["settings"]["file_key"]
    await importers.store.get(key)
    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=datetime.now(UTC) + 8 * DAY)
    assert [f.reason for f in out.findings] == ["unused"]
    with pytest.raises(ObjectMissing):
        await importers.store.get(key)


async def test_an_abandoned_upload_loses_its_parts_after_48_hours(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    data = b'{"id": "t1"}\n' * 200
    started = await begin_upload(up, w, {"tickets.ndjson": data})
    first = split(data)[0]
    ok(await put(up, w["admin"], started["id"], 0, 0, first))
    importers = importers_of(up)
    shown = ok(await up.get(f"{I}/connections/{started['id']}", headers=w["admin"]))
    assert shown["files_until"] is not None and shown["credentials_until"] is None
    stored = f"imports/{w['ws']}/{started['id']}/parts/0/0"
    assert await importers.store.get(stored) == first

    hours = datetime.now(UTC) + timedelta(hours=47)
    assert (await run_once(sm, importers, w["ws"], Mode.enforce, now=hours)).findings == []
    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=hours + 2 * timedelta(hours=1))

    assert [f.reason for f in out.findings] == ["upload_abandoned"]
    with pytest.raises(ObjectMissing):
        await importers.store.get(stored)
    r = await put(up, w["admin"], started["id"], 0, 1, split(data)[1], sha(split(data)[1]))
    assert r.status_code in (404, 409)


# Never touched while a worker owns it


async def test_a_waiting_or_leased_run_is_never_touched(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    importers, w, conn, run_id = await failed_run(im, sm)
    far = datetime.now(UTC) + 400 * DAY
    # A run queued behind a rate limit for a long time.
    await sql(sm, w["ws"], "UPDATE hd_import_run SET state = 'queued', "
              "next_run_at = now() + interval '1 day' WHERE id = :i", i=run_id)  # fmt: skip
    assert (await run_once(sm, importers, w["ws"], Mode.enforce, now=far)).findings == []
    # A failed run a worker still holds the lease of.
    await sql(sm, w["ws"], "UPDATE hd_import_run SET state = 'failed', "
              "lease_until = :until WHERE id = :i", i=run_id, until=far + DAY)  # fmt: skip
    assert (await run_once(sm, importers, w["ws"], Mode.enforce, now=far)).findings == []
    assert (await conn_row(sm, w["ws"], conn["id"]))["state"] == "connected"
    await end_runs(sm, w["ws"])


async def test_a_run_someone_holds_is_skipped_until_the_next_pass(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    """A sync-stop or a worker holding the run row: the sweep never waits on it (no deadlock
    with the connection lock) and looks again next pass."""
    sm = app_sessionmaker
    importers, w, conn, run_id = await failed_run(im, sm)
    later = datetime.now(UTC) + 15 * DAY
    async with workspace_session(sm, w["ws"]) as held:
        await held.execute(
            text("SELECT id FROM hd_import_run WHERE id = :i FOR UPDATE"),
            {"i": run_id},
        )
        busy = await run_once(sm, importers, w["ws"], Mode.enforce, now=later)
        assert busy.findings == []
    assert (await conn_row(sm, w["ws"], conn["id"]))["state"] == "connected"
    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=later)
    assert [f.reason for f in out.findings] == ["failed_expired"]


# Sync (L-6)


async def syncing(im: AsyncClient, sm: Sm) -> tuple[Any, ...]:
    _, importers, w, conn = await connected(im, sm)
    run_id = await start(im, w, conn, kinds=["tickets"], sync=True)
    await pass_(sm, importers, w["ws"])
    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "done" and row["sync_on"]
    return importers, w, conn, run_id


async def test_a_stale_sync_is_stopped_and_its_credentials_deleted(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    importers, w, conn, run_id = await syncing(im, sm)
    await sql(sm, w["ws"], "UPDATE hd_import_run SET last_sync_at = now() - interval '8 days', "
              "next_run_at = now() + interval '1 hour' WHERE id = :i", i=run_id)  # fmt: skip

    out = await run_once(sm, importers, w["ws"], Mode.enforce)

    assert [f.reason for f in out.findings] == ["sync_stale"]
    assert (await run_row(sm, w["ws"], run_id))["sync_on"] is False
    assert (await conn_row(sm, w["ws"], conn["id"]))["credentials_sealed"] is None
    [stopped] = await events(sm, w["ws"], "sync_stopped")
    assert stopped["detail"] == {"reason": "sync_stale"}
    # The Admin's own stop, a moment later, finds nothing left to stop.
    r = await im.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"])
    assert r.status_code == 409


async def test_a_sync_stopped_by_the_admin_first_leaves_the_sweep_nothing(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    importers, w, _, run_id = await syncing(im, sm)
    ok(await im.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"]))
    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=datetime.now(UTC) + 99 * DAY)
    assert out.findings == []
    [event] = await events(sm, w["ws"], "credentials_deleted")
    assert event["detail"] == {} and event["member_id"] is not None  # the Admin's, as before


async def test_admins_extend_a_sync_thirty_days(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    importers, w, conn, run_id = await syncing(im, sm)
    before = ok(await im.get(f"{I}/connections/{conn['id']}", headers=w["admin"]))
    assert before["sync_extensions"] == 0 and before["sync_warn_at"] is not None

    after = ok(await im.post(f"{I}/connections/{conn['id']}/extend-sync", headers=w["admin"]))

    moved = datetime.fromisoformat(after["credentials_until"]) - datetime.fromisoformat(
        before["credentials_until"]
    )
    assert after["sync_extensions"] == 1 and moved == timedelta(days=30)
    [said] = await audits(sm, w["ws"], "sync_extended")
    assert said["detail"] == {"extensions": 1, "days": 30}
    # 89 days in: past the old maximum, inside the new one.
    healthy = datetime.now(UTC) + 91 * DAY
    await sql(sm, w["ws"], "UPDATE hd_import_run SET last_sync_at = :t WHERE id = :i",
              t=healthy - timedelta(hours=1), i=run_id)  # fmt: skip
    out = await run_once(sm, importers, w["ws"], Mode.enforce, now=healthy)
    assert [(f.action, f.reason) for f in out.findings] == [("warn", "sync_max")]
    assert (await conn_row(sm, w["ws"], conn["id"]))["state"] == "connected"
    assert len(await audits(sm, w["ws"], "sync_expiring")) == 1
    r = await im.post(f"{I}/connections/{conn['id']}/extend-sync", headers=w["asha"])
    assert r.status_code == 403
    await end_runs(sm, w["ws"])


async def test_only_a_syncing_connection_can_be_extended(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    _, _, w, conn = await connected(im, sm)
    r = await im.post(f"{I}/connections/{conn['id']}/extend-sync", headers=w["admin"])
    assert r.status_code == 409 and "isn't syncing" in r.json()["error"]["message"]


# What the API shows; workspaces apart


async def test_a_connection_shows_until_when_and_other_workspaces_see_nothing(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    _, importers, w, conn = await connected(im, sm)
    assert conn["credentials_stored"] is True and conn["credentials_until"] is not None
    shown = ok(await im.get(f"{I}/connections/{conn['id']}", headers=w["admin"]))
    assert shown["credentials_hint"] == "1234" and shown["files_until"] is None
    other = await desk(im, sm)
    r = await im.get(f"{I}/connections/{conn['id']}", headers=other["admin"])
    assert r.status_code == 404
    # Another workspace's sweep never sees it either.
    out = await run_once(sm, importers, other["ws"], Mode.enforce, now=datetime.now(UTC) + 99 * DAY)
    assert out.findings == []
    assert (await conn_row(sm, w["ws"], conn["id"]))["state"] == "connected"
    r = await im.post(f"{I}/connections/{conn['id']}/close", headers=w["admin"])
    assert r.status_code == 204
    closed = ok(await im.get(f"{I}/connections/{conn['id']}", headers=w["admin"]))
    assert closed["credentials_stored"] is False and closed["credentials_until"] is None
