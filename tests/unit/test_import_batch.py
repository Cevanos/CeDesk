"""Small import fixes, one test each: what a source says must come over as it means it."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.service.imports import framework, gorgias_parse, http
from cedesk.helpdesk.service.imports.csv_source import BadFile, CsvConnector
from cedesk.helpdesk.service.imports.freshdesk import FreshdeskConnector

HEADER = (
    "ticket_id,subject,requester_email,requester_name,message_from,message_body,message_created_at"
)
AT = datetime(2025, 3, 1, 10, 0, tzinfo=UTC)


def read(*rows: str, header: str = HEADER) -> CsvConnector:
    dated = [f"{row},2025-03-01T10:00:00Z" for row in rows]
    return CsvConnector(("\n".join([header, *dated]) + "\n").encode())


def tickets(c: CsvConnector) -> list[Any]:
    return list(asyncio.run(c.page("tickets", None)).items)


def test_a_quote_never_closed_is_refused_with_its_line() -> None:
    with pytest.raises(BadFile, match="line 3"):
        read("T1,A,a@x.org,A,customer,ok", 'T2,B,b@x.org,B,customer,"oops', "T3,C,,,customer,gone")


def test_quoted_newlines_and_stray_quotes_are_still_read() -> None:
    c = read('T1,A,a@x.org,A,customer,"two\nlines"', 'T2,B,b@x.org,B,customer,5" pipe')
    assert [t.messages[0].body for t in tickets(c)] == ["two\nlines", '5" pipe']


def test_nul_characters_are_removed() -> None:
    [t] = tickets(read("T1,A\x00B,a@x.org,A,customer,hi\x00 there"))
    assert (t.subject, t.messages[0].body) == ("AB", "hi there")
    assert rules.body("a\x00b") == "ab" and rules.subject("a\x00b") == "ab"


def test_a_column_twice_is_refused_by_name() -> None:
    with pytest.raises(BadFile, match="requester_email"):
        read("T1,A,a@x.org,A,customer,hi,b@x.org", header="Requester Email," + HEADER)


def test_placeholders_for_an_email_do_not_merge_customers() -> None:
    a, b = tickets(read("T1,A,N/A,,customer,hi", "T2,B,N/A,,customer,yo"))
    assert a.requester.external_id != b.requester.external_id
    assert (a.requester.name, a.requester.email) == ("Unknown customer", None)


def test_another_identifier_still_names_and_joins_a_customer() -> None:
    a, b = tickets(read("T1,A,+91 98765,,customer,hi", "T2,B,+91 98765,,customer,yo"))
    assert a.requester.external_id == b.requester.external_id
    assert a.requester.name == "+91 98765"


def test_two_fields_mapped_to_one_are_counted() -> None:
    losses = rules.Losses()
    with rules.collecting(losses):
        out = rules.map_fields({"a": "1", "b": "2"}, {"a": "x", "b": "x"})
    assert out == {"x": "1"} and losses.counts["field_collision"] == 1


def test_a_link_that_is_not_an_address_is_not_downloaded() -> None:
    async def allow(host: str) -> None:
        return None

    c = http.SourceHttp(
        "https://acme.zendesk.com",
        headers={},
        guard=allow,
        transport=httpx.MockTransport(lambda r: httpx.Response(200)),
    )
    for url in ("https://[half", "https://x.org:99999/f", "https://x.org/\x01"):
        assert asyncio.run(c.download(url, 100)) is None


def test_a_gorgias_link_that_is_not_an_address_stays_a_link() -> None:
    class Broken:
        async def fetch(self, attachment: rules.Attachment, limit: int) -> bytes | None:
            raise ValueError("Invalid IPv6 URL")

    att = rules.Attachment(name="a", url="https://[half")
    assert asyncio.run(framework._fetch(Broken(), att)) == (None, "file_unreachable")


def test_a_restricted_freshdesk_folder_gives_drafts() -> None:
    row = {"id": 1, "status": 2, "title": "T", "description_text": "b"}
    assert FreshdeskConnector._article(row, "9", "F", 1).published
    assert not FreshdeskConnector._article(row, "9", "F", 2).published


def gorgias(**row: Any) -> Any:
    base = {"id": 1, "created_datetime": AT.isoformat(), "from_agent": True, "public": True}
    return gorgias_parse.message(rules.RecordFailures(), "1", {**base, **row}, [], AT)


def test_a_gorgias_reply_that_failed_to_send_is_a_note() -> None:
    assert gorgias(body_text="hi", failed_datetime=AT.isoformat()).kind == "note"
    assert gorgias(body_text="hi").kind == "agent"


def test_gorgias_quoted_text_is_dropped_but_a_forward_keeps_it() -> None:
    quoted = {"body_text": "Yes\n> old thread", "stripped_text": "Yes"}
    assert gorgias(**quoted).body == "Yes"
    assert gorgias(**quoted, subject="Fwd: order").body == "Yes\n> old thread"
    assert gorgias(body_text="Only", stripped_text="").body == "Only"


def test_an_unclosed_quote_past_the_csv_modules_default_limit_is_refused_not_a_crash() -> None:
    with pytest.raises(BadFile, match="never closed"):
        read('T1,A,a@x.org,A,customer,"' + "x" * 140_000)


def test_nul_is_removed_from_every_text_of_a_record() -> None:
    contact = rules.Contact(external_id="c1", email="a@x.org", name="A\x00nn")
    ticket = rules.Ticket(
        external_id="t1", subject="S", status="open", requester=contact, created_at=AT,
        tags=["a\x00b"], fields={"k\x00": "v\x00"}, csat=rules.Csat(5, "o\x00k"),
    )  # fmt: skip
    [clean] = rules.without_nul([ticket])
    assert (clean.requester.name, clean.tags, clean.fields) == ("Ann", ["ab"], {"k": "v"})
    assert clean.csat.comment == "ok" and clean.created_at == AT


def test_a_freshdesk_cursor_saved_without_visibility_is_read_again() -> None:
    class Old(FreshdeskConnector):
        def __init__(self) -> None:
            pass

        async def _article_folders(self) -> list[tuple[str, str, int]]:
            return [("1", "A", 1), ("2", "B", 2)]

    cursor = {"folders": [["1", "A"], ["2", "B"], ["3", "gone"]], "i": 1, "p": 4}
    got = asyncio.run(Old()._with_visibility(cursor))
    assert got == {"folders": [["1", "A", 1], ["2", "B", 2], ["3", "gone", 0]], "i": 1, "p": 4}
