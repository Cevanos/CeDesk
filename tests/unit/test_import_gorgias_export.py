"""The Gorgias export importer (Gorgias plan G-4 to G-8): files read in memory, no database,
no network.

The fixtures (`fixtures/imports/gorgias/export/SYNTHETIC/`) are SYNTHETIC: written from the
column lists Gorgias documents, not taken from a real export (see their README). Passing here
is not proof of compatibility with a real Gorgias export.
"""

import asyncio
import hashlib
import io
import json
import os
import tracemalloc
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import Limits
from cedesk.helpdesk.service.imports import gorgias_account, gorgias_export
from cedesk.helpdesk.service.imports import gorgias_parse as parse
from cedesk.helpdesk.service.imports.file_source import MEMBER_URL, OpenedSet, Validation

SYNTHETIC = (
    Path(__file__).parent.parent / "fixtures" / "imports" / "gorgias" / "export" / "SYNTHETIC"
)


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gorgias_export, "index_dir", lambda: tmp_path / "index")


def fixture(name: str) -> bytes:
    return (SYNTHETIC / name).read_bytes()


def zipped(files: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0)), data,
                        compress_type=zipfile.ZIP_DEFLATED)  # fmt: skip
    return out.getvalue()


def opened(files: Mapping[str, bytes]) -> OpenedSet:
    stored: dict[str, bytes] = {}
    raw = []
    prefix = f"imports/test/{uuid4()}/parts"
    for i, (name, data) in enumerate(files.items()):
        stored[f"{prefix}/{i}/0"] = data
        raw.append({"name": name, "size": len(data), "parts": 1,
                    "part_size": max(len(data), 1),
                    "sha256": hashlib.sha256(data).hexdigest()})  # fmt: skip
    return OpenedSet(stored.__getitem__, prefix=prefix, files=raw, limits=Limits(), verify=False)


def checked(
    files: Mapping[str, bytes], declared: str | None = None
) -> tuple[OpenedSet, Validation]:
    s = opened(files)
    settings = {gorgias_account.DECLARED_KEY: declared} if declared else {}
    return s, gorgias_account.settle_account(gorgias_export.validate(s), settings)


def both() -> dict[str, bytes]:
    return {"view.csv": fixture("view.csv"), "drilldown.csv": fixture("drilldown.csv")}


def export_connector(
    files: Mapping[str, bytes] | None = None, declared: str | None = None
) -> gorgias_export.GorgiasExportConnector:
    s, v = checked(files or both(), declared)
    assert not v.problems, v.problems
    settings = {"mode": "export", "format": gorgias_export.FORMAT_ID,
                "upload": {"state": "complete", "prefix": s.prefix},
                "files": s.raw, "validation": v.as_json()}  # fmt: skip
    return gorgias_export.GorgiasExportConnector(s, settings)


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


def collected(fn: Any) -> tuple[Any, dict[str, int]]:
    losses = rules.Losses()
    with rules.collecting(losses):
        out = fn()
    return out, losses.take()


# Recognising the files (G-4)


def test_files_are_recognised_by_their_header_not_their_name() -> None:
    files = {"a.csv": fixture("view.csv"), "b.csv": fixture("drilldown.csv")}
    _, v = checked(files)
    assert not v.problems, v.problems
    kinds = {i["name"]: (i["kind"], i["content"]) for i in v.report["inputs"]}
    assert kinds == {"a.csv": ("view", False), "b.csv": ("drilldown", True)}


def test_an_undocumented_layout_is_reported_as_not_used_never_read() -> None:
    files = {**both(), "unknown-layout.csv": fixture("unknown-layout.csv"), "notes.txt": b"x"}
    _, v = checked(files)
    assert not v.problems
    assert v.report["unused"] == ["unknown-layout.csv", "notes.txt"]
    assert any("unknown-layout.csv" in w and "anonymised sample" in w for w in v.warnings)


def test_only_an_undocumented_file_is_refused() -> None:
    _, v = checked({"custom.csv": fixture("unknown-layout.csv")})
    assert v.problems and "No Gorgias export found" in v.problems[0].reason


def test_a_zip_of_the_exports_is_read_member_by_member() -> None:
    members = {"exports/view.csv": fixture("view.csv"), "__MACOSX/exports/._view.csv": b"junk",
               "exports/drilldown.csv": fixture("drilldown.csv")}  # fmt: skip
    files = {"gorgias.zip": zipped(members)}
    _, v = checked(files)
    assert not v.problems, v.problems
    assert v.counts["tickets"] == 5


def test_a_missing_required_column_is_named() -> None:
    bad = b"Ticket ID,Subject,Number of agent messages\n1,Hi,0\n"
    _, v = checked({"view.csv": bad})
    assert v.problems and "creation date" in v.problems[0].reason


def test_malformed_and_non_utf8_files_are_refused_with_the_file_named() -> None:
    header = b"Ticket ID,Creation date,Number of agent messages\n"
    _, v = checked({"latin1.csv": header + "1,2025-01-01,caf\xe9\n".encode("latin-1")})
    assert v.problems and v.problems[0].file == "latin1.csv" and "UTF-8" in v.problems[0].reason


def test_the_report_says_metadata_only_and_quarantines_message_text() -> None:
    _, v = checked(both())
    r = v.report
    assert r["coverage"] == "metadata_only" and r["account_found"] == "acme"
    assert r["tickets"] == 5 and r["customers"] == 4
    assert r["messages_imported"] == 0 and r["notes_imported"] == 0
    assert r["message_texts_quarantined"] == 3 and r["messages_in_source"] == 9
    assert r["tickets_without_customer_email"] == 1
    assert r["fields"] == ["order number"]
    assert r["provided"]["messages"] is False and r["provided"]["attachments"] is False
    assert v.warnings[0] == gorgias_export.METADATA_ONLY
    assert any("3 message text(s)" in w for w in v.warnings)
    assert any("SLA policies" in w for w in v.warnings)


# The account (G-2)


def test_the_account_comes_from_the_ticket_links_or_the_admin() -> None:
    _, v = checked(both(), declared="ACME.gorgias.com")
    assert not v.problems and v.report["account"] == "acme"
    _, v = checked(both(), declared="beta")
    assert v.problems and "beta" in v.problems[0].reason
    no_links = b"Ticket ID,Creation date,Number of agent messages\n1,2025-01-01,0\n"
    _, v = checked({"v.csv": no_links})
    assert v.problems[0].reason == gorgias_account.UNKNOWN_EXPORT
    _, v = checked({"v.csv": no_links}, declared="acme")
    assert not v.problems and v.report["account_from"] == "declared"


def test_files_of_two_accounts_are_refused() -> None:
    other = fixture("view.csv").replace(
        b"acme.gorgias.com/app/ticket/104", b"beta.gorgias.com/app/ticket/104"
    )
    _, v = checked({"view.csv": other})
    assert v.problems and "more than one Gorgias account" in v.problems[0].reason


# Tickets and customers (G-5, G-6)


def test_tickets_are_metadata_only_and_never_claim_a_full_history() -> None:
    c = export_connector()
    tickets, losses = collected(lambda: walk(c, "tickets"))
    assert [t.external_id for t in tickets] == ["100", "104", "300", "301", "302"]
    assert all(t.messages == () and t.history == gorgias_export.HISTORY for t in tickets)
    line = rules.history_line("gorgias", None, "100", "open", tickets[0].history)
    assert "full history" not in line and "without its messages" in line
    assert losses["messages_not_in_export"] == 5 and losses["status_inferred"] == 5
    assert losses["message_direction_unknown"] == 3  # two for 300, one for 302
    noted = c.failures.take()
    assert {f.external_id for f in noted} == {"100", "104", "300", "301", "302"}
    assert {f.category for f in noted} == {"incomplete"}


def test_ticket_details_map_like_the_api_importer() -> None:
    c = export_connector()
    t = {t.external_id: t for t in walk(c, "tickets")}
    t100, t104, t300 = t["100"], t["104"], t["300"]
    assert t100.subject == "Where is my order" and t100.status == "open"
    assert t100.priority == "high" and t100.channel == "email"
    assert t100.tags == ["vip-order", "refund"]
    assert t100.assignee_email == "agent@acme.com" and t100.assignee_name == "Gorgias Agent"
    assert (
        t100.requester.email == "ann@example.com"
        and t100.requester.external_id == "email:ann@example.com"
    )
    assert t100.fields["order number"] == "A-1"
    assert t100.fields["Last used integration name"] == "Acme Mail"
    assert "first response time" not in t100.fields  # statistics are not ticket data
    assert t100.source_url == "https://acme.gorgias.com/app/ticket/100"
    assert t100.created_at == datetime(2025, 3, 1, 10, tzinfo=UTC)
    assert t104.status == "closed" and t104.resolved_at == datetime(2025, 3, 8, 10, tzinfo=UTC)
    assert parse.STATUS_MAP[t104.status] == "resolved"
    assert t300.csat is not None and t300.csat.score == 4 and t300.csat.comment is None
    assert t300.created_at.utcoffset() is not None and t300.created_at.hour == 9
    # the view export wins over the drill-down; the drill-down fills a ticket the view lacks
    assert t300.tags == ["returns"] and t["302"].subject == "Only in analytics"


def test_no_message_text_ever_reaches_a_ticket_or_the_index() -> None:
    c = export_connector()
    tickets = walk(c, "tickets")
    dump = json.dumps([[t.subject, t.fields] for t in tickets])
    for secret in ("I need a return label", "Here it is", "Hello?"):
        assert secret not in dump
        assert secret.encode() not in c.index.path.read_bytes()


def test_customers_are_keyed_by_email_and_one_without_email_is_a_placeholder() -> None:
    c = export_connector()
    people = walk(c, "contacts")
    assert [p.email for p in people] == ["ann@example.com", "bo@example.com", "cy@example.com",
                                         "di@example.com"]  # fmt: skip
    t301 = next(t for t in walk(c, "tickets") if t.external_id == "301")
    assert t301.requester.email is None and t301.requester.external_id == "ticket-301"


def test_ticket_exports_bring_no_replies_and_nothing_brings_articles() -> None:
    c = export_connector()
    assert walk(c, "replies") == [] and walk(c, "articles") == []


def test_the_macro_export_is_recognised_by_its_documented_columns() -> None:
    _, v = checked({"anything.csv": fixture("macros.csv")}, declared="acme")
    assert not v.problems, v.problems
    assert [(i["kind"], i["name"]) for i in v.report["inputs"]] == [("macros", "anything.csv")]
    r = v.report
    assert (r["macros"], r["macro_duplicates"], r["macros_without_id"]) == (4, 1, 1)
    assert r["macros_without_text"] == 1 and r["macros_with_tags_not_kept"] == 1
    assert r["provided"]["macros"] and not r["provided"]["tickets"]
    assert r["coverage"] == "no_tickets" and r["macro_actions_in_export"] is False
    assert v.counts["replies"] == 4 and v.counts["tickets"] == 0
    assert gorgias_export.MACROS_NOTE in v.warnings
    assert gorgias_export.METADATA_ONLY not in v.warnings  # no ticket here to describe
    assert any("without an id" in w for w in v.warnings)


def test_a_macro_file_alone_needs_the_admin_to_name_the_account() -> None:
    _, v = checked({"macros.csv": fixture("macros.csv")})
    assert v.problems and "account" in v.problems[0].reason.lower()


def test_macros_become_saved_replies_keyed_by_their_gorgias_id() -> None:
    c = export_connector({"macros.csv": fixture("macros.csv")}, declared="acme")
    got = [(r.external_id, r.shortcut, r.body) for r in walk(c, "replies")]
    assert got == [
        ("7", "refund-policy", "Refunds take 5 days."),
        ("13", "shipping-times", "Orders ship in 2 days.\nTracking follows by email."),
        ("15", "same-words", "Thanks for waiting!"),
        ("16", "same-words-again", "Thanks for waiting!"),  # same text, other id: both kept
    ]
    assert walk(c, "tickets") == [] and walk(c, "contacts") == []
    # The API importer's key for the same macro is the same id (one saved reply for both).
    text = {"name": "setResponseText", "arguments": {"body_text": "Refunds take 5 days."}}
    api = parse.reply({"id": 7, "name": "Refund Policy!", "actions": [text]})
    assert api is not None and api.external_id == "7"


def test_macros_with_tickets_in_one_upload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    c = export_connector({**both(), "macros.csv": fixture("macros.csv")})
    assert [r.external_id for r in walk(c, "replies")] == ["7", "13", "15", "16"]
    assert len(walk(c, "tickets")) == 5


def test_dates_are_never_guessed() -> None:
    assert gorgias_export.parse_date("2025-03-01 10:00:00") == (
        datetime(2025, 3, 1, 10, tzinfo=UTC),
        True,
    )
    at, assumed = gorgias_export.parse_date("2025-03-01T10:00:00+02:00")
    assert at is not None and at.utcoffset() is not None and not assumed
    assert gorgias_export.parse_date("03/01/2025 10:00") == (None, False)  # day or month first?
    assert gorgias_export.parse_date("") == (None, False)


def test_the_same_ticket_twice_in_the_view_keeps_the_first_values() -> None:
    view = fixture("view.csv")
    again = view.split(b"\r\n")[1].replace(b"Where is my order", b"Changed later")
    _, v = checked({"view.csv": view + again + b"\r\n"})
    assert v.report["duplicates"] == 1
    c = export_connector({"view.csv": view + again + b"\r\n"})
    assert (
        next(t for t in walk(c, "tickets") if t.external_id == "100").subject == "Where is my order"
    )


def test_paging_resumes_from_any_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "PAGE_MAX", 2)
    c = export_connector()
    first = c.read_page("tickets", None)
    assert [t.external_id for t in first.items] == ["100", "104"]
    fresh = export_connector()  # a new process, the same cursor
    second = fresh.read_page("tickets", json.loads(json.dumps(first.cursor)))
    assert [t.external_id for t in second.items] == ["300", "301"]


def bounded(n: int) -> None:
    header = fixture("view.csv").split(b"\r\n")[0]
    row = ("https://acme.gorgias.com/app/ticket/{i},{i},t,email,normal,,,false,Subject {i},"
           "2025-03-01 10:00:00,,,,,,c{i}@example.com,C,,,1,1,\r\n")  # fmt: skip
    data = header + b"\r\n" + "".join(row.format(i=i) for i in range(n)).encode()
    tracemalloc.start()
    try:
        _, v = checked({"view.csv": data})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert not v.problems and v.counts["tickets"] == n
    # Traced from after the upload's bytes were made: what reading them costs. The rows go
    # to the on-disk index, never a list in memory.
    assert peak < 32 * 1024 * 1024, peak


def test_a_large_view_export_is_read_with_bounded_memory() -> None:
    bounded(100_000)


@pytest.mark.slow
@pytest.mark.skipif(os.environ.get("CEDESK_SLOW_TESTS") != "1", reason="CEDESK_SLOW_TESTS=1")
def test_a_million_row_view_export_the_documented_maximum() -> None:
    bounded(1_000_000)


# File mode never contacts anything (G-9)


def test_file_mode_never_fetches_a_link() -> None:
    seen: list[httpx.Request] = []
    c = export_connector()
    c.http_transport = httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200))
    link = rules.Attachment("x.pdf", "https://uploads.gorgias.io/abc/x.pdf", 10, "application/pdf")
    with pytest.raises(rules.FileUnusable) as caught:
        asyncio.run(c.fetch(link, 1000))
    assert caught.value.key == "file_link_not_fetched" and seen == []
    member = rules.Attachment("x", MEMBER_URL + "0/missing", 1, None)
    assert asyncio.run(c.fetch(member, 1000)) is None


def test_the_index_is_removed_with_the_files(tmp_path: Path) -> None:
    c = export_connector()
    walk(c, "tickets")
    path = c.index.path
    assert path.exists() and path.name.startswith("gx-")
    gorgias_export.forget_index(c.settings)
    assert not path.exists()


# Message identity across modes (G-8)


def test_identity_spaces() -> None:
    assert parse.identity_space([]) == "none"
    assert parse.identity_space(["1", "2"]) == "real"
    assert parse.identity_space(["gx:a"]) == "synthetic"
    assert parse.identity_space(["1", "gx:a"]) == "mixed"


@pytest.mark.parametrize(
    ("here", "coming", "conflict"),
    [
        ([], ["1"], False),  # a metadata-only ticket takes API messages
        ([], ["gx:a"], False),
        (["1"], [], False),
        (["1", "2"], ["1", "2", "3"], False),  # API again: matched by id
        (["gx:a"], ["gx:a", "gx:b"], False),  # the same kind of export again
        (["1"], ["gx:a"], True),  # API history, id-less export: never merged
        (["gx:a"], ["1", "2"], True),  # id-less history, API (import or sync): blocked
        (["1", "gx:a"], ["1"], True),
    ],
)
def test_cross_mode_conflicts(here: list[str], coming: list[str], conflict: bool) -> None:
    assert parse.cross_mode_conflict(set(here), coming) is conflict


def test_synthetic_ids_are_stable_and_never_merge_identical_messages() -> None:
    at = datetime(2025, 1, 1, tzinfo=UTC)
    msgs = [(at, "customer", "public", "Hi"), (at, "customer", "public", "Hi"),
            (at, "agent", "public", "Hi"), (at, "customer", "public", "Hi  ")]  # fmt: skip
    ids = parse.synthetic_ids("1", msgs)
    assert len(set(ids[:3])) == 3  # two identical messages stay two; another author differs
    assert ids[3] not in ids[:3]  # a third identical one (whitespace aside) is a third
    assert ids == parse.synthetic_ids("1", msgs)  # the same export again: the same ids
    assert ids != parse.synthetic_ids("2", msgs)  # another ticket
    assert all(i.startswith(parse.SYNTHETIC_PREFIX) for i in ids)
