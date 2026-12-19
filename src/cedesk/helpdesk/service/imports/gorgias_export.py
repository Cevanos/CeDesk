"""The Gorgias export importer: files a Gorgias Admin downloads, or that Gorgias Support makes
on request, uploaded as CSV files or a ZIP of them (Gorgias plan, Phases G-4 to G-8 and §24).
No Gorgias credential is asked for, and no Gorgias host (nor any other) is contacted: links
in the files are never fetched.

Format `gorgias-export-v1`, offered only with `CEDESK_IMPORT_GORGIAS_EXPORT` (off by
default). The Gorgias API importer (`gorgias.py`) is unchanged by it; both write
`source = "gorgias"` with Gorgias's ticket id as `source_id`, so they meet on the same CeDesk
tickets (`gorgias_account.py` makes sure it is one Gorgias account). A file is recognised by
its header row, never by its name; a ZIP is read member by member.

**Standard exports** (documented, docs read 15 Dec 2026):

- View export (https://docs.gorgias.com/en-US/export-tickets-from-gorgias-404844): one row per
  ticket. Columns: A link to the ticket; Ticket ID; Tags; Initial channel; Priority; Last used
  integration name; Last used integration type; Created by an agent; Subject; Creation date;
  Closed date; Survey score; Survey replied date; Assignee name; Assignee email; Customer
  email; Customer name; First response time; Resolution time; Number of agent messages; Number
  of customer messages; and "Ticket and customer fields" (one column per field). Recognised by
  Ticket ID with Number of agent/customer messages.
- Analytics drill-down export (https://docs.gorgias.com/en-US/drill-down-338008): the same
  ticket columns without the counts, plus Messages sent during the period, Ticket handle time
  and, "with message content", Message text. Recognised by Ticket ID with Messages sent during
  the period or Ticket handle time. Its Message text says neither who wrote it nor who could
  see it: quarantined (counted, never written).
- Macro export (Settings > Productivity > Macros > "Export Macros as CSV",
  https://docs.gorgias.com/en-US/import-and-export-macros-207786): `name`, `body_text`,
  `tags`, `id`.

These carry no messages: a ticket from them alone is metadata only, noted incomplete
(`messages_not_in_export`), and its first system line says "without its messages".

**Custom exports from Gorgias Support** (§24): Gorgias lists what one may hold but publishes
no layout, so its files are recognised by their columns (`gorgias_custom.py`: tickets,
messages, ticket tags, customers with notes, agents, macros, Help Center articles, the field
list, integrations, a tag list) and every column is optional but the few a kind needs. What
can't be tied to a documented relationship is marked NEEDS_REAL_GORGIAS_EXPORT_SAMPLE there
and kept fallback-safe.

**Decisions:**
- Tickets: Ticket ID is the id. Where files overlap, the view export wins, then a custom
  export's ticket columns, then the drill-down; a later row only fills what an earlier one
  left empty. A ticket id twice in view exports: counted as `duplicates`.
- Messages: only from a custom export's message rows, and only when the export says who wrote
  each (customer or agent) and, for an agent's, whether it was public; an internal note only
  when the export says so (`gorgias_custom.message_kind`). Others are quarantined: counted,
  noted on their ticket, never written. Never made up from message counts.
- Message ids: Gorgias's own Message ID when given (the API importer's id, so the two meet on
  one message). A ticket whose messages have none gets stable `gx:` ids
  (`gorgias_parse.synthetic_ids`); in a ticket with both, the ones without an id are left out
  (`message_without_id`). Ids of the two kinds are never matched to each other
  (`cross_mode_conflict`: that ticket is left as it is).
- Order: by the message's time; a message without one is placed after the one before it in
  the export's order (its sequence column, else its row), counted and noted, never given a
  made-up time of its own.
- Status: a status column when there is one (open, closed, snoozed); else from the closed
  date (`status_inferred`). An existing ticket is never changed by an export
  (`keeps_existing`).
- A ticket already in CeDesk (from an earlier export, the API, or changed here) is reused,
  never copied, and only *enriched* (`framework._enrich`): its messages that aren't here yet
  (by id), a field whose key it doesn't have yet, and a satisfaction rating when it has none;
  a system line says what was added. Status, priority, subject, assignee, team, tags, existing
  field values, existing ratings and every message here stay as they are.
- Customers: by the custom export's customer id when given (the API importer's contact key),
  else by email (`email:<address>`); CeDesk's contacts merge by email either way. Notes and
  customer columns that no contact field takes become one contact note, added once.
- Agents: used to tell who wrote a message and to keep a name or email as historical
  attribution. No member, login or seat is created; an assignee email is matched to an
  active member the usual way. Roles and bios have no place in CeDesk: counted only.
- Teams: no team column is documented: no team is set.
- Tags: split on commas [ASSUMPTION: the separator; verify with a sample].
- Satisfaction: score (1 to 5), date and, when given, comment.
- Fields: columns that aren't a known role are ticket fields under their column name (text,
  never coerced). A custom export's field list feeds the field plan (Phase 5): its types and
  choices decide how values are stored, conflicts with fields here are shown in the dry run.
- Help Center articles (custom export): always drafts, never published by the import; title,
  content, SEO title and description; the Gorgias URL is not kept as a canonical URL.
- Integrations: listed in the report only, never connected or recreated.
- Attachments: only files inside the upload, matched exactly to what a message names; a link
  is kept as a link line and never fetched; a name with neither is noted on its ticket.
- Dates: ISO dates only; a date in another form counts as missing; one without a time zone is
  read as UTC and counted (`date_timezone_assumed`).
- Account: the host of a ticket link (`<domain>.gorgias.com`), else the domain the Admin typed
  when starting the upload (`gorgias_account.settle_account`). Never guessed.
"""

import functools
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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain import markdown
from cedesk.helpdesk.domain.import_files import BadExport, FileProblem
from cedesk.helpdesk.domain.imports import (
    Article,
    Attachment,
    Category,
    Contact,
    Csat,
    Message,
    Page,
    Reply,
    SourceField,
    Ticket,
)
from cedesk.helpdesk.service.imports import export_reader as reader
from cedesk.helpdesk.service.imports import gorgias_account
from cedesk.helpdesk.service.imports import gorgias_custom as custom
from cedesk.helpdesk.service.imports import gorgias_parse as parse
from cedesk.helpdesk.service.imports.file_source import (
    FILE_FORMATS,
    MEMBER_URL,
    FileImportSource,
    OpenedSet,
    Validation,
    in_file_thread,
)
from cedesk.helpdesk.service.imports.http import safe_urlsplit

FORMAT_ID = gorgias_account.EXPORT_FORMAT
LABEL = "Gorgias export"
INDEX_VERSION = "3"
INDEX_KEEP_SECONDS = 3 * 24 * 3600
LIST_MAX = 200  # ticket ids kept in the report per problem
MESSAGES_MAX = 200_000  # messages read per ticket: a safety limit, as the API importer's

# The documented columns, lower case (the header is matched without case or outer spaces).
LINK = "a link to the ticket"
TICKET_ID = "ticket id"
TAGS = "tags"
CHANNEL = "initial channel"
PRIORITY = "priority"
INTEGRATION_NAME = "last used integration name"
INTEGRATION_TYPE = "last used integration type"
BY_AGENT = "created by an agent"
SUBJECT = "subject"
CREATED = "creation date"
CLOSED = "closed date"
SCORE = "survey score"
SCORED = "survey replied date"
ASSIGNEE_NAME = "assignee name"
ASSIGNEE_EMAIL = "assignee email"
CUSTOMER_EMAIL = "customer email"
CUSTOMER_NAME = "customer name"
AGENT_MESSAGES = "number of agent messages"
CUSTOMER_MESSAGES = "number of customer messages"
SENT_IN_PERIOD = "messages sent during the period"
HANDLE_TIME = "ticket handle time"
MESSAGE_TEXT = "message text"
STATISTICS = ("first response time", "resolution time", AGENT_MESSAGES, CUSTOMER_MESSAGES,
              SENT_IN_PERIOD, HANDLE_TIME)  # fmt: skip
# A custom export's ticket columns are stored under these names too (`_canonical`); the
# ones the standard exports don't have:
STATUS = "status"
CUSTOMER_ID = "customer id"
ASSIGNEE_ID = "assignee id"
INTEGRATION_ID = "integration id"
INTEGRATION_ADDRESS = "integration address"
SURVEY_COMMENT = "survey comment"
FRT_KEPT = "custom export: first response time"
RESOLUTION_KEPT = "custom export: resolution time"
CHAT_PAGE = "page where a chat was initiated"
CANONICAL: Mapping[str, str] = {
    "url": LINK, "subject": SUBJECT, "created": CREATED, "closed": CLOSED, "channel": CHANNEL,
    "status": STATUS, "priority": PRIORITY, "csat": SCORE, "survey_date": SCORED,
    "csat_comment": SURVEY_COMMENT, "frt": FRT_KEPT, "resolution": RESOLUTION_KEPT,
    "chat_page": CHAT_PAGE, "tags": TAGS, "assignee_email": ASSIGNEE_EMAIL,
    "assignee_name": ASSIGNEE_NAME, "assignee_id": ASSIGNEE_ID,
    "customer_email": CUSTOMER_EMAIL, "customer_name": CUSTOMER_NAME,
    "customer_id": CUSTOMER_ID, "integration_name": INTEGRATION_NAME,
    "integration_type": INTEGRATION_TYPE, "integration_id": INTEGRATION_ID,
    "integration_address": INTEGRATION_ADDRESS,
}  # fmt: skip
DOCUMENTED = frozenset({
    LINK, TICKET_ID, TAGS, CHANNEL, PRIORITY, INTEGRATION_NAME, INTEGRATION_TYPE, BY_AGENT,
    SUBJECT, CREATED, CLOSED, SCORE, SCORED, ASSIGNEE_NAME, ASSIGNEE_EMAIL, CUSTOMER_EMAIL,
    CUSTOMER_NAME, MESSAGE_TEXT, *STATISTICS, *CANONICAL.values(),
})  # fmt: skip
KEPT_AS_FIELDS = {INTEGRATION_NAME: "Last used integration name",
                  INTEGRATION_TYPE: "Last used integration type",
                  BY_AGENT: "Created by an agent",
                  INTEGRATION_ID: "Integration ID",
                  INTEGRATION_ADDRESS: "Integration address",
                  FRT_KEPT: "First response time",
                  RESOLUTION_KEPT: "Resolution time",
                  CHAT_PAGE: "Chat started on page"}  # fmt: skip
REQUIRED = (TICKET_ID, CREATED)
STATUSES = frozenset(parse.STATUS_MAP)

HISTORY = "from a Gorgias ticket export, without its messages"
CUSTOM_HISTORY = "from a Gorgias Support export"
CUSTOM_NO_ROWS = "from a Gorgias Support export, without messages for this ticket"
NO_MESSAGES = (
    "Gorgias's ticket export has no messages: this ticket's conversation was not imported "
    "(metadata only)."
)
NO_ROWS = "The export has no messages for this ticket: its conversation was not imported."
METADATA_ONLY = (
    "These files hold ticket details only: no customer message, agent reply or internal note "
    "is imported from them. CeDesk calls this a metadata-only migration, not a full history."
)
QUARANTINED = (
    "{n} message text(s) in the analytics export were not imported: the export doesn't say "
    "who wrote each one (customer or agent), so CeDesk won't show them as public messages."
)
CUSTOM_MESSAGES = (
    "Messages from a Gorgias Support export: {ok} will be imported ({customer} customer "
    "messages, {agent} agent replies, {notes} internal notes). This is what the export holds, "
    "not a promise of a full history."
)
CUSTOM_LEFT_OUT = (
    "{n} message(s) will not be imported: the export doesn't say who wrote them, or whether an "
    "agent's message was public or an internal note ({direction} without an author, "
    "{visibility} without a visibility, {no_id} without a message id next to ones with one). "
    "CeDesk never guesses: they are listed on their tickets."
)
NO_VISIBILITY = (
    "Internal note visibility was not provided by the export. Internal notes cannot be safely "
    "reconstructed: agent messages without a visibility are left out, never shown as public "
    "replies."
)
NO_AUTHOR = (
    "Message authors were not provided by the export (no direction, sender type, from-agent "
    "flag, sender, or agent list): messages can't be told apart and are left out."
)
NO_MESSAGE_IDS = (
    "Message ids were not provided: CeDesk gives each message a stable id of its own, so the "
    "same file imported again adds nothing. A later API import can't match its messages to "
    "these; such tickets are then left as they are and listed."
)
NO_MESSAGE_TIMES = (
    "Some messages have no usable time ({n}): they are placed after the message before them "
    "in the export's order and noted on their ticket."
)
ATTACHMENTS_IN_UPLOAD = "{n} attachment(s) are in the upload and will be copied."
ATTACHMENTS_LINKED = (
    "{n} attachment(s) are only links: kept as links on their messages, never fetched (file "
    "mode contacts no Gorgias host)."
)
ATTACHMENTS_MISSING = (
    "{n} attachment(s) named by messages are neither in the upload nor a link: noted on their "
    "tickets."
)
ARTICLES_DRAFTS = (
    "Help Center articles are imported as drafts: nothing is published until someone "
    "publishes it in CeDesk. SEO title and description are kept; the Gorgias address isn't."
)
AGENTS_NOTE = (
    "Gorgias agents ({n}) are used to tell who wrote each message and to keep historical "
    "names. No CeDesk member, login or seat is created; roles and bios are not stored."
)
INTEGRATIONS_NOTE = (
    "Integrations ({n}) are listed here only: nothing is connected or recreated in CeDesk."
)
FIELD_CONFLICTS = (
    "The field list names {n} field(s) twice with different types ({names}): the first one is used."
)
NOT_SUPPORTED = (
    "{name}: not a Gorgias export CeDesk can read (its columns match none of the ticket view, "
    "drill-down or macro exports, nor a custom export's tickets, messages, customers, agents, "
    "articles, field list, integrations or tags). Send it to CeDesk support with an anonymised "
    "sample so it can be added."
)
NOT_PROVIDED = "Not in these files, so not imported: {missing}."
ALWAYS_MISSING = (
    "Rules, automations, SLA policies and settings have no Gorgias export: recreate them in CeDesk."
)
MACRO_ID, MACRO_NAME, MACRO_BODY, MACRO_TAGS = "id", "name", "body_text", "tags"
MACRO_COLUMNS = (MACRO_ID, MACRO_NAME, MACRO_BODY)
MACROS_NOTE = (
    "Macros: only each macro's reply text becomes a saved reply. What a macro does (assign, "
    "set the status, add tags, Shopify or other app actions) is not imported: recreate those "
    "steps as CeDesk rules if you need them."
)
MACROS_NO_ID = (
    "{n} macro row(s) without an id were not imported: without Gorgias's id CeDesk can't tell "
    "them apart when the file is imported again."
)
TIMEZONE = "Dates without a time zone were read as UTC (the export doesn't say which it used)."
DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")
TICKET_KINDS = ("view", "drilldown", "tickets", "messages")
PRIORITY_OF = {"view": 2, "tickets": 1, "messages": 1, "drilldown": 0}
IDENT = {r: r for r in custom.MESSAGE_ROLES}  # message values are stored by role


def _key(header: object) -> str:
    return str(header or "").replace("﻿", "").strip().lower()


@dataclass(frozen=True)
class Input:
    """One readable export file (or ZIP member): `kind` is `view`, `drilldown`, `macros`, or
    a custom-export kind (`gorgias_custom.classify`); `columns`: role -> column key."""

    file: int
    member: str | None
    kind: str
    name: str
    content: bool = False  # a drill-down "with message content"
    columns: Mapping[str, str] = field(default_factory=dict)
    extra: tuple[str, ...] = ()  # columns no role took (ticket and customer fields)

    def as_json(self) -> dict[str, Any]:
        return {"file": self.file, "member": self.member, "kind": self.kind, "name": self.name,
                "content": self.content, "columns": dict(self.columns),
                "extra": list(self.extra)}  # fmt: skip

    @classmethod
    def of(cls, raw: Mapping[str, Any]) -> "Input":
        return cls(int(raw["file"]), raw.get("member"), str(raw["kind"]), str(raw["name"]),
                   bool(raw.get("content")), dict(raw.get("columns") or {}),
                   tuple(raw.get("extra") or ()))  # fmt: skip


def kind_of(header: Sequence[str]) -> tuple[str | None, bool]:
    """`view`, `drilldown`, `macros` (the standard exports) or None for a header row, and
    whether it has message text."""
    keys = {_key(h) for h in header}
    if TICKET_ID not in keys:
        if all(c in keys for c in MACRO_COLUMNS):
            return "macros", False
        return None, False
    if AGENT_MESSAGES in keys or CUSTOMER_MESSAGES in keys:
        return "view", MESSAGE_TEXT in keys
    if SENT_IN_PERIOD in keys or HANDLE_TIME in keys:
        return "drilldown", MESSAGE_TEXT in keys
    return None, False


def _rows(files: OpenedSet, inp: Input) -> Iterator[tuple[int, dict[str, str]]]:
    """(line, row by lower-case column) of one input, streamed."""
    stream = files.stream(inp.file, inp.member)
    keys: dict[str, str] = {}  # the header's columns, normalised once
    try:
        for record in reader.csv_rows(stream, files.limits, file=inp.name, member=inp.member):
            row: dict[str, str] = {}
            for k, v in record.value.items():
                if not k:
                    continue
                key = keys.get(k)
                if key is None:
                    key = keys[k] = _key(k)
                row[key] = (v or "").strip()
            yield int(record.line or 0), row
    finally:
        stream.close()


def _header(files: OpenedSet, i: int, member: str | None, name: str) -> list[str] | None:
    stream = files.stream(i, member)
    try:  # a file that isn't readable CSV raises `BadExport`: a problem named for the file
        first = next(reader.csv_rows(stream, files.limits, file=name, member=member), None)
    finally:
        stream.close()
    return list(first.header or ()) if first is not None else None


@dataclass(frozen=True)
class Member:
    """A non-CSV file inside a ZIP of the upload: a possible attachment."""

    file: int
    member: str


def find_inputs(files: OpenedSet) -> tuple[list[Input], list[str], list[Member]]:
    """The readable exports, the names of files that aren't one, and the other files inside
    the ZIPs (possible attachments: used only when a message names them)."""
    inputs: list[Input] = []
    unused: list[str] = []
    members: list[Member] = []
    for i, f in enumerate(files.files):
        names: list[str | None] = [None]
        if files.is_zip(i):
            _, entries = files.zip(i)
            names = [e.name for e in entries if not e.name.endswith("/")
                     and not e.name.startswith("__MACOSX/")
                     and not e.name.rsplit("/", 1)[-1].startswith(".")]  # fmt: skip
        for member in names:
            name = f"{f.name}/{member}" if member else f.name
            if not name.lower().endswith(".csv"):
                if member:
                    members.append(Member(i, member))
                else:
                    unused.append(name)
                continue
            header = _header(files, i, member, f.name) or []
            kind, content = kind_of(header)
            columns: dict[str, str] = {}
            if kind == "macros":
                columns = custom.resolve(header, custom.MACRO_ROLES)
            elif kind is None:
                kind, columns = custom.classify(header)
            if kind is None:
                unused.append(name)
                continue
            extra = tuple(custom.extras(header, columns)) if kind in (
                "tickets", "messages", "customers") else ()  # fmt: skip
            inputs.append(Input(i, member, kind, name, content, columns, extra))
    return inputs, unused, members


def parse_date(raw: str) -> tuple[datetime | None, bool]:
    """An export date and whether its time zone was assumed (UTC). Only ISO forms: a date
    whose day/month order would be a guess is None."""
    text = raw.strip()
    if not text:
        return None, False
    try:
        found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        found = None
        for fmt in DATE_FORMATS:
            try:
                found = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if found is None:
        return None, False
    if found.tzinfo is None:
        return found.replace(tzinfo=UTC), True
    return found, False


@functools.lru_cache(maxsize=64)
def _account_of_host(host: str) -> str | None:
    return gorgias_account.clean(host) if host.endswith(".gorgias.com") else None


def account_in(link: str) -> str | None:
    """The Gorgias domain of a ticket link (`https://acme.gorgias.com/app/ticket/1`)."""
    parts = safe_urlsplit(link.strip())
    return _account_of_host((parts.hostname or "").lower()) if parts else None


def _split_tags(raw: str) -> list[str]:
    out: list[str] = []
    for tag in raw.split(","):
        tag = tag.strip()
        if tag and tag not in out:
            out.append(tag)
    return out


def _int(raw: str) -> int | None:
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return int(value) if value.is_integer() else None


def _number(raw: str) -> float | None:
    try:
        return float(raw.strip())
    except ValueError:
        return None


def _id(raw: str) -> str:
    """A Gorgias id as the API importer keeps it (a spreadsheet's `.0` dropped)."""
    return custom.message_id(raw) or ""


# The index: everything joined across files, kept on disk (never in memory)


_INDEX_LOCK = threading.Lock()
_SCHEMA = """
CREATE TABLE tickets (id TEXT PRIMARY KEY, num INTEGER, value TEXT, view INTEGER,
                      texts INTEGER, rows INTEGER);
CREATE INDEX tickets_order ON tickets (num, id);
CREATE TABLE contacts (email TEXT PRIMARY KEY, name TEXT);
CREATE TABLE macros (id TEXT PRIMARY KEY, num INTEGER, name TEXT, body TEXT, tags TEXT);
CREATE INDEX macros_order ON macros (num, id);
CREATE TABLE messages (tid TEXT, mid TEXT, at TEXT, seq REAL, file INTEGER, line INTEGER,
                       value TEXT, UNIQUE (tid, mid));
CREATE INDEX messages_ticket ON messages (tid, file, line);
CREATE TABLE ticket_tags (tid TEXT, tag TEXT, PRIMARY KEY (tid, tag));
CREATE TABLE customers (key TEXT PRIMARY KEY, id TEXT, email TEXT, name TEXT, notes TEXT,
                        phone TEXT, extra TEXT);
CREATE INDEX customers_email ON customers (email);
CREATE INDEX customers_id ON customers (id);
CREATE TABLE agents (key TEXT PRIMARY KEY, id TEXT, email TEXT, name TEXT, role TEXT,
                     bio TEXT);
CREATE TABLE articles (key TEXT PRIMARY KEY, num INTEGER, value TEXT);
CREATE INDEX articles_order ON articles (num, key);
CREATE TABLE fields (key TEXT PRIMARY KEY, id TEXT, name TEXT, type TEXT, entity TEXT,
                     choices TEXT);
CREATE TABLE integrations (key TEXT PRIMARY KEY, name TEXT, type TEXT, address TEXT);
CREATE TABLE tag_list (name TEXT PRIMARY KEY);
CREATE TABLE members (path TEXT PRIMARY KEY, file INTEGER, member TEXT, base TEXT);
CREATE INDEX members_base ON members (base);
"""


def index_dir() -> Path:
    return Path(tempfile.gettempdir()) / "cedesk-import-index"


def index_key(prefix: str, files: Sequence[Mapping[str, Any]]) -> str:
    seed = json.dumps(["gorgias", INDEX_VERSION, prefix,
                       [str(f.get("sha256") or "") for f in files]])  # fmt: skip
    return "gx-" + hashlib.sha256(seed.encode()).hexdigest()[:40]


@dataclass
class _Stats:
    rows: int = 0
    duplicates: int = 0
    texts: int = 0
    bad_ids: list[int] = field(default_factory=list)
    accounts: set[str] = field(default_factory=set)
    dates_assumed: int = 0
    first: datetime | None = None
    last: datetime | None = None
    expected_messages: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)
    macros_without_id: int = 0
    macros_without_text: int = 0
    macro_duplicates: int = 0
    macros_with_tags: int = 0
    macros_with_actions: int = 0
    message_duplicates: int = 0
    customer_duplicates: int = 0
    customers_without_key: int = 0
    articles_without_id: int = 0
    articles_published: int = 0
    field_conflicts: list[str] = field(default_factory=list)
    fields_other_object: int = 0

    def dated(self, raw: str) -> None:
        at, assumed = parse_date(raw)
        if at is None:
            return
        self.dates_assumed += int(assumed)
        self.first = at if self.first is None or at < self.first else self.first
        self.last = at if self.last is None or at > self.last else self.last


def _merge(db: sqlite3.Connection, tid: str, kept: Mapping[str, str], kind: str, text: int,
           s: _Stats) -> None:  # fmt: skip
    prio = PRIORITY_OF[kind]
    num = int(tid) if tid.isdigit() else None
    added = db.execute("INSERT OR IGNORE INTO tickets VALUES (?,?,?,?,?,1)",
                       (tid, num, json.dumps(kept), prio, text))  # fmt: skip
    if added.rowcount:
        return
    found = db.execute("SELECT value, view FROM tickets WHERE id = ?", (tid,)).fetchone()
    before, had = json.loads(found[0]), int(found[1])
    if kind == "view" and had == PRIORITY_OF["view"]:
        s.duplicates += 1  # the same ticket twice in view exports: the first one's values stay
    if prio > had:
        merged = {**before, **kept}  # the stronger export wins
    else:
        merged = {**kept, **before}  # later rows only fill what is empty
    if merged != before or prio > had or text:
        db.execute("UPDATE tickets SET value = ?, view = max(view, ?), texts = texts + ?, "
                   "rows = rows + 1 WHERE id = ?",
                   (json.dumps(merged), prio, text, tid))  # fmt: skip


def _macro(db: sqlite3.Connection, cols: Mapping[str, str], row: Mapping[str, str],
           s: _Stats) -> None:  # fmt: skip
    mid = _id(row.get(cols.get("id", MACRO_ID), ""))
    if not mid or len(mid) > 200:
        s.macros_without_id += 1
        return
    body = row.get(cols.get("body", MACRO_BODY), "")
    if not body:
        s.macros_without_text += 1
        return
    num = int(mid) if mid.isdigit() else None
    tags = row.get(cols.get("tags", MACRO_TAGS), "")
    values = (mid, num, row.get(cols.get("name", MACRO_NAME), ""), body, tags)
    added = db.execute("INSERT OR IGNORE INTO macros VALUES (?,?,?,?,?)", values)
    if not added.rowcount:
        s.macro_duplicates += 1  # the same macro twice: the first row stays
        return
    if tags:
        s.macros_with_tags += 1
    if row.get(cols.get("actions", ""), ""):
        s.macros_with_actions += 1


def _canonical(inp: Input, row: Mapping[str, str]) -> dict[str, str]:
    """A custom export's ticket columns under the standard exports' names, plus its other
    columns (fields) under their own."""
    out: dict[str, str] = {}
    for role, key in inp.columns.items():
        name = CANONICAL.get(role)
        if name is not None and row.get(key):
            out[name] = row[key]
    if inp.kind == "tickets":
        for key in inp.extra:
            if row.get(key) and key not in out:
                out[key] = row[key]
    return out


def _ticket_row(db: sqlite3.Connection, inp: Input, line: int, tid: str,
                kept: dict[str, str], s: _Stats) -> None:  # fmt: skip
    """What every ticket row adds to the index: its account, dates and customer."""
    link = kept.get(LINK, "")
    if link:  # the host only (`https://<host>/...`): parsing every link is slow
        host = link.split("/", 3)[2] if link.count("/") >= 2 else ""
        found = _account_of_host(host.lower())
        if found:
            s.accounts.add(found)
    s.dated(kept.get(CREATED, ""))
    if inp.kind == "view":
        for col in (AGENT_MESSAGES, CUSTOMER_MESSAGES):
            s.expected_messages += max(0, _int(kept.get(col, "")) or 0)
    text = 1 if inp.content and kept.get(MESSAGE_TEXT) else 0
    if text:
        s.texts += 1
    _merge(db, tid, {k: v for k, v in kept.items() if k != MESSAGE_TEXT and v}, inp.kind, text,
           s)  # fmt: skip
    email = kept.get(CUSTOMER_EMAIL, "").lower()
    if "@" in email:
        db.execute("INSERT OR IGNORE INTO contacts VALUES (?,?)",
                   (email, kept.get(CUSTOMER_NAME) or None))  # fmt: skip


def _message(db: sqlite3.Connection, inp: Input, line: int, tid: str, row: Mapping[str, str],
             s: _Stats) -> None:  # fmt: skip
    roles = {r: row.get(k, "") for r, k in inp.columns.items() if r in custom.MESSAGE_ROLES}
    mid = custom.message_id(roles.get("message_id", ""))
    seq = _number(roles.get("sequence", ""))
    value = {k: v for k, v in roles.items() if v and k not in ("message_id", "sequence", "at")}
    added = db.execute("INSERT OR IGNORE INTO messages VALUES (?,?,?,?,?,?,?)",
                       (tid, mid, roles.get("at", ""), seq, inp.file, line,
                        json.dumps(value)))  # fmt: skip
    if not added.rowcount:
        s.message_duplicates += 1


def _customer(db: sqlite3.Connection, inp: Input, row: Mapping[str, str], s: _Stats) -> None:
    c = inp.columns
    cid = _id(row.get(c.get("customer_id", ""), ""))
    email = row.get(c.get("email", ""), "").strip().lower()
    email = email if "@" in email else ""
    if not cid and not email:
        s.customers_without_key += 1
        return
    key = cid or f"email:{email}"
    extra = {k: row[k] for k in inp.extra if row.get(k)}
    values = (key, cid or None, email or None, row.get(c.get("name", ""), "") or None,
              row.get(c.get("notes", ""), "") or None, row.get(c.get("phone", ""), "") or None,
              json.dumps(extra))  # fmt: skip
    if db.execute("INSERT OR IGNORE INTO customers VALUES (?,?,?,?,?,?,?)", values).rowcount:
        return
    s.customer_duplicates += 1  # the same customer twice: later rows fill what is empty
    db.execute("UPDATE customers SET email = coalesce(email, ?), name = coalesce(name, ?), "
               "notes = coalesce(notes, ?), phone = coalesce(phone, ?) WHERE key = ?",
               (values[2], values[3], values[4], values[5], key))  # fmt: skip


def _field_def(db: sqlite3.Connection, inp: Input, row: Mapping[str, str], s: _Stats) -> None:
    c = inp.columns
    name = row.get(c.get("name", ""), "").strip()
    kind = row.get(c.get("type", ""), "").strip()
    if not name or not kind:
        return
    word = custom.norm(row.get(c.get("entity", ""), "")) or "ticket"
    entity = ("contact" if word in ("customer", "customers", "contact", "contacts")
              else "ticket" if word in ("ticket", "tickets") else "")  # fmt: skip
    if not entity:
        s.fields_other_object += 1
        return
    key = f"{entity}:{rules.field_key(name)}"
    choices = custom.attachment_entries(row.get(c.get("choices", ""), ""))
    added = db.execute("INSERT OR IGNORE INTO fields VALUES (?,?,?,?,?,?)",
                       (key, row.get(c.get("id", ""), "") or None, name, kind, entity,
                        json.dumps(choices)))  # fmt: skip
    if not added.rowcount:
        found = db.execute("SELECT type FROM fields WHERE key = ?", (key,)).fetchone()
        if found and custom.norm(found[0]) != custom.norm(kind) and len(s.field_conflicts) < 50:
            s.field_conflicts.append(name)


def _load(db: sqlite3.Connection, files: OpenedSet, inputs: Sequence[Input],
          s: _Stats | None = None, members: Sequence[Member] = ()) -> None:  # fmt: skip
    s = s or _Stats()
    for m in members:
        db.execute("INSERT OR IGNORE INTO members VALUES (?,?,?,?)",
                   (f"{m.file}/{m.member}", m.file, m.member,
                    m.member.rsplit("/", 1)[-1].lower()))  # fmt: skip
    for inp in inputs:
        c = inp.columns
        for line, row in _rows(files, inp):
            s.rows += 1
            s.by_kind[inp.kind] = s.by_kind.get(inp.kind, 0) + 1
            if inp.kind == "macros":
                _macro(db, c, row, s)
                continue
            if inp.kind == "customers":
                _customer(db, inp, row, s)
                continue
            if inp.kind == "agents":
                aid, email = _id(row.get(c.get("agent_id", ""), "")), row.get(c["email"], "")
                email = email.strip().lower()
                if aid or "@" in email:
                    db.execute("INSERT OR IGNORE INTO agents VALUES (?,?,?,?,?,?)",
                               (aid or f"email:{email}", aid or None, email or None,
                                row.get(c.get("name", ""), "") or None,
                                row.get(c.get("role", ""), "") or None,
                                row.get(c.get("bio", ""), "") or None))  # fmt: skip
                continue
            if inp.kind == "articles":
                _article(db, inp, row, s)
                continue
            if inp.kind == "fields":
                _field_def(db, inp, row, s)
                continue
            if inp.kind == "integrations":
                iid = row.get(c.get("id", ""), "")
                name = row.get(c.get("name", ""), "")
                kind = row.get(c.get("type", ""), "")
                if iid or name:
                    db.execute("INSERT OR IGNORE INTO integrations VALUES (?,?,?,?)",
                               (iid or f"{name}|{kind}", name or None, kind or None,
                                row.get(c.get("address", ""), "") or None))  # fmt: skip
                continue
            if inp.kind == "tags":
                tag = row.get(c["tag"], "").strip()
                if tag:
                    db.execute("INSERT OR IGNORE INTO tag_list VALUES (?)", (tag[:200],))
                continue
            tid = _id(row.get(c.get("ticket_id", TICKET_ID), ""))
            if not tid or len(tid) > 200:
                if len(s.bad_ids) < LIST_MAX:
                    s.bad_ids.append(line)
                continue
            if inp.kind == "ticket_tags":
                for tag in _split_tags(row.get(c["tag"], "")):
                    db.execute("INSERT OR IGNORE INTO ticket_tags VALUES (?,?)", (tid, tag))
                continue
            kept = row if inp.kind in ("view", "drilldown") else _canonical(inp, row)
            _ticket_row(db, inp, line, tid, dict(kept), s)
            if inp.kind == "messages":
                _message(db, inp, line, tid, row, s)
    db.commit()


def _article(db: sqlite3.Connection, inp: Input, row: Mapping[str, str], s: _Stats) -> None:
    c = inp.columns
    aid = _id(row.get(c.get("id", ""), ""))
    url = row.get(c.get("url", ""), "").strip()
    key = aid or url
    if not key or len(key) > 200:
        s.articles_without_id += 1  # nothing stable to tell it by on a later import
        return
    value = {r: row.get(k, "") for r, k in c.items() if row.get(k)}
    num = int(aid) if aid.isdigit() else None
    db.execute("INSERT OR IGNORE INTO articles VALUES (?,?,?)", (key, num, json.dumps(value)))


def _new_index() -> tuple[Path, sqlite3.Connection]:
    folder = index_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    cutoff = time.time() - INDEX_KEEP_SECONDS
    for path in folder.glob("gx-*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue
    fd, name = tempfile.mkstemp(dir=folder, prefix="gx-", suffix=".building")
    os.close(fd)
    db = sqlite3.connect(name, check_same_thread=False)
    db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;" + _SCHEMA)
    return Path(name), db


@dataclass(frozen=True)
class Agents:
    by_id: Mapping[str, tuple[str | None, str | None]]  # id -> (email, name)
    by_email: Mapping[str, str | None]  # email -> name
    ids: set[str] = field(default_factory=set)
    emails: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class MessageRow:
    mid: str | None
    at: str
    seq: float | None
    file: int
    line: int
    value: Mapping[str, str]


CustomerRef = tuple[str | None, str | None, str | None]  # (id, email, name)


class ExportIndex:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = sqlite3.connect(str(path), check_same_thread=False)

    def close(self) -> None:
        self.db.close()

    def tickets(
        self, after: tuple[int, str] | None, limit: int
    ) -> list[tuple[str, int, dict[str, Any], int]]:
        num, tid = after if after is not None else (-1, "")
        rows = self.db.execute(
            "SELECT id, coalesce(num, -1), value, texts FROM tickets "
            "WHERE (coalesce(num, -1), id) > (?, ?) ORDER BY coalesce(num, -1), id LIMIT ?",
            (num, tid, limit),
        ).fetchall()  # fmt: skip
        return [(str(r[0]), int(r[1]), json.loads(r[2]), int(r[3])) for r in rows]

    def contacts(self, after: str, limit: int) -> list[tuple[str, str | None]]:
        """Ticket customers by email, but those the customer file has (read from there)."""
        rows = self.db.execute(
            "SELECT email, name FROM contacts WHERE email > ? AND email NOT IN (SELECT email "
            "FROM customers WHERE email IS NOT NULL) ORDER BY email LIMIT ?", (after, limit)
        ).fetchall()  # fmt: skip
        return [(str(r[0]), r[1]) for r in rows]

    def customers(self, after: str, limit: int) -> list[tuple[str, ...]]:
        return [tuple(r) for r in self.db.execute(
            "SELECT key, id, email, name, notes, phone, extra FROM customers WHERE key > ? "
            "ORDER BY key LIMIT ?", (after, limit)).fetchall()]  # fmt: skip

    def customer(self, *, cid: str = "", email: str = "") -> CustomerRef | None:
        """(id, email, name) of the customer file's customer with this id or email."""
        if cid:
            row = self.db.execute("SELECT id, email, name FROM customers WHERE id = ? LIMIT 1",
                                  (cid,)).fetchone()  # fmt: skip
        else:
            row = self.db.execute("SELECT id, email, name FROM customers WHERE email = ? "
                                  "LIMIT 1", (email,)).fetchone()  # fmt: skip
        return (row[0], row[1], row[2]) if row else None

    def agents(self) -> Agents:
        by_id: dict[str, tuple[str | None, str | None]] = {}
        by_email: dict[str, str | None] = {}
        for aid, email, name in self.db.execute("SELECT id, email, name FROM agents"):
            if aid:
                by_id[str(aid)] = (email, name)
            if email:
                by_email[str(email)] = name
        return Agents(by_id, by_email, set(by_id), set(by_email))

    def messages(self, tid: str) -> list[MessageRow]:
        rows = self.db.execute(
            "SELECT mid, at, seq, file, line, value FROM messages WHERE tid = ? "
            "ORDER BY file, line LIMIT ?", (tid, MESSAGES_MAX + 1)).fetchall()  # fmt: skip
        return [MessageRow(r[0], str(r[1] or ""), r[2], int(r[3]), int(r[4]), json.loads(r[5]))
                for r in rows]  # fmt: skip

    def ticket_tags(self, tid: str) -> list[str]:
        return [str(r[0]) for r in self.db.execute(
            "SELECT tag FROM ticket_tags WHERE tid = ? ORDER BY tag", (tid,))]  # fmt: skip

    def member(self, entry: str) -> Member | None:
        """The upload's file a message names: by its path in the ZIP, else by a file name
        that is in the upload once. Never a guess between two."""
        path = entry.strip().lstrip("/")
        rows = self.db.execute("SELECT file, member FROM members WHERE member = ? OR member "
                               "LIKE ? ESCAPE '\\' LIMIT 2",
                               (path, "%/" + path.replace("\\", "\\\\").replace("%", "\\%")
                                .replace("_", "\\_"))).fetchall()  # fmt: skip
        if len(rows) != 1:
            base = path.rsplit("/", 1)[-1].lower()
            rows = self.db.execute("SELECT file, member FROM members WHERE base = ? LIMIT 2",
                                   (base,)).fetchall()  # fmt: skip
        return Member(int(rows[0][0]), str(rows[0][1])) if len(rows) == 1 else None

    def macros(self, after: tuple[int, str] | None, limit: int) -> list[tuple[str, int, str, str]]:
        num, mid = after if after is not None else (-1, "")
        rows = self.db.execute(
            "SELECT id, coalesce(num, -1), name, body FROM macros "
            "WHERE (coalesce(num, -1), id) > (?, ?) ORDER BY coalesce(num, -1), id LIMIT ?",
            (num, mid, limit),
        ).fetchall()  # fmt: skip
        return [(str(r[0]), int(r[1]), str(r[2] or ""), str(r[3] or "")) for r in rows]

    def articles(self, after: tuple[int, str] | None, limit: int) -> list[tuple[str, int, dict[
            str, str]]]:  # fmt: skip
        num, key = after if after is not None else (-1, "")
        rows = self.db.execute(
            "SELECT key, coalesce(num, -1), value FROM articles "
            "WHERE (coalesce(num, -1), key) > (?, ?) ORDER BY coalesce(num, -1), key LIMIT ?",
            (num, key, limit),
        ).fetchall()  # fmt: skip
        return [(str(r[0]), int(r[1]), json.loads(r[2])) for r in rows]

    def field_defs(self) -> list[tuple[str, str | None, str, str, str, list[str]]]:
        return [(str(r[0]), r[1], str(r[2]), str(r[3]), str(r[4]), json.loads(r[5]))
                for r in self.db.execute("SELECT key, id, name, type, entity, choices FROM "
                                         "fields ORDER BY rowid")]  # fmt: skip

    def count(self, table: str) -> int:
        assert table in (
            "tickets",
            "contacts",
            "macros",
            "messages",
            "customers",
            "agents",
            "articles",
            "fields",
            "integrations",
            "tag_list",
            "ticket_tags",
        )
        return int(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608


def open_index(files: OpenedSet, inputs: Sequence[Input], key: str) -> ExportIndex:
    final = index_dir() / f"{key}.sqlite"
    with _INDEX_LOCK:
        if not final.exists():
            building, db = _new_index()
            try:
                _, _, members = find_inputs(files) if any(
                    files.is_zip(i) for i in range(len(files.files))) else ([], [], [])  # fmt: skip
                _load(db, files, inputs, members=members)
            except BaseException:
                db.close()
                building.unlink(missing_ok=True)
                raise
            db.close()
            os.replace(building, final)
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


# Messages of one ticket (a custom export): who wrote them, their order, their ids


@dataclass
class Built:
    messages: list[Message] = field(default_factory=list)
    problems: Counter[str] = field(default_factory=Counter)
    kinds: Counter[str] = field(default_factory=Counter)
    files_in_upload: int = 0
    files_linked: int = 0
    members: set[str] = field(default_factory=set)
    capped: bool = False


def _attachments(entries: str, index: ExportIndex, built: Built) -> list[Attachment]:
    out: list[Attachment] = []
    for entry in custom.attachment_entries(entries):
        found = index.member(entry)
        if found is not None:
            built.files_in_upload += 1
            built.members.add(f"{found.file}/{found.member}")
            out.append(Attachment(found.member.rsplit("/", 1)[-1],
                                  f"{MEMBER_URL}{found.file}/{found.member}"))  # fmt: skip
        elif entry.lower().startswith(("https://", "http://")):
            built.files_linked += 1
            out.append(Attachment(entry.rsplit("/", 1)[-1][:200] or "file", entry))
        else:
            built.problems["attachment_missing"] += 1
    return out


def build_messages(
    tid: str, rows: Sequence[MessageRow], customer_email: str, fallback: datetime | None,
    agents: Agents, index: ExportIndex,
) -> Built:  # fmt: skip
    """A ticket's messages from its export rows (`gorgias_custom` says who wrote each and who
    could see it): in time order, a message without a time placed after the one before it in
    the export's order; Gorgias's message ids, else stable `gx:` ids. `problems`: what was
    left out or assumed, by loss key."""
    built = Built()
    if len(rows) > MESSAGES_MAX:
        built.capped = True
        rows = rows[:MESSAGES_MAX]
    ordered = sorted(rows, key=lambda r: (r.seq is None, r.seq or 0.0, r.file, r.line))
    has_real = any(r.mid for r in ordered)
    keep: list[tuple[MessageRow, str, datetime | None, str, list[Attachment]]] = []
    for r in ordered:
        v = r.value
        who = custom.direction(v, IDENT, agents.ids, agents.emails, customer_email)
        kind, problem = custom.message_kind(who, custom.public(v, IDENT))
        if kind is not None and has_real and not r.mid:
            kind, problem = None, "message_without_id"
        if kind is None:
            built.problems[problem or "message_direction_unknown"] += 1
            continue
        text = rules.body(parse.text_of(v.get("body"), v.get("body_html")))
        files = _attachments(v.get("attachments", ""), index, built)
        if not text and not files:
            built.problems["message_without_text"] += 1
            continue
        at, assumed = parse_date(r.at)
        built.problems["date_timezone_assumed"] += int(assumed)
        keep.append((r, kind, at, text or "(attachment only)", files))
    # Times: a message without one goes right after the one before it (export order).
    placed: list[tuple[datetime, int, tuple[MessageRow, str, datetime | None, str,
                                            list[Attachment]]]] = []  # fmt: skip
    last, step = fallback, 0
    for n, item in enumerate(keep):
        at = item[2]
        if at is not None:
            last, step = at, 0
            placed.append((at, n, item))
            continue
        built.problems["message_time_missing"] += 1
        step += 1
        base = last or datetime.now(UTC)
        placed.append((base + timedelta(microseconds=step), n, item))
    placed.sort(key=lambda p: (p[0], p[1]))
    ids: list[str | None] = [p[2][0].mid for p in placed]
    if not has_real and placed:
        ids = list(parse.synthetic_ids(tid, [
            (p[2][2], "customer" if p[2][1] == "customer" else "agent",
             "private" if p[2][1] == "note" else "public", p[2][3]) for p in placed]))  # fmt: skip
    for (at, _, (r, kind, _, text, files)), mid in zip(placed, ids, strict=True):
        v = r.value
        sender_id = v.get("sender_id", "").strip()
        email = v.get("sender_email", "").strip().lower() or None
        name = v.get("sender_name", "").strip() or None
        if kind != "customer" and sender_id in agents.by_id:
            known_email, known_name = agents.by_id[sender_id]
            email, name = email or known_email, name or known_name
        if kind != "customer" and email and not name:
            name = agents.by_email.get(email)
        if kind == "customer" and not email:
            email = customer_email or None
        built.kinds[kind] += 1
        built.messages.append(Message(
            kind=kind, body=text, created_at=at, external_id=mid, author_name=name,
            author_email=email, attachments=files,
        ))  # fmt: skip
    return built


def _left_out_note(problems: Mapping[str, int]) -> str | None:
    parts = []
    names = {
        "message_direction_unknown": "the export doesn't say who wrote them",
        "message_visibility_unknown": "the export doesn't say whether an agent's message was "
        "public or an internal note",
        "message_without_id": "they have no message id next to messages that have one",
        "message_without_text": "they have no text and no file",
    }  # fmt: skip
    for key, why in names.items():
        if problems.get(key):
            parts.append(f"{problems[key]} message(s) left out: {why}")
    if problems.get("message_time_missing"):
        parts.append(f"{problems['message_time_missing']} message(s) had no time and were "
                     "placed after the message before them in the export")  # fmt: skip
    if problems.get("attachment_missing"):
        parts.append(f"{problems['attachment_missing']} attachment(s) named in the export are "
                     "not in the upload")  # fmt: skip
    return ("; ".join(parts) + ".") if parts else None


# Validation: what the upload holds, said before anything is imported


def validate(files: OpenedSet) -> Validation:
    """What the upload holds (blocking). A file that can't be read is a problem named for it,
    with its line."""
    try:
        return _validate(files)
    except BadExport as exc:
        return Validation(problems=[exc.problem])


def _message_stats(index: ExportIndex) -> tuple[Built, int, set[str]]:
    """Every ticket's messages built as the run will build them: totals, the tickets with at
    least one, and the upload's files they use."""
    total = Built()
    with_messages = 0
    agents = index.agents()
    tids = [str(r[0]) for r in index.db.execute("SELECT DISTINCT tid FROM messages")]
    for tid in tids:
        found = index.db.execute("SELECT json_extract(value, '$.\"customer email\"') FROM "
                                 "tickets WHERE id = ?", (tid,)).fetchone()  # fmt: skip
        email = str((found[0] if found else "") or "").lower()
        built = build_messages(tid, index.messages(tid), email, None, agents, index)
        total.problems.update(built.problems)
        total.kinds.update(built.kinds)
        total.files_in_upload += built.files_in_upload
        total.files_linked += built.files_linked
        total.members |= built.members
        with_messages += int(bool(built.messages))
    return total, with_messages, total.members


def _validate(files: OpenedSet) -> Validation:
    inputs, unused, members = find_inputs(files)
    if not inputs:
        return Validation(problems=[FileProblem(
            "", "No Gorgias export found. Upload the CSV of a ticket view export (Inbox > a "
            "view > Export tickets), of an analytics drill-down export, of the macro export "
            "(Settings > Macros > Export Macros as CSV), or the files of a custom export from "
            "Gorgias Support.")])  # fmt: skip
    problems: list[FileProblem] = []
    for inp in inputs:
        if inp.kind not in ("view", "drilldown"):
            continue  # recognised by their required columns
        header = {_key(h) for h in _header(files, inp.file, inp.member, inp.name) or []}
        missing = [c for c in REQUIRED if c not in header]
        if missing:
            problems.append(FileProblem(inp.name, "Columns missing: " + ", ".join(missing) + "."))
    if problems:
        return Validation(problems=problems)
    building, db = _new_index()
    s = _Stats()
    try:
        _load(db, files, inputs, s, members)
        index = ExportIndex(building)
        try:
            built, tickets_with_messages, used = _message_stats(index)
        finally:
            index.close()
        n = {t: int(db.execute(f"SELECT count(*) FROM {t}").fetchone()[0])  # noqa: S608
             for t in ("tickets", "macros", "contacts", "messages", "customers", "agents",
                       "articles", "fields", "integrations", "tag_list",
                       "ticket_tags")}  # fmt: skip
        contacts = n["customers"] + int(db.execute(
            "SELECT count(*) FROM contacts WHERE email NOT IN (SELECT email FROM customers "
            "WHERE email IS NOT NULL)").fetchone()[0])  # fmt: skip
        no_email = int(db.execute(
            "SELECT count(*) FROM tickets WHERE coalesce(json_extract(value, '$.\"customer "
            "email\"'), '') NOT LIKE '%@%'").fetchone()[0])  # fmt: skip
        assignee = "json_extract(value, '$.\"assignee email\"')"
        assignees = int(db.execute(
            f"SELECT count(DISTINCT lower({assignee})) FROM tickets "  # noqa: S608 (constant)
            f"WHERE {assignee} LIKE '%@%'").fetchone()[0])  # fmt: skip
        notes = int(db.execute("SELECT count(*) FROM customers WHERE notes IS NOT NULL")
                    .fetchone()[0])  # fmt: skip
        roles = dict(Counter(str(r[0] or "(none)") for r in db.execute(
            "SELECT role FROM agents")))  # fmt: skip
        integration_types = dict(Counter(str(r[0] or "(none)") for r in db.execute(
            "SELECT type FROM integrations")))  # fmt: skip
        published = sum(1 for (v,) in db.execute("SELECT value FROM articles")
                        if custom.norm(json.loads(v).get("status", "")) in ("published",
                                                                            "public"))  # fmt: skip
        columns: set[str] = set()
        for (value,) in db.execute("SELECT value FROM tickets"):
            columns |= set(json.loads(value))
    finally:
        db.close()
        building.unlink(missing_ok=True)
    tickets, macros, articles = n["tickets"], n["macros"], n["articles"]
    if len(s.accounts) > 1:
        return Validation(problems=[FileProblem("", "These files are from more than one Gorgias "
                          "account (" + ", ".join(sorted(s.accounts)) + "): upload one account's "
                          "files.")])  # fmt: skip
    has_macros = any(i.kind == "macros" for i in inputs)
    if not tickets and not macros and not contacts and not articles:
        what = "macros with an id and reply text" if has_macros else "tickets"
        return Validation(problems=[FileProblem("", f"The export has no {what}.")])
    message_inputs = [i for i in inputs if i.kind == "messages"]
    ok = sum(built.kinds.values())
    p = built.problems
    left_out = (p["message_direction_unknown"] + p["message_visibility_unknown"]
                + p["message_without_id"])  # fmt: skip
    fields = sorted(c for c in columns if c not in DOCUMENTED)
    warnings: list[str] = []
    if tickets and not ok:
        warnings.append(METADATA_ONLY)
    if ok:
        warnings.append(CUSTOM_MESSAGES.format(ok=ok, customer=built.kinds["customer"],
                                               agent=built.kinds["agent"],
                                               notes=built.kinds["note"]))  # fmt: skip
    if left_out:
        warnings.append(CUSTOM_LEFT_OUT.format(
            n=left_out, direction=p["message_direction_unknown"],
            visibility=p["message_visibility_unknown"], no_id=p["message_without_id"]))  # fmt: skip
    if message_inputs:
        cols = set().union(*(set(i.columns) for i in message_inputs))
        if not cols & {"public", "visibility", "internal", "message_channel"}:
            warnings.append(NO_VISIBILITY)
        if not cols & {"from_agent", "sender_type", "sender_id", "sender_email"}:
            warnings.append(NO_AUTHOR)
        if "message_id" not in cols:
            warnings.append(NO_MESSAGE_IDS)
    if p["message_time_missing"]:
        warnings.append(NO_MESSAGE_TIMES.format(n=p["message_time_missing"]))
    if built.files_in_upload:
        warnings.append(ATTACHMENTS_IN_UPLOAD.format(n=built.files_in_upload))
    if built.files_linked:
        warnings.append(ATTACHMENTS_LINKED.format(n=built.files_linked))
    if p["attachment_missing"]:
        warnings.append(ATTACHMENTS_MISSING.format(n=p["attachment_missing"]))
    if articles:
        warnings.append(ARTICLES_DRAFTS)
    if n["agents"]:
        warnings.append(AGENTS_NOTE.format(n=n["agents"]))
    if n["integrations"]:
        warnings.append(INTEGRATIONS_NOTE.format(n=n["integrations"]))
    if s.field_conflicts:
        names = ", ".join(s.field_conflicts[:10])
        warnings.append(FIELD_CONFLICTS.format(n=len(s.field_conflicts), names=names))
    if has_macros:
        warnings.append(MACROS_NOTE)
    if s.macros_without_id:
        warnings.append(MACROS_NO_ID.format(n=s.macros_without_id))
    if s.texts:
        warnings.append(QUARANTINED.format(n=s.texts))
    unused_members = [f"{files.files[m.file].name}/{m.member}" for m in members
                      if f"{m.file}/{m.member}" not in used]  # fmt: skip
    unused = unused + unused_members
    warnings += [NOT_SUPPORTED.format(name=name) for name in unused[:10]]
    provided = {
        "tickets": tickets > 0,
        "customers": contacts > 0,
        "messages": ok > 0,
        "notes": built.kinds["note"] > 0,
        "attachments": built.files_in_upload > 0,
        "teams": False,
        "macros": macros > 0,
        "articles": articles > 0,
        "agents": n["agents"] > 0,
        "field_definitions": n["fields"] > 0,
        "rules": False,
        "sla": False,
    }
    labels = {"messages": "messages", "notes": "internal notes", "attachments": "attachments",
              "teams": "teams", "articles": "Help Center articles", "agents": "the agent list",
              "field_definitions": "field definitions"}  # fmt: skip
    missing = [label for key, label in labels.items() if not provided[key]]
    if missing:
        warnings.append(NOT_PROVIDED.format(missing=", ".join(missing)))
    warnings.append(ALWAYS_MISSING)
    if s.dates_assumed or p["date_timezone_assumed"]:
        warnings.append(TIMEZONE)
    report: dict[str, Any] = {
        "inputs": [i.as_json() for i in inputs],
        "unused": unused[:LIST_MAX],
        "account_found": next(iter(s.accounts), None),
        "coverage": "messages" if ok else ("metadata_only" if tickets else "no_tickets"),
        "tickets": tickets,
        "rows": s.rows,
        "rows_by_kind": s.by_kind,
        "duplicates": s.duplicates,
        "rows_without_ticket_id": s.bad_ids,
        "customers": contacts,
        "customers_with_notes": notes,
        "customer_duplicates": s.customer_duplicates,
        "customers_without_id_or_email": s.customers_without_key,
        "tickets_without_customer_email": no_email,
        "agents": assignees,
        "agent_list": n["agents"],
        "agent_roles": roles,
        "messages_imported": ok,
        "messages_by_kind": {
            "customer": built.kinds["customer"],
            "agent": built.kinds["agent"],
            "note": built.kinds["note"],
        },
        "messages_in_export": n["messages"],
        "messages_left_out": {
            "direction_unknown": p["message_direction_unknown"],
            "visibility_unknown": p["message_visibility_unknown"],
            "without_id": p["message_without_id"],
            "without_text": p["message_without_text"],
        },
        "message_duplicates": s.message_duplicates,
        "messages_without_time": p["message_time_missing"],
        "tickets_with_messages": tickets_with_messages,
        "messages_in_source": s.expected_messages,  # the view export's counts
        "message_texts_quarantined": s.texts,
        "notes_imported": built.kinds["note"],
        "attachments_imported": built.files_in_upload,
        "attachments_linked": built.files_linked,
        "attachments_missing": p["attachment_missing"],
        "macros": macros,
        "macro_duplicates": s.macro_duplicates,
        "macros_without_id": s.macros_without_id,
        "macros_without_text": s.macros_without_text,
        "macros_with_tags_not_kept": s.macros_with_tags,
        "macros_with_actions_not_imported": s.macros_with_actions,
        "macro_actions_in_export": s.macros_with_actions > 0,
        "articles": articles,
        "articles_without_id": s.articles_without_id,
        "articles_published_in_gorgias": published,
        "articles_publish": False,  # always drafts
        "field_definitions": n["fields"],
        "field_definition_conflicts": s.field_conflicts,
        "field_definitions_other_object": s.fields_other_object,
        "integrations": n["integrations"],
        "integration_types": integration_types,
        "tags_listed": n["tag_list"],
        "ticket_tags": n["ticket_tags"],
        "fields": [f for f in fields][:LIST_MAX],
        "statistics_not_imported": [c for c in STATISTICS if c in columns],
        "first_at": s.first.isoformat() if s.first else None,
        "last_at": s.last.isoformat() if s.last else None,
        "dates_timezone_assumed": s.dates_assumed + p["date_timezone_assumed"],
        "provided": provided,
        "missing": missing,
    }
    kinds = {inp.file: inp.kind for inp in inputs}
    return Validation(counts={"contacts": contacts, "tickets": tickets, "replies": macros,
                              "articles": articles},
                      kinds=kinds, warnings=warnings, report=report)  # fmt: skip


# The connector


class GorgiasExportConnector(FileImportSource):
    """Pages of customers, tickets (with a custom export's messages), articles (drafts) and
    saved replies from the joined export; the field list for the field plan."""

    status_map = parse.STATUS_MAP
    keeps_existing = True  # an export never changes a ticket CeDesk already has

    def __init__(self, files: OpenedSet, settings: Mapping[str, Any]) -> None:
        super().__init__(files, settings, source=parse.SOURCE)
        report = (settings.get("validation") or {}).get("report") or {}
        self.inputs = [Input.of(i) for i in report.get("inputs") or []]
        self.account = gorgias_account.account_of(settings)
        self.failures = rules.RecordFailures()
        self._index: ExportIndex | None = None
        self._agents: Agents | None = None
        self.has_messages = any(i.kind == "messages" for i in self.inputs)

    @property
    def index(self) -> ExportIndex:
        if self._index is None:
            prefix = str((self.settings.get("upload") or {}).get("prefix") or "")
            key = index_key(prefix, self.settings.get("files") or [])
            self._index = open_index(self.files, self.inputs, key)
        return self._index

    @property
    def agents(self) -> Agents:
        if self._agents is None:
            self._agents = self.index.agents()
        return self._agents

    async def fetch(self, attachment: Attachment, limit: int) -> bytes | None:
        """Only files inside the upload. A link is never fetched (no Gorgias host, nor any
        other, is contacted from file mode)."""
        url = attachment.url or ""
        if url.startswith(MEMBER_URL):
            return await super().fetch(attachment, limit)
        raise rules.FileUnusable("file_link_not_fetched")

    async def field_definitions(self) -> list[SourceField]:
        """The custom export's field list (Phase 5), or none."""
        return await in_file_thread(self.read_definitions)

    def read_definitions(self) -> list[SourceField]:
        out: list[SourceField] = []
        for _, fid, name, kind, entity, choices in self.index.field_defs():
            out.append(SourceField(entity=entity, external_id=fid or name, key=name, label=name,
                                   kind=kind, choices=tuple((c, c) for c in choices)))  # fmt: skip
        return out

    def _contact_fields(self) -> set[str]:
        return {rules.field_key(name) for _, _, name, _, entity, _ in self.index.field_defs()
                if entity == "contact"}  # fmt: skip

    def read_page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        limit = rules.PAGE_MAX
        if kind == "contacts":
            return self._contacts(cursor or {}, limit)
        if kind == "tickets":
            at = cursor or {}
            place = (int(at["num"]), str(at["id"])) if "id" in at else None
            rows = self.index.tickets(place, limit)
            items = [self._ticket(tid, value, texts) for tid, _, value, texts in rows]
            later: dict[str, Any] | None = None
            if len(rows) == limit:
                later = {"num": rows[-1][1], "id": rows[-1][0]}
            return Page(items, later)
        if kind == "articles":
            at = cursor or {}
            place = (int(at["num"]), str(at["key"])) if "key" in at else None
            found = self.index.articles(place, limit)
            articles = [self._article(key, v) for key, _, v in found]
            more: dict[str, Any] | None = None
            if len(found) == limit:
                more = {"num": found[-1][1], "key": found[-1][0]}
            return Page(articles, more)
        if kind == "replies":
            at = cursor or {}
            place = (int(at["num"]), str(at["id"])) if "id" in at else None
            found_macros = self.index.macros(place, limit)
            replies: list[Reply] = []
            for mid, _, name, body in found_macros:
                shortcut = parse.slug(name, mid)
                if shortcut and body.strip():
                    replies.append(Reply(mid, shortcut, rules.body(body)))
            next_macros: dict[str, Any] | None = None
            if len(found_macros) == limit:
                next_macros = {"num": found_macros[-1][1], "id": found_macros[-1][0]}
            return Page(replies, next_macros)
        return Page([], None)

    def _contacts(self, at: Mapping[str, Any], limit: int) -> Page[Contact]:
        """The customer file's customers first, then ticket customers it doesn't have."""
        if at.get("part", "customers") == "customers":
            after = str(at.get("after") or "")
            found = self.index.customers(after, limit)
            defined = self._contact_fields()
            people = [self._customer(row, defined) for row in found]
            if len(found) == limit:
                return Page(people, {"part": "customers", "after": found[-1][0]})
            return Page(people, {"part": "emails", "after": ""})
        after = str(at.get("after") or "")
        emails = self.index.contacts(after, limit)
        listed = [Contact(f"email:{e}", e, (n or e.split("@")[0])[:200]) for e, n in emails]
        return Page(listed, {"part": "emails", "after": emails[-1][0]}
                    if len(emails) == limit else None)  # fmt: skip

    @staticmethod
    def _customer(row: Sequence[Any], defined: set[str]) -> Contact:
        key, cid, email, name, notes, phone, extra = row
        values = json.loads(extra or "{}")
        attributes = {k: v for k, v in values.items() if rules.field_key(k) in defined}
        rest = {k: v for k, v in values.items() if k not in attributes}
        parts = []
        if notes and str(notes).strip():
            parts.append("Gorgias customer notes:\n" + str(notes).strip())
        if rest:
            parts.append(
                "Gorgias customer fields:\n" + "\n".join(f"{k}: {v}" for k, v in rest.items())
            )
        label = (name or (email or "").split("@")[0] or "Unknown")[:200]
        return Contact(str(cid) if cid else str(key), email, label, phone=phone,
                       attributes=attributes, notes="\n\n".join(parts) or None)  # fmt: skip

    def _requester(self, tid: str, v: Mapping[str, str]) -> Contact:
        cid = _id(v.get(CUSTOMER_ID, ""))
        email = (v.get(CUSTOMER_EMAIL) or "").lower()
        email = email if "@" in email else ""
        name = (v.get(CUSTOMER_NAME) or "").strip()
        found = self.index.customer(cid=cid) if cid else (
            self.index.customer(email=email) if email else None)  # fmt: skip
        if found is not None:
            cid = cid or (found[0] or "")
            email = email or (found[1] or "")
            name = name or (found[2] or "")
        label = (name or email.split("@")[0])[:200] or "Unknown"
        if cid:
            return Contact(cid, email or None, label)
        if email:
            return Contact(f"email:{email}", email, label)
        return Contact(f"ticket-{tid}", None, label)

    def _article(self, key: str, v: Mapping[str, str]) -> Article:
        category = v.get("category", "").strip()
        return Article(
            external_id=key,
            title=rules.subject(v.get("title")),
            body=markdown.from_html(v.get("content", "")),
            category=Category(f"name:{category.lower()}"[:200], category) if category else None,
            published=False,  # never published by an import
            meta_title=v.get("seo_title") or None,
            meta_description=v.get("seo_description") or None,
        )

    def _ticket(self, tid: str, v: Mapping[str, str], texts: int) -> Ticket:
        requester = self._requester(tid, v)
        created, assumed = parse_date(v.get(CREATED, ""))
        closed, assumed_closed = parse_date(v.get(CLOSED, ""))
        if assumed or assumed_closed:
            rules.loss("date_timezone_assumed")
        status = (v.get(STATUS) or "").strip().lower()
        if status not in STATUSES:
            rules.loss("status_inferred")
            status = "closed" if closed else "open"
        if texts:
            rules.loss("message_direction_unknown", texts)
        messages: list[Message] = []
        history = HISTORY
        if not self.has_messages:
            rules.loss("messages_not_in_export")
            self.failures.incomplete("ticket", tid, NO_MESSAGES)
        else:
            rows = self.index.messages(tid)
            first = next((d for d in (parse_date(r.at)[0] for r in rows) if d), None)
            fallback = rules.first_date(created, first, closed)
            built = build_messages(tid, rows, (requester.email or "").lower(), fallback,
                                   self.agents, self.index)  # fmt: skip
            messages = built.messages
            for key, n in built.problems.items():
                if n:
                    rules.loss(key, n)
            if built.capped:
                rules.loss("history_capped")
                self.failures.incomplete("ticket", tid, f"Only the first {MESSAGES_MAX} "
                                         "messages were read (a safety limit).")  # fmt: skip
            note = _left_out_note(built.problems)
            if note:
                self.failures.incomplete("ticket", tid, note)
            history = CUSTOM_HISTORY if messages else CUSTOM_NO_ROWS
            if not rows:
                rules.loss("messages_not_in_export")
                self.failures.incomplete("ticket", tid, NO_ROWS)
        created = rules.dated(self.failures, "ticket", tid, created,
                              messages[0].created_at if messages else None, closed)  # fmt: skip
        fields: dict[str, Any] = {}
        for key, label in KEPT_AS_FIELDS.items():
            if v.get(key):
                fields[label] = v[key]
        for key, value in v.items():
            if key not in DOCUMENTED and value:
                fields[key] = value
        score = _int(v.get(SCORE, ""))
        csat = None
        if score is not None and 1 <= score <= 5:
            csat = Csat(score, (v.get(SURVEY_COMMENT) or "").strip() or None,
                        parse_date(v.get(SCORED, ""))[0])  # fmt: skip
        link = v.get(LINK, "")
        source_url = link if link.startswith("https://") and account_in(link) else None
        assignee = (v.get(ASSIGNEE_EMAIL) or "").strip()
        assignee_name = (v.get(ASSIGNEE_NAME) or "").strip()
        aid = _id(v.get(ASSIGNEE_ID, ""))
        if aid and aid in self.agents.by_id:
            known_email, known_name = self.agents.by_id[aid]
            assignee = assignee or (known_email or "")
            assignee_name = assignee_name or (known_name or "")
        tags = _split_tags(v.get(TAGS, ""))
        if self.inputs and any(i.kind == "ticket_tags" for i in self.inputs):
            tags += [t for t in self.index.ticket_tags(tid) if t not in tags]
        return Ticket(
            external_id=tid,
            subject=rules.subject(v.get(SUBJECT)),
            status=status,
            created_at=created,
            requester=requester,
            messages=tuple(messages),
            priority=(v.get(PRIORITY) or "").lower() or None,
            channel=(v.get(CHANNEL) or "").lower() or None,
            assignee_email=assignee if "@" in assignee else None,
            assignee_name=assignee_name[:200] or None,
            tags=tags,
            fields=fields,
            resolved_at=closed,
            csat=csat,
            source_url=source_url,
            history=history,
        )

    def close(self) -> None:
        if self._index is not None:
            self._index.close()
            self._index = None
        super().close()


class GorgiasExportFormat:
    id = FORMAT_ID
    label = LABEL
    sources: tuple[str, ...] = (parse.SOURCE,)

    def validate(self, files: OpenedSet) -> Validation:
        return validate(files)

    def connector(self, files: OpenedSet, settings: Mapping[str, Any]) -> FileImportSource:
        return GorgiasExportConnector(files, settings)


FORMAT = GorgiasExportFormat()


def register() -> None:
    """Adds the format (done at import, as the other formats)."""
    FILE_FORMATS[FORMAT_ID] = FORMAT


register()
