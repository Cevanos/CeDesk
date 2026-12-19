"""The Zendesk export importer (import plan Phase 3), format `zendesk-export-v1`: tickets,
users and organizations from the files of a Zendesk **full JSON export** an Admin uploaded.
No Zendesk credential is asked for, sent or stored.

This is a second, separate path beside the API importer (`zendesk.py`, kept as it is, the
"legacy" path until Phase 8): the connection's `settings.mode = "export"` and
`settings.format = "zendesk-export-v1"` say which one runs. Both map records with
`zendesk_parse`, and both use `source = "zendesk"` (D-8), so tickets, contacts and messages
already brought by the API are matched, not duplicated.

Inputs (each a file, or a member of an uploaded ZIP), recognised by their first record, never
by their name:

| kind | what | shape |
|---|---|---|
| tickets | the full JSON export's tickets (required) | NDJSON, or a JSON array |
| users | the users export | NDJSON / array; records with `role` |
| organizations | the organizations export | NDJSON / array; `domain_names` |
| groups | optional | saved `GET /api/v2/groups.json`, NDJSON / array, or CSV `id,name` |
| ticket_fields | optional | saved `GET /api/v2/ticket_fields.json`, NDJSON / array |

Documented by Zendesk (support.zendesk.com, "Exporting data to a JSON, CSV, or XML file",
article 4408886165402): the JSON export is newline-delimited JSON; a ticket over 1 MB is
exported **without its comments**, and the export's ZIP holds a second file listing those
tickets with an error message. Here a ticket record whose `comments` are absent or empty is
imported with its subject, description and metadata, noted `incomplete` in the run's failures
("comments absent from the export") and counted (`comments_absent`): never passed off as
complete. A ticket that appears in two files (the second file above) is imported once.

Not done here (recorded in the plan): Zendesk's XML export (its element names aren't
documented, so comments are not recovered from it; an XML file is reported "not used");
Help Center articles and macros (not in Zendesk's exports; the API mode reads them); field
definitions and company fields (Phase 5).

Lookups (users, organizations, groups, fields, where each ticket was first seen) live in a
SQLite file in the process's temp folder, built from the uploaded files: by validation, and
again by a worker that doesn't have it (it is a cache, never the only copy). Memory stays flat
however big the account.

Attachments are `content_url` links. They are fetched with no credentials, only from
`*.zendesk.com` and `*.zdusercontent.com` (every redirect hop too); a refused (401/403) or
login-page answer is "this source's files can't be read by the importer" (`file_no_access`),
kept as a link and the ticket noted `incomplete` (Zendesk's "require authentication to
download attachments" setting makes every attachment so).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from cedesk.egress import Guard
from cedesk.helpdesk.domain import import_fields as fields_rules
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import (
    SAMPLES_SHOWN,
    BadExport,
    FileProblem,
    bad_links_result,
    link_sample,
)
from cedesk.helpdesk.domain.imports import (
    Attachment,
    Contact,
    Group,
    Page,
    SourceCompany,
    SourceField,
    Ticket,
)
from cedesk.helpdesk.service.imports import export_reader as reader
from cedesk.helpdesk.service.imports import zendesk_parse as parse
from cedesk.helpdesk.service.imports.file_source import (
    FILE_FORMATS,
    FileImportSource,
    OpenedSet,
    Validation,
    in_file_thread,
)
from cedesk.helpdesk.service.imports.http import SourceHttp, bad_link, safe_urlsplit, when
from cedesk.helpdesk.service.imports.zendesk_parse import Directory, as_int

FORMAT_ID = "zendesk-export-v1"
LABEL = "Zendesk export"
KINDS = ("tickets", "users", "organizations", "groups", "ticket_fields")
HEAD_BYTES = 64 * 1024
API_OBJECT_MAX = 64 * 1024 * 1024  # a saved API response (groups, fields) is read whole
LIST_MAX = 200  # ticket ids kept in the report per problem (the run's failures list all)
FILE_HOSTS = (".zendesk.com", ".zdusercontent.com")
INDEX_VERSION = "1"
INDEX_KEEP_SECONDS = 3 * 24 * 3600  # cached index files older than this are removed
NOT_IN_EXPORT = (
    "Help Center articles and macros aren't in Zendesk's exports: connect with the API "
    "(legacy) to bring them."
)
COMMENTS_ABSENT = (
    "Comments absent from the Zendesk export (Zendesk leaves out the comments of a ticket "
    "over 1 MB): imported with its subject, description and details only."
)
_API_KEYS = {"tickets", "users", "organizations", "groups", "ticket_fields"}
_ROLES = ("end-user", "agent", "admin")
_UNSUPPORTED_FIELD_TYPES = ("lookup", "partialcreditcard")


# What each input holds


@dataclass(frozen=True)
class Input:
    """One file (or ZIP member) and what it holds. `how`: ndjson | json_array | api | csv."""

    file: int
    member: str | None
    name: str
    how: str
    kind: str
    key: str | None = None  # `api`: the list's key in the saved response

    def as_json(self) -> dict[str, Any]:
        return {"file": self.file, "member": self.member, "name": self.name, "how": self.how,
                "kind": self.kind, "key": self.key}  # fmt: skip

    @classmethod
    def of(cls, raw: Mapping[str, Any]) -> Input:
        return cls(int(raw["file"]), raw.get("member"), str(raw["name"]), str(raw["how"]),
                   str(raw["kind"]), raw.get("key"))  # fmt: skip


def kind_of(value: Any) -> str | None:
    """The kind of a Zendesk record by its keys, or None."""
    if not isinstance(value, Mapping) or "id" not in value:
        return None
    keys = set(value)
    if "requester_id" in keys and ({"subject", "description", "status", "comments"} & keys):
        return "tickets"
    if value.get("role") in _ROLES:
        return "users"
    if "domain_names" in keys or "organization_fields" in keys:
        return "organizations"
    if "type" in keys and ("title" in keys or "raw_title" in keys):
        return "ticket_fields"
    if "name" in keys and not ({"email", "role", "requester_id", "domain_names"} & keys):
        return "groups"
    return None


def is_ticket(value: Any) -> bool:
    return kind_of(value) == "tickets" and as_int(value.get("id")) is not None


def host_of(value: Any) -> str | None:
    """The account a record came from: its `url`'s host (`acme.zendesk.com`)."""
    url = value.get("url") if isinstance(value, Mapping) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    parts = safe_urlsplit(url)
    host = (parts.hostname or "").lower() if parts else ""
    return host if host.endswith(".zendesk.com") else None


def _label(files: OpenedSet, i: int) -> str:
    return files.files[i].name


def _records(files: OpenedSet, inp: Input) -> Iterator[tuple[int, Any]]:
    """Every record of an input with its position (unique within the input)."""
    label = _label(files, inp.file)
    limits = files.limits
    if inp.how == "api":
        yield from enumerate(_api_list(files, inp))
        return
    with files.stream(inp.file, inp.member) as stream:
        if inp.how == "ndjson":
            it = reader.ndjson(stream, limits, file=label, member=inp.member)
        elif inp.how == "json_array":
            it = reader.json_array(stream, limits, file=label, member=inp.member)
        else:
            it = reader.csv_rows(stream, limits, file=label, member=inp.member)
        for record in it:
            yield record.next_offset, record.value


def _api_list(files: OpenedSet, inp: Input) -> list[Any]:
    """A saved API response (`{"groups": [...], ...}`), read whole: only for small files."""
    label = _label(files, inp.file)
    with files.stream(inp.file, inp.member) as stream:
        data = stream.read(API_OBJECT_MAX + 1)
    if len(data) > API_OBJECT_MAX:
        raise BadExport(FileProblem(label, "This file is too big to read whole. Export it as "
                                    "NDJSON instead.", member=inp.member))  # fmt: skip
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BadExport(FileProblem(label, "This file is not valid JSON.",
                                    member=inp.member)) from None  # fmt: skip
    found = value.get(inp.key or "") if isinstance(value, Mapping) else None
    return list(found) if isinstance(found, list) else []


def _detect(files: OpenedSet, i: int, member: str | None) -> tuple[Input | None, str | None]:
    """What one file or member holds: (input, None), or (None, why it isn't used). In a ZIP,
    a member that is hidden or system metadata (`__MACOSX/`, `.DS_Store`, `._x`), empty, or
    neither JSON nor readable CSV is listed as not used: one stray file never refuses the
    export (review finding 1.F2). A file uploaded on its own is still checked strictly."""
    name = member or _label(files, i)
    if member is not None and _stray(member):
        return None, f"{name}: a hidden or system file; not used."
    with files.stream(i, member) as stream:
        head = stream.read(HEAD_BYTES)
    text = head.removeprefix(reader.BOM).lstrip()
    if not text:
        if member is not None:
            return None, f"{name}: empty; not used."
        raise BadExport(FileProblem(_label(files, i), "The file is empty.", member=member))
    if text[:1] == b"<":
        return None, (
            f"{name}: an XML file. Zendesk's XML export isn't read yet (its layout isn't "
            "documented); comments are taken from the JSON export only."
        )
    first: Any = None
    how = "ndjson"
    key: str | None = None
    if text[:1] == b"[":
        how = "json_array"
    elif text[:1] != b"{":
        how = "csv"
    probe = Input(i, member, name, how, "")
    if how == "ndjson":
        broken: BadExport | None = None
        try:
            first = next((v for _, v in _records(files, probe)), None)
        except BadExport as exc:  # maybe one JSON object over several lines (an API response)
            broken = exc
        if broken is not None or (isinstance(first, Mapping) and set(first) & _API_KEYS
                                  and kind_of(first) is None):  # fmt: skip
            if broken is not None:
                keys = _api_keys_of(files, probe)
            else:
                keys = sorted(k for k in _API_KEYS if isinstance(first.get(k), list))
            if not keys and broken is not None:
                raise broken
            if keys:
                how, key = "api", keys[0]
                probe = Input(i, member, name, how, "", key)
                first = next((v for _, v in _records(files, probe)), None)
    elif how == "csv" and member is not None:
        try:
            first = next((v for _, v in _records(files, probe)), None)
        except BadExport:
            return None, f"{name}: not a Zendesk export file this importer reads; not used."
    else:
        first = next((v for _, v in _records(files, probe)), None)
    if how == "csv":
        if isinstance(first, Mapping) and {"id", "name"} <= set(first):
            return Input(i, member, name, how, "groups"), None
        return None, f"{name}: not a Zendesk export file this importer reads; not used."
    kind = kind_of(first)
    if kind is None:
        if first is None:
            raise BadExport(FileProblem(_label(files, i), "The file holds no records.",
                                        member=member))  # fmt: skip
        return None, f"{name}: not a Zendesk export file this importer reads; not used."
    return Input(i, member, name, how, kind, key), None


def _stray(member: str) -> bool:
    parts = member.replace("\\", "/").split("/")
    return "__MACOSX" in parts[:-1] or parts[-1].startswith(".") or parts[-1] in (
        "Thumbs.db", "desktop.ini")  # fmt: skip


def _api_keys_of(files: OpenedSet, probe: Input) -> list[str]:
    try:
        data = _api_object(files, probe)
    except BadExport:
        return []
    return sorted(k for k in _API_KEYS if isinstance(data.get(k), list))


def _api_object(files: OpenedSet, probe: Input) -> Mapping[str, Any]:
    with files.stream(probe.file, probe.member) as stream:
        data = stream.read(API_OBJECT_MAX + 1)
    if len(data) > API_OBJECT_MAX:
        raise BadExport(FileProblem(probe.name, "too big"))
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BadExport(FileProblem(_label(files, probe.file), "This file is not valid JSON.",
                                    member=probe.member)) from None  # fmt: skip
    return value if isinstance(value, Mapping) else {}


def find_inputs(files: OpenedSet) -> tuple[list[Input], list[str]]:
    """Every input of the upload and the notes on what isn't used. Raises `BadExport` for a
    file that can't be read at all (empty, broken ZIP)."""
    inputs: list[Input] = []
    unused: list[str] = []
    for i in range(len(files.files)):
        members: list[str | None] = [None]
        if files.is_zip(i):
            _, entries = files.zip(i)
            members = [e.name for e in entries]
        for member in members:
            found, why = _detect(files, i, member)
            if found is not None:
                inputs.append(found)
            elif why:
                unused.append(why)
    return inputs, unused


# The index: lookups kept on disk, not in memory


_INDEX_LOCK = threading.Lock()


def index_dir() -> Path:
    return Path(tempfile.gettempdir()) / "cedesk-import-index"


def index_key(prefix: str, files: Sequence[Mapping[str, Any]]) -> str:
    print_ = json.dumps([INDEX_VERSION, prefix, [str(f.get("sha256") or "") for f in files]])
    return hashlib.sha256(print_.encode()).hexdigest()[:40]


_SCHEMA = """
CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, role TEXT, phone TEXT,
                    org INTEGER);
CREATE TABLE orgs (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE groups_ (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE fields (id INTEGER PRIMARY KEY, def TEXT);
CREATE TABLE tickets (id INTEGER PRIMARY KEY, input INTEGER, pos INTEGER);
"""


class ExportIndex:
    """Users, organizations, groups, field definitions and where each ticket is first seen.
    `get_*` return None for an id the export doesn't have."""

    def __init__(self, path: Path, db: sqlite3.Connection | None = None) -> None:
        self.path = path
        self.db = db or sqlite3.connect(str(path), check_same_thread=False)
        self._users: dict[int, parse.User | None] = {}

    def close(self) -> None:
        self.db.close()

    def user(self, uid: int) -> parse.User | None:
        if uid in self._users:
            return self._users[uid]
        row = self.db.execute(
            "SELECT name, email, role, phone, org FROM users WHERE id = ?", (uid,)
        ).fetchone()
        found = None
        if row is not None:
            found = parse.User(row[0] or "", row[1], row[2] or "end-user", phone=row[3],
                               organization_id=row[4])  # fmt: skip
        if len(self._users) > 20_000:
            self._users.clear()
        self._users[uid] = found
        return found

    def org(self, oid: int) -> str | None:
        row = self.db.execute("SELECT name FROM orgs WHERE id = ?", (oid,)).fetchone()
        return None if row is None else str(row[0])

    def groups(self) -> list[tuple[int, str]]:
        return [(int(r[0]), str(r[1])) for r in self.db.execute(
            "SELECT id, name FROM groups_ ORDER BY name, id")]  # fmt: skip

    def fields(self) -> dict[int, Mapping[str, Any]]:
        return {int(r[0]): json.loads(r[1]) for r in self.db.execute("SELECT id, def FROM fields")}

    def first_seen(self, tid: int) -> tuple[int, int] | None:
        row = self.db.execute("SELECT input, pos FROM tickets WHERE id = ?", (tid,)).fetchone()
        return None if row is None else (int(row[0]), int(row[1]))

    def count(self, table: str) -> int:
        assert table in ("users", "orgs", "groups_", "fields", "tickets")
        return int(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608


def _new_index() -> tuple[Path, sqlite3.Connection]:
    folder = index_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _prune(folder)
    fd, name = tempfile.mkstemp(dir=folder, suffix=".building")
    os.close(fd)
    db = sqlite3.connect(name)
    db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;" + _SCHEMA)
    return Path(name), db


def _prune(folder: Path) -> None:
    cutoff = time.time() - INDEX_KEEP_SECONDS
    for path in folder.glob("*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _load_directory(db: sqlite3.Connection, files: OpenedSet, inputs: Sequence[Input]) -> None:
    """Users, organizations, groups and field definitions into the index."""
    for inp in inputs:
        if inp.kind == "users":
            rows = []
            for _, v in _records(files, inp):
                uid = as_int(v.get("id")) if isinstance(v, Mapping) else None
                if uid is None:
                    continue
                u = parse.user_of(v)
                rows.append((uid, u.name, u.email, u.role, u.phone, u.organization_id))
                if len(rows) >= 5000:
                    db.executemany("INSERT OR IGNORE INTO users VALUES (?,?,?,?,?,?)", rows)
                    rows.clear()
            db.executemany("INSERT OR IGNORE INTO users VALUES (?,?,?,?,?,?)", rows)
        elif inp.kind in ("organizations", "groups"):
            table = "orgs" if inp.kind == "organizations" else "groups_"
            rows2 = []
            for _, v in _records(files, inp):
                oid = as_int(v.get("id")) if isinstance(v, Mapping) else None
                if oid is not None:
                    rows2.append((oid, str(v.get("name") or oid)))
            db.executemany(f"INSERT OR IGNORE INTO {table} VALUES (?,?)", rows2)  # noqa: S608
        elif inp.kind == "ticket_fields":
            for _, v in _records(files, inp):
                fid = as_int(v.get("id")) if isinstance(v, Mapping) else None
                if fid is not None:
                    keep = {k: v.get(k) for k in ("title", "raw_title", "type",
                                                  "custom_field_options")}  # fmt: skip
                    keep["id"] = fid
                    db.execute("INSERT OR IGNORE INTO fields VALUES (?,?)", (fid, json.dumps(keep)))
    db.commit()


def _load_tickets(db: sqlite3.Connection, files: OpenedSet, inputs: Sequence[Input]) -> None:
    for k, inp in enumerate(inputs):
        if inp.kind != "tickets":
            continue
        rows = []
        for pos, v in _records(files, inp):
            tid = as_int(v.get("id")) if is_ticket(v) else None
            if tid is not None:
                rows.append((tid, k, pos))
            if len(rows) >= 5000:
                db.executemany("INSERT OR IGNORE INTO tickets VALUES (?,?,?)", rows)
                rows.clear()
        db.executemany("INSERT OR IGNORE INTO tickets VALUES (?,?,?)", rows)
    db.commit()


def _publish(building: Path, db: sqlite3.Connection, key: str) -> Path:
    db.close()
    final = index_dir() / f"{key}.sqlite"
    os.replace(building, final)
    return final


def forget_index(settings: Mapping[str, Any]) -> None:
    """Removes this host's lookup cache of an upload (names and emails) once its files are
    deleted. Other hosts' copies go by age (`INDEX_KEEP_SECONDS`)."""
    if settings.get("format") != FORMAT_ID:
        return
    prefix = str((settings.get("upload") or {}).get("prefix") or "")
    key = index_key(prefix, settings.get("files") or [])
    with _INDEX_LOCK:
        (index_dir() / f"{key}.sqlite").unlink(missing_ok=True)


def open_index(files: OpenedSet, inputs: Sequence[Input], key: str) -> ExportIndex:
    """The cached index for this upload, built when this process doesn't have it."""
    final = index_dir() / f"{key}.sqlite"
    with _INDEX_LOCK:
        if not final.exists():
            building, db = _new_index()
            try:
                _load_directory(db, files, inputs)
                _load_tickets(db, files, inputs)
            except BaseException:
                db.close()
                building.unlink(missing_ok=True)
                raise
            _publish(building, db, key)
        os.utime(final)
    return ExportIndex(final)


# Validation: the discovery report


@dataclass
class _Stats:
    tickets: int = 0
    deleted: int = 0
    duplicates: int = 0
    unsupported: int = 0
    comments: int = 0
    public: int = 0
    private: int = 0
    attachments: int = 0
    attachments_unusable: int = 0
    bad_links: int = 0
    bad_samples: list[str] = field(default_factory=list)
    comments_absent: list[int] = field(default_factory=list)
    comments_absent_count: int = 0
    first: datetime | None = None
    last: datetime | None = None
    statuses: Counter[str] = field(default_factory=Counter)
    priorities: Counter[str] = field(default_factory=Counter)
    channels: Counter[str] = field(default_factory=Counter)
    tags: set[str] = field(default_factory=set)
    field_ids: set[int] = field(default_factory=set)
    group_ids: set[int] = field(default_factory=set)
    missing_users: set[int] = field(default_factory=set)
    missing_orgs: set[int] = field(default_factory=set)
    unknown_authors: int = 0
    hosts: set[str] = field(default_factory=set)

    def dated(self, at: datetime | None) -> None:
        if at is None:
            return
        self.first = at if self.first is None or at < self.first else self.first
        self.last = at if self.last is None or at > self.last else self.last


def _scan_ticket(s: _Stats, v: Mapping[str, Any], idx: ExportIndex, has_users: bool,
                 has_orgs: bool) -> None:  # fmt: skip
    s.tickets += 1
    if (h := host_of(v)) is not None:
        s.hosts.add(h)
    s.dated(when(v.get("created_at")))
    s.statuses[str(v.get("status") or "")] += 1
    s.priorities[str(v.get("priority") or "none")] += 1
    s.channels[str(parse.obj(v.get("via")).get("channel") or "unknown")] += 1
    for t in v.get("tags") or []:
        if len(s.tags) < 100_000:
            s.tags.add(str(t))
    for cf in v.get("custom_fields") or []:
        fid = as_int(cf.get("id")) if isinstance(cf, Mapping) else None
        if fid is not None and cf.get("value") not in (None, ""):
            s.field_ids.add(fid)
    if (g := as_int(v.get("group_id"))) is not None:
        s.group_ids.add(g)
    if has_orgs and (o := as_int(v.get("organization_id"))) is not None and idx.org(o) is None:
        s.missing_orgs.add(o)
    comments = v.get("comments")
    tid = int(v["id"])
    if not isinstance(comments, list) or not comments:
        s.comments_absent_count += 1
        if len(s.comments_absent) < LIST_MAX:
            s.comments_absent.append(tid)
        comments = []
    people = parse.people(v)
    for c in comments:
        if not isinstance(c, Mapping):
            continue
        s.comments += 1
        if c.get("public") is False:
            s.private += 1
        else:
            s.public += 1
        if (a := as_int(c.get("author_id"))) is not None:
            people.add(a)
            if idx.user(a) is None:
                s.unknown_authors += 1
        for att in c.get("attachments") or []:
            s.attachments += 1
            url = str(att.get("content_url") or "") if isinstance(att, Mapping) else ""
            if url.startswith("https://") and bad_link(url):
                s.bad_links += 1
                if len(s.bad_samples) < SAMPLES_SHOWN:
                    s.bad_samples.append(link_sample(f"ticket {v.get('id')}", url))
            elif not _allowed(url):
                s.attachments_unusable += 1
    if has_users:
        for uid in people:
            if idx.user(uid) is None and len(s.missing_users) < 1_000_000:
                s.missing_users.add(uid)


def validate(files: OpenedSet) -> Validation:
    """Reads the whole upload once (blocking): what it holds, what is wrong, and the report
    an Admin reads before importing. Builds the index on the way."""
    problems: list[FileProblem] = []
    try:
        inputs, unused = find_inputs(files)
    except BadExport as exc:
        return Validation(problems=[exc.problem])
    by_kind = Counter(i.kind for i in inputs)
    warnings = list(unused)
    if not by_kind["tickets"]:
        problems.append(FileProblem("", "No tickets file found. Upload the tickets file of "
                                    "Zendesk's full JSON export (or its ZIP)."))  # fmt: skip
    if problems:
        return Validation(problems=problems, kinds=_kinds(files, inputs))
    building, db = _new_index()
    stats = _Stats()
    try:
        _load_directory(db, files, inputs)
        idx = ExportIndex(building, db)
        has_users, has_orgs = by_kind["users"] > 0, by_kind["organizations"] > 0
        for k, inp in enumerate(inputs):
            if inp.kind != "tickets":
                continue
            for pos, v in _records(files, inp):
                if not is_ticket(v):
                    stats.unsupported += 1
                    continue
                tid = int(v["id"])
                if db.execute("SELECT 1 FROM tickets WHERE id = ?", (tid,)).fetchone():
                    stats.duplicates += 1
                    continue
                db.execute("INSERT INTO tickets VALUES (?,?,?)", (tid, k, pos))
                if str(v.get("status") or "") == parse.SKIPPED_STATUS:
                    stats.deleted += 1
                    continue
                _scan_ticket(stats, v, idx, has_users, has_orgs)
        db.commit()
        users = _user_counts(db)
        orgs, groups, defs = idx.count("orgs"), idx.count("groups_"), idx.fields()
    except BadExport as exc:
        db.close()
        building.unlink(missing_ok=True)
        return Validation(problems=[exc.problem], kinds=_kinds(files, inputs))
    except BaseException:
        db.close()
        building.unlink(missing_ok=True)
        raise
    key = index_key(files.prefix, files.raw)
    _publish(building, db, key)
    if len(stats.hosts) > 1:
        problems.append(FileProblem("", "These files come from more than one Zendesk account ("
                                    + ", ".join(sorted(stats.hosts)) + "). Upload one account's "
                                    "export at a time."))  # fmt: skip
    if stats.tickets == 0 and not problems:
        problems.append(FileProblem("", "The tickets file holds no tickets to import."))
    held, noted = bad_links_result(stats.bad_links, stats.bad_samples, files.accepted)
    problems += held
    warnings += noted
    warnings += _warnings(stats, by_kind, users, defs)
    report = _report(stats, inputs, users, orgs, groups, defs, by_kind)
    counts = {
        "contacts": users["end_users"],
        "tickets": stats.tickets,
        "articles": 0,
        "replies": 0,
        "groups": groups or len(stats.group_ids),
    }
    return Validation(problems=problems, counts=counts, kinds=_kinds(files, inputs),
                      warnings=warnings, report=report)  # fmt: skip


def _kinds(files: OpenedSet, inputs: Sequence[Input]) -> dict[int, str]:
    out: dict[int, str] = {}
    for inp in inputs:
        out[inp.file] = "zip" if inp.member else inp.kind
    for i in range(len(files.files)):
        out.setdefault(i, "unused")
    return out


def _user_counts(db: sqlite3.Connection) -> dict[str, int]:
    rows = dict(db.execute("SELECT role, count(*) FROM users GROUP BY role").fetchall())
    return {
        "users": sum(int(v) for v in rows.values()),
        "end_users": int(rows.get("end-user", 0)),
        "agents": int(rows.get("agent", 0)) + int(rows.get("admin", 0)),
    }


def _warnings(s: _Stats, by_kind: Counter[str], users: Mapping[str, int],
              defs: Mapping[int, Mapping[str, Any]]) -> list[str]:  # fmt: skip
    out: list[str] = []
    if s.comments_absent_count:
        out.append(f"{s.comments_absent_count} tickets have no comments in the export (Zendesk "
                   "leaves them out of tickets over 1 MB): they will be imported incomplete, "
                   "with their description only, and listed in the run's failures.")  # fmt: skip
    if not by_kind["users"]:
        out.append("No users file: comment authors and agents show as unknown, and "
                   "requesters have no name or email but their Zendesk id.")  # fmt: skip
    elif s.missing_users:
        out.append(f"{len(s.missing_users)} users the tickets name aren't in the users file: "
                   "their messages show an unknown author.")  # fmt: skip
    if not by_kind["organizations"]:
        out.append("No organizations file: contacts get no company.")
    elif s.missing_orgs:
        out.append(f"{len(s.missing_orgs)} organizations the tickets name aren't in the "
                   "organizations file.")  # fmt: skip
    if not by_kind["groups"] and s.group_ids:
        out.append(f"No groups file: the {len(s.group_ids)} Zendesk groups are shown by id for "
                   "the team mapping.")  # fmt: skip
    if s.field_ids and not defs:
        out.append("No ticket fields file: custom field values are kept under the field's id.")
    elif s.field_ids - set(defs):
        out.append(f"{len(s.field_ids - set(defs))} custom fields used on tickets have no "
                   "definition in the fields file: kept under their id.")  # fmt: skip
    odd = Counter(str(d.get("type")) for d in defs.values()
                  if d.get("type") in _UNSUPPORTED_FIELD_TYPES)  # fmt: skip
    if odd:
        out.append("Custom field types kept as plain text: "
                   + ", ".join(f"{t} ({n})" for t, n in sorted(odd.items())) + ".")  # fmt: skip
    if s.unsupported:
        out.append(f"{s.unsupported} records in the tickets file aren't tickets: not imported.")
    if s.duplicates:
        out.append(f"{s.duplicates} tickets appear more than once in the files: imported once.")
    if s.deleted:
        out.append(f"{s.deleted} deleted tickets in the export are skipped.")
    if s.attachments_unusable:
        out.append(f"{s.attachments_unusable} attachments point outside Zendesk's file hosts: "
                   "kept as links, not copied.")  # fmt: skip
    if s.attachments:
        out.append(
            f"{s.attachments} attachments are downloaded without credentials: an "
            "account that requires sign-in to download them keeps them as links."
        )
    out.append(NOT_IN_EXPORT)
    if not users.get("agents") and by_kind["users"]:
        out.append("The users file lists no agents.")
    return out


def _report(s: _Stats, inputs: Sequence[Input], users: Mapping[str, int], orgs: int,
            groups: int, defs: Mapping[int, Mapping[str, Any]],
            by_kind: Counter[str]) -> dict[str, Any]:  # fmt: skip
    """The discovery report kept on the upload (`settings.validation.report`)."""
    return {
        "format": FORMAT_ID,
        "account": next(iter(s.hosts)) if len(s.hosts) == 1 else None,
        "inputs": [i.as_json() for i in inputs],
        "files": dict(by_kind),
        "tickets": s.tickets,
        "deleted_tickets": s.deleted,
        "duplicate_tickets": s.duplicates,
        "unsupported_records": s.unsupported,
        "comments": s.comments,
        "public_comments": s.public,
        "private_notes": s.private,
        "attachments": s.attachments,
        "attachments_not_copyable": s.attachments_unusable,
        "attachments_bad_link": s.bad_links,
        "users": users.get("users", 0),
        "end_users": users.get("end_users", 0),
        "agents": users.get("agents", 0),
        "organizations": orgs,
        "groups": groups,
        "group_ids": sorted(s.group_ids)[:5000],
        "tags": len(s.tags),
        "custom_fields_used": len(s.field_ids),
        "field_definitions": len(defs),
        "field_types": dict(Counter(str(d.get("type")) for d in defs.values())),
        "statuses": dict(s.statuses),
        "priorities": dict(s.priorities),
        "channels": dict(s.channels),
        "first_created_at": s.first.isoformat() if s.first else None,
        "last_created_at": s.last.isoformat() if s.last else None,
        "missing_users": len(s.missing_users),
        "missing_organizations": len(s.missing_orgs),
        "unknown_authors": s.unknown_authors,
        "incomplete": {
            "comments_absent": s.comments_absent_count,
            "ticket_ids": s.comments_absent,
        },
    }


# The connector


def _allowed(url: str) -> bool:
    parts = safe_urlsplit(url)
    if parts is None:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host.endswith(h) for h in FILE_HOSTS)


class _Fields:
    """Field definitions by id; a field the export has no definition for keeps its values
    under its id ("Zendesk field 123"), never dropped."""

    def __init__(self, defs: Mapping[int, Mapping[str, Any]]) -> None:
        self._defs = {fid: parse.field_of(d) for fid, d in defs.items()}

    def get(self, fid: int, /) -> parse.Field | None:
        return self._defs.get(fid) or parse.Field(f"Zendesk field {fid}")


class _Users:
    def __init__(self, idx: ExportIndex) -> None:
        self._idx = idx

    def get(self, uid: int, /) -> parse.User | None:
        return self._idx.user(uid)


class _Orgs:
    def __init__(self, idx: ExportIndex) -> None:
        self._idx = idx

    def get(self, oid: int, /) -> str | None:
        return self._idx.org(oid)


INFER_SAMPLE = 2000  # records looked at to infer user and organization field kinds


class ZendeskExportConnector(FileImportSource):
    """Pages of contacts (end-users) and tickets (with their comments) from the export.
    Agents are never made contacts or members: they are authors on messages, matched to
    CeDesk members by email the usual way (D-7)."""

    status_map = parse.STATUS_MAP

    def __init__(self, files: OpenedSet, settings: Mapping[str, Any]) -> None:
        super().__init__(files, settings, source="zendesk")
        report = (settings.get("validation") or {}).get("report") or {}
        self.report: Mapping[str, Any] = report
        self.inputs = [Input.of(raw) for raw in report.get("inputs") or []]
        self.failures = rules.RecordFailures()
        self._index: ExportIndex | None = None
        self._dir: Directory | None = None
        self.http_guard: Guard | None = None  # tests replace the address check

    # Lookups

    def index(self) -> ExportIndex:
        if self._index is None:
            key = index_key(self.files.prefix, self.files.raw)
            self._index = open_index(self.files, self.inputs, key)
        return self._index

    def directory(self) -> Directory:
        if self._dir is None:
            idx = self.index()
            host = str(self.report.get("account") or "zendesk.com")
            self._dir = Directory(host, _Users(idx), _Orgs(idx), _Fields(idx.fields()))
        return self._dir

    # FileImportSource

    def warnings(self) -> list[str]:
        return list(super().warnings())

    def read_groups(self) -> Sequence[Group]:
        if any(i.kind == "groups" for i in self.inputs):
            if self._index is not None:
                return [Group(str(gid), name) for gid, name in self._index.groups()]
            found: dict[int, str] = {}  # read from the small groups file(s), not the index
            for value in self._small("groups"):
                gid = as_int(value.get("id"))
                if gid is not None and gid not in found:
                    found[gid] = str(value.get("name") or gid)
            return [Group(str(g), n) for g, n in sorted(found.items(), key=lambda x: (x[1], x[0]))]
        return [Group(str(g), f"Zendesk group {g}") for g in self.report.get("group_ids") or []]

    def read_page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        if kind == "contacts":
            return self._walk("users", cursor, self._contact)
        if kind == "tickets":
            return self._walk("tickets", cursor, self._ticket)
        return Page([], None)  # articles, replies: not in Zendesk's exports (warned)

    def _walk(self, kind: str, cursor: Mapping[str, Any] | None, build: Any) -> Page[Any]:
        """Records of every input of `kind`, in upload order. The cursor is the input's
        number and the reader's place in it."""
        mine = [k for k, i in enumerate(self.inputs) if i.kind == kind]
        at = dict(cursor or {})
        k = int(at.get("input", mine[0] if mine else 0))
        place = at.get("at")
        items: list[Any] = []
        while k in mine:
            inp = self.inputs[k]
            records, after = self._take(inp, place)
            for pos, value in records:
                made = build(k, pos, value)
                if made is not None:
                    items.append(made)
            if after is None:
                later = [m for m in mine if m > k]
                k, place = (later[0], None) if later else (-1, None)
                if k == -1:
                    return Page(items, None)
            else:
                place = after
            if items:
                return Page(items, {"input": k, "at": place})
        return Page(items, None)

    def _take(self, inp: Input, place: Any) -> tuple[list[tuple[int, Any]], Any]:
        if inp.how == "api":
            values = _api_list(self.files, inp)
            start = int(place or 0)
            chunk = values[start : start + rules.PAGE_MAX]
            end = start + len(chunk)
            return list(enumerate(chunk, start)), (end if end < len(values) else None)
        records, after = self.take(inp.file, inp.member, inp.how, place)
        return [(r.next_offset, r.value) for r in records], after

    def _contact(self, k: int, pos: int, value: Any) -> Contact | None:
        uid = as_int(value.get("id")) if isinstance(value, Mapping) else None
        if uid is None or value.get("role") != "end-user":
            return None  # agents and admins are identities on messages, not contacts
        found = parse.contact(self.directory(), str(uid), parse.user_of(value))
        values = parse.custom_values(value.get("user_fields"))
        return dataclasses.replace(found, attributes=values) if values else found

    # Phase 5: field definitions and companies

    async def field_definitions(self) -> list[SourceField]:
        return await in_file_thread(self.read_definitions)

    async def companies(self) -> list[SourceCompany]:
        return await in_file_thread(self.read_companies)

    def read_definitions(self) -> list[SourceField]:
        """Ticket fields from the ticket fields file when there is one. User and organization
        fields aren't in Zendesk's export: they are inferred from the values of the first
        `INFER_SAMPLE` records (all booleans: checkbox; all numbers: number; else text), so
        a dropdown comes as text."""
        if self._index is not None:
            defs = list(self._index.fields().values())
        else:  # the small ticket fields file(s): the dry run never builds the whole index
            seen: dict[int, Mapping[str, Any]] = {}
            for v in self._small("ticket_fields"):
                fid = as_int(v.get("id"))
                if fid is not None and fid not in seen:
                    keep = {k: v.get(k) for k in ("title", "raw_title", "type",
                                                  "custom_field_options")}  # fmt: skip
                    seen[fid] = {**keep, "id": fid}
            defs = [seen[k] for k in sorted(seen)]  # as the index lists them (by id)
        out = [parse.ticket_field(d) for d in defs]
        for kind, entity, key in (("users", "contact", "user_fields"),
                                  ("organizations", "company", "organization_fields")):  # fmt: skip
            samples: list[Mapping[str, Any]] = []
            for inp in (i for i in self.inputs if i.kind == kind):
                for _, value in _records(self.files, inp):
                    if isinstance(value, Mapping) and isinstance(value.get(key), Mapping):
                        if kind != "users" or value.get("role") == "end-user":
                            samples.append(value[key])
                    if len(samples) >= INFER_SAMPLE:
                        break
                if len(samples) >= INFER_SAMPLE:
                    break
            out += fields_rules.infer(entity, samples)
        return out

    def _small(self, kind: str) -> Iterator[Mapping[str, Any]]:
        """The records of the small inputs (groups, ticket fields), read directly (review
        finding 1.F2: on the API host the index would re-read every big file)."""
        for inp in (i for i in self.inputs if i.kind == kind):
            for _, value in _records(self.files, inp):
                if isinstance(value, Mapping):
                    yield value

    def read_companies(self) -> list[SourceCompany]:
        out: list[SourceCompany] = []
        for inp in (i for i in self.inputs if i.kind == "organizations"):
            for _, value in _records(self.files, inp):
                if isinstance(value, Mapping) and as_int(value.get("id")) is not None:
                    out.append(parse.company(value))
        return out

    def _ticket(self, k: int, pos: int, value: Any) -> Ticket | None:
        if not is_ticket(value):
            rules.loss("record_unsupported")
            return None
        tid = int(value["id"])
        if str(value.get("status") or "") == parse.SKIPPED_STATUS:
            return None
        if self.index().first_seen(tid) not in (None, (k, pos)):
            return None  # the same ticket again (the export's oversized-tickets file)
        raw = value.get("comments")
        comments = [c for c in raw if isinstance(c, Mapping)] if isinstance(raw, list) else []
        d = self.directory()
        if not comments:
            rules.loss("comments_absent")
            self.failures.incomplete("ticket", str(tid), COMMENTS_ABSENT)
        for c in comments:
            a = as_int(c.get("author_id"))
            if a is None or d.users.get(a) is None:
                rules.loss("author_unknown")
        return parse.ticket(d, value, comments, self.failures)

    async def fetch(self, attachment: Attachment, limit: int) -> bytes | None:
        """Only from Zendesk's file hosts, with no credentials; a refusal or a sign-in page
        is `file_no_access`."""
        url = attachment.url or ""
        if not _allowed(url):
            raise rules.FileUnusable("file_no_access")
        http = SourceHttp("", headers={}, guard=self.http_guard, transport=self.http_transport,
                          label="Zendesk")  # fmt: skip
        data = await http.download(url, limit, hosts=_allowed, refused="file_no_access")
        if data is not None and _looks_like_sign_in(data, attachment.mime):
            raise rules.FileUnusable("file_no_access")
        return data

    def close(self) -> None:
        if self._index is not None:
            self._index.close()
            self._index = None
        super().close()


def _looks_like_sign_in(data: bytes, mime: str | None) -> bool:
    """Zendesk answers a file that needs sign-in with its HTML sign-in page."""
    if (mime or "").startswith("text/html"):
        return False
    head = data[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html"))


class ZendeskExportFormat:
    id = FORMAT_ID
    label = LABEL
    sources: tuple[str, ...] = ("zendesk",)

    def validate(self, files: OpenedSet) -> Validation:
        return validate(files)

    def connector(self, files: OpenedSet, settings: Mapping[str, Any]) -> FileImportSource:
        return ZendeskExportConnector(files, settings)


FORMAT = ZendeskExportFormat()


def register() -> None:
    """Offers the format (the API refuses it while `CEDESK_IMPORT_ZENDESK_EXPORT` is off)."""
    FILE_FORMATS[FORMAT_ID] = FORMAT


register()
