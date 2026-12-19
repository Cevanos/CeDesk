"""Reading uploaded export files a record at a time (import plan Phase 1).

An upload is stored as parts of at most 8 MiB (`imports/{ws}/{connection}/parts/{file}/{n}`).
Nothing here ever holds a whole file, or writes one to disk:

- `PartReader`: a read-only, seekable file over one file's stored parts; one part in memory
  at a time (fetched when the position enters it, checked against the SHA-256 recorded when
  it was received).
- `open_zip` / `open_member`: a ZIP file read in place. Every member is checked from the
  central directory before anything is inflated (`domain.import_files.check_zip_entry`), and
  the bytes a member inflates to are counted while it is read, so a header that lies is
  caught too.
- `ndjson`, `json_array`, `csv_rows`, `xml_records`: one record at a time from a stream, each
  with where to start again (`Record.next_offset`, in bytes from the start of the file or
  member; for XML, the count of records). A run saves that in its cursor; a resume skips to
  it (a seek in a plain file; inside a deflated member, inflating again from the member's
  start: CPU only, nothing lost).

The functions are blocking (zipfile and the parsers are): a connector calls them in a thread
(`asyncio.to_thread`), and `PartReader` asks the event loop for each part.
"""

import codecs
import csv
import hashlib
import io
import json
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import IO, Any
from xml.etree import ElementTree as ET
from xml.parsers import expat

from cedesk.helpdesk.domain.import_files import (
    MIB,
    RECORD_MAX_BYTES,
    BadExport,
    FileProblem,
    Limits,
    ZipEntry,
    check_zip_entry,
    check_zip_set,
    inflate_limit,
    parts_for,
)

# The csv module refuses a field over 128 KiB by default; one row may be a whole record. The
# limit is process-wide, so it is only ever raised, once, at import, and stays bounded.
csv.field_size_limit(max(csv.field_size_limit(), RECORD_MAX_BYTES))

BUFFER = MIB  # read size of the buffered streams over parts and members
WINDOW = 4096  # first bytes decoded for one JSON array element (doubled while too small)
BOM = codecs.BOM_UTF8


def _bad(
    file: str, reason: str, *, member: str | None = None, line: int | None = None
) -> BadExport:
    return BadExport(FileProblem(file, reason, line=line, member=member))


# One file's stored parts as a seekable file


class PartReader(io.RawIOBase):
    """`fetch(n)` returns part `n`'s bytes (from the object store). `check(n, data)` raises
    when they aren't what was received (a different SHA-256)."""

    def __init__(
        self,
        fetch: Callable[[int], bytes],
        *,
        size: int,
        part_size: int,
        name: str,
        check: Callable[[int, bytes], None] | None = None,
    ) -> None:
        super().__init__()
        self._fetch = fetch
        self._check = check
        self.size = size
        self.part_size = part_size
        self.parts = parts_for(size, part_size)
        self.name_label = name
        self._pos = 0
        self._cached: tuple[int, bytes] | None = None  # LRU of one

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            pos = offset
        elif whence == io.SEEK_CUR:
            pos = self._pos + offset
        elif whence == io.SEEK_END:
            pos = self.size + offset
        else:
            raise ValueError("Bad whence.")
        if pos < 0:
            raise ValueError("Negative position.")
        self._pos = pos
        return pos

    def _part(self, n: int) -> bytes:
        if self._cached is not None and self._cached[0] == n:
            return self._cached[1]
        self._cached = None  # the old part goes before the next one is fetched
        data = self._fetch(n)
        want = self.part_size if n < self.parts - 1 else self.size - self.part_size * n
        if len(data) != want:
            raise _bad(
                self.name_label, "A part of the file is missing or damaged. Upload it again."
            )
        if self._check is not None:
            self._check(n, data)
        self._cached = (n, data)
        return data

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        if self._pos >= self.size or not len(view):
            return 0
        n, inside = divmod(self._pos, self.part_size)
        data = self._part(n)
        chunk = data[inside : inside + len(view)]
        view[: len(chunk)] = chunk
        self._pos += len(chunk)
        return len(chunk)


def buffered(raw: io.RawIOBase) -> io.BufferedReader:
    return io.BufferedReader(raw, buffer_size=BUFFER)


def sha256_of(stream: IO[bytes]) -> str:
    """The SHA-256 of a whole stream, read 1 MiB at a time."""
    digest = hashlib.sha256()
    while chunk := stream.read(BUFFER):
        digest.update(chunk)
    return digest.hexdigest()


# ZIP files, read in place


ZIP_DIRECTORY_MAX = 48 * MIB  # the central directory, read whole by `zipfile` (~250k names)
_EOCD = b"PK\x05\x06"
_EOCD64_LOCATOR = b"PK\x06\x07"
_EOCD64 = b"PK\x06\x06"


def zip_directory(stream: IO[bytes]) -> tuple[int, int] | None:
    """(entries, central directory bytes) from the ZIP's end records, read before `zipfile`
    loads the whole directory into memory (final pre-push review: a ZIP of a million empty
    members cost ~600 MiB before the member limit was checked). None: no end record.

    The numbers are found the way `zipfile` finds them (the end record with no comment first,
    else the last one). Pythons differ on where the ZIP64 record is: just before its locator,
    or where the locator points. A locator is accepted only when both places hold the same
    record, so the numbers checked are the ones any `zipfile` then reads; else None."""
    stream.seek(0, io.SEEK_END)
    size = stream.tell()
    tail_len = min(size, 22 + 0xFFFF)
    stream.seek(size - tail_len)
    tail = stream.read(tail_len)
    if len(tail) >= 22 and tail[-22:-18] == _EOCD and tail[-2:] == b"\0\0":
        at = len(tail) - 22
    else:
        at = tail.rfind(_EOCD)
        if at < 0 or len(tail) - at < 22:
            return None
    entries = int.from_bytes(tail[at + 10 : at + 12], "little")
    cd_size = int.from_bytes(tail[at + 12 : at + 16], "little")
    end_at = size - tail_len + at
    if end_at >= 20 + 56:
        stream.seek(end_at - 20 - 56)
        rec, loc = stream.read(56), stream.read(20)
        if loc[:4] == _EOCD64_LOCATOR:
            pointed_at = int.from_bytes(loc[8:16], "little")
            if rec[:4] != _EOCD64 or pointed_at != end_at - 20 - 56:
                return None  # a ZIP64 record that isn't where both readers look for it
            entries = int.from_bytes(rec[32:40], "little")
            cd_size = int.from_bytes(rec[40:48], "little")
    stream.seek(0)
    return entries, cd_size


def open_zip(
    stream: IO[bytes], limits: Limits, *, file: str, inflated_before: int = 0
) -> tuple[zipfile.ZipFile, list[ZipEntry]]:
    """The ZIP file and its members (folders left out), or `BadExport` with the first
    problem: a member that tries to leave its folder, a link, an encrypted or nested ZIP, a
    ratio too high, too many members or too much once inflated."""
    try:
        found = zip_directory(stream)
    except (OSError, ValueError):
        found = None
    if found is None:  # `zipfile` is never handed a directory whose size wasn't checked
        raise _bad(file, "This is not a ZIP file, or it is damaged. Export it again.")
    entries_total, cd_size = found
    if entries_total > limits.zip_max_members:
        raise _bad(file, f"The ZIP file has more than {limits.zip_max_members} members.")
    if cd_size > ZIP_DIRECTORY_MAX:
        raise _bad(file, "The ZIP file's list of members is too large.")
    try:
        zf = zipfile.ZipFile(stream)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError):
        raise _bad(file, "This is not a ZIP file, or it is damaged. Export it again.") from None
    entries = [
        ZipEntry(i.filename, i.file_size, i.compress_size, i.flag_bits, i.external_attr)
        for i in zf.infolist()
    ]
    for entry in entries:
        problem = check_zip_entry(entry, limits, file=file)
        if problem is not None:
            zf.close()
            raise BadExport(problem)
    members = [e for e in entries if not e.is_dir]
    problems = check_zip_set(members, limits, file=file, inflated_before=inflated_before)
    if problems:
        zf.close()
        raise BadExport(problems[0])
    return zf, members


class _Inflating(io.RawIOBase):
    """A member being inflated, counted: past what its header (or the ratio) allows, or a
    damaged stream, raises `BadExport`."""

    def __init__(self, inner: IO[bytes], limit: int, *, file: str, member: str) -> None:
        super().__init__()
        self._inner = inner
        self._limit = limit
        self._count = 0
        self._file = file
        self._member = member

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        try:
            data = self._inner.read(len(view))
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError):
            raise _bad(
                self._file, "A member is damaged (its data doesn't match its checksum).",
                member=self._member,
            ) from None  # fmt: skip
        self._count += len(data)
        if self._count > self._limit:
            raise _bad(
                self._file, "A member expands to more than its header says (a ZIP bomb).",
                member=self._member,
            )  # fmt: skip
        view[: len(data)] = data
        return len(data)

    def close(self) -> None:
        self._inner.close()
        super().close()


def open_member(
    zf: zipfile.ZipFile, entry: ZipEntry, limits: Limits, *, file: str
) -> io.BufferedReader:
    try:
        inner = zf.open(entry.name)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError):
        raise _bad(file, "A member can't be read (damaged, or an unknown compression).",
                   member=entry.name) from None  # fmt: skip
    return buffered(_Inflating(inner, inflate_limit(entry, limits), file=file, member=entry.name))


# Records


@dataclass(frozen=True)
class Record:
    """One record and where the next one starts. `next_offset`: bytes from the start of the
    file or member (NDJSON, JSON array, CSV); `index`: records read so far, this one
    included (the JSON array element or XML record count); `line`: for messages."""

    value: Any
    next_offset: int
    index: int = 0
    line: int | None = None
    header: tuple[str, ...] | None = None


def skip_to(stream: IO[bytes], offset: int, *, file: str, member: str | None = None) -> None:
    """Moves to `offset`: a seek when the stream can, else reading and dropping (inside a
    deflated ZIP member). A stream shorter than that is a file that changed."""
    if offset <= 0:
        return
    if stream.seekable():
        stream.seek(offset)
        return
    left = offset
    while left:
        chunk = stream.read(min(left, BUFFER))
        if not chunk:
            raise _bad(file, "The file is shorter than where the import stopped. Upload it "
                       "again.", member=member)  # fmt: skip
        left -= len(chunk)


def depth_ok(value: Any, limit: int) -> bool:
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > limit:
            return False
        if isinstance(item, dict):
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
    return True


def _json_value(text: str, limits: Limits, bad: Callable[[str], BadExport]) -> Any:
    try:
        value = json.loads(text)
    except RecursionError:
        raise bad(f"A record is nested deeper than {limits.depth_max} levels.") from None
    if not depth_ok(value, limits.depth_max):
        raise bad(f"A record is nested deeper than {limits.depth_max} levels.")
    return value


def ndjson(
    stream: IO[bytes],
    limits: Limits,
    *,
    file: str,
    member: str | None = None,
    offset: int = 0,
    line: int = 0,
) -> Iterator[Record]:
    """One JSON value per line. Blank lines are skipped; a last line without its newline is
    read when it is whole JSON, and is "the file was cut off" when it isn't."""
    skip_to(stream, offset, file=file, member=member)
    pos = offset
    cap = limits.record_max_bytes
    while True:
        raw = stream.readline(cap + 1)
        if not raw:
            return
        start = pos
        pos += len(raw)
        line += 1

        def bad(reason: str, at: int = line) -> BadExport:
            return _bad(file, reason, member=member, line=at)

        if len(raw) > cap:
            raise bad(f"A record is larger than {cap // MIB} MiB.")
        if start == 0 and raw.startswith(BOM):
            raw = raw[len(BOM) :]
        text = raw.strip()
        if not text:
            continue
        try:
            decoded = text.decode("utf-8")
        except UnicodeDecodeError:
            raise bad("This line is not UTF-8 text.") from None
        try:
            value = _json_value(decoded, limits, bad)
        except json.JSONDecodeError:
            if not raw.endswith(b"\n"):
                raise bad("The file was cut off in the middle of its last line. Export it "
                          "again.") from None  # fmt: skip
            raise bad("This line is not valid JSON.") from None
        yield Record(value, pos, line=line)


_WS = b" \t\r\n"


def json_array(
    stream: IO[bytes],
    limits: Limits,
    *,
    file: str,
    member: str | None = None,
    offset: int = 0,
    index: int = 0,
) -> Iterator[Record]:
    """The elements of a top-level JSON array, one at a time, never the whole array.
    `offset`/`index` from the last `Record` resume after that element."""
    skip_to(stream, offset, file=file, member=member)
    cap = limits.record_max_bytes
    buf = bytearray()
    base = offset  # the file offset of buf[0]
    i = 0  # read position in buf
    eof = False

    def bad(reason: str) -> BadExport:
        return _bad(file, reason, member=member, line=index + 1)

    def fill() -> bool:
        nonlocal eof, buf, base, i
        if i:
            del buf[:i]
            base += i
            i = 0
        chunk = stream.read(max(BUFFER, len(buf)))
        if not chunk:
            eof = True
            return False
        buf += chunk
        return True

    def next_byte() -> int | None:
        nonlocal i
        while True:
            while i < len(buf) and buf[i] in _WS:
                i += 1
            if i < len(buf):
                return buf[i]
            if eof or not fill():
                return None

    if offset == 0:
        fill()
        if buf.startswith(BOM):
            i = len(BOM)
        if next_byte() != ord("["):
            raise _bad(file, "This file is not a JSON array.", member=member)
        i += 1
    need_comma = index > 0
    while True:
        c = next_byte()
        if c is None:
            raise bad("The file was cut off before the array ended. Export it again.")
        if c == ord("]"):
            return
        if need_comma:
            if c != ord(","):
                raise bad("The array's elements aren't separated by commas.")
            i += 1
            c = next_byte()
            if c is None:
                raise bad("The file was cut off before the array ended. Export it again.")
        # Decode a small window that doubles only while the element doesn't fit in it: never
        # the whole buffer for every element (review finding 1.F2: that was quadratic).
        window = WINDOW
        while True:
            avail = len(buf) - i
            w = min(window, avail)
            chunk = bytes(buf[i : i + w])
            more = w < avail or not eof  # bytes may follow this chunk
            broken = False  # bytes that are not UTF-8 (not just a character cut by the read)
            try:
                text = chunk.decode("utf-8")
            except UnicodeDecodeError as exc:
                cut = exc.reason == "unexpected end of data" and exc.start >= len(chunk) - 3
                broken = not (cut and more)
                text = chunk[: exc.start].decode("utf-8")
            try:
                value, end = json.JSONDecoder().raw_decode(text)
            except RecursionError:
                raise bad(f"An element is nested deeper than {limits.depth_max} levels.") from None
            except json.JSONDecodeError:
                end = -1
                value = None
            touching = end == len(text) and more  # a number may go on after the chunk
            if end >= 0 and not touching:
                break
            if broken:
                raise bad("This element is not UTF-8 text.")
            if w > cap:
                raise bad(f"An element is larger than {cap // MIB} MiB.")
            if w < avail:  # more is buffered already: look at twice as much
                window = w * 2
                continue
            if eof or not fill():
                if end >= 0:
                    break
                raise bad("The file was cut off in the middle of an element. Export it again.")
            window = max(window, w * 2)
        used = len(text[:end].encode("utf-8"))
        if used > cap:
            raise bad(f"An element is larger than {cap // MIB} MiB.")
        if not depth_ok(value, limits.depth_max):
            raise bad(f"An element is nested deeper than {limits.depth_max} levels.")
        i += used
        index += 1
        need_comma = True
        yield Record(value, base + i, index=index, line=index)


def csv_rows(
    stream: IO[bytes],
    limits: Limits,
    *,
    file: str,
    member: str | None = None,
    offset: int = 0,
    header: tuple[str, ...] | None = None,
) -> Iterator[Record]:
    """Rows of a UTF-8 CSV file (with or without a BOM) as dicts by the header row. Quoted
    fields may hold newlines. The header is read at offset 0 and given back in each `Record`
    (`header`), so a resume passes it in again. Blank rows are skipped."""
    skip_to(stream, offset, file=file, member=member)
    cap = limits.record_max_bytes
    consumed = offset
    line = 0

    def lines() -> Iterator[str]:
        nonlocal consumed, line
        while True:
            raw = stream.readline(cap + 1)
            if not raw:
                return
            if len(raw) > cap:
                raise _bad(file, f"A row is larger than {cap // MIB} MiB.", member=member,
                           line=line + 1)  # fmt: skip
            start = consumed
            consumed += len(raw)
            line += 1
            if start == 0 and raw.startswith(BOM):
                raw = raw[len(BOM) :]
            try:
                yield raw.decode("utf-8")
            except UnicodeDecodeError:
                raise _bad(file, "This line is not UTF-8 text.", member=member,
                           line=line) from None  # fmt: skip

    reader = csv.reader(lines())
    try:
        if header is None:
            first = next(reader, None)
            if first is None:
                raise _bad(file, "The file is empty.", member=member)
            header = tuple(h.strip() for h in first)
        row_start = consumed
        for row in reader:
            if consumed - row_start > cap:
                raise _bad(file, f"A row is larger than {cap // MIB} MiB.", member=member,
                           line=line)  # fmt: skip
            row_start = consumed
            if not any(cell.strip() for cell in row):
                continue
            yield Record(dict(zip(header, row, strict=False)), consumed, line=line, header=header)
    except csv.Error as exc:
        raise _bad(file, f"This is not valid CSV ({exc}).", member=member, line=line) from None


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def xml_records(
    stream: IO[bytes],
    tag: str,
    limits: Limits,
    *,
    file: str,
    member: str | None = None,
    index: int = 0,
) -> Iterator[Record]:
    """Each outermost `<tag>` element, one at a time (an `ElementTree.Element`; the rest of the
    document is never kept). A DOCTYPE or any entity declaration refuses the file: no entity
    is ever expanded and nothing outside the file is ever read. `index`: records already
    read; a resume parses from the start again and skips them without building them."""
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.buffer_text = True
    done: list[tuple[ET.Element, int]] = []
    stack: list[ET.Element] = []
    inside = 0  # depth inside the current record (built or skipped)
    seen = 0  # records met so far
    started = 0  # byte where the current record started
    building = False
    cap = limits.record_max_bytes

    def refuse_doctype(*_: Any) -> None:
        raise _Refused("The file declares a DOCTYPE, which isn't allowed in an export.")

    def refuse_entity(*_: Any) -> None:
        raise _Refused("The file declares an entity, which isn't allowed in an export.")

    def start(name: str, attrs: Mapping[str, str]) -> None:
        nonlocal inside, seen, started, building
        if inside:
            inside += 1
            if inside > limits.depth_max:
                raise _Refused(f"A record is nested deeper than {limits.depth_max} levels.")
            if building:
                stack.append(ET.SubElement(stack[-1], name, dict(attrs)))
            return
        if name != tag:
            return
        inside = 1
        seen += 1
        building = seen > index
        if building:
            started = parser.CurrentByteIndex
            stack.append(ET.Element(name, dict(attrs)))

    def end(name: str) -> None:
        nonlocal inside, building
        if not inside:
            return
        inside -= 1
        if building:
            element = stack.pop()
            if inside == 0:
                if parser.CurrentByteIndex - started > cap:
                    raise _Refused(f"A record is larger than {cap // MIB} MiB.")
                done.append((element, seen))
                building = False

    def text(data: str) -> None:
        if not (building and stack):
            return
        current = stack[-1]
        if len(current):
            last = current[-1]
            last.tail = (last.tail or "") + data
        else:
            current.text = (current.text or "") + data

    parser.StartDoctypeDeclHandler = refuse_doctype
    parser.EntityDeclHandler = refuse_entity
    parser.UnparsedEntityDeclHandler = refuse_entity
    parser.ExternalEntityRefHandler = lambda *_: 0
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text

    def feed(data: bytes, final: bool) -> None:
        try:
            parser.Parse(data, final)
        except _Refused as exc:
            raise _bad(file, exc.reason, member=member, line=parser.CurrentLineNumber) from None
        except expat.ExpatError as exc:
            raise _bad(file, f"This is not valid XML ({expat.errors.messages[exc.code]}).",
                       member=member, line=exc.lineno) from None  # fmt: skip

    while True:
        chunk = stream.read(BUFFER)
        feed(chunk, not chunk)
        for element, n in done:
            yield Record(element, n, index=n, line=None)
        done.clear()
        if not chunk:
            return
