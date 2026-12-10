"""The self-hosting control center (differentiator plan #10); the rules are in
domain/ops.py.

`status` runs every check and never fails on one: a check that can't read what it needs
says `skipped` or `problem` with the reason. Only Admins of the workspace named by
`CEDESK_OPS_ADMIN_WORKSPACE` see it; for everyone else, and when the setting is empty, the
route answers 404 as if it didn't exist.
"""

import asyncio
import os
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ops as rules
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.ops import Check
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import ops as repo
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound
from cedesk.scanning import Scanner
from cedesk.settings import Settings

NOT_FOUND = "Not Found"
SCAN_TIMEOUT = 5.0
UPDATE_TIMEOUT = 5.0
VERSION = "0.1.0"
ROOT = Path(__file__).resolve().parents[4]


def migration_head() -> str | None:
    """The migration the code expects, or None when the migrations aren't shipped."""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        ini = ROOT / "alembic.ini"
        if not ini.exists():
            return None
        return ScriptDirectory.from_config(Config(str(ini))).get_current_head()
    except Exception:
        return None


def allowed(settings: Settings, caller: Caller) -> bool:
    ws = settings.ops_admin_workspace.strip()
    if not ws or caller.api_key_id is not None:
        return False
    try:
        return UUID(ws) == caller.workspace_id and caller.can(Action.settings)
    except ValueError:
        return False


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")[:100_000]
    except OSError:
        return None


def _usage(path: str) -> tuple[int | None, int | None]:
    if not path:
        return None, None
    try:
        found = shutil.disk_usage(path)
    except OSError:
        return None, None
    return found.free, found.total


async def _scan(scanner: Scanner | None) -> str | None:
    assert scanner is not None
    try:
        async with asyncio.timeout(SCAN_TIMEOUT):
            await scanner.scan(b"CeDesk control center check")
    except TimeoutError:
        return "no answer in 5 seconds"
    except Exception as exc:
        return type(exc).__name__
    return None


async def _latest(url: str) -> tuple[str | None, str | None]:
    """(latest version, error). The URL answers JSON {"version": "x.y.z"} or plain text."""
    if not url:
        return None, None
    try:
        async with httpx.AsyncClient(timeout=UPDATE_TIMEOUT) as client:
            r = await client.get(url)
            r.raise_for_status()
        try:
            value = r.json().get("version")
        except ValueError:
            value = r.text.strip()
        return (str(value)[:40] if value else None), None
    except httpx.HTTPError as exc:
        return None, type(exc).__name__


@dataclass(frozen=True)
class Status:
    overall: rules.OpsResult
    checked_at: datetime
    checks: list[Check]


async def _safe(name: str, make: Callable[[], Awaitable[Check]]) -> Check:
    try:
        return await make()
    except Exception as exc:  # one broken check never hides the others
        return Check(name, rules.OpsResult.problem, f"This check failed: {type(exc).__name__}.")


async def status(
    sm: Sessionmaker,
    caller: Caller,
    settings: Settings,
    scanner: Scanner | None,
    *,
    head_in_code: str | None,
) -> Status:
    if not allowed(settings, caller):
        raise NotFound(NOT_FOUND)
    now = datetime.now(UTC)

    async def database() -> Check:
        async with sm() as s, s.begin():
            found = await repo.migration(s)
            size = await repo.database_size(s)
        check = rules.database(found, head_in_code)
        return Check(
            check.name, check.result, check.detail, {**(check.data or {}), "size_bytes": size}
        )

    async def worker() -> Check:
        async with sm() as s, s.begin():
            return rules.worker(await repo.last_beat(s), now)

    async def outbox() -> Check:
        async with sm() as s, s.begin():
            ids = await auth_repo.all_workspace_ids(s)
        waiting, oldest = 0, None
        for ws in ids:
            async with workspace_session(sm, ws) as s:
                count, first = await repo.outbox_waiting(s)
            waiting += count
            if first is not None and (oldest is None or first < oldest):
                oldest = first
        return rules.outbox(waiting, oldest, now)

    async def ai() -> Check:
        async with sm() as s, s.begin():
            ids = await auth_repo.all_workspace_ids(s)
        queued, failed, paused, oldest = 0, 0, 0, None
        for ws in ids:
            async with workspace_session(sm, ws) as s:
                row = await ai_repo.job_counts(s, now - timedelta(hours=24))
                health = await ai_repo.health_name(s)
            queued += int(row["queued"])
            failed += int(row["failed"])
            paused += int(health not in (None, "ok"))
            first = row["oldest"]
            if first is not None and (oldest is None or first < oldest):
                oldest = first
        return rules.ai(queued, oldest, failed, paused, now)

    async def virus() -> Check:
        return rules.scanner(
            scanner is not None, await _scan(scanner) if scanner is not None else None
        )

    async def version() -> Check:
        latest, error = await _latest(settings.ops_update_url)
        return rules.version(VERSION, settings.git_commit or None, latest, error)

    uploads = settings.storage_local_path if settings.storage_driver.value == "local" else ""
    checks = [
        Check("api", rules.OpsResult.ok, "Answers."),
        await _safe("database", database),
        await _safe("worker", worker),
        await _safe("virus_scanner", virus),
        rules.disk("disk_uploads", "Uploaded files", *_usage(uploads)),
        rules.disk("disk_database", "Database volume", *_usage(settings.ops_db_data_path)),
        rules.memory(_read("/proc/meminfo")),
        rules.cpu(_read("/proc/loadavg"), os.cpu_count()),
        rules.backup(_read(settings.ops_backup_status_path), now),
        await _safe("version", version),
        await _safe("outbox", outbox),
        await _safe("ai", ai),
        rules.cost(settings.ops_monthly_cost),
    ]
    return Status(rules.overall(checks), now, checks)


async def beat(sm: Sessionmaker) -> None:
    """The worker, after each pass."""
    async with sm() as s, s.begin():
        await repo.beat(s)
