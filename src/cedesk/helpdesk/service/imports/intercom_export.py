"""The Intercom export importer (Intercom plan I-3, I-4, I-5): conversations and what goes with
them, read from files the customer exported from Intercom, with no Intercom credential.

Format `intercom-cloud-export-v1`, offered while `CEDESK_IMPORT_INTERCOM_EXPORT` is on. The
expected upload is a ZIP of the folder Intercom's cloud-storage export wrote (Settings > Data
> Imports & exports > Export conversations data to cloud storage), JSON or JSON Lines in the
REST API's record shapes, with the files under `attachments/<conversation id>/<part id>/`.
What the importer reads, every file (or ZIP member) recognised by its first record, never
by its name:

| Kind | Recognised by | Used for |
|---|---|---|
| conversations | `type: conversation` (or `conversation_parts` and `source`) | tickets |
| tickets | `type: ticket` with `ticket_parts` or `ticket_attributes` | tickets (Intercom Tickets) |
| admins | `type: admin` (the teammate export, or a saved `GET /admins`) | authors, assignees |
| contacts | `type: contact` (a saved `GET /contacts`), a CSV with an id, the Users CSV | contacts |
| companies | `type: company`, or a CSV with id, name and a company column | companies |
| data_attributes | `type: data_attribute` (a saved `GET /data_attributes`) | field plan |
| teams | `type: team` (a saved `GET /teams`) | team names |
| macros, articles, collections | `type: macro` / `article` / `collection` | replies, articles |
| attachment files | `attachments/<conversation>/<part>/<name>` | the messages' files |

A file can be a JSON array, JSON Lines (one record a line), one JSON object (a record, or a
list wrapper such as `{"type": "conversation.list", "conversations": [...]}`), or CSV
(contacts and companies only). Big files are read record by record; a whole JSON object is
read only when it is under `WHOLE_MAX`. Saved API responses (macros, articles, data
attributes, teams) are optional: the customer makes them with their own token outside CeDesk
(H-5); without them the import goes on and the report says what wasn't provided.

Records are mapped by `intercom_parse`, as the API importer maps them, with the same ids:
conversation id -> ticket `source_id`, part id -> message id, contact id -> contact map,
company id -> company. An API import and an export import of one Intercom workspace
therefore meet on the same CeDesk records (`intercom_account.py` makes sure it is one).

Not verified against a real export (none was available; H-2): the cloud export's file names,
whether its files are arrays or lines, whether notes are in it (the report says whether any
were found), whether Intercom Tickets appear in it, the attachment folder layout, and the
columns of Intercom's contacts and companies CSV exports (the CSV readers accept a few
likely names and report what they didn't recognise). Everything else follows Intercom's
documented REST schemas (API 2.14-2.18).

Large uploads: an on-disk SQLite index (in the temp folder, one per upload and host, as the
Zendesk export's) holds contacts, admins, companies, teams, attachment members and where each
conversation's newest copy is; it is built at validation and again on a worker host that
doesn't have it, and removed when the upload is deleted (`forget_index`).
"""

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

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
    Article,
    Attachment,
    Contact,
    Group,
    Message,
    Page,
    Reply,
    SourceCompany,
    SourceField,
    Ticket,
)
from cedesk.helpdesk.service.imports import export_reader as reader
from cedesk.helpdesk.service.imports import intercom_account
from cedesk.helpdesk.service.imports import intercom_parse as parse
from cedesk.helpdesk.service.imports.file_source import (
    FILE_FORMATS,
    MEMBER_URL,
    FileImportSource,
    OpenedSet,
    Validation,
    in_file_thread,
)
from cedesk.helpdesk.service.imports.http import SourceHttp, bad_link, safe_urlsplit, when

FORMAT_ID = intercom_account.EXPORT_FORMAT
LABEL = "Intercom export"
HEAD_BYTES = 64 * 1024
WHOLE_MAX = 64 * 1024 * 1024  # one JSON object (a list wrapper, a pretty-printed record)
INDEX_VERSION = "1"
INDEX_KEEP_SECONDS = 3 * 24 * 3600
INFER_SAMPLE = 2000  # contacts and companies looked at to infer field kinds (no definitions)
LIST_MAX = 200  # ids kept in the report per problem
FILE_HOSTS = (".intercomcdn.com", ".intercomcdn.eu", ".intercom-attachments.com",
              ".intercom.io")  # fmt: skip
"""Hosts a file link in the export may be fetched from (no credential is ever sent). The
export's own files are used first; a link is only a fallback."""

KINDS = ("conversations", "tickets", "admins", "contacts", "companies", "data_attributes",
         "teams", "macros", "articles", "collections")  # fmt: skip
_TYPES = {"conversation": "conversations", "ticket": "tickets", "admin": "admins",
          "contact": "contacts", "user": "contacts", "lead": "contacts",
          "company": "companies", "data_attribute": "data_attributes", "team": "teams",
          "macro": "macros", "article": "articles", "collection": "collections"}  # fmt: skip
_LIST_KEYS = ("conversations", "tickets", "admins", "contacts", "companies", "teams", "data")
_ATTACHMENT = re.compile(r"(?:^|/)attachments/([^/]+)/([^/]+)/([^/]+)$")
_CSV_ID = ("id", "intercom id", "intercom_id", "intercom user id", "intercom contact id",
           "intercom company id", "contact id")  # fmt: skip
_CSV_EMAIL = ("email", "email address")
_CSV_NAME = ("name", "full name", "company name")
_CSV_PHONE = ("phone", "phone number")
_CSV_ROLE = ("role", "type", "contact type", "user type")
_CSV_COMPANY = ("company", "company name", "company id")
_CSV_WORKSPACE = ("workspace id", "workspace_id", "app id", "app_id")
_CSV_BODY = ("body_plain_text", "body_markdown", "body_html")  # a macros CSV, never a company
# Without one of these, `id,name` could be any list (groups, tags): not read as companies.
_CSV_COMPANY_HINT = ("website", "company website", "company name", "company id",
                     "intercom company id")  # fmt: skip
_CSV_USERS = ("email", "user id")  # Intercom's Users export has no id column of its own
_CSV_KNOWN = (*_CSV_ID, *_CSV_EMAIL, *_CSV_NAME, *_CSV_PHONE, *_CSV_ROLE, *_CSV_COMPANY,
              *_CSV_WORKSPACE, "created at", "signed up", "last seen", "website",
              "company website")  # fmt: skip

NOTES_ABSENT = (
    "No internal notes were found in the conversations: Intercom's export may leave them out. "
    "Check one conversation that has a note in Intercom."
)
PARTS_ABSENT = "Intercom's export has no conversation parts for this conversation."
PARTS_SHORT = "Intercom's export has fewer parts than the conversation has ({have} of {total})."
NOT_PROVIDED = (
    "{what} weren't in the upload: none are imported. They are optional; a CSV of them "
    "isn't read (a saved API response can be added, or use the API import)."
)


# What each input holds


@dataclass(frozen=True)
class Input:
    """One file (or ZIP member) and what it holds. `how`: ndjson | json_array | whole | api |
    csv (`api`: a list wrapper read whole, its list under `key`)."""

    file: int
    member: str | None
    name: str
    how: str
    kind: str
    key: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {"file": self.file, "member": self.member, "name": self.name, "how": self.how,
                "kind": self.kind, "key": self.key}  # fmt: skip

    @classmethod
    def of(cls, raw: Mapping[str, Any]) -> "Input":
        return cls(int(raw["file"]), raw.get("member"), str(raw["name"]), str(raw["how"]),
                   str(raw["kind"]), raw.get("key"))  # fmt: skip


def kind_of(value: Any) -> str | None:
    """The kind of an Intercom record, or None."""
    if not isinstance(value, Mapping) or value.get("id") is None:
        return None
    found = _TYPES.get(str(value.get("type") or ""))
    if found == "tickets" and not ({"ticket_parts", "ticket_attributes", "ticket_type"}
                                   & set(value)):  # fmt: skip
        return None
    if found is not None:
        return found
    if "conversation_parts" in value and "source" in value:
        return "conversations"
    if "help_center_id" in value and "name" in value and "title" not in value:
        return "collections"  # `GET /help_center/collections` items carry no `type`
    if str(value.get("role") or "") in ("user", "lead"):
        return "contacts"
    return None


def _wrapper_key(value: Any) -> str | None:
    """The list key of a saved API response (`{"type": "admin.list", "admins": [...]}`)."""
    if not isinstance(value, Mapping) or kind_of(value) is not None:
        return None
    for key in _LIST_KEYS:
        if isinstance(value.get(key), list):
            return key
    return None


def _csv_kind(header: Sequence[str]) -> str | None:
    names = {h.strip().lower() for h in header}
    if names & set(_CSV_BODY):
        return None
    if not names & set(_CSV_ID):
        return "contacts" if set(_CSV_USERS) <= names else None
    if names & set(_CSV_EMAIL) or names & set(_CSV_ROLE):
        return "contacts"
    if names & {"name", "company name"} and names & set(_CSV_COMPANY_HINT):
        return "companies"
    return None


def _stray(member: str) -> bool:
    parts = member.replace("\\", "/").split("/")
    return "__MACOSX" in parts[:-1] or parts[-1].startswith(".") or parts[-1] in (
        "Thumbs.db", "desktop.ini")  # fmt: skip


def attachment_of(member: str) -> tuple[str, str, str] | None:
    """(conversation id, part id, file name) of a member under `attachments/`, else None."""
    found = _ATTACHMENT.search(member.replace("\\", "/"))
    if found is None:
        return None
    return found.group(1), found.group(2), unquote(found.group(3))


def _whole(files: OpenedSet, i: int, member: str | None) -> Any:
    label = files.files[i].name
    with files.stream(i, member) as stream:
        data = stream.read(WHOLE_MAX + 1)
    if len(data) > WHOLE_MAX:
        raise BadExport(FileProblem(label, "This JSON file is one object too big to read whole. "
                                    "Export it as JSON Lines (one record a line).",
                                    member=member))  # fmt: skip
    try:
        return json.loads(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise BadExport(FileProblem(label, "This file is not UTF-8 text.", member=member)) from None
    except json.JSONDecodeError as exc:
        raise BadExport(FileProblem(label, f"This file is not valid JSON ({exc.msg}).",
                                    line=exc.lineno, member=member)) from None  # fmt: skip


def records(files: OpenedSet, inp: Input, place: Any = None) -> Iterator[tuple[Any, Any, Any]]:
    """(position, value, place after it) of each record of an input from `place`. The
    position is unique within the input; the place is what a cursor keeps to resume."""
    label = files.files[inp.file].name
    if inp.how in ("whole", "api"):
        value = _whole(files, inp.file, inp.member)
        values = [value] if inp.how == "whole" else list(value.get(inp.key or "") or [])
        start = int(place or 0)
        for n, v in enumerate(values[start:], start):
            yield n, v, n + 1
        return
    at = dict(place or {})
    with files.stream(inp.file, inp.member) as stream:
        if inp.how == "ndjson":
            it = reader.ndjson(stream, files.limits, file=label, member=inp.member,
                               offset=int(at.get("offset") or 0),
                               line=int(at.get("line") or 0))  # fmt: skip
        elif inp.how == "json_array":
            it = reader.json_array(stream, files.limits, file=label, member=inp.member,
                                   offset=int(at.get("offset") or 0),
                                   index=int(at.get("index") or 0))  # fmt: skip
        else:
            header = at.get("header")
            it = reader.csv_rows(stream, files.limits, file=label, member=inp.member,
                                 offset=int(at.get("offset") or 0),
                                 header=tuple(header) if header else None)  # fmt: skip
        for r in it:
            after: dict[str, Any] = {"offset": r.next_offset, "index": r.index}
            if r.line is not None:
                after["line"] = r.line
            if r.header is not None:
                after["header"] = list(r.header)
            yield r.next_offset, r.value, after


def _detect(files: OpenedSet, i: int, member: str | None) -> tuple[Input | None, str | None]:
    """What one file or member holds: (input, None) or (None, why it isn't used). A stray
    member (hidden, system, empty, unknown) of a ZIP is noted, never refused; a file
    uploaded on its own is checked strictly."""
    label = files.files[i].name
    name = member or label
    if member is not None and _stray(member):
        return None, f"{name}: a hidden or system file; not used."
    with files.stream(i, member) as stream:
        head = stream.read(HEAD_BYTES)
    text = head.removeprefix(reader.BOM).lstrip()
    if not text:
        if member is not None:
            return None, f"{name}: empty; not used."
        raise BadExport(FileProblem(label, "The file is empty.", member=member))
    if text[:1] == b"[":
        probe = Input(i, member, name, "json_array", "")
        first = next((v for _, v, _ in records(files, probe)), None)
        return _known(probe, first, member, label)
    if text[:1] == b"{":
        probe = Input(i, member, name, "ndjson", "")
        try:
            first = next((v for _, v, _ in records(files, probe)), None)
        except BadExport:  # one JSON object over several lines
            first = _whole(files, i, member)
            probe = Input(i, member, name, "whole", "")
        key = _wrapper_key(first)
        if key is not None:
            if probe.how == "ndjson":
                first = _whole(files, i, member)  # a wrapper is one object: read it whole
            probe = Input(i, member, name, "api", "", key)
            items = first.get(key) if isinstance(first, Mapping) else None
            listed = items if isinstance(items, list) else []
            # The first item that says what it is (a data attribute list starts with
            # built-in attributes, which have no id).
            first = next((x for x in listed if kind_of(x) is not None), listed[0] if listed
                         else None)  # fmt: skip
            if first is None:
                return None, f"{name}: a saved list with no records; not used."
        return _known(probe, first, member, label)
    probe = Input(i, member, name, "csv", "")
    try:
        row = next(iter(reader.csv_rows(io.BytesIO(head), files.limits, file=label,
                                        member=member)), None)  # fmt: skip
    except BadExport:
        row = None
    if row is not None and row.header and (kind := _csv_kind(row.header)) is not None:
        return replace(probe, kind=kind), None
    if member is not None:
        return None, f"{name}: not an Intercom export file this importer reads; not used."
    raise BadExport(FileProblem(label, "This isn't an Intercom export file this importer reads "
                                "(JSON, JSON Lines, or a contacts or companies CSV; export with "
                                "all columns).",
                                member=member))  # fmt: skip


def _known(
    probe: Input, first: Any, member: str | None, label: str
) -> tuple[Input | None, str | None]:
    kind = kind_of(first)
    if kind is None:
        if first is None and member is None:
            raise BadExport(FileProblem(label, "The file holds no records.", member=member))
        return None, f"{probe.name}: not an Intercom export file this importer reads; not used."
    return replace(probe, kind=kind), None


def find_inputs(files: OpenedSet) -> tuple[list[Input], list[tuple[int, str]], list[str]]:
    """The inputs, the attachment members (file index, member), and notes on what isn't
    used. Raises `BadExport` for a file that can't be read at all."""
    inputs: list[Input] = []
    attached: list[tuple[int, str]] = []
    unused: list[str] = []
    for i in range(len(files.files)):
        members: list[str | None] = [None]
        if files.is_zip(i):
            _, entries = files.zip(i)
            members = [e.name for e in entries if not e.name.endswith("/")]
        for member in members:
            if member is not None and attachment_of(member) and not _stray(member):
                attached.append((i, member))
                continue
            found, why = _detect(files, i, member)
            if found is not None:
                inputs.append(found)
            elif why:
                unused.append(why)
    return inputs, attached, unused


# The index: lookups kept on disk


_INDEX_LOCK = threading.Lock()
_SCHEMA = """
CREATE TABLE records (kind TEXT, id TEXT, value TEXT, PRIMARY KEY (kind, id));
CREATE TABLE convs (id TEXT PRIMARY KEY, input INTEGER, pos TEXT, updated INTEGER);
CREATE TABLE files (conv TEXT, part TEXT, name TEXT, file INTEGER, member TEXT);
CREATE INDEX files_by_part ON files (conv, part);
"""
_KEEP = {
    "contacts": ("id", "type", "role", "email", "name", "phone", "external_id", "workspace_id",
                 "created_at", "signed_up_at", "last_seen_at", "location", "companies",
                 "custom_attributes"),
    "admins": ("id", "name", "email", "team_ids"),
    "companies": ("id", "name", "company_id", "app_id", "website", "industry", "size", "plan",
                  "monthly_spend", "user_count", "remote_created_at", "custom_attributes",
                  "tags"),
    "teams": ("id", "name"),
    "collections": ("id", "name"),
}  # fmt: skip


def index_dir() -> Path:
    return Path(tempfile.gettempdir()) / "cedesk-import-index"


def index_key(prefix: str, files: Sequence[Mapping[str, Any]]) -> str:
    seed = json.dumps(["intercom", INDEX_VERSION, prefix,
                       [str(f.get("sha256") or "") for f in files]])  # fmt: skip
    return "ic-" + hashlib.sha256(seed.encode()).hexdigest()[:40]


class ExportIndex:
    def __init__(self, path: Path, db: sqlite3.Connection | None = None) -> None:
        self.path = path
        self.db = db or sqlite3.connect(str(path), check_same_thread=False)

    def close(self) -> None:
        self.db.close()

    def get(self, kind: str, rid: str) -> Mapping[str, Any] | None:
        row = self.db.execute("SELECT value FROM records WHERE kind = ? AND id = ?",
                              (kind, rid)).fetchone()  # fmt: skip
        return None if row is None else json.loads(row[0])

    def all(self, kind: str) -> Iterator[Mapping[str, Any]]:
        for row in self.db.execute("SELECT value FROM records WHERE kind = ? ORDER BY id", (kind,)):
            yield json.loads(row[0])

    def count(self, kind: str) -> int:
        return int(self.db.execute("SELECT count(*) FROM records WHERE kind = ?",
                                   (kind,)).fetchone()[0])  # fmt: skip

    def newest(self, cid: str) -> tuple[int, str] | None:
        row = self.db.execute("SELECT input, pos FROM convs WHERE id = ?", (cid,)).fetchone()
        return None if row is None else (int(row[0]), str(row[1]))

    def files_of(self, conv: str, part: str) -> list[tuple[str, int, str]]:
        return [(str(r[0]), int(r[1]), str(r[2])) for r in self.db.execute(
            "SELECT name, file, member FROM files WHERE conv = ? AND part = ? ORDER BY name",
            (conv, part))]  # fmt: skip

    def file_count(self) -> int:
        return int(self.db.execute("SELECT count(*) FROM files").fetchone()[0])


def _new_index() -> tuple[Path, sqlite3.Connection]:
    folder = index_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    cutoff = time.time() - INDEX_KEEP_SECONDS
    for path in folder.glob("ic-*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue
    fd, name = tempfile.mkstemp(dir=folder, prefix="ic-", suffix=".building")
    os.close(fd)
    db = sqlite3.connect(name, check_same_thread=False)
    db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;" + _SCHEMA)
    return Path(name), db


def _put(db: sqlite3.Connection, kind: str, value: Mapping[str, Any]) -> None:
    keep = _KEEP.get(kind)
    kept = {k: value.get(k) for k in keep if k in value} if keep else dict(value)
    db.execute("INSERT OR IGNORE INTO records VALUES (?,?,?)",
               (kind, str(value["id"]), json.dumps(kept)))  # fmt: skip


def _csv_record(kind: str, row: Mapping[str, Any]) -> dict[str, Any] | None:
    """A contacts or companies CSV row in the API record's shape (best effort; Intercom's
    CSV columns are not documented: unknown columns become custom attributes)."""
    lower = {str(k).strip().lower(): v for k, v in row.items() if k is not None}

    def pick(names: Sequence[str]) -> str | None:
        for n in names:
            v = lower.get(n)
            if v not in (None, ""):
                return str(v).strip()
        return None

    rid = pick(_CSV_ID)
    external = None
    users = kind == "contacts" and not set(lower) & set(_CSV_ID) and set(_CSV_USERS) <= set(lower)
    if users:  # prefixed: the customer's own ids must not meet Intercom's
        external, email = pick(("user id",)), pick(_CSV_EMAIL)
        if external:
            rid = f"user:{external}"
        elif email:
            rid = f"email:{email.lower()}"
    if not rid:
        return None
    known = (*_CSV_KNOWN, "user id") if users else _CSV_KNOWN
    custom = {str(k).strip(): v for k, v in row.items()
              if k is not None and str(k).strip().lower() not in known
              and v not in (None, "", "[]")}  # fmt: skip
    if kind == "companies":
        return {
            "type": "company",
            "id": rid,
            "name": pick(_CSV_NAME) or rid,
            "website": pick(("website", "company website")),
            "custom_attributes": custom,
        }
    role = (pick(_CSV_ROLE) or "").lower()
    out: dict[str, Any] = {
        "type": "contact", "id": rid, "email": pick(_CSV_EMAIL),
        "name": pick(("name", "full name")),
        "phone": pick(_CSV_PHONE), "role": role if role in ("user", "lead") else None,
        "workspace_id": pick(_CSV_WORKSPACE), "custom_attributes": custom,
    }  # fmt: skip
    if external:
        out["external_id"] = external
    company, company_id = pick(("company name", "company")), pick(("company id",))
    if company or company_id:
        out["companies"] = {"data": [{"id": company_id or company, "name": company}]}
    return out


def _value(inp: Input, value: Any) -> Any:
    if inp.how == "csv" and isinstance(value, Mapping):
        return _csv_record(inp.kind, value)
    return value


def _load(db: sqlite3.Connection, files: OpenedSet, inputs: Sequence[Input],
          attached: Sequence[tuple[int, str]], stats: "_Stats | None" = None) -> None:  # fmt: skip
    """Everything the index holds, in one pass over every input. `stats`: the validation's
    counters, filled on the way."""
    for k, inp in enumerate(inputs):
        for pos, raw, _ in records(files, inp):
            value = _value(inp, raw)
            if inp.kind in ("conversations", "tickets"):
                if not isinstance(value, Mapping) or kind_of(value) != inp.kind:
                    if stats is not None:
                        stats.unsupported += 1
                    continue
                cid = _conv_key(inp.kind, str(value["id"]))
                at = when(value.get("updated_at"))
                updated = int(at.timestamp()) if at else 0
                before = db.execute("SELECT updated FROM convs WHERE id = ?", (cid,)).fetchone()
                if before is None:
                    db.execute("INSERT INTO convs VALUES (?,?,?,?)", (cid, k, str(pos), updated))
                else:
                    if stats is not None:
                        stats.duplicates += 1
                    if updated >= int(before[0]):  # the newest copy wins (periodic exports)
                        db.execute("UPDATE convs SET input = ?, pos = ?, updated = ? WHERE id = ?",
                                   (k, str(pos), updated, cid))  # fmt: skip
                continue
            if not isinstance(value, Mapping) or value.get("id") is None:
                if stats is not None:
                    stats.unsupported += 1
                continue
            if inp.kind in ("contacts", "admins", "companies", "teams", "collections",
                            "data_attributes", "macros", "articles"):  # fmt: skip
                _put(db, inp.kind, value)
                if stats is not None and inp.kind == "contacts":
                    stats.contact(value)
    rows = []
    for i, member in attached:
        found = attachment_of(member)
        if found is not None:
            rows.append((found[0], found[1], found[2], i, member))
    db.executemany("INSERT INTO files VALUES (?,?,?,?,?)", rows)
    db.commit()


def _conv_key(kind: str, rid: str) -> str:
    """Conversations and Intercom Tickets have separate ids (as in the API importer)."""
    return rid if kind == "conversations" else f"ticket:{rid}"


def _publish(building: Path, db: sqlite3.Connection, key: str) -> Path:
    db.close()
    final = index_dir() / f"{key}.sqlite"
    os.replace(building, final)
    return final


def open_index(files: OpenedSet, inputs: Sequence[Input], attached: Sequence[tuple[int, str]],
               key: str) -> ExportIndex:  # fmt: skip
    final = index_dir() / f"{key}.sqlite"
    with _INDEX_LOCK:
        if not final.exists():
            building, db = _new_index()
            try:
                _load(db, files, inputs, attached)
            except BaseException:
                db.close()
                building.unlink(missing_ok=True)
                raise
            _publish(building, db, key)
        os.utime(final)
    return ExportIndex(final)


def forget_index(settings: Mapping[str, Any]) -> None:
    """Removes this host's index of an upload once its files are deleted. Other hosts' copies
    go by age (`INDEX_KEEP_SECONDS`)."""
    if settings.get("format") != FORMAT_ID:
        return
    prefix = str((settings.get("upload") or {}).get("prefix") or "")
    key = index_key(prefix, settings.get("files") or [])
    with _INDEX_LOCK:
        (index_dir() / f"{key}.sqlite").unlink(missing_ok=True)


# Validation: the discovery report


@dataclass
class _Stats:
    conversations: int = 0
    tickets: int = 0
    duplicates: int = 0
    unsupported: int = 0
    parts: Counter[str] = field(default_factory=Counter)
    notes: int = 0
    incomplete: list[str] = field(default_factory=list)
    incomplete_count: int = 0
    attachments: int = 0
    attachments_in_export: int = 0
    attachments_missing: int = 0
    bad_links: int = 0
    bad_samples: list[str] = field(default_factory=list)
    unknown_authors: int = 0
    unknown_teams: set[str] = field(default_factory=set)
    unknown_assignees: set[str] = field(default_factory=set)
    rated: int = 0
    first: datetime | None = None
    last: datetime | None = None
    statuses: Counter[str] = field(default_factory=Counter)
    accounts: set[str] = field(default_factory=set)
    roles: Counter[str] = field(default_factory=Counter)

    def dated(self, at: datetime | None) -> None:
        if at is None:
            return
        self.first = at if self.first is None or at < self.first else self.first
        self.last = at if self.last is None or at > self.last else self.last

    def contact(self, value: Mapping[str, Any]) -> None:
        self.roles[str(value.get("role") or "unknown")] += 1
        found = intercom_account.clean(value.get("workspace_id"))
        if found:
            self.accounts.add(found)


def _parts(value: Mapping[str, Any], kind: str) -> tuple[list[Mapping[str, Any]], int | None]:
    """A record's parts and the total Intercom says it has (None: not said)."""
    if kind == "tickets":
        holder = parse.as_dict(value.get("ticket_parts"))
        listed = parse.as_list(holder.get("ticket_parts"))
    else:
        holder = parse.as_dict(value.get("conversation_parts"))
        listed = parse.as_list(holder.get("conversation_parts"))
    total = holder.get("total_count")
    parts = [p for p in listed if isinstance(p, Mapping)]
    return parts, total if isinstance(total, int) and not isinstance(total, bool) else None


def _scan(s: _Stats, idx: ExportIndex, kind: str, v: Mapping[str, Any], has_admins: bool,
          teams: set[str]) -> None:  # fmt: skip
    if kind == "tickets":
        s.tickets += 1
        s.statuses[str(parse.as_dict(v.get("ticket_state")).get("category")
                       or v.get("ticket_state") or "")] += 1  # fmt: skip
    else:
        s.conversations += 1
        s.statuses[str(v.get("state") or "")] += 1
    s.dated(when(v.get("created_at")))
    parts, total = _parts(v, kind)
    if (kind == "conversations" and "conversation_parts" not in v) or (
            total is not None and total > len(parts)):  # fmt: skip
        s.incomplete_count += 1
        if len(s.incomplete) < LIST_MAX:
            s.incomplete.append(str(v["id"]))
    if parse.as_dict(v.get("conversation_rating")).get("rating") is not None:
        s.rated += 1
    team = parse.source_id(v.get("team_assignee_id"))
    if team and team not in teams:
        s.unknown_teams.add(team)
    assignee = parse.source_id(v.get("admin_assignee_id"))
    if has_admins and assignee and idx.get("admins", assignee) is None:
        s.unknown_assignees.add(assignee)
    cid = str(v["id"])
    src = parse.as_dict(v.get("source"))
    everything = ([("source", src)] if kind == "conversations" and src else []) + [
        (str(p.get("id") or ""), p) for p in parts]  # fmt: skip
    for where, p in everything:
        ptype = str(p.get("part_type") or ("source" if where == "source" else ""))
        s.parts[ptype] += 1
        if ptype in ("note", "note_and_reopen"):
            s.notes += 1
        author = parse.as_dict(p.get("author"))
        aid = parse.source_id(author.get("id"))
        if has_admins and author.get("type") == "admin" and aid and idx.get("admins", aid) is None:
            s.unknown_authors += 1
        part_id = str(src.get("id") or "") if where == "source" else where
        raw_files = [a for a in parse.as_list(p.get("attachments")) if isinstance(a, Mapping)]
        present = {name for name, _, _ in idx.files_of(cid, part_id)} if part_id else set()
        s.attachments_in_export += len(present)
        for a in raw_files:
            s.attachments += 1
            url = str(a.get("url") or "")
            if _link(a) and bad_link(url) and _file_name(a) not in present:
                s.bad_links += 1
                if len(s.bad_samples) < SAMPLES_SHOWN:
                    s.bad_samples.append(link_sample(f"conversation {cid}", url))
            if _file_name(a) not in present and not _link(a):
                s.attachments_missing += 1


def _file_name(raw: Mapping[str, Any]) -> str:
    name = str(raw.get("name") or "").strip()
    if name:
        return name
    url = str(raw.get("url") or "")
    if not url:
        return ""
    parts = safe_urlsplit(url)
    return unquote(parts.path.rsplit("/", 1)[-1]) if parts else "attachment"


def _link(raw: Mapping[str, Any]) -> str | None:
    url = str(raw.get("url") or "")
    return url if url.startswith("https://") else None


def validate(files: OpenedSet) -> Validation:
    """Reads the whole upload once (blocking): what it holds, what is wrong, and the report
    an Admin reads before importing. Builds the index on the way."""
    try:
        inputs, attached, unused = find_inputs(files)
    except BadExport as exc:
        return Validation(problems=[exc.problem])
    by_kind = Counter(i.kind for i in inputs)
    kinds = _kinds(files, inputs, attached)
    talks = bool(by_kind["conversations"] or by_kind["tickets"])
    # Only CSVs uploaded on their own may come without conversations: a ZIP or JSON upload
    # with none is most likely an export that wasn't read.
    csv_only = bool(inputs) and all(i.how == "csv" and i.member is None for i in inputs)
    if not talks and not csv_only:
        return Validation(problems=[FileProblem("", (
            "No conversations found. Upload the folder Intercom's conversation export wrote "
            "(as one ZIP) or its JSON files, or a contacts or companies CSV on its own."
        ))], kinds=kinds)  # fmt: skip
    building, db = _new_index()
    stats = _Stats()
    try:
        _load(db, files, inputs, attached, stats)
        idx = ExportIndex(building, db)
        has_admins = by_kind["admins"] > 0
        teams = {str(t.get("id")) for t in idx.all("teams")}
        for k, inp in enumerate(inputs):
            if inp.kind not in ("conversations", "tickets"):
                continue
            for pos, raw, _ in records(files, inp):
                if kind_of(raw) != inp.kind:
                    continue
                if idx.newest(_conv_key(inp.kind, str(raw["id"]))) != (k, str(pos)):
                    continue  # an older copy of a conversation listed again
                _scan(stats, idx, inp.kind, raw, has_admins, teams)
        listed = ("contacts", "admins", "companies", "teams", "macros", "articles")
        counts_of = {kind: idx.count(kind) for kind in listed}
        files_total = idx.file_count()
    except BadExport as exc:
        db.close()
        building.unlink(missing_ok=True)
        return Validation(problems=[exc.problem], kinds=kinds)
    except BaseException:
        db.close()
        building.unlink(missing_ok=True)
        raise
    _publish(building, db, index_key(files.prefix, files.raw))
    problems: list[FileProblem] = []
    if len(stats.accounts) > 1:
        problems.append(FileProblem("", "These files come from more than one Intercom workspace ("
                                    + ", ".join(sorted(stats.accounts)) + "). Upload one "
                                    "workspace's export at a time."))  # fmt: skip
    if talks and stats.conversations + stats.tickets == 0:
        problems.append(FileProblem("", "The conversation files hold no conversations."))
    if not talks and not counts_of["contacts"] and not counts_of["companies"]:
        problems.append(FileProblem("", "No contacts or companies could be read from these files."))
    held, noted = bad_links_result(stats.bad_links, stats.bad_samples, files.accepted)
    problems += held
    warnings = list(unused) + noted + _warnings(stats, by_kind, counts_of)
    report = {
        "inputs": [i.as_json() for i in inputs],
        "account": next(iter(stats.accounts)) if len(stats.accounts) == 1 else None,
        "account_found": next(iter(stats.accounts)) if len(stats.accounts) == 1 else None,
        "conversations": stats.conversations,
        "ticket_objects": stats.tickets,
        "duplicates": stats.duplicates,
        "unsupported_records": stats.unsupported,
        "parts": dict(stats.parts),
        "notes_found": stats.notes > 0,
        "incomplete": stats.incomplete,
        "incomplete_count": stats.incomplete_count,
        "attachments": stats.attachments,
        "attachment_files": files_total,
        "attachments_missing": stats.attachments_missing,
        "attachments_bad_link": stats.bad_links,
        "unknown_authors": stats.unknown_authors,
        "unknown_teams": sorted(stats.unknown_teams)[:LIST_MAX],
        "unknown_assignees": sorted(stats.unknown_assignees)[:LIST_MAX],
        "rated": stats.rated,
        "first_at": stats.first.isoformat() if stats.first else None,
        "last_at": stats.last.isoformat() if stats.last else None,
        "statuses": dict(stats.statuses),
        "contact_roles": dict(stats.roles),
        "provided": {kind: by_kind[kind] > 0 for kind in KINDS},
        **{f"{kind}_count": n for kind, n in counts_of.items()},
    }
    counts = {
        "contacts": counts_of["contacts"],
        "tickets": stats.conversations + stats.tickets,
        "articles": counts_of["articles"],
        "replies": counts_of["macros"],
        "groups": counts_of["teams"] or len(stats.unknown_teams),
    }
    return Validation(problems=problems, counts=counts, kinds=kinds, warnings=warnings,
                      report=report)  # fmt: skip


def _kinds(files: OpenedSet, inputs: Sequence[Input],
           attached: Sequence[tuple[int, str]]) -> dict[int, str]:  # fmt: skip
    out: dict[int, str] = {}
    for inp in inputs:
        out[inp.file] = "zip" if inp.member else inp.kind
    for i, _ in attached:
        out[i] = "zip"
    for i in range(len(files.files)):
        out.setdefault(i, "unused")
    return out


def _warnings(s: _Stats, by_kind: Counter[str], counts: Mapping[str, int]) -> list[str]:
    out: list[str] = []
    if s.parts and not s.notes:
        out.append(NOTES_ABSENT)
    if s.duplicates:
        out.append(f"{s.duplicates} conversations are in the files more than once: the newest "
                   "copy of each is imported.")  # fmt: skip
    if s.unsupported:
        out.append(f"{s.unsupported} records couldn't be read or aren't complete: not "
                   "imported.")  # fmt: skip
    if not by_kind["conversations"] and not by_kind["tickets"]:
        out.append("No conversations in this upload: only contacts and companies are imported.")
        return out
    if s.incomplete_count:
        out.append(
            f"{s.incomplete_count} conversations have fewer parts in the export than "
            "in Intercom: imported with what there is, each listed as incomplete."
        )
    if s.attachments_missing:
        out.append(f"{s.attachments_missing} attached files are neither in the export nor "
                   "linked: listed, not imported.")  # fmt: skip
    if not by_kind["admins"]:
        out.append("No teammate export: authors and assignees keep only what the conversations "
                   "say (an assignee becomes 'Intercom teammate <id>'). Add Intercom's teammate "
                   "export to name them.")  # fmt: skip
    elif s.unknown_authors or s.unknown_assignees:
        out.append(f"{s.unknown_authors} messages and {len(s.unknown_assignees)} assignees are "
                   "teammates the teammate export doesn't list.")  # fmt: skip
    if s.unknown_teams:
        out.append(f"{len(s.unknown_teams)} teams are named only by their id: Intercom's export "
                   "has no team names (add a saved team list to name them).")  # fmt: skip
    if not by_kind["contacts"]:
        out.append("No contacts export: each conversation's contact is made from what the "
                   "conversation says (name and email); contact attributes and companies "
                   "aren't imported.")  # fmt: skip
    if not by_kind["companies"]:
        out.append("No companies export: companies aren't imported.")
    if not by_kind["macros"]:
        out.append(NOT_PROVIDED.format(what="Macros"))
    if not by_kind["articles"]:
        out.append(NOT_PROVIDED.format(what="Help Center articles"))
    if not s.rated:
        out.append("No conversation ratings were found in the export.")
    return out


def settle_account(validation: Validation, settings: Mapping[str, Any]) -> Validation:
    """The export's Intercom workspace: the one its records carry, else the one the Admin
    gave when starting the upload; refused when they differ or when there is neither (H-3:
    never guessed, never taken from a name)."""
    if validation.problems:
        return validation
    report = dict(validation.report)
    found = intercom_account.clean(report.get("account_found"))
    declared = intercom_account.clean(settings.get(intercom_account.DECLARED_KEY))
    problem = None
    if found and declared and found != declared:
        problem = intercom_account.DECLARED_DIFFERS.format(found=found, declared=declared)
    elif not found and not declared:
        problem = intercom_account.UNKNOWN_EXPORT
    report["account"] = found or declared
    report["account_from"] = "records" if found else ("declared" if declared else None)
    if problem:
        return replace(validation, problems=[FileProblem("", problem)], report=report)
    return replace(validation, report=report)


# The connector


class IntercomExportConnector(FileImportSource):
    """Pages of contacts, tickets (conversations, then Intercom Tickets), articles and saved
    replies from the export; companies and field definitions for the plan. Teammates are
    never made members: they are authors and assignees, matched to CeDesk members by email
    the usual way, else kept as historical names (D-11)."""

    status_map = parse.STATUS_MAP

    def __init__(self, files: OpenedSet, settings: Mapping[str, Any]) -> None:
        super().__init__(files, settings, source="intercom")
        report = (settings.get("validation") or {}).get("report") or {}
        self.report: Mapping[str, Any] = report
        self.inputs = [Input.of(raw) for raw in report.get("inputs") or []]
        self.failures = rules.RecordFailures()
        self._index: ExportIndex | None = None
        self._admins: dict[str, tuple[str | None, str | None]] | None = None
        self._company_names: dict[str, str] | None = None
        self._defs: list[SourceField] | None = None
        self._conv_dates: frozenset[str] | None = None
        self._people: dict[str, Contact | None] = {}  # contact id -> contact (bounded)
        self.http_guard: Any = None  # tests replace the address check

    def index(self) -> ExportIndex:
        if self._index is None:
            attached = [(i, m) for i, m in self._attached()]
            self._index = open_index(self.files, self.inputs, attached,
                                     index_key(self.files.prefix, self.files.raw))  # fmt: skip
        return self._index

    def _attached(self) -> Iterator[tuple[int, str]]:
        for i in range(len(self.files.files)):
            if not self.files.is_zip(i):
                continue
            _, entries = self.files.zip(i)
            for e in entries:
                if attachment_of(e.name) and not _stray(e.name):
                    yield i, e.name

    def admins(self) -> dict[str, tuple[str | None, str | None]]:
        if self._admins is None:
            self._admins = {str(a["id"]): (a.get("name"), a.get("email"))
                            for a in self.index().all("admins")}  # fmt: skip
        return self._admins

    def company_names(self) -> dict[str, str]:
        if self._company_names is None:
            self._company_names = {}
            for raw in self.index().all("companies"):
                found = parse.company(raw)
                if found is not None:
                    self._company_names[found.external_id] = found.name
        return self._company_names

    # FileImportSource

    def read_groups(self) -> Sequence[Group]:
        named = {str(t["id"]): str(t.get("name") or t["id"]) for t in self.index().all("teams")}
        for tid in self.report.get("unknown_teams") or []:
            named.setdefault(str(tid), f"Intercom team {tid}")
        return [Group(k, v) for k, v in sorted(named.items(), key=lambda x: (x[1], x[0]))]

    def read_page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        if kind == "contacts":
            return self._walk(("contacts",), cursor, self._contact)
        if kind == "tickets":
            return self._walk(("conversations", "tickets"), cursor, self._ticket)
        if kind == "articles":
            return self._walk(("articles",), cursor, self._article)
        if kind == "replies":
            return self._walk(("macros",), cursor, self._reply)
        return Page([], None)

    def _walk(
        self, kinds: Sequence[str], cursor: Mapping[str, Any] | None, build: Any
    ) -> Page[Any]:
        """Records of every input of `kinds`, in upload order. The cursor is the input's
        number and the place in it."""
        mine = [k for k, i in enumerate(self.inputs) if i.kind in kinds]
        if not mine:
            return Page([], None)
        at = dict(cursor or {})
        k = int(at.get("input", mine[0]))
        place = at.get("at")
        items: list[Any] = []
        while k in mine:
            inp = self.inputs[k]
            taken = 0
            after: Any = None
            for pos, raw, after in records(self.files, inp, place):
                made = build(k, inp, pos, _value(inp, raw))
                if made is not None:
                    items.append(made)
                taken += 1
                if len(items) >= rules.PAGE_MAX or taken >= rules.PAGE_MAX * 4:
                    return Page(items, {"input": k, "at": after})
            later = [m for m in mine if m > k]
            if not later:
                return Page(items, None)
            k, place = later[0], None
            if items:
                return Page(items, {"input": k, "at": None})
        return Page(items, None)

    def _contact_defs(self) -> list[SourceField]:
        return [f for f in self.read_definitions() if f.entity == "contact"]

    def _contact(self, k: int, inp: Input, pos: Any, value: Any) -> Contact | None:
        if kind_of(value) != "contacts":
            rules.loss("record_unsupported")
            return None
        return parse.contact(value, self.company_names(), parse.date_keys(self._contact_defs()))

    def _requester(self, v: Mapping[str, Any]) -> tuple[Contact, list[str]]:
        listed = [parse.as_dict(c) for c in parse.as_list(
            parse.as_dict(v.get("contacts")).get("contacts"))]  # fmt: skip
        src = parse.as_dict(v.get("source"))
        author = parse.as_dict(src.get("author"))
        found: Contact | None = None
        first = parse.source_id(listed[0].get("id")) if listed else None
        if first:
            found = self._person(first)
        if found is None:
            cid = str(first or author.get("id") or "")
            found = parse.fallback_requester(str(v["id"]), author, cid)
        cc: list[str] = []
        for ref in listed[1:]:
            rid = parse.source_id(ref.get("id"))
            raw = self.index().get("contacts", rid) if rid else None
            email = (raw or {}).get("email") or ref.get("email")
            if email and email != found.email and email not in cc:
                cc.append(str(email))
        return found, cc

    def _person(self, cid: str) -> Contact | None:
        """A contact of the export by id, read once (as the API importer's lookups are)."""
        if cid not in self._people:
            if len(self._people) > 20_000:
                self._people.clear()
            raw = self.index().get("contacts", cid)
            dates = parse.date_keys(self._contact_defs())
            self._people[cid] = parse.contact(raw, self.company_names(), dates) if raw else None
        return self._people[cid]

    def _ticket(self, k: int, inp: Input, pos: Any, v: Any) -> Ticket | None:
        if kind_of(v) != inp.kind:
            rules.loss("record_unsupported")
            return None
        rid = str(v["id"])
        if self.index().newest(_conv_key(inp.kind, rid)) != (k, str(pos)):
            return None  # an older copy of the same record: the newest one is imported
        admins = self.admins()
        created = rules.dated(self.failures, "ticket", rid, when(v.get("created_at")),
                              when(v.get("updated_at")))  # fmt: skip
        parts, total = _parts(v, inp.kind)
        if inp.kind == "conversations" and "conversation_parts" not in v:
            rules.loss("parts_absent")
            self.failures.incomplete("ticket", rid, PARTS_ABSENT)
        elif total is not None and total > len(parts):
            rules.loss("parts_absent")
            self.failures.incomplete("ticket", rid, PARTS_SHORT.format(have=len(parts),
                                                                       total=total))  # fmt: skip
        requester, cc = self._requester(v)
        if inp.kind == "tickets":
            ticket = self._prepared_ticket(v, parts)
            found, resolved_at = parse.ticket_messages(ticket, created, admins)
            messages = [self._with_files(rid, where, m, ticket) for where, m in found]
            messages.sort(key=lambda m: m.created_at)
            return parse.ticket_object(v, messages, created, resolved_at, admins, requester, cc)
        prepared = self._prepared(v, parts)
        out = [self._with_files(rid, where, m, prepared)
               for where, m in parse.conversation_messages(prepared, prepared["_parts"], created,
                                                           admins)]  # fmt: skip
        out.sort(key=lambda m: m.created_at)
        for m in out:
            if m.kind == "agent" and m.author_email is None and m.author_name is None:
                rules.loss("author_unknown")
        return parse.conversation_ticket(prepared, out, created, admins, requester, cc,
                                         self._conversation_dates())  # fmt: skip

    def _prepared(self, v: Mapping[str, Any], parts: list[Mapping[str, Any]]) -> dict[str, Any]:
        """The conversation with each part's attachment list made whole from the export's
        files: a file in the export with no `https` link in the record gets a stand-in link,
        so the shared mapping keeps it (replaced by the file itself in `_with_files`)."""
        cid = str(v["id"])
        src = dict(parse.as_dict(v.get("source")))
        if src:
            src["attachments"] = self._listed(cid, str(src.get("id") or ""), src)
        fixed = [{**p, "attachments": self._listed(cid, str(p.get("id") or ""), p)}
                 for p in parts]  # fmt: skip
        return {**v, "source": src, "_parts": fixed}

    def _prepared_ticket(
        self, v: Mapping[str, Any], parts: list[Mapping[str, Any]]
    ) -> dict[str, Any]:
        """An Intercom Ticket with its parts' attachment lists made whole, as `_prepared`
        does for a conversation."""
        tid = str(v["id"])
        fixed = [{**p, "attachments": self._listed(tid, str(p.get("id") or ""), p)}
                 for p in parts]  # fmt: skip
        holder = dict(parse.as_dict(v.get("ticket_parts")))
        return {**v, "ticket_parts": {**holder, "ticket_parts": fixed}}

    def _listed(self, cid: str, part: str, p: Mapping[str, Any]) -> list[dict[str, Any]]:
        raw = [dict(a) for a in parse.as_list(p.get("attachments")) if isinstance(a, Mapping)]
        present = {name: member for name, _, member in self.index().files_of(cid, part)} if (
            part) else {}  # fmt: skip
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for a in raw:
            name = _file_name(a)
            if not name and not _link(a):
                rules.loss("attachment_missing")  # a malformed reference: no name, no link
                continue
            seen.add(name)
            if name in present and (not _link(a) or bad_link(str(a.get("url") or ""))):
                a = {**a, "url": "https://intercom-export.invalid/" + quote(present[name])}
            elif name not in present and not _link(a):
                rules.loss("attachment_missing")
                continue
            out.append({**a, "name": name})
        for name, member in present.items():  # a file of this part the record doesn't list
            if name not in seen:
                out.append(
                    {"name": name, "url": "https://intercom-export.invalid/" + quote(member)}
                )
        return out

    def _with_files(self, cid: str, where: str | None, m: Message, v: Mapping[str, Any]) -> Message:
        """The message's files as members of the export when they are in it (never a link to
        Intercom then); a link only for a file the export doesn't have."""
        if not m.attachments:
            return m
        part = where or ""
        if where == "source":
            part = str(parse.as_dict(v.get("source")).get("id") or "")
        present = {name: (i, member) for name, i, member in self.index().files_of(cid, part)} if (
            part) else {}  # fmt: skip
        out: list[Attachment] = []
        for a in m.attachments:
            hit = present.get(a.name)
            if hit is not None:
                out.append(replace(a, url=f"{MEMBER_URL}{hit[0]}/{hit[1]}"))
            elif a.url.startswith("https://intercom-export.invalid/"):
                rules.loss("attachment_missing")
            else:
                rules.loss("attachment_not_in_export")
                out.append(a)
        return replace(m, attachments=out)

    def _article(self, k: int, inp: Input, pos: Any, value: Any) -> Article | None:
        names = {str(c["id"]): str(c.get("name") or c["id"]) for c in self.index().all(
            "collections")}  # fmt: skip
        return parse.article(value, names)

    def _reply(self, k: int, inp: Input, pos: Any, value: Any) -> Reply | None:
        return parse.macro(value)

    # Field definitions and companies (Phase I-4)

    async def field_definitions(self) -> list[SourceField]:
        return await in_file_thread(self.read_definitions)

    async def companies(self) -> list[SourceCompany]:
        return await in_file_thread(self.read_companies)

    def read_definitions(self) -> list[SourceField]:
        """`CONTACT_BUILTINS`, then the saved data attributes when the upload has them; else
        kinds inferred from the first `INFER_SAMPLE` contacts' and companies' custom values
        (booleans: checkbox; numbers: number; else text)."""
        if self._defs is not None:
            return self._defs
        attrs = list(self.index().all("data_attributes"))
        out = parse.contact_fields([])
        if attrs:
            out += parse.data_attributes(attrs, "contact") + parse.data_attributes(attrs, "company")
        else:
            for kind, entity in (("contacts", "contact"), ("companies", "company")):
                samples: list[Mapping[str, Any]] = []
                for raw in self.index().all(kind):
                    custom = raw.get("custom_attributes")
                    if isinstance(custom, Mapping):
                        samples.append(custom)
                    if len(samples) >= INFER_SAMPLE:
                        break
                out += fields_rules.infer(entity, samples)
        self._defs = out
        return out

    def _conversation_dates(self) -> frozenset[str]:
        """The date conversation attributes of the saved data attributes (none without them):
        ticket values only, never in the field plan."""
        if self._conv_dates is None:
            attrs = list(self.index().all("data_attributes"))
            self._conv_dates = parse.date_keys(parse.data_attributes(attrs, "conversation"))
        return self._conv_dates

    def read_companies(self) -> list[SourceCompany]:
        dates = parse.date_keys([f for f in self.read_definitions() if f.entity == "company"])
        out: list[SourceCompany] = []
        for raw in self.index().all("companies"):
            found = parse.company(raw, dates)
            if found is not None:
                out.append(found)
        return out

    async def fetch(self, attachment: Attachment, limit: int) -> bytes | None:
        """A file of the export, else (a fallback) a link on Intercom's file hosts, with no
        credential: anything else is `file_no_access`."""
        url = attachment.url or ""
        if url.startswith(MEMBER_URL):
            return await super().fetch(attachment, limit)
        if not _allowed(url):
            raise rules.FileUnusable("file_no_access")
        http = SourceHttp("", headers={}, guard=self.http_guard, transport=self.http_transport,
                          label="Intercom")  # fmt: skip
        return await http.download(url, limit, hosts=_allowed, refused="file_no_access")

    def close(self) -> None:
        if self._index is not None:
            self._index.close()
            self._index = None
        super().close()


def _allowed(url: str) -> bool:
    if not url.startswith("https://"):
        return False
    parts = safe_urlsplit(url)
    host = (parts.hostname or "").lower() if parts else ""
    return any(host.endswith(h) or host == h.lstrip(".") for h in FILE_HOSTS)


class IntercomExportFormat:
    id = FORMAT_ID
    label = LABEL
    sources: tuple[str, ...] = ("intercom",)

    def validate(self, files: OpenedSet) -> Validation:
        return validate(files)

    def connector(self, files: OpenedSet, settings: Mapping[str, Any]) -> FileImportSource:
        return IntercomExportConnector(files, settings)


FORMAT = IntercomExportFormat()


def register() -> None:
    """Offers the format (the API refuses it while `CEDESK_IMPORT_INTERCOM_EXPORT` is off)."""
    FILE_FORMATS[FORMAT_ID] = FORMAT


register()
