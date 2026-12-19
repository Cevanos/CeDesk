"""Intercom in both modes end to end (Intercom plan I-2 .. I-7), through the real API, worker
and writer, with RLS on. API mode is the unit tests' recorded-shape Intercom (`Mock`); file
mode is the same records written as an export ZIP (`tests/unit/test_import_intercom_export.py`;
documented schemas, not a real sample).

- a file import persists what the API import persists (the same records, the same rows);
- the two modes meet on the same CeDesk records: API then file, file then API, the same file
  twice, a partial export then the full one, a sync look after a file import, a run stopped
  after every page: nothing is created twice;
- one Intercom workspace per CeDesk workspace, by Intercom's stable id (`app.id_code`): a
  different id is refused at upload, at run, at connect and at a token change, before
  anything is written; a renamed workspace, a new token and an old connection are allowed;
- teammates: matched by email, else history only: no member (login, seat) is made;
- workflows: drafts in the Sandbox, always disabled;
- the format is refused while `CEDESK_IMPORT_INTERCOM_EXPORT` is off; the lookup cache is
  removed with the files.
"""

import json
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.helpdesk.domain import import_files as file_rules
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.domain.imports import SourceConnector
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework, intercom, intercom_export
from cedesk.helpdesk.service.imports.file_source import open_file_source
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_file_source import OnePagePerPass
from tests.db.test_import_intercom import ALL_KINDS, CREDENTIALS, FILE, Intercom, persisted
from tests.db.test_import_uploads import PART, UP, MemoryStore, complete, send
from tests.db.test_imports import I, desk, end_runs, sql
from tests.db.test_rule_import_phase7 import sandbox_rules
from tests.unit.test_import_intercom import TOKEN, allow, fx
from tests.unit.test_import_intercom_export import members, zipped

pytestmark = pytest.mark.db

ON = Settings(sign_in_limit=100_000, import_file_uploads=True, import_intercom_export=True)
TEAMS = ("700", "701")


class Fake(Intercom):
    """The API fake, whose workspace can be renamed or replaced (`app` changes `/me`)."""

    def __init__(self) -> None:
        super().__init__()
        self.app: dict[str, Any] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/me" and self.app:
            self.requests.append(request)
            me = fx("me")
            me["app"].update(self.app)
            return httpx.Response(200, json=me)
        return super().__call__(request)


def make_client(sm: Sm, settings: Settings) -> AsyncClient:
    app = create_app(settings)
    app.state.sessionmaker = sm
    store = MemoryStore()
    limits = Limits(part_bytes=PART * 64)
    fake = Fake()

    async def build(source: str, conn: Mapping[str, Any], secret: str | None) -> SourceConnector:
        if file_rules.is_file_mode(conn):
            found = await open_file_source(store, conn, limits, source)
            found.http_transport = httpx.MockTransport(fake)
            if isinstance(found, intercom_export.IntercomExportConnector):
                found.http_guard = allow
            return found
        assert source == "intercom" and secret is not None and TOKEN in secret
        return intercom.make(dict(conn), CREDENTIALS, transport=httpx.MockTransport(fake),
                             guard=allow)  # fmt: skip

    app.state.importers = framework.make_importers(
        settings.secret_key.get_secret_value(), store, build=build, limits=limits,
        intercom_export=settings.import_intercom_export,
    )  # fmt: skip
    c = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
    c.desk_app = app  # type: ignore[attr-defined]
    c.fake = fake  # type: ignore[attr-defined]
    return c


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intercom_export, "index_dir", lambda: tmp_path / "index")


@pytest.fixture
async def ic(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    async with make_client(app_sessionmaker, ON) as c:
        yield c


def fake_of(c: AsyncClient) -> Fake:
    found: Fake = c.fake  # type: ignore[attr-defined]
    return found


def importers_of(c: AsyncClient) -> framework.Importers:
    found: framework.Importers = c.desk_app.state.importers  # type: ignore[attr-defined]
    return found


async def workspace(c: AsyncClient, sm: Sm) -> dict[str, Any]:
    """Agent Sam is Intercom admin 9 (matched by email); Kim (10) and Fin are not members."""
    w = await desk(c, sm)
    await add(c, w["admin"]["Authorization"].removeprefix("Bearer "), "sam@example.com",
              "agent", "Sam Agent")  # fmt: skip
    return w


def export(**kw: Any) -> dict[str, bytes]:
    """The API fake's records as an export: the same file bytes, companies and fields."""
    files = members(companies=True, **kw)
    for name in list(files):
        if "/attachments/" in name:
            files[name] = FILE
    files["export/teams.json"] = b'{"type": "team.list", "teams": ' + (
        b'[{"type": "team", "id": "700", "name": "Billing"},'
        b' {"type": "team", "id": "701", "name": "Support"}]}')  # fmt: skip
    return {"intercom-export.zip": zipped(files)}


async def begin(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes],
                account: str | None = None) -> Any:  # fmt: skip
    listed = [{"name": n, "size": len(d)} for n, d in files.items()]
    body: dict[str, Any] = {"source": "intercom", "format": intercom_export.FORMAT_ID,
                            "files": listed}  # fmt: skip
    if account:
        body["account"] = account
    return await c.post(UP, headers=w["admin"], json=body)


async def uploaded(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes],
                   account: str | None = None) -> Any:  # fmt: skip
    upload = ok(await begin(c, w, files, account), 201)
    await send(c, w, upload, list(files.values()))
    return upload, await complete(c, w["admin"], upload["id"])


async def ready(c: AsyncClient, w: dict[str, Any], files: Mapping[str, bytes],
                account: str | None = None) -> dict[str, Any]:  # fmt: skip
    _, r = await uploaded(c, w, files, account)
    return ok(r)  # type: ignore[no-any-return]


async def connect(c: AsyncClient, w: dict[str, Any]) -> Any:
    body = {"source": "intercom", "settings": {"region": "us"}, "credentials": CREDENTIALS}
    return await c.post(f"{I}/connections", headers=w["admin"], json=body)


async def start(c: AsyncClient, w: dict[str, Any], conn_id: str, **body: Any) -> Any:
    sent = {"team_map": {t: w["team"] for t in TEAMS}, **body}
    return await c.post(f"{I}/connections/{conn_id}/run", headers=w["admin"], json=sent)


async def until_done(c: AsyncClient, sm: Sm, ws: Any, run_id: str) -> Mapping[str, Any]:
    for _ in range(200):
        await sql(sm, ws, "UPDATE hd_import_run SET next_run_at = now() WHERE state <> 'failed'")
        await framework.run_due(sm, importers_of(c))
        row = await run_row(sm, ws, run_id)
        if row["state"] in ("done", "failed"):
            return row
    raise AssertionError("the run never ended")


async def run(c: AsyncClient, sm: Sm, w: dict[str, Any], conn_id: str,
              **body: Any) -> Mapping[str, Any]:  # fmt: skip
    row = await until_done(c, sm, w["ws"], ok(await start(c, w, conn_id, **body), 202)["id"])
    assert row["state"] == "done", row["last_error"]
    return row


async def by_api(c: AsyncClient, sm: Sm, w: dict[str, Any], **body: Any) -> Mapping[str, Any]:
    conn = ok(await connect(c, w), 201)
    return await run(c, sm, w, conn["id"], kinds=ALL_KINDS, **body)


async def by_file(c: AsyncClient, sm: Sm, w: dict[str, Any], files: Mapping[str, bytes],
                  **body: Any) -> Mapping[str, Any]:  # fmt: skip
    done = await ready(c, w, files)
    return await run(c, sm, w, done["connection"]["id"], **body)


def without_notes(got: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in got.items() if k != "notes"}


async def member_emails(sm: Sm, ws: Any) -> list[str]:
    return [r["email"] for r in await sql(sm, ws, "SELECT email FROM member ORDER BY email")]


# The file import itself


async def test_a_file_import_persists_what_the_api_import_persists(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    a = await workspace(ic, sm)
    await by_api(ic, sm, a)
    api = await persisted(sm, a["ws"])
    await end_runs(sm, a["ws"])

    b = await workspace(ic, sm)
    before = await member_emails(sm, b["ws"])
    done = await ready(ic, b, export())
    report = done["report"]
    assert report["account"] == "abc123" and report["conversations"] == 3
    assert any("Macros weren't in the upload" in x for x in done["warnings"])
    row = await run(ic, sm, b, done["connection"]["id"])
    assert row["counts"]["tickets"]["created"] == 5
    assert row["counts"]["tickets"]["files"] == 2
    got = await persisted(sm, b["ws"])
    # The same tickets, messages (source part ids, kinds, authors), files, rating, contacts
    # (leads and users), companies. Articles and macros: not in this export.
    for key in ("tickets", "messages", "files", "csat", "contacts", "companies"):
        assert got[key] == api[key], key
    assert got["articles"] == [] and got["replies"] == []
    # Teammates: Sam (by email) wrote as the member; Kim and Fin are history, not members.
    assert await member_emails(sm, b["ws"]) == before
    authors = {(m["channel_message_id"], m["author_name"], m["by_member"])
               for m in got["messages"]}  # fmt: skip
    assert ("p2", "Sam Agent", True) in authors
    assert ("p3", "Kim Note (Intercom, not in CeDesk)", False) in authors
    # 503's http:// file isn't in the export: counted, never silently dropped.
    assert row["counts"]["losses"]["attachment_missing"] == 1
    await end_runs(sm, b["ws"])


async def test_an_unassigned_teammate_keeps_a_name_not_a_seat(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(ic, sm)  # no Sam: Intercom admin 9 matches nobody
    before = await member_emails(sm, w["ws"])
    await by_file(ic, sm, w, export())
    rows = await sql(sm, w["ws"], "SELECT assignee_id, fields->>'source_assignee' AS was "
                     "FROM hd_ticket WHERE source = 'intercom' AND source_id = '501'")  # fmt: skip
    assert rows == [{"assignee_id": None, "was": "Sam Agent <sam@example.com>"}]
    assert await member_emails(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


# The same records by both modes


async def test_api_then_file_creates_nothing_twice(ic: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    await by_api(ic, sm, w)
    first = await persisted(sm, w["ws"])
    row = await by_file(ic, sm, w, export())
    assert row["counts"]["tickets"].get("created", 0) == 0
    assert row["counts"]["contacts"].get("created", 0) == 0
    assert await persisted(sm, w["ws"]) == first
    await end_runs(sm, w["ws"])


async def test_file_then_api_creates_nothing_twice(ic: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    await by_file(ic, sm, w, export())
    first = await persisted(sm, w["ws"])
    row = await by_api(ic, sm, w)
    assert row["counts"]["tickets"].get("created", 0) == 0
    after = await persisted(sm, w["ws"])
    for key in ("tickets", "messages", "files", "csat", "contacts", "companies"):
        assert after[key] == first[key], key
    # Only what the export didn't hold is added: the Help Center and macros.
    assert len(after["articles"]) == 2 and len(after["replies"]) == 2
    await end_runs(sm, w["ws"])


async def test_the_same_file_twice_creates_nothing_and_says_so(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    await by_file(ic, sm, w, export())
    first = await persisted(sm, w["ws"])
    done = await ready(ic, w, export())
    assert any("imported before (same contents)" in x for x in done["warnings"]), done
    row = await run(ic, sm, w, done["connection"]["id"])
    assert row["counts"]["tickets"].get("created", 0) == 0
    assert await persisted(sm, w["ws"]) == first
    await end_runs(sm, w["ws"])


async def test_a_partial_export_then_the_full_one(ic: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    row = await by_file(ic, sm, w, export(conversations=[fx("conversation_501")], tickets=False))
    assert row["counts"]["tickets"]["created"] == 1
    part = await persisted(sm, w["ws"])
    row = await by_file(ic, sm, w, export())
    assert row["counts"]["tickets"]["created"] == 4  # 501 was there: matched, not copied
    full = await persisted(sm, w["ws"])
    assert [m for m in full["messages"] if m["source_id"] == "501"] == [
        m for m in part["messages"] if m["source_id"] == "501"]  # fmt: skip
    ids = [m["channel_message_id"] for m in full["messages"]]
    assert len(ids) == len(set(ids))
    await end_runs(sm, w["ws"])


async def test_a_sync_look_after_a_file_import_adds_only_what_is_new(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    await by_file(ic, sm, w, export())
    before = await persisted(sm, w["ws"])
    conn = ok(await connect(ic, w), 201)
    run_id = ok(await start(ic, w, conn["id"], kinds=["contacts", "tickets"], sync=True), 202)["id"]
    row = await until_done(ic, sm, w["ws"], run_id)
    assert row["state"] == "done" and row["counts"]["tickets"].get("created", 0) == 0
    fake_of(ic).new_reply = True
    ok(await ic.post(f"{I}/runs/{run_id}/sync-now", headers=w["admin"]), 202)
    await framework.run_due(sm, importers_of(ic))
    after = await persisted(sm, w["ws"])
    added = [m for m in after["messages"] if m not in before["messages"]]
    assert [(m["source_id"], m["channel_message_id"]) for m in added] == [("501", "p99")]
    ok(await ic.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"]))
    await end_runs(sm, w["ws"])


async def test_stopped_after_every_page_it_resumes_with_no_duplicates(
    ic: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    done = await ready(ic, w, export())
    run_id = ok(await start(ic, w, done["connection"]["id"]), 202)["id"]
    clock = OnePagePerPass()
    monkeypatch.setattr(framework, "time", clock)
    real: Callable[..., Any] = repo.save_progress

    async def save_then_stop(*args: Any, **kw: Any) -> None:
        await real(*args, **kw)
        clock.saved = True

    monkeypatch.setattr(repo, "save_progress", save_then_stop)
    passes = 0
    for passes in range(1, 80):  # noqa: B007
        clock.saved = False
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await framework.run_due(sm, importers_of(ic), budget=20)
        row = await run_row(sm, w["ws"], run_id)
        if row["state"] == "done":
            break
    assert row["state"] == "done", row["last_error"]
    assert passes >= 8  # one record per pass, a new connector each time
    got = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in got["tickets"]] == ["501", "502", "503", "601", "602"]
    ids = [m["channel_message_id"] for m in got["messages"]]
    assert len(ids) == len(set(ids))
    await end_runs(sm, w["ws"])


# One Intercom workspace per CeDesk workspace (by `app.id_code`)


async def test_another_workspaces_export_is_refused_at_upload(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    await by_api(ic, sm, w)  # abc123
    before = await persisted(sm, w["ws"])
    files = {n: d for n, d in export(workspace=None, people=False).items()}
    upload, r = await uploaded(ic, w, files, account="zzz999")
    assert r.status_code == 422
    said = r.json()["error"]["message"]
    assert "zzz999" in said and "abc123" in said
    r = await ic.post(f"{I}/connections/{upload['id']}/run", headers=w["admin"], json={})
    assert r.status_code in (409, 422)
    assert await persisted(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_an_export_whose_workspace_cant_be_told_is_refused_until_declared(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    files = export(workspace=None, people=False)
    _, r = await uploaded(ic, w, files)
    assert r.status_code == 422 and "which Intercom workspace" in r.json()["error"]["message"]
    done = await ready(ic, w, files, account="abc123")
    assert done["report"]["account_from"] == "declared"
    await run(ic, sm, w, done["connection"]["id"])
    await end_runs(sm, w["ws"])


async def test_another_workspace_by_api_is_refused_after_an_export(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    await by_file(ic, sm, w, export())
    before = await persisted(sm, w["ws"])
    fake_of(ic).app = {"id_code": "zzz999", "name": "Acme Inc"}  # same name, other workspace
    r = await connect(ic, w)
    assert r.status_code == 409 and "abc123" in r.json()["error"]["message"]
    assert await persisted(sm, w["ws"]) == before
    await end_runs(sm, w["ws"])


async def test_an_export_is_refused_at_run_when_another_workspace_came_first(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    """An abc123 export is uploaded (nothing imported), then zzz999 is imported by API: the
    export can no longer start."""
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    done = await ready(ic, w, export())
    fake_of(ic).app = {"id_code": "zzz999", "name": "Globex"}
    await by_api(ic, sm, w)
    r = await start(ic, w, done["connection"]["id"])
    assert (
        r.status_code == 409 and "one Intercom workspace per CeDesk" in r.json()["error"]["message"]
    )
    runs = await sql(sm, w["ws"], "SELECT id FROM hd_import_run WHERE connection_id = :c",
                     c=done["connection"]["id"])  # fmt: skip
    assert runs == []
    await end_runs(sm, w["ws"])


async def test_a_renamed_workspace_and_a_new_token_are_the_same_workspace(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    conn = ok(await connect(ic, w), 201)
    url = f"{I}/connections/{conn['id']}/credentials"
    fake_of(ic).app = {"id_code": "zzz999"}  # a token of another workspace: refused
    r = await ic.post(url, headers=w["admin"], json={"credentials": {"token": TOKEN + "-x"}})
    assert r.status_code == 409 and "zzz999" in r.text
    fake_of(ic).app = {"name": "Acme Renamed"}  # same id_code, new name, new token: allowed
    r = await ic.post(url, headers=w["admin"], json={"credentials": {"token": TOKEN + "-2"}})
    assert r.status_code == 200, r.text
    assert TOKEN not in r.text
    await run(ic, sm, w, conn["id"], kinds=["contacts"])
    # A new connection to the renamed workspace is the same workspace.
    await by_api(ic, sm, w)
    await end_runs(sm, w["ws"])


async def test_a_connection_from_before_the_id_is_bound_on_its_next_run(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    conn = ok(await connect(ic, w), 201)
    await sql(sm, w["ws"], "UPDATE hd_import_connection SET settings = settings - "
              "'source_account' WHERE id = :c", c=conn["id"])  # fmt: skip
    await run(ic, sm, w, conn["id"], kinds=["contacts"])
    [row] = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection WHERE id = :c",
                      c=conn["id"])  # fmt: skip
    assert row["settings"]["source_account"] == "abc123"
    assert TOKEN not in str(row["settings"])
    await end_runs(sm, w["ws"])


async def test_file_mode_stores_no_token(ic: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    done = await ready(ic, w, export())
    rows = await sql(sm, w["ws"], "SELECT credentials_sealed IS NULL AS no_secret "
                     "FROM hd_import_connection WHERE id = :c",
                     c=done["connection"]["id"])  # fmt: skip
    assert rows == [{"no_secret": True}]
    await end_runs(sm, w["ws"])


# Workflows


async def test_workflows_become_disabled_drafts_never_live_rules(
    ic: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    live = {"export_version": "1.0", "app_id": 1, "workflow": {
        "id": "9001", "title": "Tag refunds", "trigger_type": "inbound_conversation",
        "state": "live", "target_channels": [], "targeting": {"predicates": [
            {"attribute": "conversation.source.body", "comparison": "contains",
             "value": "refund"}]},
        "embedded_rules": [{"actions": [{"type": "add_tag", "tag_name": "refund"}]}]}}  # fmt: skip
    odd = {"workflow": {"id": "9002", "title": "Bot", "trigger_type": "user_replied",
                        "state": "live"}}  # fmt: skip
    url = f"{I}/rule-files/intercom"
    head = {**w["admin"], "content-type": "application/json"}
    body = json.dumps({"workflows": [live, odd]})
    preview = ok(await ic.post(url, headers=head, content=body))
    assert preview["preview"] is True and await sandbox_rules(sm, w["ws"]) == []
    saved = ok(await ic.post(url, headers=head, params={"preview": "false"}, content=body))
    outcomes = {i["source_id"]: i["outcome"] for i in saved["items"]}
    assert outcomes["9002"] == "cannot_convert" and outcomes["9001"] == "draft_created"
    drafts = await sandbox_rules(sm, w["ws"])
    assert [d["enabled"] for d in drafts] == [False]
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_rule WHERE name = 'Tag refunds'") == []
    agent = await ic.post(url, headers={**w["asha"], "content-type": "application/json"},
                          content=body)  # fmt: skip
    assert agent.status_code == 403


# Flags and clean-up


async def test_the_format_is_refused_while_the_flag_is_off(app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    off = Settings(sign_in_limit=100_000, import_file_uploads=True)
    async with make_client(sm, off) as c:
        w = await workspace(c, sm)
        r = await begin(c, w, export())
        assert r.status_code == 422 and "isn't available" in r.json()["error"]["message"]
        assert await sql(sm, w["ws"], "SELECT 1 FROM hd_import_connection") == []
        await by_api(c, sm, w)  # the API importer is not behind this flag
        await end_runs(sm, w["ws"])


async def test_the_lookup_cache_and_files_are_removed_after_the_run(
    ic: AsyncClient, app_sessionmaker: Sm, tmp_path: Path
) -> None:
    sm = app_sessionmaker
    w = await workspace(ic, sm)
    done = await ready(ic, w, export())
    assert list((tmp_path / "index").glob("ic-*.sqlite"))
    await run(ic, sm, w, done["connection"]["id"])
    assert list((tmp_path / "index").glob("ic-*.sqlite")) == []
    await end_runs(sm, w["ws"])
