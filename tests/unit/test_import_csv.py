"""The CSV importer (md M1-M8): one row per message grouped by ticket id, a bad header is
refused, a bad row is reported and left out, and the file is served in pages."""

import asyncio
import csv
from datetime import UTC, datetime

import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.service.imports.csv_source import BadFile, CsvConnector

HEADER = (
    "ticket_id,subject,requester_email,requester_name,status,priority,team,tags,"
    "message_from,message_body,message_created_at,author_name,author_email,"
    "csat_score,csat_comment,field.order_id,resolved_at,ticket_created_at"
)


def make(*rows: str, header: str = HEADER) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode()


def read(data: bytes) -> CsvConnector:
    return CsvConnector(data, filename="tickets.csv")


def test_rows_are_grouped_into_tickets_in_time_order() -> None:
    c = read(
        make(
            "T1,Refund,ann@example.org,Ann,solved,high,Billing,vip;refund,agent,"
            "Done,2025-03-01T11:00:00Z,Sam,sam@example.com,5,Thanks!,1042,"
            "2025-03-01T11:30:00Z,2025-03-01T10:00:00Z",
            "T1,,,,,,,,customer,Where is it?,2025-03-01T10:00:00Z,,,,,,,",
        )
    )
    assert c.bad_rows == []
    ticket = asyncio.run(c.page("tickets", None)).items[0]
    assert ticket.external_id == "T1" and ticket.subject == "Refund"
    assert [m.kind for m in ticket.messages] == ["customer", "agent"]  # oldest first
    assert ticket.status == "solved" and ticket.priority == "high"
    assert ticket.tags == ["vip", "refund"]
    assert ticket.fields == {"order_id": "1042"}
    assert ticket.csat is not None and ticket.csat.score == 5 and ticket.csat.comment == "Thanks!"
    assert ticket.created_at == datetime(2025, 3, 1, 10, 0, tzinfo=UTC)
    assert ticket.resolved_at == datetime(2025, 3, 1, 11, 30, tzinfo=UTC)
    assert ticket.requester.email == "ann@example.org" and ticket.requester.name == "Ann"
    assert ticket.messages[1].author_email == "sam@example.com"


def test_the_ticket_date_defaults_to_its_first_message_and_a_missing_date_zone_is_utc() -> None:
    c = read(make("T9,Hi,bo@example.org,,,,,,customer,Hello,2025-03-01 09:00:00,,,,,,,"))
    ticket = asyncio.run(c.page("tickets", None)).items[0]
    assert ticket.created_at == datetime(2025, 3, 1, 9, 0, tzinfo=UTC)
    assert ticket.requester.name == "bo"  # no name: the part before the @


def test_a_bad_header_is_refused_with_what_is_missing() -> None:
    with pytest.raises(BadFile, match="message_body"):
        read(b"ticket_id,subject,requester_email,message_from,message_created_at\n")
    with pytest.raises(BadFile, match="UTF-8"):
        read(b"\xff\xfe\x00")


def test_a_bad_row_is_reported_with_its_line_and_never_stops_the_rest() -> None:
    c = read(
        make(
            ",No id,a@example.org,,,,,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,",
            "T1,Ok,a@example.org,,,,,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,",
            "T2,No body,a@example.org,,,,,,customer,,2025-03-01T10:00:00Z,,,,,,,",
            "T3,Bad date,a@example.org,,,,,,customer,Hi,yesterday,,,,,,,",
            "T4,Bad from,a@example.org,,,,,,robot,Hi,2025-03-01T10:00:00Z,,,,,,,",
            "T5,Bad csat,a@example.org,,,,,,customer,Hi,2025-03-01T10:00:00Z,,,9,,,,",
        )
    )
    assert [b.line for b in c.bad_rows] == [2, 4, 5, 6, 7]
    assert asyncio.run(c.discover()).tickets == 1  # only T1 survived
    assert "5 rows" in c.warnings()[0] and "line 2: no ticket_id" in c.warnings()[0]


def test_a_ticket_with_no_requester_email_is_reported_not_imported() -> None:
    c = read(make("T1,Hi,,,,,,,customer,Hello,2025-03-01T10:00:00Z,,,,,,,"))
    assert asyncio.run(c.discover()).tickets == 0
    assert "no requester_email" in c.warnings()[0]


def test_groups_come_from_the_team_column() -> None:
    c = read(
        make(
            "T1,A,a@example.org,,,,Billing,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,",
            "T2,B,b@example.org,,,,Billing,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,",
            "T3,C,c@example.org,,,,Shipping,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,",
        )
    )
    groups = asyncio.run(c.groups())
    assert [g.name for g in groups] == ["Billing", "Shipping"]
    assert asyncio.run(c.discover()).groups == 2
    tickets = asyncio.run(c.page("tickets", None)).items
    assert tickets[0].group_id == "Billing" and tickets[2].group_id == "Shipping"


def test_contacts_are_the_distinct_requesters() -> None:
    c = read(
        make(
            "T1,A,Ann@Example.org,Ann,,,,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,",
            "T2,B,ann@example.org,Ann,,,,,customer,Hi,2025-03-02T10:00:00Z,,,,,,,",
        )
    )
    contacts = asyncio.run(c.page("contacts", None)).items
    assert [x.email for x in contacts] == ["ann@example.org"]
    assert asyncio.run(c.discover()).contacts == 1


def test_a_csv_has_no_articles_or_saved_replies() -> None:
    c = read(make("T1,A,a@example.org,,,,,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,"))
    for kind in ("articles", "replies"):
        page = asyncio.run(c.page(kind, None))
        assert page.items == [] and page.cursor is None


def test_pages_follow_the_cursor_to_the_end() -> None:
    rows = [
        f"T{i},S{i},u{i}@example.org,,,,,,customer,Hi,2025-03-01T10:00:00Z,,,,,,,"
        for i in range(rules.PAGE_MAX + 30)
    ]
    c = read(make(*rows))
    first = asyncio.run(c.page("tickets", None))
    assert len(first.items) == rules.PAGE_MAX and first.cursor == {"offset": rules.PAGE_MAX}
    second = asyncio.run(c.page("tickets", first.cursor))
    assert len(second.items) == 30 and second.cursor is None
    seen = {t.external_id for t in first.items} | {t.external_id for t in second.items}
    assert len(seen) == rules.PAGE_MAX + 30


def test_a_byte_order_mark_and_header_case_are_forgiven() -> None:
    header = "﻿Ticket ID,Subject,Requester Email,Message From,Message Body,Message Created At"
    data = (header + "\nT1,Hi,a@example.org,customer,Hello,2025-03-01T10:00:00Z\n").encode()
    assert asyncio.run(read(data).discover()).tickets == 1


def test_status_words_the_map_does_not_know_are_offered_for_mapping() -> None:
    c = read(
        make(
            "T1,A,ann@example.org,,completed,,,,customer,x,2025-03-01T10:00:00Z,,,,,,,",
            "T2,B,ann@example.org,,Completed,,,,customer,x,2025-03-01T10:00:00Z,,,,,,,",
            "T3,C,ann@example.org,,Solved,,,,customer,x,2025-03-01T10:00:00Z,,,,,,,",
            "T4,D,ann@example.org,,,,,,customer,x,2025-03-01T10:00:00Z,,,,,,,",
        )
    )
    found = asyncio.run(c.custom_statuses())
    assert [s.code for s in found] == ["completed"]
    assert rules.unmapped_statuses(found, {"completed": "resolved"}) == []


def test_a_message_longer_than_the_csv_modules_default_field_limit_is_read() -> None:
    body = "x" * 200_000  # the csv module's default limit is 131072 characters
    c = read(make(f"T1,Hi,a@example.org,,,,,,customer,{body},2025-03-01T10:00:00Z,,,,,,,"))
    ticket = asyncio.run(c.page("tickets", None)).items[0]
    assert len(ticket.messages[0].body) == 200_000


def test_a_file_the_csv_module_cannot_read_is_refused_with_its_line() -> None:
    before = csv.field_size_limit(20)  # process-wide: put back below
    row = "T1,A subject longer than twenty,a@example.org,,,,,,customer,x,2025-03-01T09:00:00Z"
    try:
        with pytest.raises(BadFile, match="line 2 is too long"):
            read(make(row))
    finally:
        csv.field_size_limit(before)


def test_lone_carriage_returns_end_lines() -> None:
    header = "ticket_id,subject,requester_email,message_from,message_body,message_created_at"
    rows = ["T1,Hi,a@example.org,customer,Hello,2025-03-01T10:00:00Z",
            'T2,Hi,b@example.org,customer,"two\rlines",2025-03-01T10:00:00Z']  # fmt: skip
    c = read("\r".join([header, *rows]).encode())
    tickets = asyncio.run(c.page("tickets", None)).items
    assert [t.external_id for t in tickets] == ["T1", "T2"] and c.bad_rows == []
    assert tickets[1].messages[0].body.replace("\r\n", "\n").replace("\r", "\n") == "two\nlines"


def test_a_header_that_names_a_column_twice_is_refused() -> None:
    header = "ticket_id,subject,requester_email,message_from,message_body,message_created_at"
    with pytest.raises(BadFile, match="same header: subject"):
        read(
            make("T1,A,a@example.org,customer,x,2025-03-01T10:00:00Z,B", header=header + ",Subject")
        )


def test_times_without_an_offset_are_read_as_utc_and_warned_about() -> None:
    c = read(
        make(
            "T1,A,a@example.org,,,,,,customer,x,2025-03-01 09:00:00,,,,,,2025-03-02 10:00:00,",
            "T2,B,b@example.org,,,,,,customer,x,2025-03-01T09:00:00+02:00,,,,,,,",
        )
    )
    assert [w for w in c.warnings() if "UTC" in w] == [
        "2 dates have no timezone and were read as UTC. If they are local times, add the offset "
        "(2025-03-01T10:15:00+02:00) and upload the file again."
    ]
    clean = read(make("T1,A,a@example.org,,,,,,customer,x,2025-03-01T09:00:00Z,,,,,,,"))
    assert clean.warnings() == []
