"""Reading uploaded export files a record at a time (import plan Phase 1).

`PartReader` over stored parts (reads across part boundaries, seeks, keeps one part, checks
each part's SHA-256); ZIP files read in place (stored and deflated members; zip bombs by
ratio with an honest header and with a lying one; the member count limit; damaged data);
NDJSON (offsets and resume at every record; a record split across parts; a truncated last
line; non-UTF-8; depth); JSON arrays (streamed and resumed); CSV (BOM, quoted newlines,
resume); XML (DOCTYPE and entities refused; records streamed and resumed).
"""

import hashlib
import io
import json
import struct
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from cedesk.helpdesk.domain.import_files import MIB, BadExport, Limits
from cedesk.helpdesk.service.imports import export_reader as r
from cedesk.helpdesk.service.imports.file_source import OpenedSet

L = Limits(part_bytes=1024)


def parts_of(data: bytes, size: int) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)] or [b""]


def part_reader(data: bytes, size: int, fetched: list[int] | None = None,
                check: Callable[[int, bytes], None] | None = None) -> r.PartReader:  # fmt: skip
    parts = parts_of(data, size)

    def fetch(n: int) -> bytes:
        if fetched is not None:
            fetched.append(n)
        return parts[n]

    return r.PartReader(fetch, size=len(data), part_size=size, name="f.bin", check=check)


# PartReader


def test_part_reader_reads_across_part_boundaries_and_seeks() -> None:
    data = bytes(range(256)) * 40  # 10240 bytes, 10 parts of 1024 (+ 0)
    raw = part_reader(data, 1000)
    stream = r.buffered(raw)
    assert stream.read() == data
    stream.seek(995)
    assert stream.read(10) == data[995:1005]
    assert stream.tell() == 1005
    stream.seek(-5, io.SEEK_END)
    assert stream.read() == data[-5:]
    stream.seek(0)
    assert stream.read(1) == data[:1]
    assert stream.seekable() and stream.readable()


def test_part_reader_keeps_one_part_in_memory() -> None:
    data = b"x" * 5000
    fetched: list[int] = []
    raw = part_reader(data, 1000, fetched)
    for pos in (10, 20, 999, 1000, 1500, 10):
        raw.seek(pos)
        raw.read(1)
    assert fetched == [0, 1, 0]  # part 0 again only after part 1 replaced it


def test_part_reader_refuses_a_part_of_the_wrong_length_or_bytes() -> None:
    data = b"y" * 3000
    short = r.PartReader(lambda n: b"y" * 10, size=3000, part_size=1000, name="f")
    with pytest.raises(BadExport, match="missing or damaged"):
        short.read(5)

    checked: list[int] = []

    def check(n: int, got: bytes) -> None:
        checked.append(n)
        if got != b"y" * 1000:
            raise AssertionError("not reached")

    stream = part_reader(data, 1000, check=check)
    assert stream.read(5) == b"yyyyy"
    stream.seek(2500)
    stream.read(1)
    assert checked == [0, 2]  # each part checked when it is fetched


def test_opened_set_checks_each_part_against_its_received_sha256() -> None:
    data = b'{"a": 1}\n' * 300
    parts = parts_of(data, 1024)
    store = {f"p/0/{n}": p for n, p in enumerate(parts)}
    received = {str(n): hashlib.sha256(p).hexdigest() for n, p in enumerate(parts)}
    files = [{"name": "a.ndjson", "size": len(data), "parts": len(parts), "part_size": 1024,
              "received": received}]  # fmt: skip
    opened = OpenedSet(store.__getitem__, prefix="p", files=files, limits=L)
    assert opened.open(0).read() == data
    assert opened.sha256(0) == hashlib.sha256(data).hexdigest()
    store["p/0/1"] = b"z" * len(parts[1])  # changed in storage after it was received
    with pytest.raises(BadExport, match="changed since it was uploaded"):
        opened.open(0).read()


# ZIP


def zip_bytes(members: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


def open_zip(data: bytes, limits: Limits = L) -> tuple[zipfile.ZipFile, list[Any]]:
    return r.open_zip(r.buffered(part_reader(data, 700)), limits, file="export.zip")


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_zip_members_are_read_in_place(method: int) -> None:
    body = b'{"id": 1}\n{"id": 2}\n' * 200
    zf, members = open_zip(zip_bytes({"t/tickets.ndjson": body, "dir/": b""}, method))
    assert [m.name for m in members] == ["t/tickets.ndjson"]  # folders left out
    with r.open_member(zf, members[0], L, file="export.zip") as stream:
        assert stream.read() == body


def test_not_a_zip_is_refused() -> None:
    with pytest.raises(BadExport, match="not a ZIP file"):
        open_zip(b"hello, not a zip" * 100)


@pytest.mark.parametrize(
    ("name", "reason"),
    [("../evil", "leaves its folder"), ("/abs", "absolute"), ("C:/x", "absolute"),
     ("inner.zip", "itself a ZIP")],
)  # fmt: skip
def test_dangerous_members_refuse_the_whole_file(name: str, reason: str) -> None:
    with pytest.raises(BadExport, match=reason):
        open_zip(zip_bytes({"ok.ndjson": b"{}\n", name: b"x"}))


def test_symlinks_and_encrypted_members_are_refused() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        link = zipfile.ZipInfo("link")
        link.external_attr = (0o120777) << 16
        zf.writestr(link, "/etc/passwd")
    with pytest.raises(BadExport, match="symbolic link"):
        open_zip(out.getvalue())
    data = bytearray(zip_bytes({"secret": b"x"}))
    # Set the "encrypted" flag in the central directory entry (offset 8 in its header).
    at = data.rfind(b"PK\x01\x02")
    flags = struct.unpack_from("<H", data, at + 8)[0] | 0x1
    struct.pack_into("<H", data, at + 8, flags)
    with pytest.raises(BadExport, match="encrypted"):
        open_zip(bytes(data))


def test_a_zip_bomb_with_an_honest_header_is_refused_from_the_central_directory() -> None:
    bomb = zip_bytes({"bomb.ndjson": b"\0" * (300 * MIB // 100)})  # 3 MiB of zeros, ratio ~1000
    with pytest.raises(BadExport, match="ZIP bomb"):
        open_zip(bomb)


def test_a_zip_bomb_with_a_lying_header_is_caught_while_inflating() -> None:
    payload = b"\0" * (3 * MIB)
    data = bytearray(zip_bytes({"bomb.ndjson": payload}))
    # Claim 1 KiB uncompressed in both headers: the ratio check passes, inflating must not.
    local = data.find(b"PK\x03\x04")
    struct.pack_into("<I", data, local + 22, 1024)
    central = data.rfind(b"PK\x01\x02")
    struct.pack_into("<I", data, central + 24, 1024)
    zf, members = open_zip(bytes(data))
    assert members[0].file_size == 1024
    with pytest.raises(BadExport), r.open_member(zf, members[0], L, file="export.zip") as s:
        while s.read(MIB):
            pass


def test_too_many_members_are_refused() -> None:
    data = zip_bytes({f"f{i}": b"x" for i in range(5)})
    with pytest.raises(BadExport, match="more than 3 members"):
        open_zip(data, Limits(part_bytes=1024, zip_max_members=3))


def test_a_damaged_member_is_refused_with_its_name() -> None:
    data = bytearray(zip_bytes({"t.ndjson": b"abc" * 1000}, zipfile.ZIP_STORED))
    at = data.find(b"abcabc")
    data[at + 10] = ord("Z")  # stored bytes changed: the CRC no longer matches
    zf, members = open_zip(bytes(data))
    with pytest.raises(BadExport, match="damaged") as caught:
        r.open_member(zf, members[0], L, file="export.zip").read()
    assert caught.value.problem.member == "t.ndjson"


# NDJSON


ROWS = [{"id": i, "text": "é" * (i % 7), "nested": {"a": [i]}} for i in range(40)]
NDJSON = b"".join(json.dumps(x, ensure_ascii=False).encode() + b"\n" for x in ROWS)


def test_ndjson_yields_records_with_their_offsets() -> None:
    got = list(r.ndjson(io.BytesIO(NDJSON), L, file="t.ndjson"))
    assert [x.value for x in got] == ROWS
    assert got[-1].next_offset == len(NDJSON)
    assert [x.line for x in got] == list(range(1, 41))


def test_ndjson_resumes_at_every_record_offset() -> None:
    got = list(r.ndjson(io.BytesIO(NDJSON), L, file="t.ndjson"))
    for k, rec in enumerate(got):
        rest = list(r.ndjson(io.BytesIO(NDJSON), L, file="t.ndjson", offset=rec.next_offset,
                             line=rec.line or 0))  # fmt: skip
        assert [x.value for x in rest] == ROWS[k + 1 :]


@pytest.mark.parametrize("part", [7, 13, 64, 1000])
def test_a_record_split_across_parts_is_read_whole(part: int) -> None:
    stream = r.buffered(part_reader(NDJSON, part))
    assert [x.value for x in r.ndjson(stream, L, file="t.ndjson")] == ROWS
    got = list(r.ndjson(r.buffered(part_reader(NDJSON, part)), L, file="t"))
    mid = got[17].next_offset
    stream = r.buffered(part_reader(NDJSON, part))
    assert [x.value for x in r.ndjson(stream, L, file="t", offset=mid)] == ROWS[18:]


def test_ndjson_inside_a_deflated_member_resumes_by_inflating_again() -> None:
    zf, members = open_zip(zip_bytes({"t.ndjson": NDJSON}))
    first = list(r.ndjson(r.open_member(zf, members[0], L, file="z"), L, file="z"))
    again = r.open_member(zf, members[0], L, file="z")
    assert not again.seekable()
    rest = list(r.ndjson(again, L, file="z", offset=first[9].next_offset))
    assert [x.value for x in rest] == ROWS[10:]


def test_ndjson_blank_lines_bom_and_a_last_line_without_newline() -> None:
    data = r.BOM + b'{"a": 1}\n\n  \n{"a": 2}'
    assert [x.value for x in r.ndjson(io.BytesIO(data), L, file="t")] == [{"a": 1}, {"a": 2}]


def test_a_truncated_last_line_is_a_problem_with_its_line() -> None:
    with pytest.raises(BadExport, match="cut off") as caught:
        list(r.ndjson(io.BytesIO(b'{"a": 1}\n{"a": 2, "b"'), L, file="t.ndjson"))
    assert caught.value.problem.line == 2 and caught.value.problem.file == "t.ndjson"
    with pytest.raises(BadExport, match="not valid JSON"):
        list(r.ndjson(io.BytesIO(b'{"a": 1}\n{oops}\n{"a": 3}\n'), L, file="t"))


def test_non_utf8_records_too_large_and_too_deep_are_refused() -> None:
    with pytest.raises(BadExport, match="not UTF-8"):
        list(r.ndjson(io.BytesIO(b'{"a": "\xff"}\n'), L, file="t"))
    small = Limits(part_bytes=1024, record_max_bytes=50)
    with pytest.raises(BadExport, match="larger than"):
        list(r.ndjson(io.BytesIO(b'{"a": "' + b"x" * 100 + b'"}\n'), small, file="t"))
    deep = b"[" * 201 + b"]" * 201 + b"\n"
    with pytest.raises(BadExport, match="deeper than 200"):
        list(r.ndjson(io.BytesIO(deep), L, file="t"))
    very_deep = b"[" * 50_000 + b"]" * 50_000 + b"\n"
    with pytest.raises(BadExport, match="deeper than 200"):
        list(r.ndjson(io.BytesIO(very_deep), Limits(record_max_bytes=MIB), file="t"))
    ok = b"[" * 200 + b"]" * 200 + b"\n"
    assert len(list(r.ndjson(io.BytesIO(ok), L, file="t"))) == 1


# JSON array

ARRAY = json.dumps(ROWS, ensure_ascii=False, indent=1).encode()


def test_json_array_streams_elements_and_resumes_after_each() -> None:
    got = list(r.json_array(r.buffered(part_reader(ARRAY, 37)), L, file="a.json"))
    assert [x.value for x in got] == ROWS
    assert [x.index for x in got] == list(range(1, 41))
    for k, rec in enumerate(got):
        rest = r.json_array(io.BytesIO(ARRAY), L, file="a.json", offset=rec.next_offset,
                            index=rec.index)  # fmt: skip
        assert [x.value for x in rest] == ROWS[k + 1 :]


def test_json_array_reads_with_small_reads_and_numbers_at_buffer_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(r, "BUFFER", 5)
    data = b'\xef\xbb\xbf [12345678901234567890, "\xc3\xa9\xc3\xa9", {"k": [1, 2]}, 3.5e10 ]'
    got = [x.value for x in r.json_array(io.BytesIO(data), L, file="a")]
    assert got == [12345678901234567890, "éé", {"k": [1, 2]}, 3.5e10]
    assert [x.value for x in r.json_array(io.BytesIO(b"[]"), L, file="a")] == []


def test_json_array_problems() -> None:
    with pytest.raises(BadExport, match="not a JSON array"):
        list(r.json_array(io.BytesIO(b'{"a": 1}'), L, file="a"))
    with pytest.raises(BadExport, match="cut off"):
        list(r.json_array(io.BytesIO(b'[{"a": 1}, {"a": 2'), L, file="a"))
    with pytest.raises(BadExport, match="cut off"):
        list(r.json_array(io.BytesIO(b'[{"a": 1}, '), L, file="a"))
    with pytest.raises(BadExport, match="separated by commas"):
        list(r.json_array(io.BytesIO(b'[{"a": 1} {"a": 2}]'), L, file="a"))
    with pytest.raises(BadExport, match="not UTF-8"):
        list(r.json_array(io.BytesIO(b'["\xff\xfe"]'), L, file="a"))
    small = Limits(part_bytes=1024, record_max_bytes=40)
    with pytest.raises(BadExport, match="larger than"):
        list(r.json_array(io.BytesIO(b'["' + b"x" * 100 + b'"]'), small, file="a"))
    with pytest.raises(BadExport, match="deeper than 200"):
        list(r.json_array(io.BytesIO(b"[" + b"[" * 201 + b"]" * 201 + b"]"), L, file="a"))


# CSV

CSV = (
    r.BOM
    + b"id,subject,body\r\n"
    + b'1,Hello,"line one\r\nline two"\r\n'
    + b"\r\n"
    + b'2,"Quoted, comma","caf\xc3\xa9"\n'
    + b"3,Last,no newline"
)


def test_csv_rows_with_bom_quoted_newlines_and_resume() -> None:
    got = list(r.csv_rows(io.BytesIO(CSV), L, file="t.csv"))
    assert [x.value for x in got] == [
        {"id": "1", "subject": "Hello", "body": "line one\r\nline two"},
        {"id": "2", "subject": "Quoted, comma", "body": "café"},
        {"id": "3", "subject": "Last", "body": "no newline"},
    ]
    assert got[0].header == ("id", "subject", "body")
    for k, rec in enumerate(got):
        rest = r.csv_rows(io.BytesIO(CSV), L, file="t.csv", offset=rec.next_offset,
                          header=rec.header)  # fmt: skip
        assert [x.value for x in rest] == [x.value for x in got[k + 1 :]]


def test_csv_problems() -> None:
    with pytest.raises(BadExport, match="empty"):
        list(r.csv_rows(io.BytesIO(b""), L, file="t.csv"))
    with pytest.raises(BadExport, match="not UTF-8") as caught:
        list(r.csv_rows(io.BytesIO(b"a,b\n1,\xff\n"), L, file="t.csv"))
    assert caught.value.problem.line == 2


# XML

XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n<tickets>'
    + b"".join(
        (
            f'<ticket id="{i}"><subject>S {i} &amp; more</subject><comments>'
            "<comment>a</comment><ticket>nested, not a record</ticket></comments>tail</ticket>"
        ).encode()
        for i in range(25)
    )
    + b"</tickets>"
)


def test_xml_records_stream_and_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r, "BUFFER", 64)
    got = list(r.xml_records(io.BytesIO(XML), "ticket", L, file="t.xml"))
    assert [x.value.get("id") for x in got] == [str(i) for i in range(25)]
    first = got[0].value
    assert first.find("subject").text == "S 0 & more"
    assert [c.tag for c in first.find("comments")] == ["comment", "ticket"]
    assert first.find("comments").tail == "tail"
    assert [x.index for x in got] == list(range(1, 26))
    rest = list(r.xml_records(io.BytesIO(XML), "ticket", L, file="t.xml", index=10))
    assert [x.value.get("id") for x in rest] == [str(i) for i in range(10, 25)]


@pytest.mark.parametrize(
    ("doc", "reason"),
    [
        (b'<!DOCTYPE t [<!ENTITY a "aaaa">]><t>&a;</t>', "DOCTYPE"),
        (b'<!DOCTYPE t SYSTEM "file:///etc/passwd"><t/>', "DOCTYPE"),
        (
            b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
            b'<!ENTITY lol2 "&lol;&lol;&lol;&lol;">]><lolz>&lol2;</lolz>',
            "DOCTYPE",
        ),
        (b"<t><ticket>unclosed</t>", "not valid XML"),
    ],
)
def test_xml_doctype_entities_and_bad_xml_are_refused(doc: bytes, reason: str) -> None:
    with pytest.raises(BadExport, match=reason):
        list(r.xml_records(io.BytesIO(doc), "ticket", L, file="t.xml"))


def test_xml_undeclared_entities_are_never_resolved() -> None:
    for doc in (b"<t><ticket>&ext;</ticket></t>", b'<t><ticket a="&x;"/></t>'):
        with pytest.raises(BadExport, match="not valid XML"):
            list(r.xml_records(io.BytesIO(doc), "ticket", L, file="t.xml"))
    ok = b"<t><ticket>&lt;&amp;&#233;</ticket></t>"  # the predefined ones are plain text
    assert [x.value.text for x in r.xml_records(io.BytesIO(ok), "ticket", L, file="t")] == ["<&é"]


def test_xml_records_too_large_or_too_deep_are_refused() -> None:
    small = Limits(part_bytes=1024, record_max_bytes=30)
    doc = b"<r><ticket>" + b"x" * 100 + b"</ticket></r>"
    with pytest.raises(BadExport, match="larger than"):
        list(r.xml_records(io.BytesIO(doc), "ticket", small, file="t.xml"))
    deep = b"<ticket>" + b"<a>" * 201 + b"</a>" * 201 + b"</ticket>"
    with pytest.raises(BadExport, match="deeper than 200"):
        list(r.xml_records(io.BytesIO(deep), "ticket", L, file="t.xml"))


def test_sha256_of_a_stream() -> None:
    data = b"abc" * 1_000_000
    assert r.sha256_of(io.BytesIO(data)) == hashlib.sha256(data).hexdigest()


def test_the_inflated_limit_is_for_all_zips_of_an_upload_together() -> None:
    """Review finding (1.F2): each ZIP alone fits, together they don't."""
    member = b"a" * 4000
    one = zip_bytes({"a.ndjson": member})
    limits = Limits(part_bytes=1024, zip_max_uncompressed=6000)
    store: dict[str, bytes] = {}
    files = []
    for i in range(2):
        parts = parts_of(one, 1024)
        store.update({f"p/{i}/{n}": p for n, p in enumerate(parts)})
        files.append({"name": f"z{i}.zip", "size": len(one), "parts": len(parts),
                      "part_size": 1024})  # fmt: skip
    opened = OpenedSet(store.__getitem__, prefix="p", files=files, limits=limits)
    opened.zip(0)  # 4000 of 6000
    with pytest.raises(BadExport, match="expand to more than"):
        opened.zip(1)  # 8000 together


def test_a_big_json_array_of_small_elements_is_read_in_linear_time() -> None:
    """Review finding (1.F2): each element decoded the rest of the 1 MiB buffer."""
    import time

    rows = [{"id": n, "subject": "é" * 20} for n in range(40_000)]  # ~2.4 MB, multi-byte
    data = json.dumps(rows).encode()
    started = time.monotonic()
    got = [rec.value for rec in r.json_array(io.BytesIO(data), L, file="t.json")]
    assert got == rows
    assert time.monotonic() - started < 5  # was minutes


def test_too_many_zip_members_are_refused_before_the_directory_is_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Final pre-push review: `zipfile` loads the whole central directory into memory."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for n in range(50):
            zf.writestr(f"m{n}.json", b"")
    data = out.getvalue()
    assert r.zip_directory(io.BytesIO(data)) == (50, pytest.approx(50 * 54, rel=0.2))

    def never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the directory was loaded")

    monkeypatch.setattr(r.zipfile, "ZipFile", never)
    with pytest.raises(BadExport, match="more than 10 members"):
        r.open_zip(io.BytesIO(data), Limits(part_bytes=1024, zip_max_members=10), file="x.zip")


def test_a_zip64_directory_is_read_from_its_zip64_end_record() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", allowZip64=True) as zf:
        for n in range(70_000):  # over 65535: the count is only in the ZIP64 record
            zf.writestr(f"{n}", b"")
    assert r.zip_directory(io.BytesIO(out.getvalue()))[0] == 70_000  # type: ignore[index]


def test_a_csv_field_longer_than_the_csv_modules_default_limit_is_read() -> None:
    body = "x" * 200_000  # the csv module's default limit is 131072 characters
    data = f"id,body\n1,{body}\n".encode()
    got = list(r.csv_rows(io.BytesIO(data), L, file="t.csv"))
    assert [len(x.value["body"]) for x in got] == [200_000]


def _end_record(entries: int, cd_size: int, cd_offset: int = 0) -> bytes:
    return b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, entries, entries, cd_size, cd_offset, 0)


@pytest.mark.parametrize(
    ("entries", "cd_size"), [(0xFFFF, 0xFFFFFFFF), (10, 0xFFFFFFFF)]
)  # fmt: skip
def test_zip64_markers_without_a_zip64_record_never_reach_zipfile(
    monkeypatch: pytest.MonkeyPatch, entries: int, cd_size: int
) -> None:
    """`zipfile` would read the classic numbers and try to load 4 GiB of directory."""
    data = b"\0" * 100 + _end_record(entries, cd_size)

    def never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the directory was loaded")

    monkeypatch.setattr(r.zipfile, "ZipFile", never)
    with pytest.raises(BadExport, match="list of members is too large"):
        r.open_zip(io.BytesIO(data), L, file="x.zip")


@pytest.mark.parametrize("locator_points_at", ["small", "large"])
def test_a_zip64_record_not_where_the_locator_points_is_refused(
    monkeypatch: pytest.MonkeyPatch, locator_points_at: str
) -> None:
    """Older Pythons read the ZIP64 record just before its locator, patched ones the one
    the locator points at. Two different records there are refused before `zipfile` sees
    them, whichever one is large."""
    small = b"PK\x06\x06" + struct.pack("<QHHIIQQQQ", 44, 45, 45, 0, 0, 1, 1, 46, 0)
    large = b"PK\x06\x06" + struct.pack("<QHHIIQQQQ", 44, 45, 45, 0, 0, 1, 10**7, 4 * 2**30, 0)
    first, second = (small, large) if locator_points_at == "small" else (large, small)
    locator = b"PK\x06\x07" + struct.pack("<IQI", 0, 0, 1)  # points at the first, at 0
    data = first + second + locator + _end_record(0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    assert r.zip_directory(io.BytesIO(data)) is None

    def never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the directory was loaded")

    monkeypatch.setattr(r.zipfile, "ZipFile", never)
    with pytest.raises(BadExport, match="not a ZIP file"):
        r.open_zip(io.BytesIO(data), L, file="x.zip")


def test_a_file_with_no_end_record_never_reaches_zipfile(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("zipfile was asked")

    monkeypatch.setattr(r.zipfile, "ZipFile", never)
    with pytest.raises(BadExport, match="not a ZIP file"):
        r.open_zip(io.BytesIO(b"just some bytes" * 10), L, file="x.zip")


def test_a_zip_with_a_comment_and_one_with_exactly_65535_members_open() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("a.json", b"{}")
        zf.comment = b"an end record with a comment is found by searching back"
    zf2, members = r.open_zip(io.BytesIO(out.getvalue()), L, file="x.zip")
    zf2.close()
    assert [m.name for m in members] == ["a.json"]

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for n in range(0xFFFF):  # written without ZIP64: the count is the classic 0xFFFF
            zf.writestr(f"{n}", b"")
    assert r.zip_directory(io.BytesIO(out.getvalue()))[0] == 0xFFFF  # type: ignore[index]
