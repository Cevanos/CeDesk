"""Import plan 1.F3: one upload and import against an S3-compatible store over HTTP, not
the in-memory test store. RLS on.

The store is the real `S3Store` (boto3, signature v4, path style). By default it talks to
moto's S3 server started on 127.0.0.1 for this test (an S3 API emulator, NOT MinIO). Set
CEDESK_TEST_S3_URL (and CEDESK_TEST_S3_KEY / CEDESK_TEST_S3_SECRET) to run the same test
against a real MinIO or other S3-compatible server; a bucket is made and removed. With
neither (moto's server needs Flask), the tests are skipped:
`uv run --with "moto[server]" pytest tests/db/test_import_s3_store.py`.
"""

import os
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import boto3
import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.service.imports import framework
from cedesk.main import create_app
from cedesk.storage.s3 import S3Store
from tests.db.helpers import Sm, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_file_source import NOTE, imported, until_done
from tests.db.test_import_uploads import ON, PART, begin_upload, complete, send
from tests.db.test_imports import desk, end_runs, sql, start
from tests.support.fixture_format import fixture_format, fixture_zip

pytestmark = pytest.mark.db

__all__ = ["fixture_format"]


@pytest.fixture
def s3() -> Iterator[dict[str, Any]]:
    url = os.environ.get("CEDESK_TEST_S3_URL")
    server = None
    if url:
        key = os.environ.get("CEDESK_TEST_S3_KEY", "")
        secret = os.environ.get("CEDESK_TEST_S3_SECRET", "")
    else:
        pytest.importorskip(
            "flask", reason="no S3 server: set CEDESK_TEST_S3_URL or add moto[server]"
        )
        from moto.server import ThreadedMotoServer

        server = ThreadedMotoServer(ip_address="127.0.0.1", port=0)
        server.start()
        host, port = server.get_host_and_port()
        url, key, secret = f"http://{host}:{port}", "testing", "testing"
    bucket = f"cedesk-1f3-{time.time_ns()}"
    client = boto3.client(
        "s3", endpoint_url=url, aws_access_key_id=key, aws_secret_access_key=secret,
        region_name="us-east-1",
    )  # fmt: skip
    client.create_bucket(Bucket=bucket)
    try:
        yield {"url": url, "key": key, "secret": secret, "bucket": bucket, "client": client}
    finally:
        listed = client.list_objects_v2(Bucket=bucket).get("Contents") or []
        for item in listed:
            client.delete_object(Bucket=bucket, Key=item["Key"])
        client.delete_bucket(Bucket=bucket)
        if server is not None:
            server.stop()


def keys(s3: dict[str, Any], prefix: str = "") -> list[str]:
    found = s3["client"].list_objects_v2(Bucket=s3["bucket"], Prefix=prefix).get("Contents")
    return sorted(item["Key"] for item in found or [])


@pytest.fixture
async def s3up(
    app_sessionmaker: Sm, fixture_format: Any, s3: dict[str, Any]
) -> AsyncIterator[AsyncClient]:
    app = create_app(ON)
    app.state.sessionmaker = app_sessionmaker
    store = S3Store(
        bucket=s3["bucket"], region="us-east-1", endpoint_url=s3["url"],
        access_key_id=s3["key"], secret_access_key=s3["secret"], path_style=True,
    )  # fmt: skip
    app.state.store = store
    app.state.importers = framework.make_importers(
        ON.secret_key.get_secret_value(), store, limits=Limits(part_bytes=PART)
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.desk_app = app  # type: ignore[attr-defined]
        yield c


async def test_upload_and_import_through_an_s3_store(
    s3up: AsyncClient, app_sessionmaker: Sm, s3: dict[str, Any]
) -> None:
    sm = app_sessionmaker
    w = await desk(s3up, sm)
    data = fixture_zip(12, 9, attachment=NOTE)
    upload = await begin_upload(s3up, w, {"export.zip": data})
    await send(s3up, w, upload, [data])
    prefix = f"imports/{w['ws']}/{upload['id']}/parts/"
    assert len(keys(s3, prefix)) == upload["files"][0]["parts"] > 1  # stored in the bucket

    done = ok(await complete(s3up, w["admin"], upload["id"]))
    assert done["state"] == "complete" and done["problems"] == []
    run_id = await start(s3up, w, done["connection"])
    await until_done(s3up, sm, w["ws"], run_id)

    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "done", row["last_error"]
    assert row["counts"]["tickets"]["created"] == 9
    got = await imported(sm, w["ws"])
    assert len(got["contacts"]) == 12 and len(got["tickets"]) == 9
    files = await sql(sm, w["ws"], "SELECT object_key FROM hd_attachment")
    assert len(files) == 9
    for f in files:  # the attachments went to the same bucket, with their bytes
        body = s3["client"].get_object(Bucket=s3["bucket"], Key=f["object_key"])["Body"]
        assert body.read() == NOTE
    assert keys(s3, prefix) == []  # the run ended: the parts were deleted from the bucket
    await end_runs(sm, w["ws"])


async def test_abandon_deletes_the_parts_from_the_bucket(
    s3up: AsyncClient, app_sessionmaker: Sm, s3: dict[str, Any]
) -> None:
    w = await desk(s3up, app_sessionmaker)
    data = fixture_zip(3, 2)
    upload = await begin_upload(s3up, w, {"export.zip": data})
    await send(s3up, w, upload, [data])
    prefix = f"imports/{w['ws']}/{upload['id']}/parts/"
    assert keys(s3, prefix)
    r = await s3up.delete(f"/api/v1/imports/uploads/{upload['id']}", headers=w["admin"])
    assert r.status_code in (200, 204)
    assert keys(s3, prefix) == []
