"""Uploading export files in parts (import plan Phase 1), through the real API with RLS on.

Start, send parts, complete; the same part twice (idempotent); other bytes for a received
part (refused); a wrong checksum, length or size; completion with a part missing (refused),
then resumed after a "browser reload" from the upload's state; `Idempotency-Key` replays;
abandon (parts deleted, connection closed); an unfinished upload is refused by discover, dry
run and run and is not in the history; another workspace can't see or touch it; the routes
are 404 with the setting off and 403 for anyone but an Admin.

The parts go to an in-memory object store (so the test can see every key), and the test-only
format `test-fixture-v1` (`tests/support/fixture_format.py`) is registered per test.
"""

import hashlib
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response

from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.service.imports import framework
from cedesk.main import create_app
from cedesk.settings import Settings
from cedesk.storage import ObjectMissing
from cedesk.storage.base import check_key
from tests.db.helpers import Sm, ok
from tests.db.test_imports import I, desk, end_runs, sql
from tests.support.fixture_format import (
    FORMAT_ID,
    contact_line,
    fixture_format,
    fixture_zip,
    ndjson_bytes,
    ticket_line,
)

pytestmark = pytest.mark.db

__all__ = ["fixture_format"]  # the fixture, shared

UP = f"{I}/uploads"
ON = Settings(sign_in_limit=100_000, import_file_uploads=True)
OFF = Settings(sign_in_limit=100_000)
PART = 1024  # small parts, so a test file has many


class MemoryStore:
    """An object store in memory: every key the test leaves behind can be seen."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self.objects[check_key(key)] = bytes(data)

    async def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError:
            raise ObjectMissing(key) from None

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def download_url(self, key: str, *, name: str, content_type: str, expires_in: int) -> str:
        return f"/files/{key}"

    def parts(self, upload_id: str) -> list[str]:
        return sorted(k for k in self.objects if f"/{upload_id}/parts/" in k)


async def client(sm: Sm, settings: Settings) -> AsyncClient:
    app = create_app(settings)
    app.state.sessionmaker = sm
    store = MemoryStore()
    app.state.importers = framework.make_importers(
        settings.secret_key.get_secret_value(), store, limits=Limits(part_bytes=PART)
    )
    c = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    c.desk_app = app  # type: ignore[attr-defined]
    c.store = store  # type: ignore[attr-defined]
    return c


@pytest.fixture
async def up(app_sessionmaker: Sm, fixture_format: Any) -> AsyncIterator[AsyncClient]:
    async with await client(app_sessionmaker, ON) as c:
        yield c


def store_of(c: AsyncClient) -> MemoryStore:
    found: MemoryStore = c.store  # type: ignore[attr-defined]
    return found


def importers_of(c: AsyncClient) -> framework.Importers:
    found: framework.Importers = c.desk_app.state.importers  # type: ignore[attr-defined]
    return found


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split(data: bytes, size: int = PART) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


def files_body(files: Mapping[str, bytes], **extra: Any) -> dict[str, Any]:
    return {
        "source": "csv", "format": FORMAT_ID,
        "files": [{"name": n, "size": len(d)} for n, d in files.items()], **extra,
    }  # fmt: skip


async def begin_upload(
    c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes], headers: Mapping[str, str] = {}
) -> dict[str, Any]:
    r = await c.post(UP, headers={**w["admin"], **headers}, json=files_body(files))
    return ok(r, 201)  # type: ignore[no-any-return]


async def put(
    c: AsyncClient, who: Mapping[str, str], upload_id: str, i: int, n: int, data: bytes,
    digest: str | None = None,
) -> Response:  # fmt: skip
    return await c.put(
        f"{UP}/{upload_id}/files/{i}/parts/{n}", content=data,
        headers={**who, "X-Content-SHA256": digest or sha(data),
                 "Content-Type": "application/octet-stream"},
    )  # fmt: skip


async def send(
    c: AsyncClient, w: dict[str, Any], upload: Mapping[str, Any], files: Sequence[bytes],
    skip: set[tuple[int, int]] = frozenset(),  # type: ignore[assignment]
) -> None:  # fmt: skip
    for i, data in enumerate(files):
        for n, chunk in enumerate(split(data, upload["files"][i]["part_size"])):
            if (i, n) not in skip:
                ok(await put(c, w["admin"], upload["id"], i, n, chunk))


async def complete(c: AsyncClient, who: Mapping[str, str], upload_id: str) -> Response:
    return await c.post(f"{UP}/{upload_id}/complete", headers=who)


async def uploaded(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes]) -> dict[str, Any]:
    upload = await begin_upload(c, w, files)
    await send(c, w, upload, list(files.values()))
    return ok(await complete(c, w["admin"], upload["id"]))  # type: ignore[no-any-return]


def tickets_file(n: int = 30) -> bytes:
    return ndjson_bytes([ticket_line(i) for i in range(n)])


def contacts_file(n: int = 40) -> bytes:
    return ndjson_bytes([contact_line(i) for i in range(n)])


# The happy path


async def test_start_send_parts_and_complete(up: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    files = {"contacts.ndjson": contacts_file(), "tickets.ndjson": tickets_file()}
    upload = await begin_upload(up, w, files)
    assert upload["state"] == "receiving" and upload["format"] == FORMAT_ID
    assert upload["connection"]["state"] == "connected"
    assert upload["connection"]["credentials_hint"] is None
    assert [f["parts"] for f in upload["files"]] == [len(split(d)) for d in files.values()]
    assert all(f["received"] == [] and f["part_size"] == PART for f in upload["files"])

    await send(up, w, upload, list(files.values()))
    keys = store_of(up).parts(upload["id"])
    assert keys[0] == f"imports/{w['ws']}/{upload['id']}/parts/0/0"
    assert len(keys) == sum(f["parts"] for f in upload["files"])

    done = ok(await complete(up, w["admin"], upload["id"]))
    assert done["state"] == "complete" and done["completed_at"]
    assert done["problems"] == []
    assert done["counts"]["contacts"] == 40 and done["counts"]["tickets"] == 30
    assert [f["sha256"] for f in done["files"]] == [sha(d) for d in files.values()]
    assert [f["kind"] for f in done["files"]] == ["contacts", "tickets"]

    [event] = await sql(sm, w["ws"], "SELECT kind, detail FROM hd_import_event "
                        "WHERE connection_id = :c", c=upload["id"])  # fmt: skip
    assert event["kind"] == "connected" and event["detail"]["format"] == FORMAT_ID
    audit = await sql(sm, w["ws"], "SELECT action FROM hd_audit WHERE target_id = :c "
                      "ORDER BY at", c=upload["id"])  # fmt: skip
    assert [a["action"] for a in audit] == ["upload_started", "connected"]

    # Discover works like any source once complete; completing again changes nothing.
    found = ok(await up.get(f"{I}/connections/{upload['id']}/discover", headers=w["admin"]))
    assert found["counts"]["tickets"] == 30
    assert ok(await complete(up, w["admin"], upload["id"]))["state"] == "complete"


# Parts


async def test_the_same_part_twice_changes_nothing_and_other_bytes_are_refused(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    data = tickets_file(5)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    first = split(data)[0]
    assert ok(await put(up, w["admin"], upload["id"], 0, 0, first))["replayed"] is False
    assert ok(await put(up, w["admin"], upload["id"], 0, 0, first))["replayed"] is True
    other = b"x" * len(first)
    r = await put(up, w["admin"], upload["id"], 0, 0, other)
    assert r.status_code == 409 and "other bytes" in r.json()["error"]["message"]
    assert store_of(up).objects[store_of(up).parts(upload["id"])[0]] == first


async def test_bad_parts_are_refused(up: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(up, app_sessionmaker)
    data = tickets_file(5)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    chunk = split(data)[0]
    r = await put(up, w["admin"], upload["id"], 0, 0, chunk, digest="0" * 64)
    assert r.status_code == 422 and "X-Content-SHA256" in r.json()["error"]["message"]
    r = await put(up, w["admin"], upload["id"], 0, 0, chunk[:-1])
    assert r.status_code == 422 and "must be" in r.json()["error"]["message"]
    r = await put(up, w["admin"], upload["id"], 0, 0, chunk + b"x")
    assert r.status_code == 413
    r = await put(up, w["admin"], upload["id"], 0, 999, chunk)
    assert r.status_code == 404
    r = await put(up, w["admin"], upload["id"], 7, 0, chunk)
    assert r.status_code == 404
    r = await put(up, w["admin"], upload["id"], 0, 0, chunk, digest="z" * 64)
    assert r.status_code == 422 and "64 hex" in r.json()["error"]["message"]
    r = await put(up, w["admin"], upload["id"], 0, 0, chunk, digest="ab")
    assert r.status_code == 422  # a header that is sent must be a full SHA-256
    assert store_of(up).parts(upload["id"]) == []


async def put_unhashed(
    c: AsyncClient, who: Mapping[str, str], upload_id: str, i: int, n: int, data: bytes
) -> Response:
    """What a browser on a plain-HTTP page sends: it can't hash, so no X-Content-SHA256."""
    return await c.put(
        f"{UP}/{upload_id}/files/{i}/parts/{n}", content=data,
        headers={**who, "Content-Type": "application/octet-stream"},
    )  # fmt: skip


async def test_parts_without_a_checksum_are_accepted_and_complete(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    files = {"contacts.ndjson": contacts_file(), "tickets.ndjson": tickets_file()}
    upload = await begin_upload(up, w, files)
    for i, data in enumerate(files.values()):
        for n, chunk in enumerate(split(data, upload["files"][i]["part_size"])):
            got = ok(await put_unhashed(up, w["admin"], upload["id"], i, n, chunk))
            assert got["sha256"] == sha(chunk) and got["replayed"] is False
    done = ok(await complete(up, w["admin"], upload["id"]))
    assert done["state"] == "complete" and done["problems"] == []
    assert [f["sha256"] for f in done["files"]] == [sha(d) for d in files.values()]


async def test_without_a_checksum_retries_still_replay_and_other_bytes_are_refused(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    data = tickets_file(5)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    first = split(data)[0]
    assert ok(await put_unhashed(up, w["admin"], upload["id"], 0, 0, first))["replayed"] is False
    assert ok(await put_unhashed(up, w["admin"], upload["id"], 0, 0, first))["replayed"] is True
    assert ok(await put(up, w["admin"], upload["id"], 0, 0, first))["replayed"] is True
    r = await put_unhashed(up, w["admin"], upload["id"], 0, 0, b"x" * len(first))
    assert r.status_code == 409 and "other bytes" in r.json()["error"]["message"]
    assert store_of(up).objects[store_of(up).parts(upload["id"])[0]] == first


async def test_completion_with_a_part_missing_is_refused_then_resumed_after_a_reload(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    data = tickets_file(20)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    parts = split(data)
    await send(up, w, upload, [data], skip={(0, 1), (0, len(parts) - 1)})
    r = await complete(up, w["admin"], upload["id"])
    assert r.status_code == 422
    assert f"parts 1, {len(parts) - 1}" in r.json()["error"]["message"]

    # The browser reloads: it asks what arrived and sends only the rest.
    state = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "receiving"
    missing = sorted(set(range(len(parts))) - set(state["files"][0]["received"]))
    assert missing == [1, len(parts) - 1]
    for n in missing:
        ok(await put(up, w["admin"], upload["id"], 0, n, parts[n]))
    assert ok(await complete(up, w["admin"], upload["id"]))["state"] == "complete"


async def test_problems_are_kept_on_the_upload_and_completion_refused(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    cut = tickets_file(3)[:-40]  # the last line was cut off
    upload = await begin_upload(up, w, {"tickets.ndjson": cut})
    await send(up, w, upload, [cut])
    r = await complete(up, w["admin"], upload["id"])
    assert r.status_code == 422 and "cut off" in r.json()["error"]["message"]
    state = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "receiving"
    [problem] = state["problems"]
    assert problem["file"] == "tickets.ndjson" and problem["line"] == 3


async def test_the_same_file_twice_is_a_problem(up: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(up, app_sessionmaker)
    data = tickets_file(3)
    files = {"tickets.ndjson": data, "copy.ndjson": data}
    upload = await begin_upload(up, w, files)
    await send(up, w, upload, list(files.values()))
    r = await complete(up, w["admin"], upload["id"])
    assert r.status_code == 422 and "same file" in r.json()["error"]["message"]


async def test_a_zip_bomb_and_a_path_in_a_zip_are_refused_at_completion(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    import io
    import zipfile

    w = await desk(up, app_sessionmaker)
    for members, said in (
        ({"tickets.ndjson": b"\0" * (3 * 1024 * 1024)}, "ZIP bomb"),
        ({"../tickets.ndjson": b"{}\n"}, "leaves its folder"),
    ):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        data = out.getvalue()
        upload = await begin_upload(up, w, {"export.zip": data})
        await send(up, w, upload, [data])
        r = await complete(up, w["admin"], upload["id"])
        assert r.status_code == 422 and said in r.json()["error"]["message"], said


async def test_unknown_formats_sources_and_files_are_refused(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    files = {"tickets.ndjson": b"{}\n"}
    r = await up.post(UP, headers=w["admin"], json=files_body(files, format="zendesk-export-v1"))
    assert r.status_code == 422 and "isn't available" in r.json()["error"]["message"]
    r = await up.post(UP, headers=w["admin"], json={**files_body(files), "source": "zendesk"})
    assert r.status_code == 422 and "This format is for: csv" in r.json()["error"]["message"]
    r = await up.post(UP, headers=w["admin"], json=files_body({"a": b""}))
    assert r.status_code == 422
    r = await up.post(UP, headers=w["admin"], json={**files_body(files), "files": []})
    assert r.status_code == 422


# Idempotency


async def test_idempotency_key_replays_start_and_complete(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    files = {"tickets.ndjson": tickets_file(4)}
    key = {"Idempotency-Key": "upload-1"}
    first = await up.post(UP, headers={**w["admin"], **key}, json=files_body(files))
    again = await up.post(UP, headers={**w["admin"], **key}, json=files_body(files))
    assert ok(first, 201)["id"] == ok(again, 201)["id"]
    assert again.headers.get("Idempotent-Replayed") == "true"
    other = await up.post(UP, headers={**w["admin"], **key},
                          json=files_body({"tickets.ndjson": b"x"}))  # fmt: skip
    assert other.status_code == 422
    rows = await sql(sm, w["ws"], "SELECT id FROM hd_import_connection")
    assert len(rows) == 1

    upload = ok(first, 201)
    await send(up, w, upload, list(files.values()))
    done = await up.post(f"{UP}/{upload['id']}/complete", headers={**w["admin"], **key})
    assert done.status_code == 422  # the key was used for another request (the start)
    key2 = {"Idempotency-Key": "complete-1"}
    a = await up.post(f"{UP}/{upload['id']}/complete", headers={**w["admin"], **key2})
    b = await up.post(f"{UP}/{upload['id']}/complete", headers={**w["admin"], **key2})
    assert ok(a)["state"] == ok(b)["state"] == "complete"
    assert b.headers.get("Idempotent-Replayed") == "true"
    events = await sql(sm, w["ws"], "SELECT kind FROM hd_import_event WHERE kind = 'connected'")
    assert len(events) == 1


async def test_a_refused_complete_can_be_retried_with_the_same_key(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    """Review finding (1.F2): the key of a refused complete stayed claimed for ever."""
    w = await desk(up, app_sessionmaker)
    data = tickets_file(4)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    await send(up, w, upload, [data], skip={(0, 0)})
    key = {**w["admin"], "Idempotency-Key": "complete-retry"}
    first = await up.post(f"{UP}/{upload['id']}/complete", headers=key)
    assert first.status_code == 422 and "haven't arrived" in first.json()["error"]["message"]
    ok(await put(up, w["admin"], upload["id"], 0, 0, split(data)[0]))
    again = await up.post(f"{UP}/{upload['id']}/complete", headers=key)
    assert ok(again)["state"] == "complete"
    assert again.headers.get("Idempotent-Replayed") is None
    third = await up.post(f"{UP}/{upload['id']}/complete", headers=key)
    assert ok(third)["state"] == "complete"
    assert third.headers.get("Idempotent-Replayed") == "true"


# Abandon


async def test_abandon_deletes_the_parts_and_closes_the_connection(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    data = tickets_file(10)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    await send(up, w, upload, [data])
    assert store_of(up).parts(upload["id"])
    r = await up.delete(f"{UP}/{upload['id']}", headers=w["admin"])
    assert r.status_code == 204
    assert store_of(up).parts(upload["id"]) == []
    state = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "closed" and state["connection"]["state"] == "closed"
    assert (await up.delete(f"{UP}/{upload['id']}", headers=w["admin"])).status_code == 204
    r = await put(up, w["admin"], upload["id"], 0, 0, b"y" * PART)
    assert r.status_code == 409
    r = await complete(up, w["admin"], upload["id"])
    assert r.status_code == 409
    events = await sql(sm, w["ws"], "SELECT kind, detail FROM hd_import_event "
                       "WHERE connection_id = :c", c=upload["id"])  # fmt: skip
    assert [(e["kind"], e["detail"]["reason"]) for e in events] == [
        ("credentials_deleted", "abandoned")
    ]
    audit = await sql(sm, w["ws"], "SELECT action FROM hd_audit WHERE target_id = :c",
                      c=upload["id"])  # fmt: skip
    assert {a["action"] for a in audit} == {"upload_started", "upload_abandoned"}


# An unfinished upload is not usable


async def test_an_unfinished_upload_is_refused_and_not_listed(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(up, sm)
    data = tickets_file(5)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    conn = upload["id"]
    for r in (
        await up.get(f"{I}/connections/{conn}/discover", headers=w["admin"]),
        await up.post(f"{I}/connections/{conn}/dry-run", headers=w["admin"], json={}),
        await up.post(f"{I}/connections/{conn}/run", headers=w["admin"], json={}),
        await up.get(f"{I}/connections/{conn}/report", headers=w["admin"]),
    ):
        assert r.status_code == 409, r.text
        assert "isn't complete" in r.json()["error"]["message"]
    history = ok(await up.get(f"{I}/history", headers=w["admin"]))
    assert history["runs"] == []
    r = await up.post(f"{I}/connections/{conn}/credentials", headers=w["admin"],
                      json={"credentials": {"token": "x"}})  # fmt: skip
    assert r.status_code == 409 and "no credentials" in r.json()["error"]["message"]
    await end_runs(sm, w["ws"])


# Who can


async def test_another_workspace_cant_see_or_touch_an_upload(
    up: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(up, app_sessionmaker)
    other = await desk(up, app_sessionmaker)
    data = tickets_file(5)
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    them = other["admin"]
    assert (await up.get(f"{UP}/{upload['id']}", headers=them)).status_code == 404
    assert (await put(up, them, upload["id"], 0, 0, split(data)[0])).status_code == 404
    assert (await complete(up, them, upload["id"])).status_code == 404
    assert (await up.delete(f"{UP}/{upload['id']}", headers=them)).status_code == 404
    assert store_of(up).parts(upload["id"]) == []
    mine = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert mine["state"] == "receiving"


async def test_only_admins_upload(up: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(up, app_sessionmaker)
    data = tickets_file(3)
    r = await up.post(UP, headers=w["asha"], json=files_body({"tickets.ndjson": data}))
    assert r.status_code == 403
    upload = await begin_upload(up, w, {"tickets.ndjson": data})
    assert (await up.get(f"{UP}/{upload['id']}", headers=w["asha"])).status_code == 403
    assert (await put(up, w["asha"], upload["id"], 0, 0, split(data)[0])).status_code == 403
    assert (await complete(up, w["asha"], upload["id"])).status_code == 403
    assert (await up.delete(f"{UP}/{upload['id']}", headers=w["asha"])).status_code == 403


async def test_every_upload_route_is_404_with_the_setting_off(
    app_sessionmaker: Sm, fixture_format: Any
) -> None:
    async with await client(app_sessionmaker, OFF) as c:
        w = await desk(c, app_sessionmaker)
        some = "00000000-0000-0000-0000-000000000001"
        for r in (
            await c.post(UP, headers=w["admin"], json=files_body({"tickets.ndjson": b"{}\n"})),
            await put(c, w["admin"], some, 0, 0, b"{}\n"),
            await c.get(f"{UP}/{some}", headers=w["admin"]),
            await complete(c, w["admin"], some),
            await c.delete(f"{UP}/{some}", headers=w["admin"]),
        ):
            assert r.status_code == 404, r.text
        rows = await sql(app_sessionmaker, w["ws"], "SELECT id FROM hd_import_connection")
        assert rows == []
        assert store_of(c).objects == {}


async def test_a_zip_upload_lists_its_kind(up: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(up, app_sessionmaker)
    data = fixture_zip(3, 4)
    done = await uploaded(up, w, {"export.zip": data})
    assert done["files"][0]["kind"] == "zip"
    assert done["counts"]["contacts"] == 3 and done["counts"]["tickets"] == 4


# Big uploads are checked by the worker, not in the request (import plan 1.F1)


async def test_a_big_upload_is_checked_by_the_worker(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cedesk.helpdesk.service.imports import uploads as upload_service

    monkeypatch.setattr(upload_service, "INLINE_CHECK_BYTES", 0)  # every upload is "big"
    sm = app_sessionmaker
    w = await desk(up, sm)
    files = {"contacts.ndjson": contacts_file(), "tickets.ndjson": tickets_file()}
    upload = await begin_upload(up, w, files)
    await send(up, w, upload, list(files.values()))

    r = await complete(up, w["admin"], upload["id"])
    assert r.status_code == 202 and r.json()["state"] == "checking"
    assert r.json()["files"][0]["sha256"] == ""  # nothing was read in the request
    # Asked again while waiting: the same answer, no second check queued.
    assert (await complete(up, w["admin"], upload["id"])).status_code == 202
    # While checking, parts can't change and the upload can't be used.
    first = split(files["contacts.ndjson"])[0]
    assert (await put(up, w["admin"], upload["id"], 0, 0, b"x" * len(first))).status_code == 409
    busy = await up.get(f"{I}/connections/{upload['id']}/discover", headers=w["admin"])
    assert busy.status_code == 409 and "being checked" in busy.json()["error"]["message"]

    assert await upload_service.check_due(sm, importers_of(up)) == 1
    assert await upload_service.check_due(sm, importers_of(up)) == 0  # nothing left
    done = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert done["state"] == "complete" and done["completed_at"] and done["problems"] == []
    assert [f["sha256"] for f in done["files"]] == [sha(d) for d in files.values()]
    assert done["counts"]["tickets"] == 30
    [event] = await sql(sm, w["ws"], "SELECT kind, member_id FROM hd_import_event "
                        "WHERE connection_id = :c", c=upload["id"])  # fmt: skip
    assert event["kind"] == "connected" and event["member_id"] is not None
    audit = await sql(sm, w["ws"], "SELECT action, actor_id FROM hd_audit WHERE target_id = :c "
                      "ORDER BY at", c=upload["id"])  # fmt: skip
    assert [a["action"] for a in audit] == ["upload_started", "connected"]
    assert audit[1]["actor_id"] == event["member_id"]  # the Admin who asked, not "server"
    found = ok(await up.get(f"{I}/connections/{upload['id']}/discover", headers=w["admin"]))
    assert found["counts"]["tickets"] == 30


async def test_a_big_upload_with_problems_goes_back_to_receiving(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cedesk.helpdesk.service.imports import uploads as upload_service

    monkeypatch.setattr(upload_service, "INLINE_CHECK_BYTES", 0)
    w = await desk(up, app_sessionmaker)
    cut = tickets_file(3)[:-40]
    upload = await begin_upload(up, w, {"tickets.ndjson": cut})
    await send(up, w, upload, [cut])
    assert (await complete(up, w["admin"], upload["id"])).status_code == 202
    assert await upload_service.check_due(app_sessionmaker, importers_of(up)) == 1
    state = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "receiving"
    [problem] = state["problems"]
    assert problem["file"] == "tickets.ndjson" and problem["line"] == 3
    events = await sql(app_sessionmaker, w["ws"], "SELECT kind FROM hd_import_event "
                       "WHERE connection_id = :c", c=upload["id"])  # fmt: skip
    assert events == []


async def test_a_check_that_keeps_failing_goes_back_to_the_admin(
    up: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final pre-push review: an unexpected error left the upload `checking` for ever."""
    from cedesk.helpdesk.service.imports import uploads as upload_service

    monkeypatch.setattr(upload_service, "INLINE_CHECK_BYTES", 0)
    monkeypatch.setattr(upload_service, "CHECK_LEASE_SECONDS", 0)  # re-claimable at once

    def broken(*_a: object) -> None:
        raise RuntimeError("storage down")

    monkeypatch.setattr(upload_service, "_check", broken)
    sm = app_sessionmaker
    w = await desk(up, sm)
    files = {"contacts.ndjson": contacts_file(), "tickets.ndjson": tickets_file()}
    upload = await begin_upload(up, w, files)
    await send(up, w, upload, list(files.values()))
    assert (await complete(up, w["admin"], upload["id"])).status_code == 202
    for _ in range(upload_service.CHECK_ATTEMPTS):
        await upload_service.check_due(sm, importers_of(up), budget=0.5)
        state = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
        assert state["state"] == "checking"
    await upload_service.check_due(sm, importers_of(up), budget=0.5)
    state = ok(await up.get(f"{UP}/{upload['id']}", headers=w["admin"]))
    assert state["state"] == "receiving"
    assert "couldn't be checked" in json.dumps(state["problems"])
