"""Gorgias Support custom exports in the `gorgias-export-v1` format (Gorgias plan §24): files
read in memory, no database, no network.

The fixtures (`fixtures/imports/gorgias/export/SYNTHETIC-CUSTOM/`) are SYNTHETIC: Gorgias
publishes no custom-export layout, so they follow only the list of data Gorgias says such an
export may hold (see their README). Passing here is not proof of compatibility with a real
Gorgias Support export.
"""

import io
import os
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.service.imports import gorgias_custom as custom
from cedesk.helpdesk.service.imports import gorgias_export
from cedesk.helpdesk.service.imports import gorgias_parse as parse
from cedesk.helpdesk.service.imports.file_source import MEMBER_URL
from tests.unit.test_import_gorgias_export import (
    checked,
    collected,
    export_connector,
    fixture,
    walk,
    zipped,
)

CUSTOM = (
    Path(__file__).parent.parent
    / "fixtures" / "imports" / "gorgias" / "export" / "SYNTHETIC-CUSTOM"
)  # fmt: skip


@pytest.fixture(autouse=True)
def _index_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gorgias_export, "index_dir", lambda: tmp_path / "index")


def custom_files(prefix: str = "custom/") -> dict[str, bytes]:
    """The synthetic custom export as ZIP members (attachments under `files/`)."""
    found = [p for p in sorted(CUSTOM.rglob("*")) if p.is_file() and p.name != "README.md"]
    return {f"{prefix}{p.relative_to(CUSTOM)}": p.read_bytes() for p in found}


def custom_zip(prefix: str = "custom/") -> dict[str, bytes]:
    return {"gorgias-custom.zip": zipped(custom_files(prefix))}


def csv_of(*rows: list[str]) -> bytes:
    out = io.StringIO()
    import csv

    csv.writer(out, lineterminator="\r\n").writerows(rows)
    return out.getvalue().encode()


def by_id(items: list[Any]) -> dict[str, Any]:
    return {i.external_id: i for i in items}


# Recognising the files (§24.2)


@pytest.mark.parametrize(
    ("header", "kind"),
    [
        (["Ticket ID", "Message ID", "Message body text"], "messages"),
        (["ticket_id", "BODY", "Sender Type", "Public"], "messages"),
        (["Ticket ID", "Subject", "Created time"], "tickets"),
        (["TICKET-ID", "Ticket URL"], "tickets"),
        (["Ticket ID", "Tag"], "ticket_tags"),
        (["Customer ID", "Name", "Email", "Notes"], "customers"),
        (["email", "name", "notes"], "customers"),
        (["Agent ID", "Email", "Role", "Bio"], "agents"),
        (["Email", "Role"], "agents"),
        (["Macro ID", "Macro name", "Body text", "Actions"], "macros"),
        (["Title", "Content", "SEO title"], "articles"),
        (["Field name", "Field type", "Object type"], "fields"),
        (["Integration ID", "Integration name", "Integration type"], "integrations"),
        (["Tag name"], "tags"),
        (["Order reference", "Refund amount"], None),
        (["Ticket ID", "Refund amount"], None),
        ([], None),
    ],
)
def test_custom_files_are_recognised_by_their_columns(header: list[str], kind: str | None) -> None:
    assert custom.classify(header)[0] == kind


def test_file_names_never_decide_and_standard_files_keep_their_kind() -> None:
    datas = [
        fixture("view.csv"),
        fixture("drilldown.csv"),
        fixture("macros.csv"),
        (CUSTOM / "messages.csv").read_bytes(),
        (CUSTOM / "customers.csv").read_bytes(),
    ]
    files = {f"export-{i}.csv": data for i, data in enumerate(datas)}
    _, v = checked(files)
    assert not v.problems, v.problems
    assert [i["kind"] for i in v.report["inputs"]] == [
        "view", "drilldown", "macros", "messages", "customers"]  # fmt: skip


def test_a_whole_custom_export_is_read_and_reported_by_capability() -> None:
    _, v = checked(custom_zip())
    assert not v.problems, v.problems
    r = v.report
    assert r["account_found"] == "acme"
    assert r["coverage"] == "messages"
    assert r["unused"] == []  # every file read, both attachments used
    assert sorted(i["kind"] for i in r["inputs"]) == sorted(
        ["agents", "articles", "customers", "fields", "integrations", "macros", "messages",
         "tags", "tickets"])  # fmt: skip
    assert r["messages_imported"] == 10
    assert r["messages_by_kind"] == {"customer": 4, "agent": 4, "note": 2}
    assert r["messages_left_out"]["direction_unknown"] == 1
    assert r["messages_left_out"]["visibility_unknown"] == 1
    assert r["message_duplicates"] == 1
    assert r["messages_without_time"] == 1
    assert (r["attachments_imported"], r["attachments_linked"], r["attachments_missing"]) == (
        2, 1, 1)  # fmt: skip
    assert r["customer_duplicates"] == 1 and r["customers_with_notes"] == 2
    assert r["agent_list"] == 2 and r["agent_roles"] == {"admin": 1, "agent": 1}
    assert r["articles"] == 1 and r["articles_without_id"] == 1
    assert r["articles_published_in_gorgias"] == 1 and r["articles_publish"] is False
    assert r["field_definitions"] == 2 and r["field_definition_conflicts"] == ["Order number"]
    assert r["integrations"] == 2 and r["macros_with_actions_not_imported"] == 1
    assert r["provided"] == {
        "tickets": True, "customers": True, "messages": True, "notes": True,
        "attachments": True, "teams": False, "macros": True, "articles": True,
        "agents": True, "field_definitions": True, "rules": False, "sla": False,
    }  # fmt: skip
    assert r["missing"] == ["teams"]
    assert v.counts == {"contacts": 4, "tickets": 3, "replies": 2, "articles": 1}
    text = " ".join(v.warnings)
    assert gorgias_export.METADATA_ONLY not in v.warnings  # it has messages
    assert "drafts" in text and "No CeDesk member" in text and "nothing is connected" in text
    assert "never fetched" in text and "Order number" in text


def test_missing_capabilities_are_said_and_nothing_is_called_full_history() -> None:
    files = {"m.csv": csv_of(["Ticket ID", "Message body text"], ["7", "Hi"], ["7", "Hello"])}
    _, v = checked(files, "acme")
    assert not v.problems, v.problems
    assert v.report["coverage"] == "metadata_only"  # nothing can be told apart
    assert v.report["messages_left_out"]["direction_unknown"] == 2
    assert gorgias_export.NO_VISIBILITY in v.warnings
    assert gorgias_export.NO_AUTHOR in v.warnings
    assert gorgias_export.NO_MESSAGE_IDS in v.warnings
    assert gorgias_export.METADATA_ONLY in v.warnings
    tickets, _ = collected(lambda: walk(export_connector(files, "acme"), "tickets"))
    assert [(t.external_id, t.messages, t.history) for t in tickets] == [
        ("7", (), gorgias_export.CUSTOM_NO_ROWS)
    ]


def test_mixed_standard_and_custom_files_meet_on_one_ticket() -> None:
    files = {"view.csv": fixture("view.csv"), **custom_zip()}
    c = export_connector(files)
    tickets = by_id(collected(lambda: walk(c, "tickets"))[0])
    t = tickets["100"]
    assert [m.external_id for m in t.messages] == ["1", "3", "5"]
    assert t.subject == "Where is my order"  # the view export wins where both have it
    assert t.fields["First response time"] == "01:00:00"  # what only the custom one has
    assert set(tickets) >= {"100", "104", "500", "501"}


# Tickets (§24.3)


def test_a_custom_ticket_keeps_every_documented_column() -> None:
    c = export_connector(custom_zip())
    t = by_id(collected(lambda: walk(c, "tickets"))[0])["500"]
    assert (t.subject, t.status, t.channel) == ("Return request", "closed", "chat")
    assert t.created_at == datetime(2025, 5, 1, 8, 0, tzinfo=UTC)
    assert t.resolved_at == datetime(2025, 5, 2, 9, 0, tzinfo=UTC)
    assert t.source_url == "https://acme.gorgias.com/app/ticket/500"
    assert t.tags == ["returns", "vip"]
    assert t.csat is not None and (t.csat.score, t.csat.rated_at) == (
        5, datetime(2025, 5, 2, 10, 0, tzinfo=UTC))  # fmt: skip
    assert t.fields == {"First response time": "00:02:00", "Resolution time": "25:00:00",
                        "Chat started on page": "https://shop.example.com/cart",
                        "order number": "B-7"}  # fmt: skip
    assert (t.assignee_email, t.assignee_name) == ("old.agent@acme.com", "Old Agent")  # by id
    assert t.requester.external_id == "9"  # the customer id: the API importer's contact key
    assert t.history == gorgias_export.CUSTOM_HISTORY


def test_optional_columns_may_all_be_missing() -> None:
    files = {"t.csv": csv_of(["Ticket ID", "Subject"], ["42", "Only a subject"])}
    c = export_connector(files, "acme")
    tickets, losses = collected(lambda: walk(c, "tickets"))
    [t] = tickets
    assert (t.external_id, t.subject, t.status, t.messages) == ("42", "Only a subject", "open",
                                                                 ())  # fmt: skip
    assert t.history == gorgias_export.HISTORY  # no messages file: metadata only
    assert losses["status_inferred"] == 1 and losses["date_missing"] == 1


def test_a_status_column_is_used_and_an_unknown_word_is_inferred() -> None:
    rows = csv_of(
        ["Ticket ID", "Subject", "Status", "Closed time"],
        ["1", "a", "closed", ""],
        ["2", "b", "weird", "2025-01-01"],
    )
    files = {"t.csv": rows}
    tickets, losses = collected(lambda: walk(export_connector(files, "acme"), "tickets"))
    assert [t.status for t in tickets] == ["closed", "closed"]
    assert losses["status_inferred"] == 1


# Messages (§24.4 to 24.6)


def test_messages_are_typed_only_from_what_the_export_says() -> None:
    c = export_connector(custom_zip())
    tickets, losses = collected(lambda: walk(c, "tickets"))
    t = by_id(tickets)["500"]
    got = [(m.external_id, m.kind, m.author_email) for m in t.messages]
    assert got == [
        ("53", "customer", "cy@example.com"),
        ("50", "customer", "cy@example.com"),
        ("51", "agent", "old.agent@acme.com"),  # the agent list gives the email
        ("52", "agent", "old.agent@acme.com"),
        ("56", "note", "old.agent@acme.com"),  # said private: an internal note
    ]
    # 54: an agent's message with no visibility; 55: no author. Neither is ever written.
    assert losses["message_visibility_unknown"] == 1
    assert losses["message_direction_unknown"] == 1
    noted = {f.external_id: f.error for f in c.failures.take()}
    assert "who wrote them" in noted["500"] and "internal note" in noted["500"]


def test_order_is_by_time_and_a_message_without_one_follows_its_predecessor() -> None:
    c = export_connector(custom_zip())
    tickets, losses = collected(lambda: walk(c, "tickets"))
    t = by_id(tickets)["500"]
    times = [m.created_at for m in t.messages]
    assert times == sorted(times)
    assert t.messages[0].external_id == "53"  # listed last but written first
    after, untimed = t.messages[2], t.messages[3]
    assert (after.external_id, untimed.external_id) == ("51", "52")
    assert untimed.created_at > after.created_at
    assert (untimed.created_at - after.created_at).total_seconds() < 1  # placed, not made up
    assert losses["message_time_missing"] == 1


def test_real_message_ids_are_the_api_importer_s_ids() -> None:
    c = export_connector(custom_zip())
    t = by_id(collected(lambda: walk(c, "tickets"))[0])["100"]
    assert [(m.external_id, m.kind) for m in t.messages] == [
        ("1", "customer"), ("3", "note"), ("5", "agent")]  # fmt: skip


def test_a_ticket_without_message_ids_gets_stable_synthetic_ids() -> None:
    first = by_id(collected(lambda: walk(export_connector(custom_zip()), "tickets"))[0])["501"]
    again = by_id(collected(lambda: walk(export_connector(custom_zip("renamed/")),
                                         "tickets"))[0])["501"]  # fmt: skip
    ids = [m.external_id for m in first.messages]
    assert ids == [m.external_id for m in again.messages]
    assert all(str(i).startswith(parse.SYNTHETIC_PREFIX) for i in ids)
    assert parse.identity_space(ids) == "synthetic"
    assert [m.kind for m in first.messages] == ["customer", "agent"]


def test_messages_without_an_id_next_to_ones_with_one_are_left_out() -> None:
    files = {"m.csv": csv_of(
        ["Ticket ID", "Message ID", "Body", "Sender type", "Public", "Message created time"],
        ["7", "70", "With id", "customer", "true", "2025-01-01T10:00:00+00:00"],
        ["7", "", "Without", "customer", "true", "2025-01-01T11:00:00+00:00"])}  # fmt: skip
    tickets, losses = collected(lambda: walk(export_connector(files, "acme"), "tickets"))
    assert [m.external_id for m in tickets[0].messages] == ["70"]
    assert losses["message_without_id"] == 1


@pytest.mark.parametrize(
    ("row", "kind"),
    [
        ({"from_agent": "false"}, "customer"),
        ({"sender_type": "customer", "public": "false"}, None),  # contradicts itself
        ({"from_agent": "true", "public": "true"}, "agent"),
        ({"from_agent": "true", "visibility": "internal"}, "note"),
        ({"from_agent": "true", "internal": "yes"}, "note"),
        ({"from_agent": "true", "message_channel": "internal-note"}, "note"),
        ({"from_agent": "true"}, None),  # visibility not said: never public, never a note
        ({"sender_type": "bot", "public": "true"}, None),  # an unknown word is never guessed
        ({"sender_id": "6", "public": "true"}, "agent"),  # one of the export's agents
        ({"sender_email": "ann@example.com"}, "customer"),  # the ticket's customer
        ({"public": "true", "visibility": "internal"}, None),  # disagreeing answers
        ({"public": "false"}, "note"),  # said internal: only agents write those
        ({}, None),
    ],
)
def test_who_wrote_a_message_and_who_could_see_it(row: dict[str, str], kind: str | None) -> None:
    cols = gorgias_export.IDENT
    who = custom.direction(row, cols, {"6"}, {"agent@acme.com"}, "ann@example.com")
    assert custom.message_kind(who, custom.public(row, cols))[0] == kind


# Customers, agents, fields (§24.7 to 24.9)


def test_customers_keep_ids_notes_and_fields_and_one_without_email_is_kept() -> None:
    c = export_connector(custom_zip())
    people = by_id(walk(c, "contacts"))
    assert set(people) == {"1", "9", "12", "email:dee@example.com"}
    assert people["1"].notes == "Gorgias customer notes:\nPrefers email"
    assert people["1"].attributes == {"vip level": "gold"}  # a defined customer field
    assert people["9"].name == "Cy Doe"  # the duplicate row only filled gaps
    assert people["12"].email is None  # the framework gives it a placeholder address
    assert people["email:dee@example.com"].notes is None


def test_customer_columns_without_a_definition_go_to_the_note_never_dropped() -> None:
    files = {"c.csv": csv_of(["Customer ID", "Email", "Name", "Notes", "Shoe size"],
                             ["1", "a@example.com", "A", "", "42"])}  # fmt: skip
    [person] = walk(export_connector(files, "acme"), "contacts")
    assert person.attributes == {}
    assert person.notes == "Gorgias customer fields:\nshoe size: 42"


def test_the_field_list_feeds_the_field_plan_and_a_conflict_keeps_the_first() -> None:
    c = export_connector(custom_zip())
    defs = c.read_definitions()
    assert [(d.entity, d.key, d.kind) for d in defs] == [
        ("ticket", "Order number", "text"), ("contact", "VIP level", "dropdown")]  # fmt: skip
    assert defs[1].choices == (("gold", "gold"), ("silver", "silver"), ("bronze", "bronze"))


def test_agents_are_historical_only() -> None:
    c = export_connector(custom_zip())
    assert c.agents.by_id["6"] == ("old.agent@acme.com", "Old Agent")
    t = by_id(collected(lambda: walk(c, "tickets"))[0])["500"]
    assert t.assignee_email == "old.agent@acme.com"  # matched to a member or kept historical
    assert not hasattr(c, "members")  # nothing here can make a CeDesk member


# Help Center, macros, attachments (§24.10 to 24.14)


def test_articles_are_drafts_with_their_seo_text() -> None:
    [a] = walk(export_connector(custom_zip()), "articles")
    assert (a.external_id, a.title, a.published) == ("900", "How returns work", False)
    assert a.body == "Send it back within **30 days**."
    assert (a.meta_title, a.meta_description) == ("Returns policy", "How to return an order")
    assert a.category is not None and a.category.name == "Orders"


def test_custom_export_macros_use_the_gorgias_macro_id() -> None:
    replies = walk(export_connector(custom_zip()), "replies")
    assert [(r.external_id, r.shortcut) for r in replies] == [
        ("7", "refund-policy"), ("20", "return-label")]  # fmt: skip


def test_attachments_come_only_from_the_upload_and_links_are_kept_not_fetched() -> None:
    c = export_connector(custom_zip())
    t = by_id(collected(lambda: walk(c, "tickets"))[0])["500"]
    files = {m.external_id: [a.url for a in m.attachments] for m in t.messages}
    assert files["50"] == [f"{MEMBER_URL}0/custom/files/500/photo.png"]  # by its file name
    assert files["52"] == ["https://uploads.gorgias.io/abc123/receipt.pdf"]
    assert files["51"] == []  # missing.txt: neither in the upload nor a link (noted)
    data = asyncio_run(c.fetch(t.messages[1].attachments[0], 1_000_000))
    assert data is not None and data.startswith(b"\x89PNG")
    with pytest.raises(rules.FileUnusable) as gone:
        asyncio_run(c.fetch(t.messages[3].attachments[0], 1_000_000))
    assert gone.value.key == "file_link_not_fetched"  # no host is ever contacted


def asyncio_run(coro: Any) -> Any:
    import asyncio

    return asyncio.run(coro)


def test_an_attachment_name_found_twice_is_never_guessed() -> None:
    members = {**custom_files(), "custom/files/other/photo.png": b"\x89PNG other"}
    c = export_connector({"gorgias-custom.zip": zipped(members)})
    t = by_id(collected(lambda: walk(c, "tickets"))[0])["500"]
    assert [a.url for a in t.messages[1].attachments] == []


# Account (§24.18)


def test_the_account_comes_from_ticket_links_or_must_be_given() -> None:
    _, v = checked({"c.csv": (CUSTOM / "customers.csv").read_bytes()})
    assert v.problems and "can't tell which Gorgias account" in v.problems[0].reason
    _, v = checked({"c.csv": (CUSTOM / "customers.csv").read_bytes()}, "acme")
    assert not v.problems and v.report["account"] == "acme"
    _, v = checked(custom_zip(), "other")
    assert v.problems and "not other" in v.problems[0].reason


# Paging, resume, scale (§24.19)


def test_paging_resumes_from_any_cursor_with_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    c = export_connector(custom_zip())
    whole = collected(lambda: walk(c, "tickets"))[0]
    again = export_connector(custom_zip())
    cursor: Any = None
    parts: list[Any] = []
    while True:
        page = collected(lambda c=cursor: again.read_page("tickets", c))[0]
        parts += page.items
        again.close()  # a new slice: nothing kept in memory between pages
        if page.cursor is None:
            break
        cursor = page.cursor
    assert [(t.external_id, [m.external_id for m in t.messages]) for t in parts] == [
        (t.external_id, [m.external_id for m in t.messages]) for t in whole]  # fmt: skip


def _many_messages(tickets: int, per: int) -> bytes:
    lines = ["Ticket ID,Message ID,Message body text,Message created time,Sender type,Public"]
    n = 0
    for t in range(tickets):
        for k in range(per):
            n += 1
            lines.append(f"{t},{n},Message {n} of ticket {t},2025-01-01T{k % 24:02d}:00:00Z,"
                         f"{'customer' if k % 2 else 'agent'},true")  # fmt: skip
    return ("\r\n".join(lines) + "\r\n").encode()


def test_a_large_messages_export_is_read_with_bounded_memory() -> None:
    data = _many_messages(2_000, 20)  # 40,000 messages
    files = {"m.csv": data}
    tracemalloc.start()
    try:
        _, v = checked(files, "acme")
        c = export_connector(files, "acme")
        count = 0
        cursor: Any = None
        while True:
            page = collected(lambda at=cursor: c.read_page("tickets", at))[0]
            count += sum(len(t.messages) for t in page.items)
            if page.cursor is None:
                break
            cursor = page.cursor
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert v.report["messages_imported"] == 40_000 and count == 40_000
    assert peak < 60 * 1024 * 1024, peak  # the export is on disk (SQLite), not in memory


@pytest.mark.skipif(not os.environ.get("CEDESK_SLOW_TESTS"), reason="CEDESK_SLOW_TESTS=1")
def test_a_million_message_export() -> None:
    files = {"m.csv": _many_messages(50_000, 20)}
    started = time.monotonic()
    _, v = checked(files, "acme")
    assert v.report["messages_imported"] == 1_000_000
    assert time.monotonic() - started < 900
