"""Uploaded export files as an import source (import plan Phase 1).

A file format (one per vendor export, from Phase 3 on) is registered in `FILE_FORMATS` under
its id. It does two things:

- `validate(files)`: reads the whole upload once when the Admin completes it, and says what
  it holds (counts) and what is wrong with it (problems). Blocking: run in a thread.
- `connector(files, settings)`: a `FileImportSource`, which the framework runs like any API
  source (`check`, `discover`, `groups`, `page`, `fetch`), through the same writer.

`FILE_FORMATS` is empty in production: Phase 1 adds the machinery only. Tests register a
test-only format (`tests/support/fixture_format.py`).

Files are read from the object store a part at a time (`export_reader.PartReader`), in a
thread, never written to disk. A page of records continues from the stream the previous page
left open, so a deflated ZIP member is inflated once per slice, not once per page.
"""

import asyncio
import contextvars
import hashlib
import io
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Any, Protocol

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import (
    BadExport,
    FileEntry,
    FileProblem,
    Limits,
    ZipEntry,
    part_key,
    upload_state,
)
from cedesk.helpdesk.domain.imports import (
    AccountInfo,
    Attachment,
    Counts,
    Group,
    Page,
    SourceError,
    Ticket,
)
from cedesk.helpdesk.service.imports import export_reader as reader
from cedesk.helpdesk.service.imports.http import SourceHttp
from cedesk.storage import ObjectStore

MEMBER_URL = "export-member:"
"""An attachment kept inside the upload: `export-member:<file index>/<member name>`."""

SYNC_REFUSED = "Uploaded files can't keep syncing: there is nothing to ask again."


@dataclass(frozen=True)
class Validation:
    """What a format found when the upload was completed. `counts`: per kind (contacts,
    tickets, articles, replies, groups); `kinds`: file index -> the kind of data it holds;
    `warnings`: what will import but not completely."""

    problems: Sequence[FileProblem] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    kinds: Mapping[int, str] = field(default_factory=dict)
    warnings: Sequence[str] = ()
    # A format's own discovery report (import plan Phase 3), shown to the Admin before the
    # import and read again by its connector. JSON-ready.
    report: Mapping[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        out = {
            "problems": [p.as_json() for p in self.problems],
            "counts": {k: int(v) for k, v in self.counts.items()},
            "kinds": {str(i): k for i, k in self.kinds.items()},
            "warnings": [str(w)[:300] for w in self.warnings][:50],
        }
        if self.report:
            out["report"] = dict(self.report)
        return out


# Uploaded files are read on their own threads, never the default executor: each read
# waits for `store.get`, which itself runs on the default executor, so sharing it could
# leave every thread waiting for one that can never start (final pre-push review).
FILE_THREADS = 8
FETCH_TIMEOUT = 300  # seconds for one stored part
_file_pool = ThreadPoolExecutor(max_workers=FILE_THREADS, thread_name_prefix="import-files")


async def in_file_thread[T](fn: Callable[..., T], *args: Any) -> T:
    """`fn(*args)` on the upload-reading threads, with this task's context variables."""
    context = contextvars.copy_context()  # as `asyncio.to_thread` does (loss counting)
    return await asyncio.get_running_loop().run_in_executor(
        _file_pool, partial(context.run, fn, *args)
    )


class OpenedSet:
    """The files of one upload, read from the object store. Blocking: call from a thread
    (each part is fetched on the event loop the set was made on)."""

    def __init__(
        self,
        fetch: Callable[[str], bytes],
        *,
        prefix: str,
        files: Sequence[Mapping[str, Any]],
        limits: Limits,
        verify: bool = True,
        accepted: frozenset[str] = frozenset(),
    ) -> None:
        self._fetch = fetch
        self.accepted = accepted  # problems the Admin chose to continue past (`complete`)
        self.prefix = prefix
        self.raw = [dict(f) for f in files]
        self.files = [
            FileEntry(
                name=str(f["name"]), size=int(f["size"]), parts=int(f["parts"]),
                part_size=int(f["part_size"]), kind=str(f.get("kind") or ""),
                sha256=str(f.get("sha256") or ""),
            )
            for f in files
        ]  # fmt: skip
        self.limits = limits
        self._verify = verify
        self._zips: dict[int, tuple[zipfile.ZipFile, list[ZipEntry]]] = {}
        # What the ZIPs opened so far inflate to: the upload's limit is for all of them
        # together (review finding 1.F2), not for each ZIP alone.
        self._inflated = 0

    @classmethod
    def on_loop(
        cls,
        store: ObjectStore,
        loop: asyncio.AbstractEventLoop,
        *,
        prefix: str,
        files: Sequence[Mapping[str, Any]],
        limits: Limits,
        accepted: frozenset[str] = frozenset(),
    ) -> "OpenedSet":
        def fetch(key: str) -> bytes:
            return asyncio.run_coroutine_threadsafe(store.get(key), loop).result(FETCH_TIMEOUT)

        return cls(fetch, prefix=prefix, files=files, limits=limits, accepted=accepted)

    def _checker(self, i: int) -> Callable[[int, bytes], None] | None:
        received = self.raw[i].get("received") or {}
        if not self._verify or not received:
            return None
        name = self.files[i].name

        def check(n: int, data: bytes) -> None:
            want = received.get(str(n))
            if want and hashlib.sha256(data).hexdigest() != want:
                raise BadExport(FileProblem(name, "A stored part has changed since it was "
                                            "uploaded. Upload the file again."))  # fmt: skip

        return check

    def open(self, i: int) -> io.BufferedReader:
        f = self.files[i]
        raw = reader.PartReader(
            lambda n: self._fetch(part_key(self.prefix, i, n)),
            size=f.size, part_size=f.part_size, name=f.name, check=self._checker(i),
        )  # fmt: skip
        return reader.buffered(raw)

    def is_zip(self, i: int) -> bool:
        with self.open(i) as stream:
            return stream.read(4) == b"PK\x03\x04"

    def zip(self, i: int, *, inflated_before: int = 0) -> tuple[zipfile.ZipFile, list[ZipEntry]]:
        if i not in self._zips:
            opened = reader.open_zip(
                self.open(i), self.limits, file=self.files[i].name,
                inflated_before=self._inflated + inflated_before,
            )  # fmt: skip
            self._inflated += sum(e.file_size for e in opened[1])
            self._zips[i] = opened
        return self._zips[i]

    def member(self, i: int, name: str) -> io.BufferedReader:
        zf, members = self.zip(i)
        for entry in members:
            if entry.name == name:
                return reader.open_member(zf, entry, self.limits, file=self.files[i].name)
        raise BadExport(FileProblem(self.files[i].name, "A member the import needs is missing.",
                                    member=name))  # fmt: skip

    def stream(self, i: int, member: str | None) -> io.BufferedReader:
        return self.member(i, member) if member else self.open(i)

    def sha256(self, i: int) -> str:
        with self.open(i) as stream:
            return reader.sha256_of(stream)

    def close(self) -> None:
        for zf, _ in self._zips.values():
            zf.close()
        self._zips.clear()


class FileFormat(Protocol):
    id: str
    label: str
    sources: tuple[str, ...]  # the connection sources this format may be uploaded for

    def validate(self, files: OpenedSet) -> Validation:
        """Reads the whole upload once (blocking) and says what it holds and what is wrong."""
        ...

    def connector(self, files: OpenedSet, settings: Mapping[str, Any]) -> "FileImportSource": ...


FILE_FORMATS: dict[str, FileFormat] = {}
"""Format id -> format. Empty in production until a format is added (Phase 3 on)."""


def file_format(format_id: str) -> FileFormat | None:
    return FILE_FORMATS.get(format_id)


# The connector


@dataclass
class _Open:
    records: Iterator[reader.Record]
    position: dict[str, Any]  # the cursor `pending` starts at
    pending: reader.Record | None = None


How = str  # ndjson | json_array | csv | xml


class FileImportSource:
    """A `SourceConnector` over an upload. A format subclasses it and gives `read_page` (and
    `read_groups` when its export has groups); everything else is shared. Sync is refused:
    an upload is a picture of one moment."""

    status_map: Mapping[str, str] = {
        "new": "open", "open": "open", "pending": "pending", "hold": "pending",
        "on-hold": "pending", "solved": "resolved", "resolved": "resolved", "closed": "resolved",
    }  # fmt: skip

    def __init__(self, files: OpenedSet, settings: Mapping[str, Any], *, source: str) -> None:
        self.files = files
        self.settings = settings
        self.source = source
        validation = settings.get("validation") or {}
        self._counts: Mapping[str, Any] = validation.get("counts") or {}
        self._warnings: list[str] = list(validation.get("warnings") or [])
        self._problems: list[Any] = list(validation.get("problems") or [])
        self._open: dict[tuple[int, str | None, str], _Open] = {}
        self.http_transport: Any = None  # tests replace the transport of URL downloads

    # SourceConnector

    async def check(self) -> AccountInfo:
        if upload_state(self.settings) != "complete":
            raise BadExport(FileProblem("", "The upload isn't complete yet."))
        if self._problems:
            raise BadExport(FileProblem("", "The upload has problems. Fix them and upload again."))
        return AccountInfo(str(self.settings.get("label") or "Uploaded files"))

    async def discover(self) -> Counts:
        c = self._counts
        return Counts(
            contacts=int(c.get("contacts") or 0), tickets=int(c.get("tickets") or 0),
            articles=int(c.get("articles") or 0), replies=int(c.get("replies") or 0),
            groups=int(c.get("groups") or 0),
        )  # fmt: skip

    async def groups(self) -> Sequence[Group]:
        return await in_file_thread(self.read_groups)

    async def page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        return await in_file_thread(self.read_page, kind, cursor)

    async def fetch(self, attachment: Attachment, limit: int) -> bytes | None:
        url = attachment.url or ""
        if url.startswith(MEMBER_URL):
            return await in_file_thread(self.read_member, url[len(MEMBER_URL) :], limit)
        if url.startswith("https://"):  # a link the export points to; no credentials sent
            http = SourceHttp("", headers={}, transport=self.http_transport,
                              label=rules.label(self.source))  # fmt: skip
            return await http.download(url, limit)
        return None

    async def changed_tickets(
        self, since: datetime, cursor: Mapping[str, Any] | None
    ) -> Page[Ticket]:
        raise SourceError(SYNC_REFUSED, permanent=True)

    def warnings(self) -> list[str]:
        return self._warnings

    # What a format gives

    def read_groups(self) -> Sequence[Group]:
        return []

    def read_page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        """Up to `rules.PAGE_MAX` records of `kind` after `cursor` (blocking). A format
        builds it with `take`."""
        raise NotImplementedError

    # Shared reading

    def read_member(self, where: str, limit: int) -> bytes | None:
        index, _, name = where.partition("/")
        if not index.isdigit() or not name or int(index) >= len(self.files.files):
            return None
        try:
            with self.files.member(int(index), name) as stream:
                data = stream.read(limit + 1)
        except BadExport:
            return None
        return None if len(data) > limit else data

    def records(
        self, file: int, member: str | None, how: How, cursor: Mapping[str, Any] | None,
        *, tag: str = "",
    ) -> _Open:  # fmt: skip
        """The records of one file (or member) from `cursor`, continuing the stream the last
        page left open when it stopped exactly there."""
        key = (file, member, how)
        at = dict(cursor or {})
        found = self._open.pop(key, None)
        if found is not None and _same_place(found.position, at, how):
            self._open[key] = found
            return found
        stream = self.files.stream(file, member)
        limits = self.files.limits
        label = self.files.files[file].name
        offset, index = int(at.get("offset") or 0), int(at.get("index") or 0)
        if how == "ndjson":
            it = reader.ndjson(stream, limits, file=label, member=member, offset=offset,
                               line=int(at.get("line") or 0))  # fmt: skip
        elif how == "json_array":
            it = reader.json_array(stream, limits, file=label, member=member, offset=offset,
                                   index=index)  # fmt: skip
        elif how == "csv":
            header = at.get("header")
            it = reader.csv_rows(stream, limits, file=label, member=member, offset=offset,
                                 header=tuple(header) if header else None)  # fmt: skip
        elif how == "xml":
            it = reader.xml_records(stream, tag, limits, file=label, member=member, index=index)
        else:
            raise ValueError(f"Unknown record reader {how!r}.")
        opened = _Open(it, at)
        opened.pending = next(opened.records, None)
        self._open[key] = opened
        return opened

    def take(
        self, file: int, member: str | None, how: How, cursor: Mapping[str, Any] | None,
        *, tag: str = "", limit: int | None = None,
    ) -> tuple[list[reader.Record], dict[str, Any] | None]:  # fmt: skip
        """Up to `limit` records (default `rules.PAGE_MAX`) and the cursor after them (None:
        the file is done)."""
        limit = limit or rules.PAGE_MAX
        opened = self.records(file, member, how, cursor, tag=tag)
        out: list[reader.Record] = []
        while opened.pending is not None and len(out) < limit:
            out.append(opened.pending)
            opened.pending = next(opened.records, None)
        if opened.pending is None:
            self._open.pop((file, member, how), None)
            return out, None
        after = _cursor_after(out[-1], how) if out else opened.position
        opened.position = after
        return out, dict(after)

    def close(self) -> None:
        self._open.clear()
        self.files.close()


def _cursor_after(record: reader.Record, how: How) -> dict[str, Any]:
    if how == "xml":
        return {"index": record.index}
    out: dict[str, Any] = {"offset": record.next_offset}
    if how == "json_array":
        out["index"] = record.index
    if how == "ndjson" and record.line is not None:
        out["line"] = record.line
    if how == "csv" and record.header is not None:
        out["header"] = list(record.header)
    return out


def _same_place(position: Mapping[str, Any], at: Mapping[str, Any], how: How) -> bool:
    if how == "xml":
        return int(position.get("index") or 0) == int(at.get("index") or 0)
    return int(position.get("offset") or 0) == int(at.get("offset") or 0)


async def open_file_source(
    store: ObjectStore, settings: Mapping[str, Any], limits: Limits, source: str
) -> FileImportSource:
    """The connector for an uploaded-files connection, by its format. Reading starts only
    when a page is asked for."""
    fmt = file_format(str(settings.get("format") or ""))
    if fmt is None:
        raise BadExport(FileProblem("", "This export format isn't available on this server."))
    upload = settings.get("upload") or {}
    opened = OpenedSet.on_loop(
        store, asyncio.get_running_loop(), prefix=str(upload.get("prefix") or ""),
        files=settings.get("files") or [], limits=limits,
    )  # fmt: skip
    connector = fmt.connector(opened, settings)
    connector.source = source
    return connector
