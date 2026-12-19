"""SQL for imports (md section 8). Always inside a `workspace_session`."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.import_verify import LINK_PREFIX
from cedesk.helpdesk.domain.imports import Failure, LeaseLost

Row = RowMapping

_RUN = (
    "SELECT id, workspace_id, connection_id, source, state, options, cursor, counts, sync_on, "
    "last_sync_at, next_run_at, lease_until, last_error, started_by, started_at, finished_at, "
    "retry_attempts, lease_token, (SELECT count(*) FROM hd_import_failure f "
    "WHERE f.run_id = hd_import_run.id AND f.status = 'open') AS open_failures, "
    "(SELECT count(*) FROM hd_import_check k "
    "WHERE k.run_id = hd_import_run.id AND k.state = 'open' "
    # Only changed in CeDesk since import (an agent resolved it): not an exception.
    "AND NOT (k.problems <@ k.changed)) AS open_checks, "
    "signed_off_by, signed_off_at, sign_off_note, accepted_exceptions, "
    "(SELECT m.name FROM member m WHERE m.workspace_id = hd_import_run.workspace_id "
    "AND m.id = hd_import_run.signed_off_by) AS signed_off_by_name FROM hd_import_run"
)  # lease_token: for the worker's own checks; never in a response (`_run_view` picks fields)
_RUN_ONE = _RUN + " WHERE id = :id"
_RUN_LOCKED = _RUN_ONE + " FOR UPDATE"


# Connections


async def insert_connection(
    session: AsyncSession,
    *,
    connection_id: UUID,
    workspace_id: UUID,
    source: str,
    label: str,
    settings: Mapping[str, Any],
    sealed: bytes | None,
    hint: str | None,
    created_by: UUID,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_import_connection (id, workspace_id, source, label, settings, "
            "credentials_sealed, credentials_hint, created_by) VALUES (:id, :ws, :source, "
            ":label, CAST(:settings AS jsonb), :sealed, :hint, :by)"
        ),
        {
            "id": connection_id, "ws": workspace_id, "source": source, "label": label,
            "settings": json.dumps(dict(settings)), "sealed": sealed, "hint": hint,
            "by": created_by,
        },
    )  # fmt: skip


_CONNECTION = (
    "SELECT id, workspace_id, source, label, settings, credentials_sealed, credentials_hint, "
    "state, created_by, created_at, updated_at FROM hd_import_connection WHERE id = :id"
)
_CONNECTION_LOCKED = _CONNECTION + " FOR UPDATE"


async def connection(
    session: AsyncSession, connection_id: UUID, *, lock: bool = False
) -> Row | None:
    """`lock`: held until the transaction ends, so starting, resuming and closing runs of one
    connection happen one after the other."""
    result = await session.execute(
        text(_CONNECTION_LOCKED if lock else _CONNECTION), {"id": connection_id}
    )
    return result.mappings().first()


async def close_connection(session: AsyncSession, connection_id: UUID) -> bool:
    """Deletes the credentials and the stored file reference; the row stays as history.
    False when the connection was already closed."""
    result = await session.execute(
        text(
            "UPDATE hd_import_connection SET credentials_sealed = NULL, credentials_hint = NULL, "
            "settings = settings - 'file_key', state = 'closed', updated_at = now() "
            "WHERE id = :id AND state <> 'closed' RETURNING id"
        ),
        {"id": connection_id},
    )
    return result.first() is not None


async def replace_credentials(
    session: AsyncSession, connection_id: UUID, *, sealed: bytes, hint: str | None
) -> bool:
    """New sealed credentials for a connection that is still open. False when it was closed
    (its credentials were deleted) meanwhile."""
    result = await session.execute(
        text(
            "UPDATE hd_import_connection SET credentials_sealed = :sealed, "
            "credentials_hint = :hint, updated_at = now() "
            "WHERE id = :id AND state = 'connected' RETURNING id"
        ),
        {"id": connection_id, "sealed": sealed, "hint": hint},
    )
    return result.first() is not None


# Uploaded export files (import plan Phase 1): the upload lives in `settings` (jsonb)


async def open_connections(session: AsyncSession) -> list[UUID]:
    """Ids of the workspace's connections that are not closed (import plan Phase 2)."""
    result = await session.execute(
        text("SELECT id FROM hd_import_connection WHERE state <> 'closed' ORDER BY created_at")
    )
    return [r[0] for r in result]


_CONNECTION_RUNS = (
    "SELECT id, state, sync_on, last_sync_at, next_run_at, lease_until, started_at, "
    "finished_at FROM hd_import_run WHERE connection_id = :c ORDER BY started_at DESC, id DESC"
)
_CONNECTION_RUNS_LOCKED = _CONNECTION_RUNS + " FOR UPDATE NOWAIT"


async def connection_runs(
    session: AsyncSession, connection_id: UUID, *, lock: bool = False
) -> list[Row]:
    """A connection's runs, newest first. `lock`: each run row is held until the transaction
    ends, so no worker can claim one meanwhile (claims skip locked rows); NOWAIT: a row
    someone else holds raises `LockNotAvailable` (55P03) at once instead of waiting."""
    result = await session.execute(
        text(_CONNECTION_RUNS_LOCKED if lock else _CONNECTION_RUNS), {"c": connection_id}
    )
    return list(result.mappings())


async def connection_nowait(session: AsyncSession, connection_id: UUID) -> Row | None:
    """The connection locked, or 55P03 at once when someone else holds it (the lifecycle
    sweep never waits: a busy connection is looked at again next pass)."""
    result = await session.execute(text(_CONNECTION + " FOR UPDATE NOWAIT"), {"id": connection_id})
    return result.mappings().first()


async def add_sync_extension(session: AsyncSession, connection_id: UUID) -> int | None:
    """One more 30-day extension of the connection's sync; the new count (None: closed)."""
    result = await session.execute(
        text(
            "UPDATE hd_import_connection SET settings = jsonb_set(settings, '{lifecycle}', "
            "coalesce(settings->'lifecycle', '{}'::jsonb) || jsonb_build_object("
            "'sync_extensions', coalesce((settings->'lifecycle'->>'sync_extensions')::int, 0) + 1"
            ")), updated_at = now() WHERE id = :id AND state = 'connected' "
            "RETURNING (settings->'lifecycle'->>'sync_extensions')::int"
        ),
        {"id": connection_id},
    )
    found = result.first()
    return None if found is None else int(found[0])


async def reported_since(
    session: AsyncSession, connection_id: UUID, action: str, since: datetime
) -> bool:
    """Whether the sweep already wrote this report for this connection since `since` (report
    mode and sync warnings are audited once a day, not every pass)."""
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_audit WHERE area = 'imports' AND action = :action AND at >= :since "
            "AND detail->>'connection_id' = :c LIMIT 1"
        ),
        {"action": action, "since": since, "c": str(connection_id)},
    )
    return result.first() is not None


async def put_settings(
    session: AsyncSession, connection_id: UUID, settings: Mapping[str, Any]
) -> bool:
    """The whole `settings` of an open connection (an upload completed or checked). False
    when it was closed meanwhile."""
    result = await session.execute(
        text(
            "UPDATE hd_import_connection SET settings = CAST(:settings AS jsonb), "
            "updated_at = now() WHERE id = :id AND state = 'connected' RETURNING id"
        ),
        {"id": connection_id, "settings": json.dumps(dict(settings))},
    )
    return result.first() is not None


async def claim_upload_check(session: AsyncSession, now: str, lease_until: str) -> UUID | None:
    """An upload waiting for the worker's check (1.F1) whose lease ran out, leased until
    `lease_until` so one worker checks it (ISO times in UTC compare as text)."""
    found = await session.execute(
        text(
            "SELECT id FROM hd_import_connection WHERE state = 'connected' "
            "AND settings->>'mode' = 'export' AND settings->'upload'->>'state' = 'checking' "
            "AND COALESCE(settings->'upload'->'check'->>'lease_until', '') < :now "
            "ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED"
        ),
        {"now": now},
    )
    row = found.first()
    if row is None:
        return None
    await session.execute(
        text(
            "UPDATE hd_import_connection SET settings = jsonb_set(jsonb_set(settings, "
            "'{upload,check,lease_until}', to_jsonb(CAST(:lease AS text))), "
            "'{upload,check,attempts}', to_jsonb(COALESCE("
            "(settings->'upload'->'check'->>'attempts')::int, 0) + 1)) WHERE id = :id"
        ),
        {"id": row[0], "lease": lease_until},
    )
    return UUID(str(row[0]))


async def set_part(
    session: AsyncSession, connection_id: UUID, file_index: int, n: int, sha256: str, at: str
) -> bool:
    """Notes part `n` of file `file_index` as received with this SHA-256, and when. Only
    while the upload is still receiving."""
    result = await session.execute(
        text(
            "UPDATE hd_import_connection SET settings = jsonb_set(jsonb_set(settings, "
            "ARRAY['files', CAST(:i AS text), 'received', CAST(:n AS text)], to_jsonb("
            "CAST(:sha AS text))), '{upload,last_part_at}', to_jsonb(CAST(:at AS text))), "
            "updated_at = now() WHERE id = :id AND state = 'connected' "
            "AND settings->>'mode' = 'export' AND settings->'upload'->>'state' = 'receiving' "
            "RETURNING id"
        ),
        {"id": connection_id, "i": str(file_index), "n": str(n), "sha": sha256, "at": at},
    )
    return result.first() is not None


async def drop_part(session: AsyncSession, connection_id: UUID, file_index: int, n: int) -> None:
    """Forgets a received part (two different contents were sent for it at once: neither is
    trusted, and the uploader sends it again)."""
    await session.execute(
        text(
            "UPDATE hd_import_connection SET settings = settings #- "
            "ARRAY['files', CAST(:i AS text), 'received', CAST(:n AS text)], updated_at = now() "
            "WHERE id = :id AND settings->>'mode' = 'export' "
            "AND settings->'upload'->>'state' = 'receiving'"  # never once checking/complete
        ),
        {"id": connection_id, "i": str(file_index), "n": str(n)},
    )


# Runs


async def insert_run(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    connection_id: UUID,
    source: str,
    options: Mapping[str, Any],
    started_by: UUID,
    sync_on: bool = False,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_import_run (workspace_id, connection_id, source, options, "
            "started_by, sync_on) VALUES (:ws, :conn, :source, CAST(:options AS jsonb), :by, "
            ":sync) RETURNING id"
        ),
        {
            "ws": workspace_id, "conn": connection_id, "source": source,
            "options": json.dumps(dict(options)), "by": started_by, "sync": sync_on,
        },
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def run(session: AsyncSession, run_id: UUID, *, lock: bool = False) -> Row | None:
    """`lock`: held until the transaction ends (the worker ending an import, so a sync stop
    waits for it and then sees the run as it left it)."""
    result = await session.execute(text(_RUN_LOCKED if lock else _RUN_ONE), {"id": run_id})
    return result.mappings().first()


async def active_run(session: AsyncSession, connection_id: UUID) -> Row | None:
    result = await session.execute(
        text(_RUN + " WHERE connection_id = :c AND state IN ('queued', 'running') LIMIT 1"),
        {"c": connection_id},
    )
    return result.mappings().first()


async def claim_due(session: AsyncSession, now: datetime, lease_until: datetime) -> Row | None:
    """Takes the oldest run that is due and not leased, and leases it. Locked (SKIP
    LOCKED), so two workers never take the same run."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET state = 'running', lease_until = :lease, "
            "lease_token = gen_random_uuid() "
            "WHERE id = (SELECT id FROM hd_import_run WHERE state IN ('queued', 'running') "
            "AND next_run_at <= :now AND (lease_until IS NULL OR lease_until <= :now) "
            "ORDER BY next_run_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
            "RETURNING id, workspace_id, connection_id, source, state, options, cursor, counts, "
            "sync_on, last_sync_at, next_run_at, lease_until, last_error, started_by, "
            "started_at, finished_at, retry_attempts, lease_token"
        ),
        {"now": now, "lease": lease_until},
    )
    return result.mappings().first()


async def has_due(session: AsyncSession, now: datetime) -> bool:
    """Whether the workspace has an import or a sync look that `claim_due` or `claim_sync`
    would take now."""
    result = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM hd_import_run WHERE (state IN ('queued', 'running') "
            "OR (state = 'done' AND sync_on)) AND next_run_at <= :now "
            "AND (lease_until IS NULL OR lease_until <= :now))"
        ),
        {"now": now},
    )
    return bool(result.scalar_one())


async def syncing_run(session: AsyncSession, connection_id: UUID) -> Row | None:
    """The finished run of this connection that is still syncing (M9), if any."""
    result = await session.execute(
        text(_RUN + " WHERE connection_id = :c AND state = 'done' AND sync_on LIMIT 1"),
        {"c": connection_id},
    )
    return result.mappings().first()


async def claim_sync(session: AsyncSession, now: datetime, lease_until: datetime) -> Row | None:
    """Takes the syncing run that is due, leases it and leaves its state alone (`done`). Same
    locking as `claim_due`."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET lease_until = :lease, lease_token = gen_random_uuid() "
            "WHERE id = (SELECT id FROM hd_import_run WHERE state = 'done' AND sync_on "
            "AND next_run_at <= :now AND (lease_until IS NULL OR lease_until <= :now) "
            "ORDER BY next_run_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
            "RETURNING id, workspace_id, connection_id, source, state, options, cursor, counts, "
            "sync_on, last_sync_at, next_run_at, lease_until, last_error, started_by, "
            "started_at, finished_at, retry_attempts, lease_token"
        ),
        {"now": now, "lease": lease_until},
    )
    return result.mappings().first()


async def renew_lease(
    session: AsyncSession, run_id: UUID, *, token: UUID, lease_until: datetime
) -> bool:
    """Extends the lease of a run this worker still owns (its token); False when another
    worker took it, or it was released. A worker's heartbeat during a long page."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET lease_until = GREATEST(lease_until, :lease) "
            "WHERE id = :id AND lease_token = :token AND lease_until IS NOT NULL"
        ),
        {"id": run_id, "token": token, "lease": lease_until},
    )
    return bool(result.rowcount == 1)  # type: ignore[attr-defined]


async def _owned(session: AsyncSession, sql: str, values: Mapping[str, Any]) -> None:
    """A worker's write about its run (`sql` ends with `WHERE id = :id`): it applies only
    while the run carries the worker's `token`, else `LeaseLost` (the transaction is the
    caller's to roll back)."""
    result = await session.execute(text(sql + " AND lease_token = :token"), values)
    if result.rowcount != 1:  # type: ignore[attr-defined]
        raise LeaseLost("Another worker has taken this import run.")


async def finish_to_sync(
    session: AsyncSession,
    run_id: UUID,
    *,
    last_sync_at: datetime,
    next_run_at: datetime,
    counts: Mapping[str, Any],
    token: UUID,
) -> None:
    """The first import is done and the run goes on syncing: it is `done`, the credentials
    stay, and the next look at the source is `next_run_at`."""
    await _owned(
        session,
        "UPDATE hd_import_run SET state = 'done', lease_until = NULL, lease_token = NULL, "
        "finished_at = now(), last_error = NULL, cursor = '{}'::jsonb, "
        "counts = CAST(:counts AS jsonb), last_sync_at = :last, next_run_at = :next, "
        "retry_attempts = 0 WHERE id = :id",
        {
            "id": run_id, "last": last_sync_at, "next": next_run_at,
            "counts": json.dumps(dict(counts)), "token": token,
        },
    )  # fmt: skip


async def sync_pass_done(
    session: AsyncSession,
    run_id: UUID,
    *,
    last_sync_at: datetime,
    next_run_at: datetime,
    counts: Mapping[str, Any],
    token: UUID,
) -> None:
    await _owned(
        session,
        "UPDATE hd_import_run SET lease_until = NULL, lease_token = NULL, last_error = NULL, "
        "cursor = '{}'::jsonb, counts = CAST(:counts AS jsonb), last_sync_at = :last, "
        "next_run_at = :next, retry_attempts = 0 WHERE id = :id",
        {
            "id": run_id, "last": last_sync_at, "next": next_run_at,
            "counts": json.dumps(dict(counts)), "token": token,
        },
    )  # fmt: skip


async def sync_error(
    session: AsyncSession, run_id: UUID, *, next_run_at: datetime, error: str, token: UUID
) -> None:
    """A sync pass that could not finish: the run stays syncing and is tried again later,
    with a fresh count of tries and no streak of rate-limit refusals (the next pass waits out
    its first refusal as any pass does, not stopping at once on the old streak)."""
    await _owned(
        session,
        "UPDATE hd_import_run SET lease_until = NULL, lease_token = NULL, next_run_at = :at, "
        "last_error = :error, retry_attempts = 0, "
        "cursor = coalesce(cursor, '{}'::jsonb) - 'rate_limited_since' WHERE id = :id",
        {"id": run_id, "at": next_run_at, "error": error[:500], "token": token},
    )


async def sync_now(session: AsyncSession, run_id: UUID) -> bool:
    """Makes a syncing run due now. False when the run isn't syncing."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET next_run_at = now() "
            "WHERE id = :id AND state = 'done' AND sync_on RETURNING id"
        ),
        {"id": run_id},
    )
    return result.first() is not None


async def stop_sync(session: AsyncSession, run_id: UUID) -> str | None:
    """Turns syncing off and returns the run's state as it is now (None: it was already off).
    The lease is left alone: a worker on the run (the first import, or a look) keeps it until
    it is done, so no other worker can take the run meanwhile. The state is read by this
    UPDATE, after any worker that held the row committed, so the caller decides on the run
    as it really is."""
    result = await session.execute(
        text("UPDATE hd_import_run SET sync_on = false WHERE id = :id AND sync_on RETURNING state"),
        {"id": run_id},
    )
    found = result.first()
    return str(found[0]) if found is not None else None


async def still_syncing(session: AsyncSession, run_id: UUID, *, token: UUID) -> bool:
    """Whether a run this worker holds is still syncing, read with the row locked until the
    transaction ends: a stop either committed before (False) or waits for this transaction.
    `LeaseLost` when the run no longer carries the worker's token."""
    result = await session.execute(
        text(
            "SELECT sync_on FROM hd_import_run WHERE id = :id AND lease_token = :token FOR UPDATE"
        ),
        {"id": run_id, "token": token},
    )
    found = result.first()
    if found is None:
        raise LeaseLost("Another worker has taken this import run.")
    return bool(found[0])


async def add_losses(
    session: AsyncSession, run_id: UUID, losses: Mapping[str, int], *, token: UUID
) -> None:
    """Adds `losses` to the run's `counts.losses`, in the caller's transaction (what a run's
    plan counted, kept with the plan). Only by the worker that holds the run."""
    if not losses:
        return
    result = await session.execute(
        text("SELECT counts FROM hd_import_run WHERE id = :id AND lease_token = :token FOR UPDATE"),
        {"id": run_id, "token": token},
    )
    found = result.first()
    if found is None:
        raise LeaseLost("Another worker has taken this import run.")
    counts = dict(found[0] or {})
    total = {k: int(v) for k, v in (counts.get("losses") or {}).items() if isinstance(v, int)}
    for key, n in losses.items():
        total[key] = total.get(key, 0) + int(n)
    counts["losses"] = total
    await _owned(
        session,
        "UPDATE hd_import_run SET counts = CAST(:counts AS jsonb) WHERE id = :id",
        {"id": run_id, "counts": json.dumps(counts), "token": token},
    )


async def save_progress(
    session: AsyncSession,
    run_id: UUID,
    *,
    cursor: Mapping[str, Any],
    counts: Mapping[str, Any],
    lease_until: datetime,
    token: UUID,
) -> None:
    """The cursor and counts, in the same transaction as the page they describe (and the
    failures noted on it). A page saved ends the tries of the one before. Only by the worker
    that holds the run (`LeaseLost` otherwise: the page's records roll back with it)."""
    await _owned(
        session,
        "UPDATE hd_import_run SET cursor = CAST(:cursor AS jsonb), "
        "counts = CAST(:counts AS jsonb), lease_until = :lease, retry_attempts = 0 "
        "WHERE id = :id",
        {
            "id": run_id, "cursor": json.dumps(dict(cursor)), "counts": json.dumps(dict(counts)),
            "lease": lease_until, "token": token,
        },
    )  # fmt: skip


async def release(
    session: AsyncSession,
    run_id: UUID,
    *,
    next_run_at: datetime,
    token: UUID,
    error: str | None = None,
) -> None:
    """Gives the run back to be taken again at `next_run_at` (a pause, or end of a slice)."""
    await _owned(
        session,
        "UPDATE hd_import_run SET lease_until = NULL, lease_token = NULL, next_run_at = :at, "
        "last_error = :error WHERE id = :id",
        {"id": run_id, "at": next_run_at, "error": error[:500] if error else None, "token": token},
    )


async def rate_limit_streak(session: AsyncSession, run_id: UUID, *, token: UUID) -> datetime:
    """When the run's current streak of rate-limit refusals began, noted now if it is the
    first. Kept in the cursor (`rate_limited_since`), so the next saved page (which writes a
    new cursor) ends the streak. Only by the worker that holds the run (`LeaseLost`
    otherwise)."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET cursor = jsonb_set(coalesce(cursor, '{}'::jsonb), "
            "'{rate_limited_since}', coalesce(cursor->'rate_limited_since', to_jsonb(now()))) "
            "WHERE id = :id AND lease_token = :token RETURNING cursor->>'rate_limited_since'"
        ),
        {"id": run_id, "token": token},
    )
    found = result.first()
    if found is None:
        raise LeaseLost("Another worker has taken this import run.")
    return datetime.fromisoformat(str(found[0]))


async def resume(session: AsyncSession, run_id: UUID) -> bool:
    """A failed run is queued again where it stopped: its cursor, counts, options, sync
    setting and start time stay; its tries start from 0, and so does any streak of rate-limit
    refusals. Only from `failed` and with no live lease, in one statement, so two resumes (or
    a worker) can't both take it. False when the run was not failed any more."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET state = 'queued', next_run_at = now(), lease_until = NULL, "
            "lease_token = NULL, finished_at = NULL, last_error = NULL, retry_attempts = 0, "
            "cursor = coalesce(cursor, '{}'::jsonb) - 'rate_limited_since' "
            "WHERE id = :id AND state = 'failed' "
            "AND (lease_until IS NULL OR lease_until <= now()) RETURNING id"
        ),
        {"id": run_id},
    )
    return result.first() is not None


async def retry_later(
    session: AsyncSession,
    run_id: UUID,
    *,
    next_run_at: datetime,
    error: str,
    attempts: int,
    token: UUID,
) -> None:
    """A try of the page failed with a temporary error: the run waits until `next_run_at`
    and remembers it has had `attempts` failed tries (so a restart doesn't reset them)."""
    await _owned(
        session,
        "UPDATE hd_import_run SET lease_until = NULL, lease_token = NULL, next_run_at = :at, "
        "last_error = :error, retry_attempts = :attempts WHERE id = :id",
        {
            "id": run_id, "at": next_run_at, "error": error[:500], "attempts": attempts,
            "token": token,
        },
    )  # fmt: skip


async def finish(
    session: AsyncSession,
    run_id: UUID,
    *,
    state: str,
    token: UUID,
    error: str | None = None,
    counts: Mapping[str, Any] | None = None,
) -> None:
    """Ends the run; `counts`, when given, replace its counts (what the last slice learned
    after its last page, such as the source's counts asked again)."""
    await _owned(
        session,
        "UPDATE hd_import_run SET state = :state, lease_until = NULL, lease_token = NULL, "
        "finished_at = now(), last_error = :error, retry_attempts = 0, "
        "counts = COALESCE(CAST(:counts AS jsonb), counts) WHERE id = :id",
        {
            "id": run_id, "state": state, "error": error[:500] if error else None,
            "token": token, "counts": None if counts is None else json.dumps(dict(counts)),
        },
    )  # fmt: skip


# Records a run could not read (P0-2)


async def note_failures(
    session: AsyncSession,
    workspace_id: UUID,
    run_id: UUID,
    source: str,
    failures: Sequence[Failure],
    *,
    attempts: int,
) -> None:
    """Writes what a page noted, in the page's transaction. The same record noted again in
    the same run (a later sync look) adds its tries and is open again, unless an Admin
    dismissed it: that decision stays."""
    for failure in failures:
        await session.execute(
            text(
                "INSERT INTO hd_import_failure (workspace_id, run_id, source, kind, external_id, "
                "category, attempts, last_error) VALUES (:ws, :run, :source, :kind, :ext, "
                ":category, :attempts, :error) "
                "ON CONFLICT (workspace_id, run_id, kind, external_id) DO UPDATE SET "
                "category = EXCLUDED.category, last_error = EXCLUDED.last_error, "
                "attempts = hd_import_failure.attempts + EXCLUDED.attempts, "
                "last_failed_at = now(), "
                "status = CASE WHEN hd_import_failure.status = 'dismissed' THEN 'dismissed' "
                "ELSE 'open' END, "
                "resolved_at = CASE WHEN hd_import_failure.status = 'dismissed' "
                "THEN hd_import_failure.resolved_at END"
            ),
            {
                "ws": workspace_id, "run": run_id, "source": source, "kind": failure.kind,
                "ext": failure.external_id[:200], "category": failure.category,
                "attempts": attempts if failure.category == "temporary" else 1,
                "error": failure.error[:500],
            },
        )  # fmt: skip


async def resolve_failures(
    session: AsyncSession, source: str, kind: str, external_ids: Sequence[str]
) -> None:
    """Records read in full now: any open failure noted for them earlier is resolved (a
    dismissed one stays dismissed). Never called for a record noted on the same page."""
    if not external_ids:
        return
    await session.execute(
        text(
            "UPDATE hd_import_failure SET status = 'resolved', resolved_at = now() "
            "WHERE source = :source AND kind = :kind AND external_id = ANY(:ids) "
            "AND status = 'open'"
        ),
        {"source": source, "kind": kind, "ids": [e[:200] for e in external_ids]},
    )


async def failures(
    session: AsyncSession,
    run_id: UUID,
    *,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> Sequence[Row]:
    """A run's failures, last failed first."""
    at, row_id = before if before else (None, None)
    result = await session.execute(
        text(
            "SELECT id, run_id, source, kind, external_id, category, attempts, last_error, "
            "first_failed_at, last_failed_at, last_failed_at AS created_at, status, resolved_at, "
            "resolved_by AS resolved_by_id FROM hd_import_failure WHERE run_id = :run "
            "AND (CAST(:at AS timestamptz) IS NULL "
            "     OR (last_failed_at, id) < (CAST(:at AS timestamptz), CAST(:row AS uuid))) "
            "ORDER BY last_failed_at DESC, id DESC LIMIT :limit"
        ),
        {"run": run_id, "at": at, "row": row_id, "limit": limit},
    )
    return result.mappings().all()


# Which source records are already here


async def mapped(
    session: AsyncSession, source: str, kind: str, external_ids: Sequence[str]
) -> dict[str, UUID]:
    if not external_ids:
        return {}
    result = await session.execute(
        text(
            "SELECT external_id, local_id FROM hd_import_map "
            "WHERE source = :source AND kind = :kind AND external_id = ANY(:ids)"
        ),
        {"source": source, "kind": kind, "ids": list(external_ids)},
    )
    return {str(r[0]): UUID(str(r[1])) for r in result.all()}


async def put_map(
    session: AsyncSession,
    workspace_id: UUID,
    source: str,
    kind: str,
    external_id: str,
    local_id: UUID,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_import_map (workspace_id, source, kind, external_id, local_id) "
            "VALUES (:ws, :source, :kind, :ext, :local) ON CONFLICT DO NOTHING"
        ),
        {"ws": workspace_id, "source": source, "kind": kind, "ext": external_id, "local": local_id},
    )


async def mapped_counts(session: AsyncSession, source: str) -> dict[str, int]:
    """How many contacts, articles and replies this source already brought."""
    result = await session.execute(
        text("SELECT kind, count(*) FROM hd_import_map WHERE source = :s GROUP BY kind"),
        {"s": source},
    )
    return {str(r[0]): int(r[1]) for r in result.all()}


async def existing_ticket_source_ids(
    session: AsyncSession, source: str, external_ids: Sequence[str]
) -> set[str]:
    if not external_ids:
        return set()
    result = await session.execute(
        text("SELECT source_id FROM hd_ticket WHERE source = :s AND source_id = ANY(:ids)"),
        {"s": source, "ids": list(external_ids)},
    )
    return {str(v) for v in result.scalars().all()}


async def ticket_ids_by_source(
    session: AsyncSession, source: str, external_ids: Sequence[str]
) -> dict[str, UUID]:
    """The CeDesk ticket for each source id that is already here."""
    if not external_ids:
        return {}
    result = await session.execute(
        text("SELECT source_id, id FROM hd_ticket WHERE source = :s AND source_id = ANY(:ids)"),
        {"s": source, "ids": list(external_ids)},
    )
    return {str(r[0]): UUID(str(r[1])) for r in result.all()}


async def ticket_contacts(session: AsyncSession, ticket_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """Each ticket's contact."""
    if not ticket_ids:
        return {}
    result = await session.execute(
        text("SELECT id, contact_id FROM hd_ticket WHERE id = ANY(:ids)"),
        {"ids": list(ticket_ids)},
    )
    return {UUID(str(r[0])): UUID(str(r[1])) for r in result.all() if r[1] is not None}


async def ticket_addresses(
    session: AsyncSession, ticket_ids: Sequence[UUID]
) -> dict[UUID, set[str]]:
    """Each ticket's customer addresses: its contact's email and the contact's other ones."""
    out: dict[UUID, set[str]] = {t: set() for t in ticket_ids}
    if not ticket_ids:
        return out
    result = await session.execute(
        text(
            "SELECT t.id, c.email FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE t.id = ANY(:ids) UNION ALL "
            "SELECT t.id, a.email FROM hd_ticket t "
            "JOIN hd_contact_alias a ON a.contact_id = t.contact_id WHERE t.id = ANY(:ids)"
        ),
        {"ids": list(ticket_ids)},
    )
    for ticket_id, email in result.all():
        if email:
            out.setdefault(UUID(str(ticket_id)), set()).add(str(email).lower())
    return out


Stamp = tuple[str, int]  # a message's (kind, whole second)
# (source ids, every (kind, second), how many id-less imported messages each (kind, second) has)
MessageKeys = tuple[set[str], set[Stamp], dict[Stamp, int]]


async def message_keys(
    session: AsyncSession, ticket_ids: Sequence[UUID]
) -> dict[UUID, MessageKeys]:
    """Per ticket, which messages it already has: the source ids kept as `channel_message_id`,
    (kind, whole second) for every message, to tell apart those that had no source id, and
    how many messages of each (kind, second) an import kept without one. Those are the ones
    with no CeDesk author: a note or reply an agent wrote here has one, so it is never taken
    for a source message."""
    out: dict[UUID, MessageKeys] = {t: (set(), set(), {}) for t in ticket_ids}
    if not ticket_ids:
        return out
    result = await session.execute(
        text(
            "SELECT ticket_id, channel_message_id, kind, created_at, author_member_id "
            "FROM hd_message WHERE ticket_id = ANY(:ids)"
        ),
        {"ids": list(ticket_ids)},
    )
    for ticket_id, channel_id, kind, created, author in result.all():
        ids, stamps, bare = out[UUID(str(ticket_id))]
        stamp = (str(kind), int(created.timestamp()))
        if channel_id:
            ids.add(str(channel_id))
        elif author is None:
            bare[stamp] = bare.get(stamp, 0) + 1
        stamps.add(stamp)
    return out


async def adopt_message_id(
    session: AsyncSession, ticket_id: UUID, stamp: Stamp, external_id: str
) -> None:
    """Gives one message of the ticket an import kept without a source id (no CeDesk author),
    of this (kind, second), the source id it is now read with, unless the ticket already has
    a message with that id."""
    kind, second = stamp
    await session.execute(
        text(
            "UPDATE hd_message SET channel_message_id = :ext WHERE id = (SELECT id FROM "
            "hd_message WHERE ticket_id = :t AND kind = :kind AND channel_message_id IS NULL "
            "AND author_member_id IS NULL "
            "AND CAST(floor(extract(epoch FROM created_at)) AS bigint) = CAST(:second AS bigint) "
            "ORDER BY created_at, id "
            "LIMIT 1) AND NOT EXISTS (SELECT 1 FROM hd_message WHERE ticket_id = :t "
            "AND channel_message_id = :ext)"
        ),
        {"t": ticket_id, "kind": kind, "second": second, "ext": external_id[:200]},
    )


MERGE_HOPS_MAX = 10  # a merged ticket's chain of merges is followed this far


async def merge_survivors(session: AsyncSession, ticket_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """For each of these tickets that was merged into another in CeDesk, the ticket it lives
    on as now: its merge followed through later merges, at most `MERGE_HOPS_MAX` hops. A
    chain that loops, or runs longer, is left out (the ticket is then treated as unmerged)."""
    if not ticket_ids:
        return {}
    result = await session.execute(
        text(
            "WITH RECURSIVE chain(start, at, hops, path) AS ("
            "SELECT id, merged_into_id, 1, ARRAY[id] FROM hd_ticket "
            "WHERE id = ANY(:ids) AND merged_into_id IS NOT NULL "
            "UNION ALL SELECT c.start, t.merged_into_id, c.hops + 1, c.path || t.id "
            "FROM chain c JOIN hd_ticket t ON t.id = c.at "
            "WHERE t.merged_into_id IS NOT NULL AND NOT t.id = ANY(c.path) "
            "AND c.hops < :max) "
            "SELECT c.start, c.at FROM chain c JOIN hd_ticket t ON t.id = c.at "
            "WHERE t.merged_into_id IS NULL AND NOT c.at = ANY(c.path)"
        ),
        {"ids": list(ticket_ids), "max": MERGE_HOPS_MAX},
    )
    return {UUID(str(start)): UUID(str(at)) for start, at in result.all()}


async def ticket_count(session: AsyncSession, source: str) -> int:
    result = await session.execute(
        text("SELECT count(*) FROM hd_ticket WHERE source = :s"), {"s": source}
    )
    return int(result.scalar_one())


async def open_without_team(session: AsyncSession, source: str) -> int:
    """Open or pending tickets imported from `source` that have no team (cutover check)."""
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_ticket "
            "WHERE source = :s AND status <> 'resolved' AND team_id IS NULL"
        ),
        {"s": source},
    )
    return int(result.scalar_one())


async def verified_addresses(session: AsyncSession) -> int:
    """Support addresses whose forwarding was verified (cutover check)."""
    result = await session.execute(
        text("SELECT count(*) FROM hd_email_address WHERE forwarding_verified_at IS NOT NULL")
    )
    return int(result.scalar_one())


# Teams


async def team_names(session: AsyncSession) -> dict[UUID, str]:
    result = await session.execute(text("SELECT id, name FROM hd_team"))
    return {UUID(str(r[0])): str(r[1]) for r in result.all()}


# Writing imported tickets


async def insert_ticket(session: AsyncSession, values: Mapping[str, Any]) -> UUID:
    """An imported ticket with the dates, status and number it already has. Not the normal
    create path: no rules, no routing, no events (md 8.2 step 5)."""
    params = dict(values)
    params["fields"] = json.dumps(params["fields"])
    params.setdefault("id", None)  # None: the database picks one
    result = await session.execute(
        text(
            "INSERT INTO hd_ticket (id, workspace_id, number, subject, status, priority, "
            "team_id, assignee_id, contact_id, channel, fields, tags, first_reply_at, "
            "resolved_at, created_at, updated_at, source, source_id) VALUES "
            "(coalesce(CAST(:id AS uuid), gen_random_uuid()), :workspace_id, :number, "
            ":subject, :status, :priority, :team_id, :assignee_id, :contact_id, :channel, "
            "CAST(:fields AS jsonb), :tags, :first_reply_at, :resolved_at, :created_at, "
            ":updated_at, :source, :source_id) RETURNING id"
        ),
        params,
    )
    return UUID(str(result.scalar_one()))


async def insert_message(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    ticket_id: UUID,
    kind: str,
    body: str,
    created_at: datetime,
    author_member_id: UUID | None,
    author_name: str | None,
    channel_message_id: str | None,
    recipients: Mapping[str, Sequence[str]] | None = None,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, author_member_id, "
            "author_name, channel_message_id, created_at, recipients) VALUES (:ws, :ticket, "
            ":kind, :body, :author, :name, :channel_id, :at, CAST(:recipients AS jsonb)) "
            "RETURNING id"
        ),
        {
            "ws": workspace_id, "ticket": ticket_id, "kind": kind, "body": body,
            "author": author_member_id, "name": author_name, "channel_id": channel_message_id,
            "at": created_at,
            "recipients": json.dumps({k: list(v) for k, v in recipients.items()})
            if recipients else None,
        },
    )  # fmt: skip
    return UUID(str(result.scalar_one()))


async def contact_details(session: AsyncSession, contact_id: UUID, *, phone: str) -> None:
    """Fills a contact's phone from the source, only where blank: never over what an agent
    set, never on an erased contact."""
    await session.execute(
        text(
            "UPDATE hd_contact SET phone = :phone, updated_at = now() "
            "WHERE id = :id AND erased_at IS NULL AND phone IS NULL"
        ),
        {"id": contact_id, "phone": phone},
    )


TRACKED = ("status", "priority", "assignee_id", "team_id", "tags", "subject", "fields")


async def current(session: AsyncSession, ticket_id: UUID) -> Row:
    """The ticket's fields a sync look may change, locked until the look's page commits."""
    result = await session.execute(
        text(
            "SELECT status, priority, resolved_at, assignee_id, team_id, tags, subject, "
            "fields, contact_id FROM hd_ticket WHERE id = :id FOR UPDATE"
        ),
        {"id": ticket_id},
    )
    return result.mappings().one()


async def seen(session: AsyncSession, ticket_id: UUID) -> dict[str, Any] | None:
    """What the source showed for this ticket the last time it was read (P1-10)."""
    found = await session.scalar(
        text("SELECT seen FROM hd_import_seen WHERE ticket_id = :id"), {"id": ticket_id}
    )
    return dict(found) if found is not None else None


async def put_seen(
    session: AsyncSession, workspace_id: UUID, ticket_id: UUID, values: Mapping[str, Any]
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_import_seen (workspace_id, ticket_id, seen) "
            "VALUES (:ws, :id, CAST(:seen AS jsonb)) ON CONFLICT (workspace_id, ticket_id) "
            "DO UPDATE SET seen = EXCLUDED.seen, seen_at = now()"
        ),
        {"ws": workspace_id, "id": ticket_id, "seen": json.dumps(dict(values))},
    )


async def note_linked(session: AsyncSession, ticket_id: UUID, external_id: str) -> None:
    """Records on the other ticket too that the pair was linked."""
    await session.execute(
        text(
            "UPDATE hd_import_seen SET seen = jsonb_set(seen, '{linked}', "
            "(seen -> 'linked') || to_jsonb(CAST(:x AS text))) "
            "WHERE ticket_id = :id AND seen ? 'linked' AND NOT (seen -> 'linked') ? :x"
        ),
        {"id": ticket_id, "x": external_id},
    )


async def apply_changes(
    session: AsyncSession,
    ticket_id: UUID,
    changes: Mapping[str, Any],
    *,
    first_reply_at: datetime | None,
    updated_at: datetime,
) -> None:
    """Writes what a sync look decided to change (only names in `TRACKED` plus
    `resolved_at`); the time only moves forward and the first reply is only filled."""
    allowed = {k: v for k, v in changes.items() if k in (*TRACKED, "resolved_at")}
    sets = [f"{k} = :{k}" if k != "fields" else "fields = CAST(:fields AS jsonb)" for k in allowed]
    values: dict[str, Any] = {**allowed, "id": ticket_id, "first": first_reply_at,
                              "updated": updated_at}  # fmt: skip
    if "fields" in values:
        values["fields"] = json.dumps(values["fields"])
    sets += ["first_reply_at = coalesce(first_reply_at, :first)",
             "updated_at = GREATEST(updated_at, :updated)"]  # fmt: skip
    await session.execute(
        text("UPDATE hd_ticket SET " + ", ".join(sets) + " WHERE id = :id"),  # noqa: S608
        values,
    )


async def has_csat(session: AsyncSession, ticket_id: UUID) -> bool:
    result = await session.execute(
        text("SELECT EXISTS (SELECT 1 FROM hd_csat WHERE ticket_id = :id)"), {"id": ticket_id}
    )
    return bool(result.scalar_one())


async def contact_since(session: AsyncSession, contact_id: UUID, at: datetime) -> None:
    """The customer has been one since their earliest ticket, not since the import."""
    await session.execute(
        text(
            "UPDATE hd_contact SET customer_since = LEAST(customer_since, :at) "
            "WHERE id = :id AND customer_since > :at"
        ),
        {"id": contact_id, "at": at},
    )


async def insert_csat(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    ticket_id: UUID,
    contact_id: UUID,
    score: int,
    comment: str | None,
    source: str,
    rated_at: datetime,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_csat (workspace_id, ticket_id, contact_id, score, comment, source, "
            "rated_at) VALUES (:ws, :ticket, :contact, :score, :comment, :source, :at) "
            "ON CONFLICT (workspace_id, ticket_id) DO UPDATE SET score = EXCLUDED.score, "
            "comment = EXCLUDED.comment, rated_at = EXCLUDED.rated_at "
            # Only this source's own rating, and only when it changed: never a customer's.
            # One of an erased customer is left as the erase left it.
            "WHERE hd_csat.source = EXCLUDED.source AND (hd_csat.score, hd_csat.comment) "
            "IS DISTINCT FROM (EXCLUDED.score, EXCLUDED.comment) "
            "AND NOT EXISTS (SELECT 1 FROM hd_contact c WHERE c.erased_at IS NOT NULL "
            "AND (c.id = hd_csat.contact_id OR c.id = "
            "(SELECT t.contact_id FROM hd_ticket t WHERE t.id = hd_csat.ticket_id)))"
        ),
        {
            "ws": workspace_id, "ticket": ticket_id, "contact": contact_id, "score": score,
            "comment": comment, "source": source, "at": rated_at,
        },
    )  # fmt: skip


# Writing imported articles


async def category_by_name(session: AsyncSession, name: str) -> UUID | None:
    result = await session.execute(
        text("SELECT id FROM hd_article_category WHERE name = :n"), {"n": name}
    )
    value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


async def insert_category(
    session: AsyncSession, workspace_id: UUID, *, name: str, source: str, source_id: str
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_article_category (workspace_id, name, position, source, source_id) "
            "VALUES (:ws, :name, (SELECT coalesce(max(position), 0) + 1 FROM hd_article_category), "
            ":source, :sid) RETURNING id"
        ),
        {"ws": workspace_id, "name": name, "source": source, "sid": source_id},
    )
    return UUID(str(result.scalar_one()))


def _seo(value: str | None, limit: int) -> str | None:
    text_ = " ".join((value or "").split())[:limit].strip()
    return text_ or None


async def insert_article(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    category_id: UUID | None,
    title: str,
    body: str,
    published: bool,
    source: str,
    source_id: str,
    updated_by: UUID | None,
    published_at: datetime | None = None,
    updated_at: datetime | None = None,
    meta_title: str | None = None,
    meta_description: str | None = None,
) -> UUID | None:
    """None when this source article is already here (its source index said so). The
    source's own dates when it gives them (P2-28); otherwise now. `meta_title` and
    `meta_description`: the source's SEO text (cut to what the columns hold)."""
    result = await session.execute(
        text(
            "INSERT INTO hd_article (workspace_id, category_id, title, body, status, source, "
            "source_id, updated_by, published_at, created_at, updated_at, meta_title, "
            "meta_description) VALUES (:ws, :cat, :title, :body, :status, :source, :sid, :by, "
            "CASE WHEN :published THEN COALESCE(CAST(:pub AS timestamptz), now()) END, "
            "COALESCE(CAST(:pub AS timestamptz), CAST(:upd AS timestamptz), now()), "
            "COALESCE(CAST(:upd AS timestamptz), CAST(:pub AS timestamptz), now()), "
            ":meta_title, :meta_description) "
            "ON CONFLICT (workspace_id, source, source_id) WHERE source IS NOT NULL "
            "DO NOTHING RETURNING id"
        ),
        {
            "ws": workspace_id, "cat": category_id, "title": title, "body": body,
            "status": "published" if published else "draft", "published": published,
            "source": source, "sid": source_id, "by": updated_by, "pub": published_at,
            "upd": updated_at, "meta_title": _seo(meta_title, 120),
            "meta_description": _seo(meta_description, 320),
        },
    )  # fmt: skip
    value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


# History (M10)


async def history(
    session: AsyncSession, *, before: tuple[datetime, UUID] | None, limit: int
) -> Sequence[Row]:
    """Every import run, newest first, with where it came from and who started it."""
    at, row_id = before if before else (None, None)
    result = await session.execute(
        text(
            "SELECT r.id, r.connection_id, r.source, c.label, r.state, r.sync_on, r.counts, "
            "r.last_error, r.last_sync_at, r.started_by, m.name AS started_by_name, "
            "r.started_at, r.started_at AS created_at, r.finished_at, r.options, "
            "r.signed_off_at, r.signed_off_by, so.name AS signed_off_by_name "
            "FROM hd_import_run r JOIN hd_import_connection c "
            "ON c.workspace_id = r.workspace_id AND c.id = r.connection_id "
            "LEFT JOIN member m ON m.workspace_id = r.workspace_id AND m.id = r.started_by "
            "LEFT JOIN member so ON so.workspace_id = r.workspace_id AND so.id = r.signed_off_by "
            "WHERE (CAST(:at AS timestamptz) IS NULL "
            "       OR (r.started_at, r.id) < (CAST(:at AS timestamptz), CAST(:row AS uuid))) "
            "ORDER BY r.started_at DESC, r.id DESC LIMIT :limit"
        ),
        {"at": at, "row": row_id, "limit": limit},
    )
    return result.mappings().all()


# Events: the history and audit of imports


async def add_event(
    session: AsyncSession,
    workspace_id: UUID,
    connection_id: UUID,
    kind: str,
    *,
    run_id: UUID | None = None,
    member_id: UUID | None = None,
    detail: Mapping[str, Any] | None = None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_import_event (workspace_id, connection_id, run_id, kind, member_id, "
            "detail) VALUES (:ws, :conn, :run, :kind, :member, CAST(:detail AS jsonb))"
        ),
        {
            "ws": workspace_id, "conn": connection_id, "run": run_id, "kind": kind,
            "member": member_id, "detail": json.dumps(dict(detail or {})),
        },
    )  # fmt: skip


async def failure(session: AsyncSession, run_id: UUID, failure_id: UUID) -> Row | None:
    result = await session.execute(
        text(
            "SELECT id, run_id, source, kind, external_id, category, attempts, last_error, "
            "first_failed_at, last_failed_at, status, resolved_at, resolved_by AS resolved_by_id "
            "FROM hd_import_failure WHERE run_id = :run AND id = :id"
        ),
        {"run": run_id, "id": failure_id},
    )
    return result.mappings().first()


async def dismiss_failure(session: AsyncSession, failure_id: UUID, member_id: UUID) -> bool:
    """An Admin accepts what is missing: the failure ends as `dismissed`. False when it was
    not open any more."""
    result = await session.execute(
        text(
            "UPDATE hd_import_failure SET status = 'dismissed', resolved_at = now(), "
            "resolved_by = :member WHERE id = :id AND status = 'open' RETURNING id"
        ),
        {"id": failure_id, "member": member_id},
    )
    return result.first() is not None


# Record checks and sign-off (PDF 04)


async def saved_now(session: AsyncSession, ticket_ids: Sequence[UUID]) -> dict[UUID, Row]:
    """Per ticket, what CeDesk holds for a record check: status, priority, tags, fields, its
    messages that aren't system lines, its files, its file-kept-as-a-link lines, and whether
    it has a rating. Counts only: no message text is returned."""
    if not ticket_ids:
        return {}
    result = await session.execute(
        text(
            "SELECT t.id, t.status, t.priority, t.tags, t.fields, "
            "(SELECT count(*) FROM hd_message m WHERE m.ticket_id = t.id "
            " AND m.kind <> 'system') AS messages, "
            "(SELECT count(*) FROM hd_message m WHERE m.ticket_id = t.id "
            " AND m.kind = 'system' AND starts_with(m.body, :link)) AS links, "
            "(SELECT count(*) FROM hd_attachment a WHERE a.ticket_id = t.id) AS attachments, "
            "EXISTS (SELECT 1 FROM hd_csat c WHERE c.ticket_id = t.id) AS csat "
            "FROM hd_ticket t WHERE t.id = ANY(:ids)"
        ),
        {"ids": list(ticket_ids), "link": LINK_PREFIX},
    )
    return {UUID(str(r["id"])): r for r in result.mappings().all()}


async def put_check(
    session: AsyncSession,
    workspace_id: UUID,
    run_id: UUID,
    ticket_id: UUID,
    external_id: str,
    *,
    expected: Mapping[str, Any],
    saved: Mapping[str, Any],
    problems: Sequence[str],
    changed: Sequence[str] = (),
) -> None:
    """A ticket with problems. Checked again with the same problems, it keeps its state (an
    accepted one stays accepted); with other problems, it is open again."""
    await session.execute(
        text(
            "INSERT INTO hd_import_check (workspace_id, run_id, ticket_id, external_id, "
            "expected, saved, problems, changed) VALUES (:ws, :run, :ticket, :ext, "
            "CAST(:expected AS jsonb), CAST(:saved AS jsonb), :problems, :changed) "
            "ON CONFLICT (workspace_id, run_id, ticket_id) DO UPDATE SET "
            "external_id = EXCLUDED.external_id, expected = EXCLUDED.expected, "
            "saved = EXCLUDED.saved, changed = EXCLUDED.changed, checked_at = now(), "
            "state = CASE WHEN hd_import_check.problems = EXCLUDED.problems "
            "THEN hd_import_check.state ELSE 'open' END, problems = EXCLUDED.problems"
        ),
        {
            "ws": workspace_id, "run": run_id, "ticket": ticket_id, "ext": external_id[:200],
            "expected": json.dumps(dict(expected)), "saved": json.dumps(dict(saved)),
            "problems": list(problems), "changed": list(changed),
        },
    )  # fmt: skip


async def clear_checks(
    session: AsyncSession, ticket_ids: Sequence[UUID], *, run_id: UUID | None = None
) -> None:
    """The tickets' rows: of every run (a ticket written again), or of `run_id` (fine now)."""
    if ticket_ids:
        await session.execute(
            text(
                "DELETE FROM hd_import_check WHERE ticket_id = ANY(:ids) "
                "AND (CAST(:run AS uuid) IS NULL OR run_id = CAST(:run AS uuid))"
            ),
            {"ids": list(ticket_ids), "run": run_id},
        )


async def run_checked(
    session: AsyncSession, run_id: UUID, *, after: UUID | None, limit: int
) -> Sequence[Row]:
    """The tickets this run last wrote (`hd_import_seen.seen -> 'check'`), by ticket id: the
    id, the source id, and what was recorded then."""
    result = await session.execute(
        text(
            "SELECT s.ticket_id, t.source_id, s.seen -> 'check' AS checked "
            "FROM hd_import_seen s JOIN hd_ticket t "
            "ON t.workspace_id = s.workspace_id AND t.id = s.ticket_id "
            "WHERE s.seen -> 'check' ->> 'run' = :run "
            "AND (CAST(:after AS uuid) IS NULL OR s.ticket_id > CAST(:after AS uuid)) "
            "ORDER BY s.ticket_id LIMIT :limit"
        ),
        {"run": str(run_id), "after": after, "limit": limit},
    )
    return result.mappings().all()


async def checks(
    session: AsyncSession,
    run_id: UUID,
    *,
    state: str | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> Sequence[Row]:
    """A run's record checks, last checked first, with the ticket's number and subject."""
    at, row_id = before if before else (None, None)
    result = await session.execute(
        text(
            "SELECT k.id, k.ticket_id, t.number AS ticket_number, t.subject AS ticket_subject, "
            "k.external_id, k.expected, k.saved, k.problems, k.changed, k.state, k.checked_at, "
            "k.checked_at AS created_at FROM hd_import_check k JOIN hd_ticket t "
            "ON t.workspace_id = k.workspace_id AND t.id = k.ticket_id WHERE k.run_id = :run "
            "AND (CAST(:state AS text) IS NULL OR k.state = CAST(:state AS text)) "
            "AND (CAST(:at AS timestamptz) IS NULL "
            "     OR (k.checked_at, k.id) < (CAST(:at AS timestamptz), CAST(:row AS uuid))) "
            "ORDER BY k.checked_at DESC, k.id DESC LIMIT :limit"
        ),
        {"run": run_id, "state": state, "at": at, "row": row_id, "limit": limit},
    )
    return result.mappings().all()


async def check_counts(session: AsyncSession, run_id: UUID) -> dict[str, int]:
    """A run's record checks: with problems, open, and changed in CeDesk since import."""
    result = await session.execute(
        text(
            "SELECT count(*) AS with_problems, "
            "count(*) FILTER (WHERE state = 'open' AND NOT (problems <@ changed)) AS open, "
            "count(*) FILTER (WHERE cardinality(changed) > 0) AS changed_since_import "
            "FROM hd_import_check WHERE run_id = :run"
        ),
        {"run": run_id},
    )
    row = result.mappings().one()
    return {k: int(v) for k, v in row.items()}


async def sign_off(
    session: AsyncSession, run_id: UUID, member_id: UUID, note: str | None, accepted: int
) -> bool:
    """Signs the run off, once: False when it already was (another Admin was first)."""
    result = await session.execute(
        text(
            "UPDATE hd_import_run SET signed_off_by = :member, signed_off_at = now(), "
            "sign_off_note = :note, accepted_exceptions = :accepted "
            "WHERE id = :id AND signed_off_at IS NULL RETURNING id"
        ),
        {"id": run_id, "member": member_id, "note": note, "accepted": accepted},
    )
    return result.first() is not None


async def accept_checks(session: AsyncSession, run_id: UUID) -> None:
    """Signed off with its exceptions: the run's open checks are accepted (the same ones
    sign-off counted: not those only changed in CeDesk since import)."""
    await session.execute(
        text(
            "UPDATE hd_import_check SET state = 'accepted' WHERE run_id = :run "
            "AND state = 'open' AND NOT (problems <@ changed)"
        ),
        {"run": run_id},
    )


# AI import mapping (Feature 8)


async def ai_suggestions(session: AsyncSession, connection_id: UUID) -> dict[str, Any] | None:
    result = await session.execute(
        text("SELECT ai_suggestions FROM hd_import_connection WHERE id = :id"),
        {"id": connection_id},
    )
    found = result.scalar_one_or_none()
    return dict(found) if found else None


async def set_ai_suggestions(
    session: AsyncSession, connection_id: UUID, suggestions: Mapping[str, Any]
) -> None:
    await session.execute(
        text("UPDATE hd_import_connection SET ai_suggestions = CAST(:s AS jsonb) WHERE id = :id"),
        {"id": connection_id, "s": json.dumps(dict(suggestions))},
    )


async def cedesk_tags(session: AsyncSession, limit: int) -> list[str]:
    """The workspace's most used tags (imported-* left out)."""
    result = await session.execute(
        text(
            "SELECT tag FROM hd_ticket, unnest(tags) AS tag WHERE tag NOT LIKE 'imported-%' "
            "GROUP BY tag ORDER BY count(*) DESC, tag LIMIT :limit"
        ),
        {"limit": limit},
    )
    return [str(r[0]) for r in result.all()]


async def cedesk_fields(session: AsyncSession) -> list[dict[str, str]]:
    """Every ticket type's fields: key, label and kind (one row per key)."""
    result = await session.execute(
        text(
            "SELECT DISTINCT ON (f->>'key') f->>'key', f->>'label', f->>'kind' "
            "FROM hd_ticket_type, jsonb_array_elements(fields) AS f "
            "WHERE f ? 'key' ORDER BY f->>'key'"
        )
    )
    return [{"key": str(r[0]), "label": str(r[1]), "kind": str(r[2])} for r in result.all()]


# One account per source (import plan Phase 3: the Zendesk export importer's guard)


async def lock_source_accounts(session: AsyncSession, workspace_id: UUID, source: str) -> None:
    """Serialises the account check of one source in one workspace until the transaction
    ends, so two runs of different accounts can't both pass it at once."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"{workspace_id}:import-account:{source}"},
    )


async def connections_with_runs(
    session: AsyncSession, source: str, *, other_than: UUID
) -> list[Row]:
    """The workspace's connections of `source` (closed ones too) that have ever had a run:
    the ones whose data may be in CeDesk."""
    result = await session.execute(
        text(
            "SELECT c.id, c.settings, c.state FROM hd_import_connection c "
            "WHERE c.source = :source AND c.id <> :other AND EXISTS "
            "(SELECT 1 FROM hd_import_run r WHERE r.connection_id = c.id) "
            "ORDER BY c.created_at"
        ),
        {"source": source, "other": other_than},
    )
    return list(result.mappings().all())


async def busy_connections(session: AsyncSession, source: str, *, other_than: UUID) -> int:
    """How many other connections of `source` in the workspace have a run queued or
    running."""
    result = await session.execute(
        text(
            "SELECT count(DISTINCT r.connection_id) FROM hd_import_run r "
            "JOIN hd_import_connection c ON c.id = r.connection_id "
            "WHERE c.source = :source AND c.id <> :other AND r.state IN ('queued', 'running')"
        ),
        {"source": source, "other": other_than},
    )
    return int(result.scalar_one())


async def working_connections(session: AsyncSession, source: str, *, other_than: UUID) -> list[Row]:
    """The workspace's other connections of `source` with a run queued, running or syncing:
    the ones reading their source now or soon."""
    result = await session.execute(
        text(
            "SELECT c.id, c.label, c.settings FROM hd_import_connection c "
            "WHERE c.source = :source AND c.id <> :other AND EXISTS (SELECT 1 FROM "
            "hd_import_run r WHERE r.connection_id = c.id AND (r.state IN ('queued', 'running') "
            "OR (r.state = 'done' AND r.sync_on))) ORDER BY c.created_at"
        ),
        {"source": source, "other": other_than},
    )
    return list(result.mappings().all())


# Other email addresses of an imported contact (import plan Phase 4)


async def add_alias(session: AsyncSession, workspace_id: UUID, contact_id: UUID, email: str) -> str:
    """Adds `email` as another address of the contact: `added`, `same` (it is already this
    contact's) or `conflict` (another contact has it, as its address or one of its others:
    nothing changes, the contacts are never merged)."""
    owner = await session.execute(
        text(
            "SELECT id FROM hd_contact WHERE email = :e "
            "UNION ALL SELECT contact_id FROM hd_contact_alias WHERE email = :e LIMIT 1"
        ),
        {"e": email},
    )
    found = owner.scalar_one_or_none()
    if found is not None:
        return "same" if found == contact_id else "conflict"
    inserted = await session.execute(
        text(
            "INSERT INTO hd_contact_alias (workspace_id, email, contact_id) VALUES (:ws, :e, :c) "
            "ON CONFLICT (workspace_id, email) DO NOTHING RETURNING email"
        ),
        {"ws": workspace_id, "e": email, "c": contact_id},
    )
    return "added" if inserted.scalar_one_or_none() is not None else "conflict"


async def fill_attributes(
    session: AsyncSession, contact_id: UUID, attributes: Mapping[str, Any]
) -> None:
    """Custom values of an imported contact (Phase 5): only keys it has no value for, so a
    value set in CeDesk is never replaced."""
    await session.execute(
        text(
            "UPDATE hd_contact SET attributes = CAST(:a AS jsonb) || attributes, "
            "updated_at = now() WHERE id = :id"
        ),
        {"id": contact_id, "a": json.dumps(dict(attributes))},
    )


async def has_contact_note(session: AsyncSession, contact_id: UUID, body: str) -> bool:
    """Whether the contact already has an import note with this text (no author)."""
    result = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM hd_contact_note WHERE contact_id = :c "
            "AND author_id IS NULL AND body = :b)"
        ),
        {"c": contact_id, "b": body[:5000]},
    )
    return bool(result.scalar_one())


async def add_contact_note(
    session: AsyncSession, workspace_id: UUID, contact_id: UUID, body: str
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_contact_note (workspace_id, contact_id, author_id, body) "
            "VALUES (:ws, :c, NULL, :b)"
        ),
        {"ws": workspace_id, "c": contact_id, "b": body[:5000]},
    )
