"""A 2 GiB uploaded export imports in bounded memory (import plan Phase 1, acceptance).

Slow: run with `CEDESK_SLOW_TESTS=1`. Nothing is stored in git or on disk: the object store
here makes each 8 MiB part on demand from a formula (fixed-length NDJSON ticket lines), so
the test reads 2 GiB through the real path (parts -> `PartReader` -> NDJSON reader ->
`FileImportSource` -> the framework's writer) while a thread samples the process's resident
memory. The upload is completed through the service (each part's SHA-256 is checked and the
file's SHA-256 computed), then run by the worker to the end.

`CEDESK_LARGE_EXPORT_BYTES` changes the size (default 2 GiB).
"""

import asyncio
import hashlib
import json
import os
import threading
import time
from typing import Any

import pytest

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.import_files import MIB, Limits
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework
from cedesk.main import create_app
from cedesk.storage import ObjectMissing
from tests.db.helpers import Sm, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_uploads import ON, UP
from tests.db.test_imports import desk, end_runs, sql, start
from tests.support.fixture_format import FORMAT_ID, fixture_format

pytestmark = [
    pytest.mark.db,
    pytest.mark.slow,
    pytest.mark.skipif(os.environ.get("CEDESK_SLOW_TESTS") != "1", reason="CEDESK_SLOW_TESTS=1"),
]

__all__ = ["fixture_format"]

SIZE = int(os.environ.get("CEDESK_LARGE_EXPORT_BYTES", str(2 * 1024 * MIB)))
PART = 8 * MIB
LINE = 40_000  # bytes per ticket line, newline included (the body stays under BODY_MAX)
GROWTH_MAX = 64 * MIB


def line(i: int) -> bytes:
    head = {
        "id": f"t{i:09d}", "subject": f"Large {i:09d}", "status": "open",
        "created_at": "2025-01-01T08:00:00Z",
        "requester": {"id": "c-large", "email": "large@example.org", "name": "Large"},
        "messages": [{"id": f"t{i:09d}-m", "kind": "customer", "created_at":
                      "2025-01-01T09:00:00Z", "attachments": [], "body": ""}],
    }  # fmt: skip
    raw = json.dumps(head).encode()
    pad = LINE - len(raw) - 1
    return raw[:-4] + b"x" * pad + b'"}]}\n'


assert len(line(0)) == LINE and len(line(123_456)) == LINE
LINES = SIZE // LINE
TOTAL = LINES * LINE  # the file is whole lines


def part(n: int) -> bytes:
    start, end = n * PART, min(TOTAL, (n + 1) * PART)
    first, last = start // LINE, (end - 1) // LINE
    data = b"".join(line(i) for i in range(first, last + 1))
    offset = start - first * LINE
    return data[offset : offset + (end - start)]


class GeneratedStore:
    """Parts made on demand; anything else the import stores is kept in memory."""

    def __init__(self, prefix: str = "") -> None:
        self.prefix = prefix
        self.other: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, *, content_type: str) -> None:
        if "/parts/" not in key:
            self.other[key] = data

    async def get(self, key: str) -> bytes:
        if "/parts/0/" in key:
            return part(int(key.rsplit("/", 1)[1]))
        try:
            return self.other[key]
        except KeyError:
            raise ObjectMissing(key) from None

    async def delete(self, key: str) -> None:
        self.other.pop(key, None)

    async def download_url(self, key: str, *, name: str, content_type: str, expires_in: int) -> str:
        return key


def rss() -> int:
    with open("/proc/self/statm") as f:
        return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")


class Sampler:
    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.peak = max(self.peak, rss())
            time.sleep(0.02)

    def __enter__(self) -> "Sampler":
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop.set()
        self._thread.join()


async def test_a_2_gib_export_imports_in_bounded_memory(
    app_sessionmaker: Sm, fixture_format: Any
) -> None:
    from httpx import ASGITransport, AsyncClient

    sm = app_sessionmaker
    app = create_app(ON)
    app.state.sessionmaker = sm
    store = GeneratedStore()
    importers = framework.make_importers(
        ON.secret_key.get_secret_value(), store, limits=Limits(part_bytes=PART)
    )
    app.state.importers = importers
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        w = await desk(c, sm)
        upload = ok(await c.post(UP, headers=w["admin"], json={
            "source": "csv", "format": FORMAT_ID,
            "files": [{"name": "tickets.ndjson", "size": TOTAL}],
        }), 201)  # fmt: skip
        parts = upload["files"][0]["parts"]
        assert parts == -(-TOTAL // PART)
        for n in range(parts):  # the parts "arrived": their SHA-256 noted as put_part does
            digest = hashlib.sha256(part(n)).hexdigest()
            async with workspace_session(sm, w["ws"]) as s:
                await repo.set_part(s, upload["id"], 0, n, digest, "2026-12-14T00:00:00+00:00")
        t0 = time.monotonic()
        done = ok(await c.post(f"{UP}/{upload['id']}/complete", headers=w["admin"]))
        assert done["counts"]["tickets"] == LINES, done["problems"]
        checked = time.monotonic() - t0

        run_id = await start(c, w, done["connection"], kinds=["tickets"])
        await asyncio.sleep(0)
        baseline = rss()
        t1 = time.monotonic()
        with Sampler() as sampler:
            for _ in range(100_000):
                await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now() "
                          "WHERE state <> 'failed'")  # fmt: skip
                await framework.run_due(sm, importers)
                row = await run_row(sm, w["ws"], run_id)
                if row["state"] in ("done", "failed"):
                    break
        took = time.monotonic() - t1
        growth = sampler.peak - baseline
        print(
            f"\nLARGE EXPORT: {TOTAL / MIB:.0f} MiB, {LINES} tickets, {parts} parts; "
            f"complete (sha256 + validate) {checked:.0f}s; import {took:.0f}s; "
            f"baseline RSS {baseline / MIB:.0f} MiB, peak {sampler.peak / MIB:.0f} MiB, "
            f"growth {growth / MIB:.1f} MiB"
        )
        assert row["state"] == "done", row["last_error"]
        assert row["counts"]["tickets"]["created"] == LINES
        [count] = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_ticket WHERE source = 'csv'")
        assert count["n"] == LINES
        assert growth < GROWTH_MAX, f"memory grew {growth / MIB:.1f} MiB"
        await end_runs(sm, w["ws"])
