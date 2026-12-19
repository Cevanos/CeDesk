"""The import lifecycle sweep (import plan Phase 2): closes connections that kept their
credentials or uploaded files longer than the migration needs, or (report mode, the default)
only says which ones it would close.

Run by the worker at most every 10 minutes. Per open connection: decide on a plain read;
when something is due, decide again with the connection and its runs locked (a worker claiming
a run, a resume, a start or a sync-stop waits, or the sweep waits for them), and act on that
second decision only. A run that is queued, running or leased is never touched (L-5, L-9).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.exc import DBAPIError

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import import_lifecycle as life
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.imports.framework import (
    delete_connection_secrets,
    delete_files,
)
from cedesk.storage import ObjectStore

logger = logging.getLogger(__name__)

LOCK_NOT_AVAILABLE = "55P03"
REPORT_EVERY = timedelta(days=1)  # one audit entry a day per finding, not one per pass
REPORTED = "lifecycle_due"  # report mode: would be closed
WARNED = "sync_expiring"  # a sync nears its maximum (both modes)
CLOSED = "auto_closed"  # enforce mode: closed by the server


@dataclass(frozen=True)
class Finding:
    workspace_id: UUID
    connection_id: UUID
    source: str
    action: str  # warn | close
    reason: str
    due_at: datetime | None
    done: bool  # enforce: closed now. report: always False


@dataclass
class Summary:
    mode: str
    checked: int = 0
    findings: list[Finding] = field(default_factory=list)

    @property
    def closed(self) -> int:
        return sum(1 for f in self.findings if f.done)


def _detail(conn_id: UUID, decision: life.Decision) -> dict[str, Any]:
    return {
        "connection_id": str(conn_id),
        "reason": decision.reason.value if decision.reason else None,
        "due_at": decision.due_at.isoformat() if decision.due_at else None,
    }


async def sweep(
    sm: Sessionmaker,
    store: ObjectStore,
    policy: life.Policy,
    mode: life.Mode,
    *,
    now: datetime | None = None,
    workspace_ids: list[UUID] | None = None,
) -> Summary:
    """One pass over every workspace (or `workspace_ids`). Never raises for one connection:
    an error there is logged and the rest go on."""
    summary = Summary(mode=mode.value)
    if mode is life.Mode.off:
        return summary
    if workspace_ids is None:
        async with sm() as s, s.begin():
            workspace_ids = list(await auth_repo.all_workspace_ids(s))
    for ws in workspace_ids:
        async with workspace_session(sm, ws) as s:
            ids = await repo.open_connections(s)
        for conn_id in ids:
            summary.checked += 1
            try:
                found = await _one(sm, store, policy, mode, ws, conn_id, now)
            except Exception as exc:  # one bad row never stops the sweep
                logger.error(
                    "import lifecycle check failed: %s", type(exc).__name__,
                    extra={"event": "import"},
                )  # fmt: skip
                continue
            if found is not None:
                summary.findings.append(found)
    if summary.findings:
        logger.info(
            "import lifecycle (%s): %d due, %d closed", mode.value, len(summary.findings),
            summary.closed, extra={"event": "import"},
        )  # fmt: skip
    return summary


async def _one(
    sm: Sessionmaker,
    store: ObjectStore,
    policy: life.Policy,
    mode: life.Mode,
    ws: UUID,
    conn_id: UUID,
    now: datetime | None,
) -> Finding | None:
    at = now or datetime.now(UTC)
    async with workspace_session(sm, ws) as s:  # a plain read first: most are kept
        conn = await repo.connection(s, conn_id)
        runs = await repo.connection_runs(s, conn_id)
    if conn is None or not life.decide(conn, runs, at, policy).due:
        return None
    try:
        return await _locked(sm, store, policy, mode, ws, conn_id, at)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != LOCK_NOT_AVAILABLE:
            raise
        logger.info("import lifecycle: connection %s busy, next pass", conn_id,
                    extra={"event": "import"})  # fmt: skip
        return None


async def _locked(
    sm: Sessionmaker,
    store: ObjectStore,
    policy: life.Policy,
    mode: life.Mode,
    ws: UUID,
    conn_id: UUID,
    at: datetime,
) -> Finding | None:
    """Locks the connection, then its runs, both NOWAIT: sync-stop takes the run first and
    resume the connection first, so waiting here could deadlock with one of them."""
    closed: Mapping[Any, Any] | None = None
    async with workspace_session(sm, ws) as s:
        conn = await repo.connection_nowait(s, conn_id)
        if conn is None:
            return None
        runs = await repo.connection_runs(s, conn_id, lock=True)
        decision = life.decide(conn, runs, at, policy)  # again, now nothing can move
        if not decision.due or decision.reason is None:
            return None
        label = f"Import from {rules.label(conn['source'])}"
        detail = _detail(conn_id, decision)
        since = at - REPORT_EVERY
        if decision.action is life.Action.warn or mode is life.Mode.report:
            action = WARNED if decision.action is life.Action.warn else REPORTED
            logger.info(
                "import lifecycle %s: connection %s, %s", action, conn_id, detail["reason"],
                extra={"event": "import"},
            )  # fmt: skip
            if not await repo.reported_since(s, conn_id, action, since):
                await audit.record_server(s, ws, Area.imports, action, label, detail=detail)
            return Finding(ws, conn_id, conn["source"], decision.action.value,
                           decision.reason.value, decision.due_at, done=False)  # fmt: skip
        syncing = next((r for r in runs if r["state"] == "done" and r["sync_on"]), None)
        if syncing is not None:
            await repo.stop_sync(s, syncing["id"])
            await repo.add_event(
                s, ws, conn_id, "sync_stopped", run_id=syncing["id"],
                detail={"reason": decision.reason.value},
            )  # fmt: skip
        if await delete_connection_secrets(
            s, ws, conn_id, reason=decision.reason.value,
            run_id=syncing["id"] if syncing is not None else (runs[0]["id"] if runs else None),
        ):  # fmt: skip
            await audit.record_server(s, ws, Area.imports, CLOSED, label, detail=detail)
            closed = conn
    if closed is None:
        return None
    await delete_files(store, closed)  # after the commit; best effort for uploaded parts
    logger.info(
        "import lifecycle closed connection %s: %s", conn_id, decision.reason.value,
        extra={"event": "import"},
    )  # fmt: skip
    return Finding(ws, conn_id, conn["source"], "close", decision.reason.value,
                   decision.due_at, done=True)  # fmt: skip
