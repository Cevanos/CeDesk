"""The Zendesk export importer (import plan Phase 3): files read in memory, no database, no
network. The export fixtures in `fixtures/imports/zendesk/export/` are the API fixtures of
`test_import_zendesk.py` written the way Zendesk's full JSON export writes them (tickets with
their comments, one record per line), so the two importers can be compared."""

import asyncio
import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.service.imports import file_source, zendesk, zendesk_export, zendesk_parse
from cedesk.helpdesk.service.imports.file_source import OpenedSet, Validation
from cedesk.helpdesk.service.imports.zendesk_account import account_of, clash

EXPORT = Path(__file__).parent.parent / "fixtures" / "imports" / "zendesk" / "export"


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zendesk_export, "index_dir", lambda: tmp_path / "index")


def fixture_files(*names: str) -> dict[str, bytes]:
    names = names or ("tickets.ndjson", "users.ndjson", "organizations.ndjson", "groups.json",
                      "ticket_fields.json")  # fmt: skip
    return {n: (EXPORT / n).read_bytes() for n in names}


def opened(files: dict[str, bytes]) -> OpenedSet:
    """An upload held in memory: one part per file."""
    stored: dict[str, bytes] = {}
    raw = []
    prefix = f"imports/test/{uuid4()}/parts"
    for i, (name, data) in enumerate(files.items()):
        stored[f"{prefix}/{i}/0"] = data
        raw.append({"name": name, "size": len(data), "parts": 1,
                    "part_size": max(len(data), 1),
                    "sha256": hashlib.sha256(data).hexdigest()})  # fmt: skip
    return OpenedSet(stored.__getitem__, prefix=prefix, files=raw, limits=Limits(), verify=False)


def checked(files: dict[str, bytes]) -> tuple[OpenedSet, Validation]:
    s = opened(files)
    return s, zendesk_export.validate(s)


def connector(files: dict[str, bytes] | None = None) -> zendesk_export.ZendeskExportConnector:
    s, v = checked(files or fixture_files())
    assert not v.problems, v.problems
    settings = {"mode": "export", "format": zendesk_export.FORMAT_ID,
                "upload": {"state": "complete"}, "validation": v.as_json()}  # fmt: skip
    return zendesk_export.ZendeskExportConnector(s, settings)


def walk(c: Any, kind: str) -> list[Any]:
    out: list[Any] = []
    cursor = None
    while True:
        page = c.read_page(kind, cursor)
        out.extend(page.items)
        json.dumps(page.cursor)  # resumable: JSON-serialisable
        if page.cursor is None:
            return out
        cursor = page.cursor


def nd(rows: list[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


def ticket(i: int, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": i, "url": f"https://acme.zendesk.com/api/v2/tickets/{i}.json",
        "subject": f"Ticket {i}", "description": f"Question {i}", "status": "open",
        "requester_id": 1, "created_at": "2025-01-01T08:00:00Z",
        "comments": [{"id": i * 10, "author_id": 1, "public": True,
                      "plain_body": f"Question {i}", "created_at": "2025-01-01T08:00:00Z"}],
    }  # fmt: skip
    base.update(kw)
    return base


USER = {"id": 1, "name": "Ann", "email": "ann@example.org", "role": "end-user"}


# Recognising the files


def test_files_are_recognised_by_their_records_not_their_names() -> None:
    renamed = {
        "a.ndjson": (EXPORT / "tickets.ndjson").read_bytes(),
        "b.txt": (EXPORT / "users.ndjson").read_bytes(),
        "c": (EXPORT / "organizations.ndjson").read_bytes(),
        "d.json": (EXPORT / "groups.json").read_bytes(),
        "e.json": (EXPORT / "ticket_fields.json").read_bytes(),
    }
    inputs, unused = zendesk_export.find_inputs(opened(renamed))
    assert [(i.name, i.how, i.kind) for i in inputs] == [
        ("a.ndjson", "ndjson", "tickets"),
        ("b.txt", "ndjson", "users"),
        ("c", "ndjson", "organizations"),
        ("d.json", "api", "groups"),
        ("e.json", "api", "ticket_fields"),
    ]
    assert unused == []


def test_json_arrays_pretty_printed_api_files_and_a_groups_csv_are_read() -> None:
    files = {
        "tickets.json": json.dumps([ticket(1)], indent=2).encode(),
        "users.json": json.dumps({"users": [USER]}, indent=2).encode(),
        "groups.csv": b"id,name\n7,Billing\n8,Tech\n",
    }
    inputs, _ = zendesk_export.find_inputs(opened(files))
    assert [(i.how, i.kind) for i in inputs] == [
        ("json_array", "tickets"), ("api", "users"), ("csv", "groups"),
    ]  # fmt: skip
    c = connector(files)
    assert [(g.external_id, g.name) for g in c.read_groups()] == [("7", "Billing"), ("8", "Tech")]
    (t,) = walk(c, "tickets")
    assert t.requester.email == "ann@example.org"


def test_a_zip_is_read_member_by_member() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in fixture_files().items():
            zf.writestr(f"export/{name}", data)
        zf.writestr("export/readme.txt", b"hello")
    _, v = checked({"export.zip": out.getvalue()})
    assert not v.problems
    assert v.counts["tickets"] == 3 and v.kinds == {0: "zip"}
    assert any("readme.txt" in w and "not used" in w for w in v.warnings)


def test_xml_and_unknown_files_are_reported_not_ignored() -> None:
    files = {**fixture_files("tickets.ndjson"), "tickets.xml": b"<?xml version='1.0'?><tickets/>",
             "notes.csv": b"a,b\n1,2\n"}  # fmt: skip
    _, v = checked(files)
    assert not v.problems
    assert any("tickets.xml" in w and "XML" in w for w in v.warnings)
    assert any("notes.csv" in w and "not used" in w for w in v.warnings)
    assert v.kinds[1] == "unused" and v.kinds[2] == "unused"


# Validation problems


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"users.ndjson": nd([USER])}, "No tickets file"),
        ({"t.ndjson": b'{"id": 1, "requester_id": 1, "subject": "x"}\n{"id": 2,\n'},
         "not valid JSON"),
        ({"t.ndjson": nd([ticket(1)]) + b'{"id": 2, "requester_id": 1, "subject": "cut'},
         "cut off"),
        ({"t.ndjson": b"\xff\xfe" + nd([ticket(1)])}, "not UTF-8"),
        ({"t.ndjson": b"  \n\n"}, "empty"),
        ({"t.ndjson": nd([ticket(1, status="deleted")])}, "no tickets to import"),
        ({"a.ndjson": nd([ticket(1)]),
          "b.ndjson": nd([ticket(2, url="https://other.zendesk.com/api/v2/tickets/2.json")])},
         "more than one Zendesk account"),
    ],
)  # fmt: skip
def test_bad_uploads_are_problems_an_admin_can_act_on(files: dict[str, bytes], reason: str) -> None:
    _, v = checked(files)
    assert v.problems, v.warnings
    assert any(reason in p.reason for p in v.problems) or any(reason in w for w in v.warnings), (
        [str(p) for p in v.problems], v.warnings,
    )  # fmt: skip


def test_a_broken_line_names_the_file_and_line() -> None:
    _, v = checked({"t.ndjson": nd([ticket(1), ticket(2)]) + b"{not json}\n"})
    (p,) = v.problems
    assert p.file == "t.ndjson" and p.line == 3 and "not valid JSON" in p.reason


# The discovery report


def test_the_report_counts_everything_and_drops_nothing_silently() -> None:
    _, v = checked(fixture_files())
    r = v.report
    assert r["account"] == "acme.zendesk.com"
    assert (r["tickets"], r["deleted_tickets"], r["duplicate_tickets"]) == (3, 1, 0)
    assert r["comments"] == 8 and r["private_notes"] == 2 and r["public_comments"] == 6
    assert (r["users"], r["end_users"], r["agents"]) == (6, 3, 3)
    assert (r["organizations"], r["groups"], r["field_definitions"]) == (1, 2, 6)
    assert r["statuses"] == {"solved": 1, "closed": 1, "hold": 1}
    assert r["first_created_at"] < r["last_created_at"]
    assert r["incomplete"] == {"comments_absent": 1, "ticket_ids": [103]}
    assert r["attachments"] >= 1 and r["tags"] >= 1 and r["custom_fields_used"] >= 1
    assert r["missing_users"] >= 1  # users the tickets name that the users file lacks
    assert v.counts == {"contacts": 3, "tickets": 3, "articles": 0, "replies": 0, "groups": 2}
    said = " ".join(v.warnings)
    assert "1 tickets have no comments" in said and "incomplete" in said
    assert "1 deleted tickets" in said
    assert zendesk_export.NOT_IN_EXPORT in v.warnings
    json.dumps(v.as_json())  # stored on the upload as it is


def test_missing_optional_files_are_warned_about() -> None:
    _, v = checked(fixture_files("tickets.ndjson"))
    said = " ".join(v.warnings)
    assert "No users file" in said and "No organizations file" in said
    assert "No groups file" in said and "No ticket fields file" in said
    assert v.report["group_ids"]  # still offered for the team mapping, by id


def test_a_ticket_twice_is_imported_once() -> None:
    files = {"a.ndjson": nd([ticket(1), ticket(2)]), "b.ndjson": nd([ticket(2), ticket(3)]),
             "u.ndjson": nd([USER])}  # fmt: skip
    _, v = checked(files)
    assert v.report["duplicate_tickets"] == 1 and v.counts["tickets"] == 3
    assert [t.external_id for t in walk(connector(files), "tickets")] == ["1", "2", "3"]


# Mapping: tickets, conversation, people


def test_contacts_are_end_users_only_agents_are_never_contacts() -> None:
    people = walk(connector(), "contacts")
    assert sorted(p.external_id for p in people) == ["1", "2", "3"]
    first = next(p for p in people if p.external_id == "1")
    assert (first.email, first.phone, first.organization) == (
        "ann@example.org", "+1 555 0100", "Example Org",
    )  # fmt: skip


def test_tickets_keep_their_ids_status_people_fields_and_order() -> None:
    tickets = walk(connector(), "tickets")
    assert [t.external_id for t in tickets] == ["101", "103", "104"]  # 102 is deleted
    first = tickets[0]
    assert first.status == "solved" and first.ticket_type == "incident"
    assert first.source_url == "https://acme.zendesk.com/agent/tickets/101"
    assert first.requester.email == "ann@example.org"
    assert first.group_id and first.tags
    assert first.fields["Plan"] == "Gold plan" and first.fields["Seats"] == 0
    assert [(m.kind, m.external_id) for m in first.messages][:3] == [
        ("customer", "1001"), ("note", "1002"), ("agent", "1003"),
    ]  # fmt: skip


def test_private_comments_are_internal_notes_never_customer_visible() -> None:
    lines = (EXPORT / "tickets.ndjson").read_text().splitlines()
    private = {str(c["id"]) for line in lines for c in json.loads(line).get("comments") or []
               if c.get("public") is False}  # fmt: skip
    assert private == {"1002", "1007"}
    losses = rules.Losses()
    with rules.collecting(losses):
        messages = [m for t in walk(connector(), "tickets") for m in t.messages]
    assert {m.external_id for m in messages if m.kind == "note"} == {"1002"}
    assert not any(m.external_id == "1007" for m in messages)  # neither text nor a file:
    assert losses.counts.get("message_without_text") == 1  # counted, as by the API importer


def test_an_author_missing_from_the_users_file_is_counted_never_a_member() -> None:
    files = {"t.ndjson": nd([ticket(1, comments=[
        {"id": 10, "author_id": 1, "public": True, "plain_body": "Hi",
         "created_at": "2025-01-01T08:00:00Z"},
        {"id": 11, "author_id": 999, "public": True, "plain_body": "Hello",
         "created_at": "2025-01-01T09:00:00Z"},
    ])]), "u.ndjson": nd([USER])}  # fmt: skip
    losses = rules.Losses()
    with rules.collecting(losses):
        (t,) = walk(connector(files), "tickets")
    assert losses.counts.get("author_unknown") == 1
    assert [(m.kind, m.author_name) for m in t.messages] == [
        ("customer", "Ann"), ("agent", zendesk_parse.DELETED_USER),
    ]  # fmt: skip


# Incomplete history


def test_a_ticket_without_comments_is_imported_and_noted_incomplete() -> None:
    c = connector()
    losses = rules.Losses()
    with rules.collecting(losses):
        tickets = walk(c, "tickets")
    old = next(t for t in tickets if t.external_id == "103")
    assert [(m.kind, m.body) for m in old.messages] == [("customer", "Archived question")]
    assert losses.counts.get("comments_absent") == 1
    (failure,) = c.failures.take()
    assert (failure.kind, failure.external_id, failure.category) == ("ticket", "103", "incomplete")
    assert "Comments absent from the Zendesk export" in failure.error


def test_new_loss_keys_are_explained() -> None:
    for key in ("comments_absent", "author_unknown", "record_unsupported"):
        assert key in rules.LOSS_KEYS


# Resuming


def test_a_page_cursor_resumes_in_a_new_connector_without_repeats() -> None:
    rows = [ticket(i) for i in range(1, 251)]
    files = {"t.ndjson": nd(rows), "u.ndjson": nd([USER])}
    whole = [t.external_id for t in walk(connector(files), "tickets")]
    assert whole == [str(i) for i in range(1, 251)]
    first = connector(files).read_page("tickets", None)
    again = connector(files)  # another worker, after a restart: the index is rebuilt
    rest = walk_from(again, "tickets", first.cursor)
    assert [t.external_id for t in first.items] + rest == whole


def walk_from(c: Any, kind: str, cursor: Any) -> list[str]:
    out: list[str] = []
    while cursor is not None:
        page = c.read_page(kind, cursor)
        out.extend(t.external_id for t in page.items)
        cursor = page.cursor
    return out


def test_the_index_is_a_cache_rebuilt_when_missing(tmp_path: Path) -> None:
    files = fixture_files()
    c = connector(files)
    for path in (tmp_path / "index").glob("*"):
        path.unlink()
    assert [t.external_id for t in walk(c, "tickets")] == ["101", "103", "104"]


def test_articles_and_replies_are_empty_and_explained() -> None:
    c = connector()
    assert c.read_page("articles", None).items == [] and c.read_page("replies", None).items == []
    assert zendesk_export.NOT_IN_EXPORT in c.warnings()


def test_exports_never_keep_syncing() -> None:
    assert not rules.sync_allowed("zendesk", {"mode": "export"})


# Attachments


async def no_guard(host: str) -> None:
    return None


def fetch(handler: Callable[[httpx.Request], httpx.Response], url: str,
          mime: str | None = None) -> Any:  # fmt: skip
    c = connector()
    c.http_transport = httpx.MockTransport(handler)
    c.http_guard = no_guard
    return asyncio.run(c.fetch(rules.Attachment("f", url, None, mime), 1000))


def test_files_are_fetched_from_zendesk_hosts_without_credentials() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.url.host == "acme.zendesk.com":
            return httpx.Response(302, headers={"location": "https://x.zdusercontent.com/f"})
        return httpx.Response(200, content=b"%PDF-1.7 data")

    assert fetch(handler, "https://acme.zendesk.com/attachments/token/abc") == b"%PDF-1.7 data"
    assert [r.url.host for r in seen] == ["acme.zendesk.com", "x.zdusercontent.com"]
    assert all("authorization" not in r.headers for r in seen)


@pytest.mark.parametrize(
    "url",
    ["https://evil.example/f", "http://acme.zendesk.com/f", "https://zendesk.com.evil.example/f",
     "https://127.0.0.1/f", ""],
)  # fmt: skip
def test_files_outside_zendesk_hosts_are_never_fetched(url: str) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        raise AssertionError(f"fetched {r.url}")

    with pytest.raises(rules.FileUnusable) as exc:
        fetch(handler, url)
    assert exc.value.key == "file_no_access"


def test_a_redirect_off_zendesk_hosts_is_refused() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "acme.zendesk.com":
            return httpx.Response(302, headers={"location": "https://evil.example/f"})
        raise AssertionError("followed off the allowed hosts")

    with pytest.raises(rules.FileUnusable):
        fetch(handler, "https://acme.zendesk.com/attachments/token/abc")


@pytest.mark.parametrize("status", [401, 403])
def test_a_file_that_needs_sign_in_is_file_no_access(status: int) -> None:
    with pytest.raises(rules.FileUnusable) as exc:
        fetch(lambda r: httpx.Response(status), "https://acme.zendesk.com/attachments/token/a")
    assert exc.value.key == "file_no_access"


def test_a_sign_in_page_instead_of_the_file_is_never_stored() -> None:
    page = b"<!DOCTYPE html><html><body>Sign in to Zendesk</body></html>"
    with pytest.raises(rules.FileUnusable):
        fetch(lambda r: httpx.Response(200, content=page),
              "https://acme.zendesk.com/attachments/token/a", "image/png")  # fmt: skip
    # an HTML file that is the attachment itself is kept
    assert fetch(lambda r: httpx.Response(200, content=page),
                 "https://acme.zendesk.com/attachments/token/a", "text/html") == page  # fmt: skip


def test_a_gone_file_is_none() -> None:
    assert fetch(lambda r: httpx.Response(404), "https://acme.zendesk.com/attachments/a") is None


# The same mapping as the API importer


async def no_api_guard(host: str) -> None:
    return None


def test_parity_with_the_api_importer() -> None:
    """The same records read from the API and from the export map to the same tickets and
    contacts. Two differences, both on purpose: a custom field the account no longer
    defines is kept under its id by the export (the API importer drops it), and the API's
    comment pages give the same messages as the export's embedded comments."""
    from tests.unit.test_import_zendesk import Desk

    api = zendesk.make({"subdomain": "acme"}, {"email": "sam@acme.test", "token": "T"},
                       transport=httpx.MockTransport(Desk()), guard=no_api_guard)  # fmt: skip

    async def api_tickets() -> list[Any]:
        out: list[Any] = []
        cursor = None
        while True:
            page = await api.page("tickets", cursor)
            out.extend(page.items)
            if page.cursor is None:
                return out
            cursor = page.cursor

    from_api = asyncio.run(api_tickets())
    from_file = walk(connector(), "tickets")
    assert [t.external_id for t in from_api] == [t.external_id for t in from_file]
    for a, f in zip(from_api, from_file, strict=True):
        extra = {k: v for k, v in f.fields.items() if k.startswith("Zendesk field ")}
        assert {k: v for k, v in f.fields.items() if k not in extra} == a.fields
        assert f.messages == a.messages
        assert (f.requester, f.status, f.subject, f.created_at, f.priority, f.channel,
                f.group_id, f.assignee_email, list(f.tags), f.source_url, list(f.cc),
                list(f.followers), list(f.links), f.csat, f.ticket_type) == (
            a.requester, a.status, a.subject, a.created_at, a.priority, a.channel,
            a.group_id, a.assignee_email, list(a.tags), a.source_url, list(a.cc),
            list(a.followers), list(a.links), a.csat, a.ticket_type,
        )  # fmt: skip


# One account per workspace (pure part; the database part is in tests/db)


def test_the_account_of_a_connection() -> None:
    assert account_of({"subdomain": "Acme"}) == "acme.zendesk.com"
    assert account_of({"subdomain": "https://acme.zendesk.com/agent"}) == "acme.zendesk.com"
    export = {"mode": "export", "format": zendesk_export.FORMAT_ID,
              "validation": {"report": {"account": "acme.zendesk.com"}}}  # fmt: skip
    assert account_of(export) == "acme.zendesk.com"
    assert account_of({"mode": "export", "format": "other"}) is None
    assert account_of({}) is None


def test_which_accounts_clash() -> None:
    assert clash("acme.zendesk.com", []) is None
    assert clash("acme.zendesk.com", ["acme.zendesk.com"]) is None
    # Final pre-push review: a known account next to an export of unknown account is refused
    # (that export may be another account; the reverse order already was).
    said = clash("acme.zendesk.com", ["acme.zendesk.com", None])
    assert said and "can't be told" in said
    said = clash("acme.zendesk.com", ["other.zendesk.com"])
    assert said and "other.zendesk.com" in said and "isn't supported yet" in said
    assert clash(None, []) is None
    assert clash(None, ["other.zendesk.com"])


# Registered, behind its flag


def test_the_format_is_registered_for_zendesk_only() -> None:
    fmt = file_source.FILE_FORMATS[zendesk_export.FORMAT_ID]
    assert fmt.sources == ("zendesk",) and fmt.label == "Zendesk export"


def test_the_api_importer_is_still_the_one_for_api_connections() -> None:
    """The two paths stay apart: `mode: "export"` picks the file importer; anything else is
    the API importer, unchanged."""
    assert zendesk.DELETED_USER == zendesk_parse.DELETED_USER
    assert zendesk.STATUS_MAP is zendesk_parse.STATUS_MAP


# Import plan Phase 5: definitions (file, or inferred), companies, contact custom values


def phase5_files() -> dict[str, bytes]:
    files = fixture_files()
    files["users.ndjson"] = nd([
        {**USER, "user_fields": {"vip": True, "seats": 3, "region": "EU"}},
        {"id": 2, "name": "Bo", "role": "end-user", "user_fields": {"vip": False, "seats": 4}},
        {"id": 9, "name": "Sam", "role": "agent", "user_fields": {"agent_only": "x"}},
    ])  # fmt: skip
    files["organizations.ndjson"] = nd([
        {"id": 801, "name": "Example Org", "domain_names": ["Example.org"], "details": "Big",
         "organization_fields": {"industry": "Retail"}},
    ])  # fmt: skip
    return files


def test_definitions_come_from_the_fields_file_and_are_inferred_for_people() -> None:
    c = connector(phase5_files())
    defs = {(d.entity, d.key): d.kind for d in asyncio.run(c.field_definitions())}
    assert defs[("ticket", "Opted in")] == "checkbox" and defs[("ticket", "Plan")] == "tagger"
    assert defs[("contact", "vip")] == "checkbox" and defs[("contact", "seats")] == "number"
    assert defs[("contact", "region")] == "text"
    assert ("contact", "agent_only") not in defs  # agents aren't contacts
    assert defs[("company", "industry")] == "text"


def test_companies_and_contact_values_come_from_the_export() -> None:
    c = connector(phase5_files())
    (org,) = asyncio.run(c.companies())
    assert (org.name, org.domains, org.description) == ("Example Org", ("example.org",), "Big")
    assert dict(org.fields) == {"industry": "Retail"}
    ann = walk(c, "contacts")[0]
    assert dict(ann.attributes) == {"vip": True, "seats": 3, "region": "EU"}


def test_stray_zip_members_are_not_used_and_never_refuse_the_export() -> None:
    """Review finding (1.F2): a re-zipped export (macOS metadata, an empty file, binary
    junk) is still read; the stray members are listed as not used."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in fixture_files().items():
            zf.writestr(name, data)
        zf.writestr("__MACOSX/._tickets.ndjson", b"\x00\x05\x16\x07\xff\xfe binary")
        zf.writestr(".DS_Store", b"\x00\x00\x00\x01Bud1")
        zf.writestr("errors.json", b"")
        zf.writestr("notes.bin", b"\xff\xfe\x00 not text at all")
    s, v = checked({"export.zip": out.getvalue()})
    assert not v.problems, v.problems
    inputs, unused = zendesk_export.find_inputs(s)
    assert {i.kind for i in inputs} >= {"tickets", "users", "organizations"}
    text = " | ".join(unused)
    for name in ("__MACOSX/._tickets.ndjson", ".DS_Store", "errors.json", "notes.bin"):
        assert name in text, name


def test_definitions_and_groups_do_not_build_the_index() -> None:
    """Review finding (1.F2): the dry run (API host) must not re-read every big file."""
    fresh = connector()
    defs = fresh.read_definitions()
    groups = fresh.read_groups()
    assert fresh._index is None
    indexed = connector()
    indexed.index()
    assert [(d.entity, d.key, d.kind) for d in indexed.read_definitions()] == [
        (d.entity, d.key, d.kind) for d in defs
    ]
    assert [(g.external_id, g.name) for g in indexed.read_groups()] == [
        (g.external_id, g.name) for g in groups
    ]
    assert groups
