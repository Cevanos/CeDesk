"""Import rules (md M1-M10, section 8) that need no database and no network.

An import reads another help desk through a `SourceConnector` (one class per source) and
the framework (`service/imports/framework.py`) writes what it reads. This module holds the
shapes they share and the rules that decide how a source record becomes a CeDesk one:

- records a connector hands over (`Contact`, `Ticket`, `Message`, `Article`, `Reply`);
- status, priority and channel mapping (a source's words onto CeDesk's few);
- the team suggested for a source group by its name (md 8.2 step 2);
- the options of a run (what to bring, which team each group goes to) and the cursor a
  run resumes from after a crash or a pause.
"""

import hashlib
import random
import re
import unicodedata
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from cedesk.helpdesk.domain.reports import IMPORT_SOURCES

SOURCES = IMPORT_SOURCES
AVAILABLE_SOURCES: tuple[str, ...] = (
    "intercom", "zendesk", "freshdesk", "gorgias", "helpscout", "hubspot", "zoho",
)  # fmt: skip
"""Sources an Admin can connect to (md M1: all 8 with CSV). A CSV file is uploaded, not
connected."""
KINDS: tuple[str, ...] = ("contacts", "tickets", "articles", "replies")  # the order of a run
PAGE_MAX = 100  # records written per transaction: a page is a commit
BUDGET_SECONDS = 20.0  # one worker pass works on imports this long, then lets the rest run
LEASE_SECONDS = 120  # a run not heard from for this long may be taken by another worker
DEFAULT_RATE_WAIT = 60  # seconds, when a 429 carries no Retry-After
MAX_RATE_WAIT = 3600
SUBJECT_MAX = 250  # hd_ticket.subject
BODY_MAX = 50_000  # hd_message.body; a longer body is kept whole as a .txt file (P0-6)
TEXT_SAFETY_MAX = 5_000_000  # one message's text read from a source, beyond which it is cut
TAG_MAX = 20  # CeDesk's own rule (domain/tickets.py); more are kept in the field `more_tags`
FIELD_MAX = 200
FIELD_TEXT_MAX = 10_000
FILE_MAX = 25 * 1024 * 1024  # a file bigger than this is kept as a link, not copied (md 8.2 step 5)
FILES_PER_MESSAGE = 20
SYNC_SOURCES: tuple[str, ...] = AVAILABLE_SOURCES  # a CSV file has nothing to ask again


def sync_allowed(source: str, settings: Mapping[str, Any] | None = None) -> bool:
    """Whether a connection can keep syncing until go-live (M9): an API source can; a CSV
    file and uploaded export files (`settings.mode == "export"`, import plan Phase 1) can't,
    whatever source they are for: there is nothing to ask again."""
    if settings is not None and settings.get("mode") == "export":
        return False
    return source in SYNC_SOURCES


SYNC_EVERY_SECONDS = 300  # "keep syncing until go-live": the worker looks every 5 minutes
SYNC_OVERLAP_SECONDS = 300  # each look starts this far before the last one, so none is missed

LABELS = {
    "intercom": "Intercom",
    "zendesk": "Zendesk",
    "freshdesk": "Freshdesk",
    "gorgias": "Gorgias",
    "helpscout": "Help Scout",
    "hubspot": "HubSpot",
    "zoho": "Zoho Desk",
    "csv": "CSV file",
}
GROUP_NAMES = {
    "intercom": "Teams",
    "zendesk": "Groups",
    "freshdesk": "Groups",
    "gorgias": "Teams",
    "helpscout": "Mailboxes",
    "hubspot": "Pipelines",
    "zoho": "Departments",
    "csv": "Teams",
}


def label(source: str) -> str:
    return LABELS.get(source, source)


# What a connector hands over


@dataclass(frozen=True)
class AccountInfo:
    name: str  # shown after connecting: "acme.zendesk.com"
    # Import plan Phase 4 (sources that can tell): whose key this is and what it may read.
    credential_kind: str | None = None  # one of CREDENTIAL_KINDS, None: the source can't say
    admin: bool | None = None  # the key has administrator rights (None: can't tell)
    permissions: tuple[tuple[str, bool], ...] = ()  # (area, readable), each one probed
    notes: tuple[str, ...] = ()  # warnings for the Admin (a personal or an admin key, ...)
    # The source account's stable id, never its display name (Intercom: `app.id_code`).
    # None: the source can't say. Compared to tell one account from another (renames and
    # new tokens for the same account keep it).
    account_id: str | None = None


CREDENTIAL_KINDS = ("service_account", "agent", "unknown")


@dataclass(frozen=True)
class SourceField:
    """A custom field's definition in the source (import plan Phase 4, read for Phase 5,
    which creates CeDesk fields from it). `entity`: ticket, contact or company; `key`: the
    name values are keyed by in the source's records; `kind`: the source's own type name;
    `choices`: (stored value, label) of a dropdown or a status."""

    entity: str
    external_id: str
    key: str
    label: str
    kind: str
    choices: tuple[tuple[str, str], ...] = ()
    default: bool = False  # one of the source's built-in fields


@dataclass(frozen=True)
class SourceCompany:
    """A company (organization) record in the source, read in full (Phase 4) for Phase 5
    to store. Until then contacts are linked to a company by name only, as before."""

    external_id: str
    name: str
    domains: tuple[str, ...] = ()
    description: str | None = None
    fields: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceStatus:
    """A ticket status the source defines beyond the ones its `status_map` knows: the
    Admin maps it before a run may start (never "open" by default, Phase 4)."""

    code: str
    label: str


@dataclass(frozen=True)
class Counts:
    contacts: int = 0
    tickets: int = 0
    articles: int = 0
    replies: int = 0
    groups: int = 0


@dataclass(frozen=True)
class Group:
    external_id: str
    name: str


@dataclass(frozen=True)
class Contact:
    external_id: str
    email: str | None  # None: the source has none; the framework makes a placeholder one
    name: str
    phone: str | None = None
    other_emails: Sequence[str] = ()
    organization: str | None = None  # the company / organization's name in the source
    attributes: Mapping[str, Any] = field(default_factory=dict)  # custom attributes
    # The source's notes about the customer (a Gorgias custom export): kept as one contact
    # note, added once (never twice when the same text comes again).
    notes: str | None = None


@dataclass(frozen=True)
class Attachment:
    """A file on a source message. `url` is whatever the connector needs to fetch it (it
    decides how: some sources need the account's credentials, some hand out a signed link)."""

    name: str
    url: str
    size: int | None = None  # bytes, when the source says
    mime: str | None = None


@dataclass(frozen=True)
class Message:
    kind: str  # customer | agent | note
    body: str
    created_at: datetime
    external_id: str | None = None
    author_name: str | None = None
    author_email: str | None = None
    attachments: Sequence[Attachment] = ()
    to: Sequence[str] = ()  # recipients' addresses, when the source gives them (P2-21)
    cc: Sequence[str] = ()
    bcc: Sequence[str] = ()


@dataclass(frozen=True)
class Csat:
    score: int
    comment: str | None = None
    rated_at: datetime | None = None


@dataclass(frozen=True)
class Ticket:
    external_id: str
    subject: str
    status: str  # the source's word; mapped by the connector's `status_map`
    created_at: datetime
    requester: Contact
    messages: Sequence[Message] = ()
    priority: str | None = None
    channel: str | None = None
    group_id: str | None = None
    assignee_email: str | None = None
    tags: Sequence[str] = ()
    fields: Mapping[str, Any] = field(default_factory=dict)
    assignee_name: str | None = None  # Phase 5: kept when no member matches (historical)
    updated_at: datetime | None = None
    resolved_at: datetime | None = None
    csat: Csat | None = None
    ticket_type: str | None = None  # the source's type name (question, incident, ...)
    source_url: str | None = None  # where the ticket is in the source's own screens
    cc: Sequence[str] = ()  # people copied on the ticket (emails)
    followers: Sequence[str] = ()  # agents following it (emails)
    links: Sequence["Link"] = ()  # parent / child / related / merged tickets in the source
    sla_due_at: datetime | None = None  # the source's own due time, when it gives one
    sla_breached: bool | None = None
    # What the import brings of its history, when it isn't all of it (a ticket export with no
    # messages): the first system line says this instead of "with full history".
    history: str | None = None


LINK_RELATIONS: tuple[str, ...] = ("parent", "child", "related", "merged_into", "duplicate")


@dataclass(frozen=True)
class Link:
    relation: str  # one of LINK_RELATIONS, seen from the ticket that carries the link
    external_id: str  # the other ticket's id in the source


@dataclass(frozen=True)
class Category:
    external_id: str
    name: str


@dataclass(frozen=True)
class Article:
    external_id: str
    title: str
    body: str
    category: Category | None = None
    published: bool = True
    locale: str | None = None  # a translation's language; None: the source's default
    translation_of: str | None = None  # the external id of the article this translates
    published_at: datetime | None = None  # when the source first published it
    updated_at: datetime | None = None
    meta_title: str | None = None  # the source's SEO title and description, when it gives them
    meta_description: str | None = None


@dataclass(frozen=True)
class Reply:
    external_id: str
    shortcut: str
    body: str


@dataclass(frozen=True)
class Page[T]:
    items: Sequence[T]
    cursor: Mapping[str, Any] | None  # None: the last page
    # A sync page's tickets the source has since marked spam, trashed or deleted, by source
    # id, with that word: the sync closes the CeDesk copy with a note instead of leaving it.
    gone: Mapping[str, str] = field(default_factory=dict)


class RateLimited(Exception):
    """The source answered 429. The run pauses `retry_after` seconds, then goes on."""

    def __init__(self, retry_after: int | None = None) -> None:
        super().__init__("The source is rate limiting this import.")
        self.retry_after = retry_after


class SourceError(Exception):
    """The source can't be read. `permanent`: retrying won't help (bad credentials, no
    such account); otherwise it is down or slow and the run tries again, waiting at least
    `retry_after` seconds when the source said so. `status`: the HTTP status the source
    answered, when there was one (a connector tells a refused key, 401/403, from the rest by
    it, never by the words)."""

    def __init__(
        self,
        message: str,
        *,
        permanent: bool,
        retry_after: int | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.retry_after = retry_after
        self.status = status

    @property
    def refused(self) -> bool:
        """The source refused the key (401/403)."""
        return self.status in (401, 403)


class LeaseLost(Exception):
    """This worker's lease on the run ran out and another worker took the run (its
    `lease_token` changed). Raised by every write a worker makes about the run, so a stalled
    worker can't save a page, move the cursor or end the run; its transaction rolls back
    and it stops quietly."""


class FileUnusable(Exception):
    """A connector's `fetch` says a file can't be copied and why (`key`, one of
    `LOSS_KEYS`), e.g. the source answered a placeholder image instead of the file. The
    framework keeps a link line with that reason and counts it once."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class RecordGone(SourceError):
    """A 404 on a call about one record the source listed a moment ago (its messages, its
    details): it was deleted since. Only that record is left out (`RecordFailures`). Raised
    only for calls made with `record=True`; a 404 anywhere else, and a 401/403 always, is an
    account problem that stops the run."""

    def __init__(self, message: str) -> None:
        super().__init__(message, permanent=True, status=404)


# Records that could not be read (P0-2)

FAILURE_CATEGORIES: tuple[str, ...] = ("not_found", "temporary", "incomplete")
"""`not_found`: the source no longer has it (a 404 after listing it). `temporary`: it kept
failing (a 5xx, a timeout) after every retry of its page, so it was set aside. `incomplete`:
it was imported, but part of its history could not be read (a Zendesk ticket whose comments
answer 404 is imported with its description only); it stays open until a later read brings
the rest, or an Admin dismisses it."""


@dataclass(frozen=True)
class Failure:
    kind: str  # contact | ticket | article | reply
    external_id: str
    category: str  # one of FAILURE_CATEGORIES
    error: str  # our own words (`SourceError` messages): never a credential or customer text


class RecordFailures:
    """What a connector couldn't read, one record at a time, while it builds a page.

    A connector reads a ticket's messages with `guard(...)`. A record that is gone is noted
    and left out, and the rest of the page goes on. A temporary error is raised again, so the
    whole page is retried with backoff, until `isolate` is set: the framework sets it for the
    one last try after the run's retries ran out, and then the record that keeps failing is
    noted and left out too. Credentials refused (401/403), any other permanent error and a 429
    are never noted: they are about the account, not the record, and stop or pause the run.

    The framework takes the notes with `take()` and writes them in the same transaction as
    the page and its cursor, so a page never moves on without them."""

    def __init__(self, *, isolate: bool = False) -> None:
        self.isolate = isolate
        self._noted: list[Failure] = []

    def absorb(self, kind: str, external_id: str, exc: SourceError) -> bool:
        """Notes `exc` against the record when it is about that record alone; False when the
        caller must raise it."""
        if isinstance(exc, RecordGone):
            category = "not_found"
        elif not exc.permanent and self.isolate:
            category = "temporary"
        else:
            return False
        self._noted.append(Failure(kind, str(external_id)[:200], category, str(exc)[:500]))
        return True

    async def guard[T](
        self, kind: str, external_id: str, call: Callable[[], Awaitable[T]]
    ) -> T | None:
        """`call()`, or None when it failed for this record alone (and that was noted)."""
        try:
            return await call()
        except SourceError as exc:
            if not self.absorb(kind, external_id, exc):
                raise
        return None

    def incomplete(self, kind: str, external_id: str, error: str) -> None:
        """Notes a record that is imported without part of its history (the record is kept;
        what is missing is not passed off as complete)."""
        self._noted.append(Failure(kind, str(external_id)[:200], "incomplete", error[:500]))

    def take(self) -> list[Failure]:
        noted, self._noted = self._noted, []
        return noted


# Retrying a page that failed for a while (P0-2)


@dataclass(frozen=True)
class RetryPolicy:
    """How long a run keeps trying a page that fails with a temporary error (a 5xx, a
    timeout, a connection error) before it gives up on the record that fails.

    The wait doubles from `base_seconds` up to `max_seconds`, each time with jitter (between
    half and all of it, so many runs that failed together don't retry together), and never
    less than the source's own Retry-After. The defaults (8 tries: 30 s, 1, 2, 4, 8, 16 and
    32 min, then 1 h, about 1 to 2 h in all) ride out a typical outage of a help desk's API
    without holding a run for good. After `attempts` failed tries, one more try isolates the
    records that fail (`RecordFailures.isolate`); if the page itself still can't be read,
    the run stops with a message that says so. A 429 is not a failure: it waits for
    Retry-After and uses up no try. Set from `Settings.import_retry_*`."""

    attempts: int = 8
    base_seconds: float = 30.0
    max_seconds: float = 3600.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("A retry policy needs at least one attempt.")
        if self.base_seconds <= 0 or self.max_seconds < self.base_seconds:
            raise ValueError("A retry policy needs 0 < base_seconds <= max_seconds.")

    def delay(
        self, attempt: int, retry_after: int | None, *, rand: Callable[[], float] = random.random
    ) -> int:
        """Seconds to wait after the `attempt`-th failed try (1 is the first)."""
        backoff = min(self.max_seconds, self.base_seconds * 2 ** max(0, attempt - 1))
        wait = backoff * (0.5 + 0.5 * rand())
        if retry_after is not None and retry_after > 0:
            wait = max(wait, float(retry_after))
        return max(1, min(int(wait), MAX_RATE_WAIT))


class SourceConnector(Protocol):
    source: str
    status_map: Mapping[str, str]  # the source's status word -> open | pending | resolved

    async def check(self) -> AccountInfo:
        """Reads one record to prove the credentials work."""
        ...

    async def discover(self) -> Counts: ...

    async def groups(self) -> Sequence[Group]: ...

    async def page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        """One page of `kind` (one of `KINDS`) after `cursor` (None: the first page)."""
        ...


@runtime_checkable
class FileSource(Protocol):
    """A connector that can hand over the bytes of an attachment."""

    async def fetch(self, attachment: Attachment, limit: int) -> bytes | None:
        """The file's bytes, or None when the source no longer has it or it is bigger than
        `limit`. Never reads more than `limit` bytes."""
        ...


@dataclass(frozen=True)
class SourceRules:
    """A source's automation rules as the source returns them (read-only), for the rule
    import (whitespace item 05). The lists hold the source's own JSON."""

    triggers: Sequence[Mapping[str, Any]]
    automations: Sequence[Mapping[str, Any]]
    sla_policies: Sequence[Mapping[str, Any]]
    groups: Mapping[str, str]  # the source's group id -> name
    sla_note: str | None = None  # why the SLA policies could not be read, when they could not
    # Phase 7: rules of a source that types them (Freshdesk automations), as
    # (type, the rule's own JSON): ticket_creation, hourly or ticket_update.
    typed: Sequence[tuple[str, Mapping[str, Any]]] = ()
    platform: str = "Zendesk"  # the source's name in the report


@runtime_checkable
class RuleSource(Protocol):
    """A connector that can read the source's automation rules."""

    async def rules(self) -> SourceRules: ...


@runtime_checkable
class FieldSource(Protocol):
    """A connector that knows its source's custom field definitions (Phase 5)."""

    async def field_definitions(self) -> Sequence[SourceField]: ...


@runtime_checkable
class CompanySource(Protocol):
    """A connector that can list its source's companies in full (Phase 5)."""

    async def companies(self) -> Sequence[SourceCompany]: ...


@runtime_checkable
class StatusSource(Protocol):
    """A connector whose source lets an account define its own ticket statuses (Phase 4)."""

    async def custom_statuses(self) -> Sequence[SourceStatus]:
        """The statuses beyond the connector's `status_map`, read from the source."""
        ...


@runtime_checkable
class ChangeSource(Protocol):
    """A connector that can say what changed in the source since a time (M9)."""

    async def changed_tickets(
        self, since: datetime, cursor: Mapping[str, Any] | None
    ) -> Page[Ticket]:
        """Tickets created or updated at or after `since`, with all their messages, one page
        at a time (the same shape as `page("tickets", cursor)`)."""
        ...


def gave_up(source: str, tries: int, error: str, state: str) -> str:
    """What a run says when a page still can't be read after every retry and the isolating
    try (`RetryPolicy`). `state` `done` is a sync look (it is tried again later)."""
    head = f"{label(source)} kept failing after {tries} tries ({error[:200]})."
    if state == "done":
        return f"{head} This look at the source is tried again in an hour."
    return (
        f"{head} Nothing after the last saved page was imported. Start the import again "
        "when the source works: what is already here is skipped."
    )


def wait_seconds(retry_after: int | None) -> int:
    if retry_after is None or retry_after < 1:
        return DEFAULT_RATE_WAIT
    return min(retry_after, MAX_RATE_WAIT)


# Mapping a source's words onto CeDesk's


def status(raw: str | None, mapping: Mapping[str, str]) -> str:
    """open, pending or resolved. A word the map doesn't know is open: a ticket nobody
    can see because its status was unknown would be worse than one that is open."""
    found = mapping.get((raw or "").strip().lower())
    return found if found in ("open", "pending", "resolved") else "open"


_PRIORITIES = {
    "urgent": "urgent", "critical": "urgent", "p1": "urgent", "highest": "urgent",
    "high": "high", "p2": "high",
    "medium": "medium", "normal": "medium", "standard": "medium", "p3": "medium",
    "low": "low", "p4": "low", "lowest": "low",
}  # fmt: skip


def priority(raw: str | None) -> str:
    return _PRIORITIES.get((raw or "").strip().lower(), "medium")


_CHANNELS = {
    "email": "email", "mail": "email",
    "chat": "chat", "live_chat": "chat", "messenger": "chat", "whatsapp": "chat",
    "sms": "chat", "social": "chat", "twitter": "chat", "facebook": "chat", "instagram": "chat",
    "facebook_messenger": "chat", "facebook_mention": "chat", "facebook_comment": "chat",
    "facebook_post": "chat", "instagram_direct_message": "chat", "instagram_comment": "chat",
    "instagram_ad_comment": "chat", "instagram_mention": "chat", "twitter_direct_message": "chat",
    "tweet": "chat", "x": "chat", "line": "chat", "telegram": "chat", "viber": "chat",
    "slack": "chat", "mobihelp": "chat", "bot": "chat",
    "phone": "phone", "voice": "phone", "call": "phone", "aircall": "phone",
    "web": "web", "form": "web", "web_form": "web", "contact_form": "web",
    "help_center": "web", "feedback_widget": "web", "widget": "web", "forum": "web",
    "forums": "web", "community": "web", "yotpo_review": "web", "review": "web",
    "ecommerce": "web", "e_commerce": "web",
    "portal": "portal", "customer_portal": "portal", "api": "api",
}  # fmt: skip


def channel(raw: str | None) -> str:
    """The nearest CeDesk channel. The source stays in `hd_ticket.source`, which is what
    shows "Zendesk (imported)"; CeDesk's channel list is short on purpose. Spaces and
    hyphens read alike, so `facebook-messenger` and "Customer Portal" are found."""
    key = (raw or "").strip().lower().replace(" ", "_").replace("-", "_")
    return _CHANNELS.get(key, "api")


# Teams


_TEAM_WORDS = (
    ("Billing", ("billing", "pay", "account")),
    ("Shipping", ("ship", "deliver", "logistic", "return")),
    ("Tech", ("tier 2", "tech")),
)


def suggest_team(group_name: str, team_names: Sequence[str]) -> str | None:
    """The CeDesk team a source group probably maps to: the same name, else by words
    (billing, pay or account -> Billing; ship, deliver, logistic or return -> Shipping;
    tier 2 or tech -> Tech). Only a team that exists is suggested."""
    lowered = group_name.strip().lower()
    by_name = {t.lower(): t for t in team_names}
    if lowered in by_name:
        return by_name[lowered]
    for team, words in _TEAM_WORDS:
        if team.lower() in by_name and any(w in lowered for w in words):
            return by_name[team.lower()]
    return None


# Text


def without_nul(value: Any) -> Any:
    """A source record with NUL taken out of every text in it: Postgres refuses it."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list | tuple):
        return type(value)(without_nul(v) for v in value)
    if isinstance(value, Mapping):
        return {without_nul(k): without_nul(v) for k, v in value.items()}
    if is_dataclass(value) and not isinstance(value, type):
        return replace(
            value,
            **{f.name: without_nul(getattr(value, f.name)) for f in fields(value) if f.init},
        )
    return value


def subject(raw: str | None) -> str:
    text = " ".join((raw or "").replace("\x00", "").split())
    if len(text) > SUBJECT_MAX:
        loss("subject_cut")
    return text[:SUBJECT_MAX] or "(no subject)"


def body(raw: str | None) -> str:
    """A message's text. Not cut at `BODY_MAX`: the framework keeps a longer one whole, as a
    text file on the message (P0-6). Only text past `TEXT_SAFETY_MAX` is cut, and counted."""
    text = (raw or "").replace("\x00", "").strip()
    if len(text) > TEXT_SAFETY_MAX:
        loss("text_cut")
        return text[:TEXT_SAFETY_MAX]
    return text


def unknown_agent(name: str | None, source: str) -> str:
    """How an agent who isn't in CeDesk is named on their messages (md 8.2 step 5)."""
    return f"{(name or 'An agent').strip()[:80]} ({label(source)}, not in CeDesk)"


def placeholder_email(source: str, external_id: str) -> str:
    """For a contact the source knows by no email: `<source>-<id>@<source>.invalid`, never
    a real address (the same idea as the Cevanos chat customer)."""
    safe = re.sub(r"[^a-z0-9._-]", "-", external_id.lower())[:60].strip("-.") or "unknown"
    return f"{source}-{safe}@{source}.invalid"


NAME_MAX = 40  # a CeDesk tag and an `hd_ticket.fields` key
# How tags and field names are cleaned. A run keeps the rules it started with (saved in its
# options), so the Admin's mappings, drops and field decisions, keyed by cleaned names, go
# on matching for a run or sync that began before the rules changed. 1: cut at 40 and
# non-Latin letters dropped; 2: accents taken off, a code for what can't be kept, long
# names kept apart by a code.
NAMES_OLD = 1
NAMES_NOW = 2
_SHORT_HASH = 8
_KEPT = re.compile(r"[a-z0-9]")


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_SHORT_HASH]


def _fit_long(name: str, joiner: str) -> str:
    """`name` cut to 40 so that two names sharing their first 40 characters stay apart: a
    longer one is its first 31 characters, `joiner` and 8 hex of the whole name."""
    if len(name) <= NAME_MAX:
        return name
    return f"{name[: NAME_MAX - _SHORT_HASH - 1]}{joiner}{_short_hash(name)}"


def _ascii(raw: str) -> str:
    """Lower case with accents taken off (`Café` -> `cafe`, `ß` -> `ss`)."""
    decomposed = unicodedata.normalize("NFKD", raw.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _old_tag(raw: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")[:NAME_MAX]


def _tag_fit(raw: str, names: int = NAMES_NOW) -> tuple[str, str | None]:
    """A source's tag as CeDesk's tag rule takes it (`^[a-z0-9][a-z0-9_-]{0,39}$`), and the
    loss to count: `tag_renamed` when it changed beyond case and spaces, `tag_dropped` when
    nothing is left (punctuation only). A tag that loses a letter, digit or symbol the rule
    can't hold (`日本語`, `vip 日本`, `🔥`) ends in 8 hex of its text (`tag-1a2b3c4d`,
    `vip-1a2b3c4d`), so it never merges into another tag; the same source tag always gives
    the same CeDesk tag. With `NAMES_OLD`, the tag as the old rule made it, nothing counted."""
    if names == NAMES_OLD:
        return _old_tag(raw), None
    plain = " ".join(raw.split())
    if not plain:
        return "", None
    latin = _ascii(plain)
    tag = re.sub(r"[^a-z0-9_-]+", "-", latin).strip("-_")
    lost = [c for c in latin if unicodedata.category(c)[0] in "LNS" and not _KEPT.match(c)]
    if lost:
        code = _short_hash(unicodedata.normalize("NFC", plain.casefold()))
        tag = f"{tag[: NAME_MAX - _SHORT_HASH - 1].rstrip('-_') or 'tag'}-{code}"
    elif not tag:
        return "", "tag_dropped"
    tag = _fit_long(tag, "-")
    return tag, None if tag == "-".join(plain.lower().split()) else "tag_renamed"


def tag_of(raw: str, names: int = NAMES_NOW) -> str:
    """A source's tag made fit CeDesk's tag rule (lower case, `a-z 0-9 _ -`, 40 long);
    "" only for a tag with no letter, digit or symbol."""
    return _tag_fit(raw, names)[0]


def all_tags(
    tags: Sequence[str],
    source: str,
    tag_map: Mapping[str, str | None] | None = None,
    *,
    count: bool = False,
    names: int = NAMES_NOW,
) -> list[str]:
    """Every tag of the source made fit CeDesk's tag rule, `imported-<source>` first.
    `tag_map` (the Admin's mapping, keyed by the cleaned tag) renames a tag, or drops it
    (None); a tag not in it is kept as it is. `count`: the tags the rule changed or dropped
    (not the Admin's mapping) are counted (`tag_renamed`, `tag_dropped`)."""
    out = [f"imported-{source}"]
    for raw in tags:
        cleaned, lost = _tag_fit(raw, names)
        if count and lost:
            loss(lost)
        tag = tag_map[cleaned] if tag_map and cleaned in tag_map else cleaned
        if tag and tag not in out:
            out.append(tag)
    return out


def clean_tags(
    tags: Sequence[str],
    source: str,
    tag_map: Mapping[str, str | None] | None = None,
    names: int = NAMES_NOW,
) -> list[str]:
    """`all_tags` cut to CeDesk's 20. The framework keeps the rest in the field
    `more_tags` (`more_tags`) and counts it, so none is lost."""
    return all_tags(tags, source, tag_map, names=names)[:TAG_MAX]


def more_tags(
    tags: Sequence[str],
    source: str,
    tag_map: Mapping[str, str | None] | None = None,
    names: int = NAMES_NOW,
) -> str | None:
    """The tags past CeDesk's 20, comma separated, for the ticket field `more_tags`. Counts
    the tags the rule changed or dropped: it runs once per ticket's fields, where
    `tags_over_limit` is counted too."""
    extra = all_tags(tags, source, tag_map, count=True, names=names)[TAG_MAX:]
    return ", ".join(extra) or None


# Fields CeDesk writes itself on an imported ticket (service/imports/framework.py `_fields`):
# a field map can't point a source field at them.
OWN_FIELDS = frozenset({
    "more_tags", "source_type", "source_url", "source_cc", "source_followers", "source_links",
    "source_sla_due_at", "source_sla_breached",
})  # fmt: skip


def map_fields(fields: Mapping[str, str], field_map: Mapping[str, str | None]) -> dict[str, str]:
    """`field_map` (keyed by the cleaned field key) moves a field to another key, or drops
    it (None). Two fields mapped to one key: the first one in the source's order wins, and a
    different value of the other is counted (`field_collision`), never dropped unseen."""
    if not field_map:
        return dict(fields)
    out: dict[str, str] = {}
    for key, value in fields.items():
        target = field_map[key] if key in field_map else key
        if not target:
            continue
        if target not in out:
            out[target] = value
        elif out[target] != value:
            loss("field_collision")
    return out


def field_key(key: object, names: int = NAMES_NOW) -> str:
    """A source's field name as an `hd_ticket.fields` key: lower case `a-z 0-9 _`, starting
    with a letter (`f_` is put before one that starts with a digit, as CSV's `field.123`).
    A pure function of the whole name: one over 40 is its first 31 characters, `_` and 8 hex
    of the whole, so two long names never share a key and a name has one key on every
    ticket. A name of 40 or fewer keeps the key it always had. With `NAMES_OLD`, a longer
    one is cut at 40, as before."""
    name = re.sub(r"[^a-z0-9_]+", "_", str(key).strip().lower()).strip("_")
    if names == NAMES_OLD:
        name = name[:NAME_MAX]
        return f"f_{name}"[:NAME_MAX] if name and not name[0].isalpha() else name
    if name and not name[0].isalpha():
        name = f"f_{name}"
    return _fit_long(name, "_")


def clean_fields(raw: Mapping[str, Any], names: int = NAMES_NOW) -> dict[str, str]:
    """Custom field values as plain text, under keys that fit `hd_ticket.fields`. A value
    0 or False is kept (it is a value); only None and "" are "no value". A name with no
    Latin letter or digit at all becomes `field_<n>`; anything cut or left out is counted
    (`field_cut`, `fields_over_limit`)."""
    out: dict[str, str] = {}
    for n, (key, value) in enumerate(raw.items(), start=1):
        if value is None or value == "":
            continue
        name = field_key(key, names) or f"field_{n}"
        if name in out:
            name = f"{name[:34]}_{n}"
        if len(out) >= FIELD_MAX:
            loss("fields_over_limit")
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            text = ", ".join(str(v) for v in value)
        else:
            text = str(value)
        if len(text) > FIELD_TEXT_MAX:
            loss("field_cut")
        out[name] = text[:FIELD_TEXT_MAX]
    return out


def link_line(name: str, size: int | None, url: str, why: str) -> str:
    """The system line for a file kept as a link instead of a copy."""
    big = f" ({size / (1024 * 1024):.1f} MB)" if size else ""
    return f"Attachment kept as a link ({why}): {name[:120]}{big} · {url[:500]}"


def history_line(
    source: str, group: str | None, external_id: str, raw_status: str, history: str | None = None
) -> str:
    """The first system line of an imported ticket (md 8.2 step 5). `history`: what of its
    history was imported, when not all of it (never "full history" then)."""
    parts = [f"Imported from {label(source)} " + (history or "with full history")]
    if group:
        parts.append(group)
    parts.append(f"source ID {external_id}")
    parts.append(f"was {raw_status or 'open'}")
    return " · ".join(parts)


# Dates (P1-13)

EARLIEST = datetime(1980, 1, 1, tzinfo=UTC)


def valid_date(value: datetime | None, *, now: datetime | None = None) -> datetime | None:
    """`value` when it can be a real help desk date: after 1980 and not more than a day in
    the future. A source's 0 (which reads as 1 Jan 1970) or a garbled year is None."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    latest = (now or datetime.now(UTC)) + timedelta(days=1)
    return value if EARLIEST <= value <= latest else None


def first_date(*candidates: datetime | None) -> datetime | None:
    """The first of `candidates` that is a valid date."""
    for value in candidates:
        found = valid_date(value)
        if found is not None:
            return found
    return None


def dated(
    noter: "RecordFailures | None",
    kind: str,
    external_id: str,
    *candidates: datetime | None,
    what: str = "creation date",
) -> datetime:
    """The record's date: the first valid one of `candidates` (its own date first, then the
    nearest stand-in the source gives, such as the update or first message time). When the
    source gives none, the import time is used, and that is never silent: the record is
    noted `incomplete` with the reason, and counted as `date_missing`."""
    found = first_date(*candidates)
    if found is not None:
        if candidates and valid_date(candidates[0]) is None:
            loss("date_replaced")
        return found
    loss("date_missing")
    if noter is not None:
        noter.incomplete(
            kind, external_id, f"The source gave no valid {what}; the import time is used."
        )
    return datetime.now(UTC)


# What a run could not bring as it is (P0-3)

LOSS_KEYS: Mapping[str, str] = {
    "text_cut": "Message text past 5,000,000 characters was cut.",
    "body_as_file": "Messages over 50,000 characters: the whole text is kept as a .txt file.",
    "subject_cut": "Subjects over 250 characters were cut.",
    "field_collision": "Custom field values left out: two fields were mapped to one.",
    "tags_over_limit": "Tickets with more than 20 tags: the rest are in the field more_tags.",
    "tag_renamed": "Tags changed to fit CeDesk's tag rule (a-z, 0-9, - and _, 40 long): accents "
    "taken off, other characters made a dash, a long tag cut with a short code added, a tag "
    "with no Latin letter or digit named tag-<code>.",
    "tag_dropped": "Tags with no letter, digit or symbol at all (only punctuation): left out.",
    "stage_unknown": "Tickets in a pipeline stage the source no longer lists (a deleted stage, or "
    "one of an archived pipeline): resolved when they have a closed date, else open.",
    "field_cut": "Custom field values over 10,000 characters were cut.",
    "fields_over_limit": "Custom fields past 200 on one ticket were left out.",
    "date_missing": "Records without a valid date in the source: the import time is used.",
    "date_replaced": "Records whose own date was invalid: the nearest valid source date is used.",
    "history_capped": "Tickets whose history passed a safety limit: older parts not read.",
    "files_linked": "Files kept as a link line instead of a copy.",
    "file_unreachable": "Files whose host couldn't be reached: kept as a link.",
    "file_too_big": "Files over 25 MB: kept as a link.",
    "file_gone": "Files the source no longer serves: kept as a link.",
    "file_placeholder": "Files the source answered with a placeholder: kept as a link.",
    "files_over_limit": "Files past 20 on one message: kept as a link.",
    "file_empty": "Empty (0-byte) files: noted, nothing to copy.",
    "file_no_access": "Files of a source the importer can't download: kept as a link.",
    "csat_unavailable": "Satisfaction ratings the account isn't allowed to read.",
    "archived_no_rating": "Archived tickets imported without their satisfaction rating: the "
    "source's archive doesn't give it.",
    "archived_no_resolved_at": "Archived tickets imported without a resolved date: the source's "
    "archive doesn't give it.",
    "message_without_text": "Messages with neither text nor a file: left out.",
    "message_deleted": "Messages deleted in the source: noted on their ticket.",
    "reply_skipped": "Saved replies whose name couldn't become a CeDesk shortcut: left out.",
    "article_cut": "Articles over 100,000 characters were cut.",
    "archive_capped": "Archived tickets past what the source's API lists (Zoho Desk: 5,000 "
    "per department): not read.",
    "field_value_rejected": "Custom field values the approved CeDesk field couldn't hold (not a "
    "number, not one of its options, ...): kept as text in the import note.",
    "field_skipped": "Custom field values of fields the Admin chose to skip.",
    "alias_conflict": "Other email addresses of a contact that already belong to another "
    "contact in CeDesk: not added, and the two contacts are not merged.",
    "company_over_limit": "Contacts whose organisation couldn't become a company because the "
    "workspace's company limit was reached: imported without it.",
    "comments_absent": "Tickets whose comments weren't in the export (Zendesk leaves out the "
    "comments of a ticket over 1 MB): imported with their description only, listed in the "
    "run's failures.",
    "author_unknown": "Messages whose author isn't in the export's users file: shown with an "
    "unknown author.",
    "record_unsupported": "Records in an export file that weren't the kind the file holds "
    "(e.g. not a ticket in the tickets file): not imported.",
    "parts_absent": "Conversations whose export has fewer parts than the source says they have: "
    "imported with what there is, listed in the run's failures.",
    "attachment_missing": "Attached files neither in the export nor linked (or a reference with "
    "no name and no link): not imported.",
    "attachment_not_in_export": "Attached files the export lists but doesn't hold: fetched from "
    "the source's link instead (kept as a link when that fails).",
    "field_value_unsupported": "Custom attribute values that are objects or lists (CeDesk "
    "fields hold one value): not imported.",
    "messages_not_in_export": "Tickets imported from an export that holds no messages (a "
    "Gorgias ticket export): their details only, not their conversation; listed in the run's "
    "failures.",
    "message_direction_unknown": "Message texts in an export that doesn't say who wrote them "
    "or who could see them: not imported, never shown as public.",
    "status_inferred": "Tickets whose export has no status: set from the closed date (closed "
    "is resolved, else open).",
    "date_timezone_assumed": "Export dates without a time zone: read as UTC.",
    "file_link_not_fetched": "Files an export only links to: never fetched from the link "
    "(kept as a link line).",
    "message_visibility_unknown": "Agent messages in an export that doesn't say whether they "
    "were public or internal notes: not imported, never shown as public.",
    "message_without_id": "Messages without a message id in a ticket whose other messages "
    "have one: not imported (ids of two kinds can't be matched on a later import).",
    "message_time_missing": "Messages without a usable time: placed after the message before "
    "them in the export's order, and noted on their ticket.",
    "cross_mode_conflict": "Tickets whose messages here and in the import can't be matched "
    "safely (source message ids on one side, an export without them on the other): left "
    "exactly as they were, listed in the run's failures.",
    "ticket_id_too_long": "Tickets whose id in the source is over 200 characters: not "
    "imported, named in the run's warnings.",
    "ticket_id_taken": "CSV tickets whose ticket_id is already used here by a ticket of another "
    "customer (an earlier file): not imported, never merged into it; named in the run's "
    "warnings.",
}
"""Every counter a run's `losses` can hold, and what it means for the Admin."""


class Losses:
    """Counts what a run could not bring exactly as the source has it. Rules and connectors
    write with `loss(key)` while the framework is `collecting`; outside that (discover, a
    dry run, a test) `loss` does nothing."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def add(self, key: str, n: int = 1) -> None:
        if n:
            self.counts[key] = self.counts.get(key, 0) + n

    def take(self) -> dict[str, int]:
        out, self.counts = self.counts, {}
        return out


_collecting: ContextVar[Losses | None] = ContextVar("import_losses", default=None)


def loss(key: str, n: int = 1) -> None:
    """Counts `n` of `key` (one of `LOSS_KEYS`) into the run being worked, if any."""
    if key not in LOSS_KEYS:
        raise ValueError(f"Unknown loss: {key}")
    found = _collecting.get()
    if found is not None:
        found.add(key, n)


@contextmanager
def collecting(losses: Losses) -> Iterator[Losses]:
    token = _collecting.set(losses)
    try:
        yield losses
    finally:
        _collecting.reset(token)


def merge_losses(total: Mapping[str, Any] | None, more: Mapping[str, int]) -> dict[str, int]:
    out = {k: int(v) for k, v in (total or {}).items() if isinstance(v, int)}
    for key, n in more.items():
        out[key] = out.get(key, 0) + n
    return out


OUTCOMES: tuple[str, ...] = ("in_progress", "complete", "complete_with_exceptions", "failed")


def outcome(state: str, open_failures: int, losses: Mapping[str, int], gaps: int) -> str:
    """How a run ended, for the Admin: `complete` only when nothing was left out, cut,
    linked or noted; `complete_with_exceptions` when it ended but something was (see the
    report); `failed` when it stopped. A run never says complete over incomplete data."""
    if state == "failed":
        return "failed"
    if state in ("queued", "running"):
        return "in_progress"
    if open_failures or gaps or any(n for k, n in losses.items() if k != "body_as_file"):
        return "complete_with_exceptions"
    return "complete"


# Sync without undoing CeDesk's edits (P1-10)


@dataclass(frozen=True)
class SyncDecision:
    """What a sync look (or a re-run) changes on a ticket already imported.

    The rule, per field: the source's value is applied only when it changed since the source
    was last read (`hd_import_seen`); otherwise CeDesk's value stays, whatever an agent did
    to it. When both changed, the source's new value wins (it is the newer fact during
    "sync until go-live") and the system line says it replaced a CeDesk change. Tags and
    custom fields are compared one by one: a tag added in the source is added here, one
    removed there is removed here; others an agent added stay.

    Without a record of the last read (a ticket imported before this rule), the old rule
    applies once (status and priority from the source; owner and team when the source
    names one; tags only added) and the record starts from there."""

    apply: Mapping[str, Any]  # status, priority, assignee, group, subject: the source's value
    tags_added: Sequence[str] = ()
    tags_removed: Sequence[str] = ()
    fields_set: Mapping[str, str] = field(default_factory=dict)
    fields_removed: Sequence[str] = ()


SYNC_SCALARS: tuple[str, ...] = ("status", "priority", "assignee", "group", "subject")


def sync_decision(before: Mapping[str, Any] | None, now: Mapping[str, Any]) -> SyncDecision:
    """`before`/`now`: the source's values at the last read and now, as `seen_values` gives
    them. Returns only what changed in the source (see `SyncDecision`)."""
    if before is None:
        apply = {k: now.get(k) for k in ("status", "priority")}
        apply.update({k: now[k] for k in ("assignee", "group") if now.get(k) is not None})
        return SyncDecision(apply=apply, tags_added=list(now.get("tags") or []))
    apply = {k: now.get(k) for k in SYNC_SCALARS if now.get(k) != before.get(k)}
    old_tags, new_tags = list(before.get("tags") or []), list(now.get("tags") or [])
    old_fields: Mapping[str, Any] = before.get("fields") or {}
    new_fields: Mapping[str, Any] = now.get("fields") or {}
    return SyncDecision(
        apply=apply,
        tags_added=[t for t in new_tags if t not in old_tags],
        tags_removed=[t for t in old_tags if t not in new_tags],
        fields_set={k: v for k, v in new_fields.items() if old_fields.get(k) != v},
        fields_removed=[k for k in old_fields if k not in new_fields],
    )


# Options of a run


class BadOptions(ValueError):
    pass


@dataclass(frozen=True)
class Options:
    kinds: tuple[str, ...]  # what to bring, in run order
    team_map: Mapping[str, UUID | None]  # source group id -> CeDesk team
    tag_map: Mapping[str, str | None] = field(default_factory=dict)  # tag -> tag, None: drop
    field_map: Mapping[str, str | None] = field(default_factory=dict)  # key -> key, None: drop
    status_map: Mapping[str, str] = field(default_factory=dict)  # source status -> state
    field_plan: Mapping[str, str] = field(default_factory=dict)  # "entity:key" -> choice
    names: int = NAMES_NOW  # the naming rules the run uses (`NAMES_NOW`)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "names": self.names,
            "kinds": list(self.kinds),
            "team_map": {k: None if v is None else str(v) for k, v in self.team_map.items()},
        }
        if self.tag_map:
            out["tag_map"] = dict(self.tag_map)
        if self.field_map:
            out["field_map"] = dict(self.field_map)
        if self.status_map:
            out["status_map"] = dict(self.status_map)
        if self.field_plan:
            out["field_plan"] = dict(self.field_plan)
        return out


MAP_MAX = 1000
_TAG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _a_map(raw: Any, what: str, check: Callable[[str], str | None]) -> dict[str, str | None]:
    given = raw or {}
    if not isinstance(given, Mapping) or len(given) > MAP_MAX:
        raise BadOptions(f"{what} must map at most {MAP_MAX} names to names (or null).")
    out: dict[str, str | None] = {}
    for key, value in given.items():
        if not isinstance(key, str) or (value is not None and not isinstance(value, str)):
            raise BadOptions(f"{what} must map names to names (or null).")
        if value is not None and check(value) is None:
            raise BadOptions(f"{what}: {value!r} can't be used here.")
        out[key] = value
    return out


def options(raw: Mapping[str, Any] | None, *, saved: bool = False) -> Options:
    """What the Admin chose: `kinds` (default all four), `team_map` (a source group id
    to a team id, or null for "no team"), `tag_map` (a source tag to a CeDesk tag, or null
    to drop it) and `field_map` (a source field to a CeDesk field key, or null to drop it).
    `saved`: a run's options as stored, whose naming rules are the ones it was started with
    (`NAMES_OLD` when none is stored: it began before they changed); a new choice always
    gets `NAMES_NOW`. Raises `BadOptions`."""
    raw = raw or {}
    names = raw.get("names", NAMES_OLD) if saved else NAMES_NOW
    if names not in (NAMES_OLD, NAMES_NOW):
        raise BadOptions("names: unknown naming rules.")
    wanted = raw.get("kinds")
    if wanted is None:
        kinds = KINDS
    else:
        if not isinstance(wanted, list) or not all(isinstance(k, str) for k in wanted):
            raise BadOptions("kinds must be a list of names.")
        unknown = [k for k in wanted if k not in KINDS]
        if unknown:
            raise BadOptions(f"Unknown kind: {unknown[0]}.")
        kinds = tuple(k for k in KINDS if k in wanted)
    if not kinds:
        raise BadOptions("Pick at least one thing to bring.")
    team_map: dict[str, UUID | None] = {}
    given = raw.get("team_map") or {}
    if not isinstance(given, Mapping):
        raise BadOptions("team_map must map a group id to a team id.")
    for group, team in given.items():
        try:
            team_map[str(group)] = None if team is None else UUID(str(team))
        except ValueError:
            raise BadOptions(f"{team!r} is not a team id.") from None

    def tag(value: str) -> str | None:
        return value if _TAG.match(value) else None

    def field_key_ok(value: str) -> str | None:
        return value if _FIELD.match(value) and value not in OWN_FIELDS else None

    tags = {tag_of(k, names): v for k, v in _a_map(raw.get("tag_map"), "tag_map", tag).items()}
    fields = {
        field_key(k, names): v
        for k, v in _a_map(raw.get("field_map"), "field_map", field_key_ok).items()
    }
    states: dict[str, str] = {}
    for code, state in _a_map(raw.get("status_map"), "status_map", _state_ok).items():
        if state is None:
            raise BadOptions("status_map: every source status needs open, pending or resolved.")
        states[code.strip().lower()] = state
    plan: dict[str, str] = {}
    raw_plan = raw.get("field_plan")
    if raw_plan is not None and not isinstance(raw_plan, Mapping):
        raise BadOptions("field_plan: an object of entity:key -> choice.")
    for ref, choice in (raw_plan or {}).items():
        entity, _, key = str(ref).partition(":")
        if entity not in PLAN_ENTITIES or not _FIELD.match(key) or choice not in PLAN_CHOICES:
            raise BadOptions(
                f"field_plan: '{str(ref)[:60]}' must be contact:, company: or ticket: and a "
                f"field key, with one of {', '.join(PLAN_CHOICES)}."
            )
        plan[f"{entity}:{key}"] = str(choice)
    return Options(kinds, team_map, tags, fields, states, plan, names)


PLAN_ENTITIES = ("contact", "company", "ticket")
PLAN_CHOICES = ("keep", "text", "select", "tags", "skip")


def _state_ok(value: str) -> str | None:
    return value if value in ("open", "pending", "resolved") else None


def unmapped_statuses(
    found: Sequence[SourceStatus], status_map: Mapping[str, str]
) -> list[SourceStatus]:
    """The source statuses neither the connector nor the Admin maps: a run can't start with
    any (Phase 4: never silently "open")."""
    return [st for st in found if st.code.strip().lower() not in status_map]


def next_kind(kinds: Sequence[str], done: Sequence[str]) -> str | None:
    """The next kind a run brings, or None when all are done."""
    for kind in kinds:
        if kind not in done:
            return kind
    return None


def is_due(now: datetime, next_run_at: datetime, lease_until: datetime | None) -> bool:
    return next_run_at <= now and (lease_until is None or lease_until <= now)
