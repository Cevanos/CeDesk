"""How long an import connection keeps what it was given (import plan Phase 2, L-1..L-9).

A connection holds source credentials (sealed) or an uploaded file (a CSV, or the parts of
export files). Nothing here deletes anything: `decide` says, for one connection as it is now,
whether to keep it, when it will be closed and why. The sweep (service/imports/lifecycle.py)
acts on that, or only reports it. Pure: no I/O, no clock of its own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from cedesk.helpdesk.domain import import_files as file_rules

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
EXTENSION = timedelta(days=30)  # one Admin extension of a sync (L-6)
EXTENSIONS_MAX = 12  # a year of extensions; past that, connect again


class Mode(StrEnum):
    off = "off"  # the sweep doesn't run
    report = "report"  # decisions are logged and audited; nothing is deleted (the default)
    enforce = "enforce"  # due connections are closed


class Reason(StrEnum):
    """Kept in `credentials_deleted` events (`detail.reason`) and audit details."""

    unused = "unused"  # L-2: connected, never run
    upload_abandoned = "upload_abandoned"  # L-3: upload never completed
    failed_expired = "failed_expired"  # L-4: failed run not resumed in time
    sync_stale = "sync_stale"  # L-6: sync hasn't looked successfully for too long
    sync_max = "sync_max"  # L-6: sync ran its maximum time without an extension
    finished = "finished"  # L-8: one-time run done, connection still holds something


class Action(StrEnum):
    keep = "keep"  # nothing due (or not ours to touch now)
    warn = "warn"  # a sync nears its maximum: say so, delete nothing
    close = "close"  # delete the credentials / files and close the connection


@dataclass(frozen=True)
class Policy:
    unused: timedelta = 7 * DAY  # L-2
    upload_abandon: timedelta = 48 * HOUR  # L-3
    failed_keep: timedelta = 14 * DAY  # L-4
    sync_stale: timedelta = 7 * DAY  # L-6
    sync_warn: timedelta = 60 * DAY  # L-6
    sync_max: timedelta = 90 * DAY  # L-6

    def __post_init__(self) -> None:
        for name in ("unused", "upload_abandon", "failed_keep", "sync_stale", "sync_warn"):
            if getattr(self, name) <= timedelta(0):
                raise ValueError(f"{name} must be positive")
        if not self.sync_warn < self.sync_max:
            raise ValueError("the sync warning must come before the sync maximum")


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: Reason | None = None
    # When the connection is (or was) due to be closed; None: no date (kept while it runs).
    due_at: datetime | None = None
    # A sync's warning date (L-6); None for anything else.
    warn_at: datetime | None = None

    @property
    def due(self) -> bool:
        return self.action is not Action.keep


KEEP = Decision(Action.keep)


def _at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def extensions(settings: Mapping[Any, Any] | None) -> int:
    """How many times an Admin extended this connection's sync (kept in its settings)."""
    raw = ((settings or {}).get("lifecycle") or {}).get("sync_extensions", 0)
    return raw if isinstance(raw, int) and raw >= 0 else 0


def holds_secrets(conn: Mapping[Any, Any]) -> bool:
    """Whether closing the connection would delete anything: credentials, a CSV file or
    uploaded parts."""
    settings = conn.get("settings") or {}
    return (
        conn.get("credentials_sealed") is not None
        or bool(settings.get("file_key"))
        or file_rules.is_file_mode(settings)
    )


def _last_touched(conn: Mapping[Any, Any]) -> datetime:
    """The connection's last change, counting parts of an upload arriving."""
    times: list[datetime] = [conn["updated_at"]]
    upload = (conn.get("settings") or {}).get("upload") or {}
    for key in ("last_part_at", "completed_at", "created_at"):
        at = _at(upload.get(key))
        if at is not None:
            times.append(at)
    return max(times)


def _leased(run: Mapping[Any, Any], now: datetime) -> bool:
    until = run.get("lease_until")
    return until is not None and until > now


def sync_dates(
    run: Mapping[Any, Any], settings: Mapping[Any, Any] | None, policy: Policy
) -> tuple[datetime, datetime, datetime]:
    """A syncing run's (stale_at, warn_at, max_at), L-6. The sync started when the first
    import ended; it is stale once it hasn't looked successfully for `sync_stale`."""
    started = run.get("finished_at") or run["started_at"]
    looked = run.get("last_sync_at") or started
    max_at = started + policy.sync_max + extensions(settings) * EXTENSION
    warn_at = max_at - (policy.sync_max - policy.sync_warn)
    return looked + policy.sync_stale, warn_at, max_at


def decide(
    conn: Mapping[Any, Any],
    runs: Sequence[Mapping[Any, Any]],
    now: datetime,
    policy: Policy,
) -> Decision:
    """`conn`: the connection row. `runs`: its runs, newest first (any number). A closed
    connection, or one with a run that is queued, running or leased by a worker, is kept
    (L-5, L-9). The due date is returned even while it lies ahead, so the API can show it."""
    if conn["state"] == "closed" or not holds_secrets(conn):
        return KEEP
    if any(r["state"] in ("queued", "running") or _leased(r, now) for r in runs):
        return KEEP  # L-5, L-9: a worker owns it or will soon
    settings = conn.get("settings") or {}
    syncing = next((r for r in runs if r["state"] == "done" and r.get("sync_on")), None)
    if syncing is not None:  # L-6: shown with its maximum; stale only once it is
        stale_at, warn_at, max_at = sync_dates(syncing, settings, policy)
        if now >= stale_at and stale_at < max_at:
            return Decision(Action.close, Reason.sync_stale, stale_at, warn_at)
        if now >= max_at:
            return Decision(Action.close, Reason.sync_max, max_at, warn_at)
        action = Action.warn if now >= warn_at else Action.keep
        return Decision(action, Reason.sync_max, max_at, warn_at)
    if not runs:
        if file_rules.is_file_mode(settings) and file_rules.upload_state(settings) != "complete":
            due_at, reason = _last_touched(conn) + policy.upload_abandon, Reason.upload_abandoned
        else:
            due_at, reason = _last_touched(conn) + policy.unused, Reason.unused  # L-2
    else:
        latest = runs[0]
        ended = latest.get("finished_at") or latest["started_at"]
        if latest["state"] == "failed":  # L-4
            due_at, reason = ended + policy.failed_keep, Reason.failed_expired
        else:  # L-1 / L-8: done, no sync, yet something is still stored
            due_at, reason = ended, Reason.finished
    action = Action.close if now >= due_at else Action.keep
    return Decision(action, reason, due_at)


@dataclass(frozen=True)
class Shown:
    """What the API shows about a connection's stored secrets: the dates are when the sweep
    closes it (whatever the mode: in report mode, when it would)."""

    credentials_stored: bool
    credentials_until: datetime | None
    files_until: datetime | None
    sync_warn_at: datetime | None
    sync_extensions: int


def shown(
    conn: Mapping[Any, Any], runs: Sequence[Mapping[Any, Any]], now: datetime, policy: Policy
) -> Shown:
    settings = conn.get("settings") or {}
    stored = conn["state"] != "closed" and conn.get("credentials_sealed") is not None
    if conn["state"] == "closed" or not holds_secrets(conn):
        return Shown(stored, None, None, None, extensions(settings))
    decision = decide(conn, runs, now, policy)
    files = bool(settings.get("file_key")) or file_rules.is_file_mode(settings)
    return Shown(
        credentials_stored=stored,
        credentials_until=decision.due_at if stored else None,
        files_until=decision.due_at if files else None,
        sync_warn_at=decision.warn_at,
        sync_extensions=extensions(settings),
    )
