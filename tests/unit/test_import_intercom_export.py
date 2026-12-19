"""The Intercom export importer (Intercom plan I-3, I-4, I-5): files read in memory, no
database, no network.

The export is built from the API importer's fixtures (`fixtures/imports/intercom/`, the REST
schemas) written the way Intercom's cloud-storage export is documented to write them: JSON
Lines of Conversation records, the teammate export, files under
`attachments/<conversation>/<part>/<name>`, all in one ZIP. So the two importers can be
compared record for record (`test_the_export_maps_like_the_api`). The real export's file
names and layout are not verified (no real sample, H-2): nothing here depends on names.
"""

import asyncio
import hashlib
import io
import json
import tracemalloc
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.service.imports import intercom_account, intercom_export
from cedesk.helpdesk.service.imports.file_source import MEMBER_URL, OpenedSet, Validation
from tests.unit.test_import_intercom import Mock, all_tickets, connector, fx

WORKSPACE = "abc123"  # the fixtures' app.id_code (`me.json`)
PNG, PDF = b"PNG-bytes-of-the-screenshot", b"%PDF-1.7 the invoice"


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intercom_export, "index_dir", lambda: tmp_path / "index")


def nd(rows: list[Any]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


def contacts(workspace: str | None = WORKSPACE) -> list[dict[str, Any]]:
    out = fx("contacts_1")["data"] + fx("contacts_2")["data"]
    for c in out:
        if workspace:
            c["workspace_id"] = workspace
    return out


def members(
    conversations: list[Any] | None = None,
    *,
    tickets: bool = True,
    admins: bool = True,
    people: bool = True,
    companies: bool = False,
    files: bool = True,
    workspace: str | None = WORKSPACE,
) -> dict[str, bytes]:
    """The export folder's files, by member name."""
    convs = conversations if conversations is not None else [
        fx("conversation_501"), fx("conversation_502"), fx("conversation_503")]  # fmt: skip
    out = {"export/conversations/conversations-0001.jsonl": nd(convs)}
    if tickets:
        out["export/conversations/tickets-0001.json"] = json.dumps(
            [fx("ticket_601"), fx("ticket_602")]).encode()  # fmt: skip
    if admins:
        out["export/admins/admins-0001.jsonl"] = nd(fx("admins")["admins"])
    if people:
        out["export/contacts.json"] = json.dumps(
            {"type": "list", "data": contacts(workspace)}).encode()  # fmt: skip
    if companies:
        out["export/companies.json"] = json.dumps(fx("companies_scroll")).encode()
        attributes = fx("data_attributes_contact")["data"] + fx("data_attributes_company")["data"]
        out["export/data_attributes.json"] = json.dumps({"type": "list",
                                                         "data": attributes}).encode()  # fmt: skip
    if files:
        out["export/attachments/503/s3/screen.png"] = PNG
        out["export/attachments/503/p31/invoice.pdf"] = PDF
    return out


def zipped(files: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():  # a fixed date: the same files, the same bytes
            zf.writestr(zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0)), data,
                        compress_type=zipfile.ZIP_DEFLATED)  # fmt: skip
    return out.getvalue()


def opened(files: dict[str, bytes]) -> OpenedSet:
    stored: dict[str, bytes] = {}
    raw = []
    prefix = f"imports/test/{uuid4()}/parts"
    for i, (name, data) in enumerate(files.items()):
        stored[f"{prefix}/{i}/0"] = data
        raw.append({"name": name, "size": len(data), "parts": 1,
                    "part_size": max(len(data), 1),
                    "sha256": hashlib.sha256(data).hexdigest()})  # fmt: skip
    return OpenedSet(stored.__getitem__, prefix=prefix, files=raw, limits=Limits(), verify=False)


def checked(files: dict[str, bytes], declared: str | None = None) -> tuple[OpenedSet, Validation]:
    s = opened(files)
    settings = {intercom_account.DECLARED_KEY: declared} if declared else {}
    return s, intercom_export.settle_account(intercom_export.validate(s), settings)


def upload(**kw: Any) -> dict[str, bytes]:
    return {"intercom-export.zip": zipped(members(**kw))}


def export_connector(
    files: dict[str, bytes] | None = None, declared: str | None = None
) -> intercom_export.IntercomExportConnector:
    s, v = checked(files or upload(), declared)
    assert not v.problems, v.problems
    settings = {"mode": "export", "format": intercom_export.FORMAT_ID,
                "upload": {"state": "complete"}, "validation": v.as_json()}  # fmt: skip
    return intercom_export.IntercomExportConnector(s, settings)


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


# Recognising the files


def test_files_are_recognised_by_their_records_not_their_names() -> None:
    files = {f"file-{i}.bin": data for i, data in enumerate(members(files=False).values())}
    _, v = checked(files)
    assert not v.problems, v.problems
    assert sorted(v.kinds.values()) == ["admins", "contacts", "conversations", "tickets"]
    assert v.counts == {"contacts": 3, "tickets": 5, "articles": 0, "replies": 0, "groups": 2}


def test_json_array_lines_one_object_and_a_saved_list_are_all_read() -> None:
    c501, c502, c503 = (fx(f"conversation_{i}") for i in (501, 502, 503))
    files = {
        "array.json": json.dumps([c501]).encode(),
        "lines.jsonl": nd([c502]),
        "pretty.json": json.dumps(c503, indent=2).encode(),  # one record over many lines
        "saved.json": json.dumps({"type": "admin.list", "admins": fx("admins")["admins"]}).encode(),
        "people.json": json.dumps({"type": "list", "data": contacts()}).encode(),
    }
    _, v = checked(files)
    assert not v.problems, v.problems
    assert [i["how"] for i in v.report["inputs"]] == ["json_array", "ndjson", "whole", "api", "api"]
    assert v.report["conversations"] == 3 and v.report["admins_count"] == 2


def test_a_contacts_and_a_companies_csv_are_read_by_their_header() -> None:
    people = (b"ID,Email,Name,Role,Plan\nc1,ann@example.org,Ann Customer,user,pro\n"
              b"c9,lee@example.org,Lee,lead,\n")  # fmt: skip
    firms = b"ID,Name,Website\nco1,Acme,https://acme.example\n"
    files = {**upload(people=False), "people.csv": people, "firms.csv": firms}
    c = export_connector(files, declared=WORKSPACE)
    found = {x.external_id: x for x in walk(c, "contacts")}
    assert found["c9"].attributes == {"intercom_role": "lead"}
    assert found["c1"].attributes == {"Plan": "pro", "intercom_role": "user"}
    assert [x.name for x in c.read_companies()] == ["Acme"]


USERS_CSV = (
    b"First name,Last name,Name,Email,User ID,Company name,Company ID,Person tag\n"
    b"Ann,Customer,Ann Customer,Ann@example.org,u1,Acme,co9,[]\n"
    b"Lee,,Lee,lee@example.org,,,,[]\n"
    b",,,bo@example.org,,Beta,,\n"
    b",,Nobody,,,,,\n"
)


def test_the_users_export_is_read_without_conversations() -> None:
    _, v = checked({"Users_export.csv": USERS_CSV}, declared=WORKSPACE)
    assert not v.problems, v.problems
    assert v.counts["contacts"] == 3 and v.counts["tickets"] == 0
    assert "only contacts and companies" in " ".join(v.warnings)
    assert "1 records couldn't be read" in " ".join(v.warnings)
    c = export_connector({"Users_export.csv": USERS_CSV}, declared=WORKSPACE)
    found = {x.external_id: x for x in walk(c, "contacts")}
    assert set(found) == {"user:u1", "email:lee@example.org", "email:bo@example.org"}
    ann, bo = found["user:u1"], found["email:bo@example.org"]
    assert ann.organization == "Acme" and ann.attributes["intercom_external_id"] == "u1"
    assert "Person tag" not in ann.attributes and "User ID" not in ann.attributes
    assert bo.organization == "Beta" and bo.name == "bo@example.org"
    assert walk(c, "tickets") == []


@pytest.mark.parametrize(
    "data",
    [
        b"id,name,body_plain_text,body_markdown,body_html\n1,Refunds,a,a,<p>a</p>\n",
        b"Name,Email,Has Inbox Seat,Teammate URL,Roles\nDev,dev@example.org,true,x,y\n",
    ],
)
def test_a_macros_or_teammates_csv_is_not_read(data: bytes) -> None:
    _, v = checked({"export.csv": data}, declared=WORKSPACE)
    assert v.problems and "isn't an Intercom export file" in v.problems[0].reason


def test_a_csv_with_no_usable_row_is_refused() -> None:
    _, v = checked({"u.csv": b"Name,Email,User ID\nNobody,,\n"}, declared=WORKSPACE)
    assert v.problems and "No contacts or companies" in v.problems[0].reason


def test_a_plain_id_and_name_list_is_not_read_as_companies() -> None:
    _, v = checked({"groups.csv": b"id,name\n1,Support\n"}, declared=WORKSPACE)
    assert v.problems and "isn't an Intercom export file" in v.problems[0].reason


@pytest.mark.parametrize(
    "files",
    [
        {"e.zip": zipped({"conversations.txt": b"x", "users.csv": USERS_CSV})},
        {"contacts.jsonl": b'{"type":"contact","id":"c1","email":"a@example.org"}\n'},
    ],
)
def test_a_zip_or_json_without_conversations_is_still_refused(files: dict[str, bytes]) -> None:
    _, v = checked(files, declared=WORKSPACE)
    assert v.problems and "No conversations found" in v.problems[0].reason


def test_stray_and_unknown_members_are_noted_never_refused() -> None:
    files = {**members(), "__MACOSX/export/._x": b"junk", "export/readme.txt": b"hello",
             "export/empty.json": b""}  # fmt: skip
    _, v = checked({"e.zip": zipped(files)})
    assert not v.problems, v.problems
    notes = " ".join(v.warnings)
    assert "readme.txt: not an Intercom export file" in notes and "empty.json: empty" in notes


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        (
            {
                "a.jsonl": b'{"type":"conversation","id":"1","source":{},'
                b'"conversation_parts":{"conversation_parts":[]}}\n{broken\n'
            },
            "line 2",
        ),
        (
            {"a.json": b'[{"type":"conversation","id":"1","source":{},"conversation_parts":{}},'},
            "cut off",
        ),
        ({"a.json": b'{"type":"conversation","id":"1",\n"source":{} '}, "not valid JSON"),
        ({"a.csv": b"Foo,Bar\n1,2\n"}, "isn't an Intercom export file"),
        ({"a.json": b""}, "empty"),
    ],
)
def test_malformed_files_are_problems_an_admin_can_act_on(files: dict[str, bytes],
                                                          reason: str) -> None:  # fmt: skip
    _, v = checked(files)
    assert v.problems and reason in str(v.problems[0]), v.problems


def test_an_export_without_conversations_is_refused() -> None:
    _, v = checked({"zendesk.ndjson": nd([{"id": 1, "requester_id": 2, "subject": "x"}])})
    assert v.problems and "No conversations found" in v.problems[0].reason


# The report


def test_the_report_counts_everything_and_warns_about_what_is_missing() -> None:
    _, v = checked(upload())
    r = v.report
    assert (r["conversations"], r["ticket_objects"]) == (3, 2)
    assert r["notes_found"] is True and r["parts"]["note"] >= 1
    # 503's third file has an http:// link and isn't in the export: counted as missing (the
    # API importer leaves it out unseen; see the plan's I-3 notes).
    assert (r["attachments"], r["attachment_files"], r["attachments_missing"]) == (3, 2, 1)
    assert r["account"] == WORKSPACE and r["account_from"] == "records"
    assert r["contact_roles"] == {"user": 2, "lead": 1}
    assert r["provided"]["macros"] is False and r["rated"] == 1
    notes = " ".join(v.warnings)
    assert "Macros weren't in the upload" in notes and "Help Center articles" in notes
    assert "No companies export" in notes
    _, bare = checked(upload(admins=False, people=False, workspace=None), declared=WORKSPACE)
    notes = " ".join(bare.warnings)
    assert "No teammate export" in notes and "No contacts export" in notes


def test_notes_not_found_is_said() -> None:
    _, v = checked(upload(conversations=[fx("conversation_502")], tickets=False))
    assert v.report["notes_found"] is False and intercom_export.NOTES_ABSENT in v.warnings


# The workspace (Phase I-2 / H-3)


def test_the_workspace_comes_from_the_records_or_the_admin_never_a_guess() -> None:
    _, v = checked(upload())
    assert v.report["account"] == WORKSPACE and not v.problems
    _, none = checked(upload(people=False))
    assert none.problems[0].reason == intercom_account.UNKNOWN_EXPORT
    _, typed = checked(upload(people=False), declared="ABC123 ")
    assert typed.report["account"] == WORKSPACE and typed.report["account_from"] == "declared"
    _, other = checked(upload(), declared="zzz999")
    assert "zzz999" in other.problems[0].reason and WORKSPACE in other.problems[0].reason
    two = contacts()
    two[0]["workspace_id"] = "zzz999"
    files = {**members(), "export/contacts.json": json.dumps({"data": two}).encode()}
    _, mixed = checked({"e.zip": zipped(files)})
    assert "more than one Intercom workspace" in mixed.problems[0].reason


# Mapping: the same as the API importer


def _shape(t: rules.Ticket) -> dict[str, Any]:
    return {
        "id": t.external_id, "subject": t.subject, "status": t.status, "priority": t.priority,
        "channel": t.channel, "group": t.group_id, "assignee": t.assignee_email,
        "assignee_name": t.assignee_name, "tags": list(t.tags), "fields": dict(t.fields),
        "created": t.created_at, "resolved": t.resolved_at, "csat": t.csat,
        "type": t.ticket_type, "cc": list(t.cc), "links": list(t.links),
        "requester": (t.requester.external_id, t.requester.email, t.requester.name),
        "messages": [(m.external_id, m.kind, m.body, m.author_name, m.author_email,
                      m.created_at, sorted(a.name for a in m.attachments))
                     for m in t.messages],
    }  # fmt: skip


def test_the_export_maps_like_the_api() -> None:
    """The same records by API and from the export give the same tickets, ids included:
    the two modes meet on the same CeDesk records (cross-mode idempotency)."""
    by_api = {t.external_id: _shape(t) for t in asyncio.run(all_tickets(connector(Mock())))}
    by_file = {t.external_id: _shape(t) for t in walk(export_connector(), "tickets")}
    assert set(by_file) == {"501", "502", "503", "601", "602"}
    assert set(by_api) == {"501", "502", "601", "602"}  # the API fake doesn't list 503
    for key, shape in by_api.items():
        assert by_file[key] == shape, key


def test_files_are_the_exports_own_never_a_link_when_present() -> None:
    t503 = next(t for t in walk(export_connector(), "tickets") if t.external_id == "503")
    urls = {a.name: a.url for m in t503.messages for a in m.attachments}
    assert set(urls) == {"screen.png", "invoice.pdf"}
    assert all(u.startswith(MEMBER_URL) for u in urls.values())
    c = export_connector()
    got = {n: asyncio.run(c.fetch(rules.Attachment(n, u), 10_000)) for n, u in urls.items()}
    assert got == {"screen.png": PNG, "invoice.pdf": PDF}


def test_missing_files_and_malformed_references_are_counted() -> None:
    conv = fx("conversation_503")
    conv["conversation_parts"]["conversation_parts"][0]["attachments"].append({"type": "upload"})
    files = {"e.zip": zipped({**members(conversations=[conv], files=False)})}
    losses = rules.Losses()
    with rules.collecting(losses):
        t = next(t for t in walk(export_connector(files), "tickets") if t.external_id == "503")
    # Both files are linked in the records but not in the export: their links are kept (a
    # fallback, fetched with no credential); the reference with no name or link is counted.
    # (+1 missing: 503's http:// file; c1's nested attribute: field_value_unsupported)
    assert losses.counts == {
        "attachment_not_in_export": 2,
        "attachment_missing": 2,
        "field_value_unsupported": 1,
    }
    assert sorted(a.name for m in t.messages for a in m.attachments) == ["invoice.pdf",
                                                                        "screen.png"]  # fmt: skip


def test_a_file_in_the_export_the_record_doesnt_list_is_still_imported() -> None:
    files = members()
    files["export/attachments/503/p31/extra.txt"] = b"more"
    t = next(t for t in walk(export_connector({"e.zip": zipped(files)}), "tickets")
             if t.external_id == "503")  # fmt: skip
    assert "extra.txt" in {a.name for m in t.messages for a in m.attachments}


def test_an_intercom_tickets_files_in_the_export_are_imported_and_missing_ones_counted() -> None:
    files = members(conversations=[fx("conversation_502")], files=False)
    ticket = fx("ticket_601")
    ticket["ticket_parts"]["ticket_parts"][0]["attachments"] = [
        {"type": "upload", "name": "log.txt"}, {"type": "upload", "name": "gone.txt"}]  # fmt: skip
    files["export/conversations/tickets-0001.json"] = json.dumps([ticket]).encode()
    files["export/attachments/601/t1/log.txt"] = b"trace"
    losses = rules.Losses()
    with rules.collecting(losses):
        t = next(t for t in walk(export_connector({"e.zip": zipped(files)}), "tickets")
                 if t.external_id == "601")  # fmt: skip
    urls = {a.name: a.url for m in t.messages for a in m.attachments}
    assert list(urls) == ["log.txt"] and urls["log.txt"].startswith(MEMBER_URL)
    assert losses.counts.get("attachment_missing") == 1  # gone.txt: neither held nor linked


def test_links_are_fetched_only_from_intercoms_file_hosts() -> None:
    c = export_connector()
    with pytest.raises(rules.FileUnusable):
        asyncio.run(c.fetch(rules.Attachment("x", "https://evil.example/x"), 100))
    c.http_transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b"ok"))

    async def no_guard(host: str) -> None:
        return None

    c.http_guard = no_guard
    url = "https://downloads.intercomcdn.com/i/o/1/x.png"
    assert asyncio.run(c.fetch(rules.Attachment("x", url), 100)) == b"ok"


def test_a_conversation_listed_twice_is_imported_once_newest_copy() -> None:
    old, new = fx("conversation_502"), fx("conversation_502")
    new["updated_at"], new["state"] = old["updated_at"] + 60, "open"
    c = export_connector({"e.zip": zipped(members(conversations=[new, fx("conversation_501"),
                                                                  old]))})  # fmt: skip
    found = [t for t in walk(c, "tickets") if t.external_id == "502"]
    assert [t.status for t in found] == ["open"]
    assert c.report["duplicates"] == 1


def test_a_conversation_with_parts_missing_is_imported_and_listed_incomplete() -> None:
    short = fx("conversation_501")
    short["conversation_parts"]["total_count"] = 40
    bare = fx("conversation_502")
    del bare["conversation_parts"]
    c = export_connector({"e.zip": zipped(members(conversations=[short, bare]))})
    losses = rules.Losses()
    with rules.collecting(losses):
        found = {t.external_id for t in walk(c, "tickets")}
    assert {"501", "502"} <= found
    assert losses.counts["parts_absent"] == 2
    assert {f.external_id for f in c.failures.take()} == {"501", "502"}
    assert c.report["incomplete_count"] == 2


def test_without_contacts_or_teammates_the_records_still_say_who() -> None:
    files = upload(admins=False, people=False, workspace=None)
    c = export_connector(files, declared=WORKSPACE)
    t501 = next(t for t in walk(c, "tickets") if t.external_id == "501")
    assert t501.requester.external_id == "c1" and t501.requester.email == "ann@example.org"
    assert t501.assignee_email is None and t501.assignee_name == "Intercom teammate 9"
    assert walk(c, "contacts") == []  # contacts come with their conversations


def test_teams_are_named_when_listed_else_by_id() -> None:
    assert [g.name for g in export_connector().read_groups()] == [
        "Intercom team 700", "Intercom team 701"]  # fmt: skip
    files = members()
    files["export/teams.json"] = json.dumps(fx("teams")).encode()
    assert [g.name for g in export_connector({"e.zip": zipped(files)}).read_groups()] == [
        "Billing", "Support"]  # fmt: skip


# Contacts, leads, companies, fields (Phase I-4)


def test_users_and_leads_are_contacts_with_their_role_and_company() -> None:
    c = export_connector(upload(companies=True))
    found = {x.external_id: x for x in walk(c, "contacts")}
    assert found["c1"].attributes["intercom_role"] == "user"
    assert found["c2"].attributes == {"intercom_role": "lead"}
    assert found["c1"].organization == "Acme & Co"
    assert found["c1"].attributes["plan"] == "pro"


def test_companies_and_field_definitions_come_from_the_export() -> None:
    c = export_connector(upload(companies=True))
    [acme] = asyncio.run(c.companies())
    assert (acme.external_id, acme.name, acme.domains) == ("co1", "Acme & Co", ("acme.example",))
    assert dict(acme.fields) == {"tier": "A"}
    defs = {f"{f.entity}:{f.key}": f.kind for f in asyncio.run(c.field_definitions())}
    assert defs["contact:plan"] == "dropdown" and defs["contact:seats"] == "integer"
    assert defs["company:tier"] == "string" and "contact:old_field" not in defs
    inferred = {f"{f.entity}:{f.key}": f.kind for f in export_connector().read_definitions()}
    assert inferred["contact:plan"] == "text" and inferred["contact:seats"] == "number"


# Macros and articles (Phase I-5, optional)


def test_macros_and_articles_only_when_provided() -> None:
    c = export_connector()
    assert walk(c, "replies") == [] and walk(c, "articles") == []
    files = members()
    files["export/macros.json"] = json.dumps(fx("macros")).encode()
    files["export/articles.json"] = json.dumps(fx("articles")).encode()
    files["export/collections.json"] = json.dumps(fx("collections")).encode()
    c = export_connector({"e.zip": zipped(files)})
    assert [r.shortcut for r in walk(c, "replies")] == ["refund-how-long", "macro-m2"]
    titles = [(a.title, a.category.name if a.category else None) for a in walk(c, "articles")]
    assert titles == [("Reset password", "Account & billing"), ("Draft idea", None)]


# Resuming, large exports, the index


def test_a_page_cursor_resumes_in_a_new_connector_without_repeats() -> None:
    convs = []
    for i in range(1, 251):
        conv = fx("conversation_502")
        conv["id"] = str(1000 + i)
        convs.append(conv)
    files = {"e.zip": zipped(members(conversations=convs, tickets=False))}
    whole = [t.external_id for t in walk(export_connector(files), "tickets")]
    assert whole == [str(1000 + i) for i in range(1, 251)]
    first = export_connector(files).read_page("tickets", None)
    again = export_connector(files)
    rest: list[str] = []
    cursor = first.cursor
    while cursor is not None:
        page = again.read_page("tickets", cursor)
        rest.extend(t.external_id for t in page.items)
        cursor = page.cursor
    assert [t.external_id for t in first.items] + rest == whole


def test_a_large_export_is_streamed_not_held_in_memory() -> None:
    """3,000 conversations (about 8 MB of JSON Lines) read with a small, flat memory peak."""
    base = fx("conversation_501")
    convs = []
    for i in range(3000):
        conv = json.loads(json.dumps(base))
        conv["id"] = str(10_000 + i)
        noise = hashlib.sha256(str(i).encode()).hexdigest() * 32  # not too compressible
        conv["source"]["body"] = "<p>" + noise + "</p>"
        convs.append(conv)
    data = nd(convs)
    assert len(data) > 8_000_000
    files = {"e.zip": zipped({"c.jsonl": data, **{k: v for k, v in members().items()
                                                   if "conversations" not in k}})}  # fmt: skip
    c = export_connector(files)
    tracemalloc.start()
    seen = 0
    cursor = None
    while True:
        page = c.read_page("tickets", cursor)
        seen += len(page.items)
        if page.cursor is None:
            break
        cursor = page.cursor
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert seen == 3000
    assert peak < len(data) / 2, peak  # never the whole file


def test_the_index_is_a_cache_rebuilt_when_missing_and_forgotten_with_the_files(
    tmp_path: Path,
) -> None:
    c = export_connector()
    built = list((tmp_path / "index").glob("ic-*.sqlite"))
    assert len(built) == 1
    built[0].unlink()
    assert len(walk(c, "tickets")) == 5  # rebuilt on this "host"
    settings = {"format": intercom_export.FORMAT_ID, "upload": {"prefix": c.files.prefix},
                "files": c.files.raw}  # fmt: skip
    intercom_export.forget_index(settings)
    assert list((tmp_path / "index").glob("ic-*.sqlite")) == []


def test_exports_never_keep_syncing_and_new_losses_are_explained() -> None:
    assert not rules.sync_allowed("intercom", {"mode": "export"})
    for key in ("parts_absent", "attachment_missing", "attachment_not_in_export",
                "field_value_unsupported"):  # fmt: skip
        assert key in rules.LOSS_KEYS


def test_the_format_is_registered_for_intercom_only() -> None:
    fmt = intercom_export.FILE_FORMATS[intercom_export.FORMAT_ID]
    assert fmt.sources == ("intercom",) and fmt.id == "intercom-cloud-export-v1"
