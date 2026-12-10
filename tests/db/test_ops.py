"""The self-hosting control center (differentiator plan #10) through the real API: off by
default, only the owner workspace's Admins, every check present, and a stopped worker or
an old backup shown as a problem."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from cedesk.helpdesk.service import ops
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, bearer, new_workspace, ok, sign_in

pytestmark = pytest.mark.db

URL = "/api/v1/ops/status"


def server(**settings: Any) -> Settings:
    return Settings(_env_file=None, sign_in_limit=100_000, **settings)  # type: ignore[call-arg]


@asynccontextmanager
async def app_with(sm: Sm, **settings: Any) -> AsyncIterator[AsyncClient]:
    app = create_app(server(**settings))
    app.state.sessionmaker = sm
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def owner(client: AsyncClient, sm: Sm) -> dict[str, Any]:
    slug = await new_workspace(sm)
    token = await sign_in(client, slug, "admin@example.com")
    agent = await add(client, token, "neha@example.com", "agent", "Neha")
    me = ok(await client.get("/api/v1/me", headers=bearer(token)))
    return {"slug": slug, "h": bearer(token), "ws": UUID(me["workspace"]["id"]), "agent": agent}


def checks(found: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in found["checks"]}


async def test_off_by_default_and_only_for_the_owner_workspaces_admins(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await owner(client, app_sessionmaker)
    other = await owner(client, app_sessionmaker)
    assert (await client.get(URL, headers=w["h"])).status_code == 404  # setting empty
    async with app_with(app_sessionmaker, ops_admin_workspace=str(w["ws"])) as c:
        assert (await c.get(URL, headers=w["h"])).status_code == 200
        assert (await c.get(URL, headers=other["h"])).status_code == 404  # another workspace
        neha = bearer(await sign_in(c, w["slug"], "neha@example.com"))
        assert (await c.get(URL, headers=neha)).status_code == 404  # not an Admin
        key = ok(await c.post("/api/v1/api-keys", headers=w["h"],
                              json={"name": "k", "access": "admin"}), 201)  # fmt: skip
        assert (await c.get(URL, headers=bearer(key["key"]))).status_code == 403


async def test_every_check_and_what_makes_a_problem(
    client: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    w = await owner(client, app_sessionmaker)
    status_file = tmp_path / "last-backup.json"
    fresh = datetime.now(UTC) - timedelta(hours=3)
    status_file.write_text(json.dumps(
        {"at": fresh.isoformat(), "ok": True, "encrypted": True, "size_bytes": 1234}))  # fmt: skip
    settings = {
        "ops_admin_workspace": str(w["ws"]),
        "ops_backup_status_path": str(status_file),
        "ops_monthly_cost": "45 USD",
        "storage_local_path": str(tmp_path),
        "scan_backend": "none",
        "git_commit": "abcdef1234567890",
    }
    await ops.beat(app_sessionmaker)
    async with app_with(app_sessionmaker, **settings) as c:
        found = ok(await c.get(URL, headers=w["h"]))
    by_name = checks(found)
    assert set(by_name) == {
        "api", "database", "worker", "virus_scanner", "disk_uploads", "disk_database",
        "memory", "cpu", "backup", "version", "outbox", "ai", "cost",
    }  # fmt: skip
    assert by_name["database"]["result"] == "ok"
    assert by_name["database"]["data"]["migration"] == ops.migration_head()
    assert by_name["worker"]["result"] == "ok"
    assert by_name["backup"]["result"] == "ok"
    assert by_name["virus_scanner"]["result"] == "skipped"
    assert by_name["disk_database"]["result"] == "skipped"
    assert by_name["cost"]["detail"] == "45 USD a month, 540 a year."
    assert "abcdef123456" in by_name["version"]["detail"]

    # The worker stopped two minutes ago, and the backup is two days old: both red.
    await _age_heartbeat(app_sessionmaker, minutes=5)
    status_file.write_text(json.dumps({"at": (fresh - timedelta(days=2)).isoformat(),
                                       "ok": True, "encrypted": True}))  # fmt: skip
    async with app_with(app_sessionmaker, **settings) as c:
        found = ok(await c.get(URL, headers=w["h"]))
    by_name = checks(found)
    assert found["overall"] == "problem"
    assert by_name["worker"]["result"] == "problem"
    assert by_name["backup"]["result"] == "problem"
    await ops.beat(app_sessionmaker)


async def _age_heartbeat(sm: Sm, *, minutes: int) -> None:
    async with sm() as s, s.begin():
        await s.execute(
            text("UPDATE worker_heartbeat SET at = now() - make_interval(mins => :m)"),
            {"m": minutes},
        )
