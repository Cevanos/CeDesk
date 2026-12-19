"""Pure Gorgias mapping, shared by the API importer (`gorgias.py`) and the export importer
(`gorgias_export.py`) (Gorgias plan, Phase G-3).

Moved here unchanged from `gorgias.py`; that module keeps the network (requests,
authentication, paging, lookups, attachment downloads, sync) and imports these. Nothing here
reads a network, a database or a clock. `gorgias.py`'s docstring describes the decisions
(status, message kinds, dates, macros, files); they hold for both modes.
"""

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, ClassVar

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.imports import Attachment, Contact, Csat, Message, Reply
from cedesk.helpdesk.service.imports.http import when

SOURCE = "gorgias"
SHORTCUT_MAX = 32  # what a saved reply's shortcut may hold (domain/saved_replies.py)
STATUS_MAP: Mapping[str, str] = {"open": "open", "snoozed": "pending", "closed": "resolved"}

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PLACEHOLDER_SIZE = 55_782  # the "file does not exist or is private" PNG seen live (B-36)
SIZE_SLACK = 4096  # bytes a real file may differ from its declared size before it is doubted


class _Text(HTMLParser):
    _BREAKS: ClassVar[frozenset[str]] = frozenset(
        {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def strip_html(raw: str) -> str:
    """Plain text of an HTML fragment: tags dropped, block ends become line breaks."""
    parser = _Text()
    parser.feed(raw)
    parser.close()
    text = "".join(parser.parts)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def text_of(*candidates: object) -> str:
    """The first non-blank text among `candidates`; the last candidate is HTML."""
    for value in candidates[:-1]:
        if isinstance(value, str) and value.strip():
            return value.strip()
    html = candidates[-1]
    return strip_html(html) if isinstance(html, str) else ""


def slug(name: str, external_id: str = "") -> str:
    """A saved-reply shortcut from a macro name: ASCII letters and digits joined by `-`, at
    most 32 long (`Remboursé rapide!` -> `rembourse-rapide`). A name with neither (all
    symbols, or a script with no ASCII form) gives `macro-<id>`, so no macro is lost to it."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    text = text[:SHORTCUT_MAX].strip("-")
    if text:
        return text
    safe = re.sub(r"[^a-z0-9]+", "-", external_id.lower()).strip("-")
    return f"macro-{safe}"[:SHORTCUT_MAX].strip("-") if safe else ""


def id_of(value: object) -> str | None:
    return None if value is None else str(value)


def addresses(raw: object) -> list[str]:
    """Email addresses of a `source.to/cc/bcc` list (`[{name, address}]`)."""
    out: list[str] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        address = item.get("address") if isinstance(item, dict) else None
        if isinstance(address, str) and "@" in address:
            address = address.strip()
            if address and address not in out:
                out.append(address)
    return out


def placeholder(attachment: Attachment, data: bytes) -> bool:
    """True when `data` is Gorgias's "file does not exist or is private" image rather than
    the file declared on the message: a PNG came back for a file declared as another type, or
    a PNG whose size is far from the declared one (or exactly the placeholder's size when the
    file was declared otherwise). Bytes that are not a PNG are never doubted."""
    if not data.startswith(PNG_MAGIC):
        return False
    declared = (attachment.mime or "").strip().lower()
    if declared and declared != "image/png":
        return True
    size = attachment.size
    if size is None or size <= 0:
        return False
    if len(data) == PLACEHOLDER_SIZE and size != PLACEHOLDER_SIZE:
        return True
    return abs(len(data) - size) > max(SIZE_SLACK, size // 2)


def contact(raw: Mapping[str, Any]) -> Contact:
    email = raw.get("email")
    email = email.strip() if isinstance(email, str) and email.strip() else None
    name = str(raw.get("name") or "").strip() or (email or "").split("@")[0]
    phone: str | None = None
    others: list[str] = []
    channels = raw.get("channels")
    for item in channels if isinstance(channels, list) else []:
        if not isinstance(item, dict):
            continue
        address = item.get("address")
        if not isinstance(address, str) or not address.strip():
            continue
        address = address.strip()
        kind = str(item.get("type") or "").lower()
        if kind == "phone" and phone is None:
            phone = address
        elif (
            kind == "email"
            and "@" in address
            and address.lower() != (email or "").lower()
            and address not in others
        ):
            others.append(address)
    if email is None and others:
        email = others.pop(0)
    return Contact(str(raw["id"]), email, name or "Unknown", phone=phone, other_emails=others)


def reply(row: Mapping[str, Any]) -> Reply | None:
    """The saved reply a macro becomes, or None when it has no reply text."""
    if row.get("id") is None:
        return None
    text = ""
    for action in row.get("actions") or []:
        if isinstance(action, dict) and action.get("name") == "setResponseText":
            args = action.get("arguments")
            if isinstance(args, dict):
                text = text_of(args.get("body_text"), args.get("body_html"))
                break
    shortcut = slug(str(row.get("name") or ""), str(row["id"]))
    if not text or not shortcut:
        return None
    return Reply(str(row["id"]), shortcut, rules.body(text))


def attachments(raw: object) -> tuple[list[Attachment], int]:
    """`attachments: [{name, url, content_type, size}]` and how many had no URL at all.
    A non-https URL is kept: the framework writes it as a link line (`fetch` won't read
    it)."""
    out: list[Attachment] = []
    missing = 0
    if not isinstance(raw, list):
        return out, missing
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            missing += 1
            continue
        size = item.get("size")
        mime = item.get("content_type")
        name = item.get("name")
        out.append(
            Attachment(
                name=name.strip() if isinstance(name, str) and name.strip() else "file",
                url=url.strip(),
                size=size if isinstance(size, int) and not isinstance(size, bool) else None,
                mime=mime if isinstance(mime, str) and mime else None,
            )
        )
    return out, missing


def _own_words(row: Mapping[str, Any]) -> str:
    """The message without the thread quoted under it. A forward keeps everything: what it
    forwards is what it is about."""
    full = text_of(row.get("body_text"), row.get("body_html"))
    subject = str(row.get("subject") or "").strip().lower()
    if subject.startswith(("fw:", "fwd:")) or "forwarded message" in full.lower():
        return full
    return text_of(row.get("stripped_text"), row.get("stripped_html")) or full


def message(
    failures: rules.RecordFailures,
    tid: str,
    row: Mapping[str, Any],
    files: list[Attachment],
    fallback: datetime | None,
) -> Message | None:
    text = rules.body(_own_words(row))
    if not text and not files:
        rules.loss("message_without_text")
        return None
    text = text or "(attachment only)"
    raw_sender = row.get("sender")
    sender: Mapping[str, Any] = raw_sender if isinstance(raw_sender, dict) else {}
    unsent = bool(row.get("from_agent") and row.get("failed_datetime"))  # never arrived
    kind = (
        "note"
        if row.get("public") is False or unsent
        else "agent"
        if row.get("from_agent")
        else "customer"
    )
    email = sender.get("email")
    raw_source = row.get("source")
    source: Mapping[str, Any] = raw_source if isinstance(raw_source, dict) else {}
    created = rules.dated(
        failures,
        "ticket",
        tid,
        when(row.get("created_datetime")),
        when(row.get("sent_datetime")),
        fallback,
        what="message date",
    )
    return Message(
        kind=kind,
        body=text,
        created_at=created,
        external_id=id_of(row.get("id")),
        author_name=str(sender["name"]) if sender.get("name") else None,
        author_email=email if isinstance(email, str) and email else None,
        attachments=files,
        to=addresses(source.get("to")),
        cc=addresses(source.get("cc")),
        bcc=addresses(source.get("bcc")),
    )


def fields(raw: object) -> dict[str, Any]:
    out: dict[str, Any] = {}
    items: list[Any] = []
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(value, dict):
                items.append({"name": value.get("name") or f"field_{key}", **value})
            else:
                out[f"field_{key}" if str(key).isdigit() else str(key)] = value
    elif isinstance(raw, list):
        items = [i for i in raw if isinstance(i, dict)]
    for item in items:
        key = item.get("name") or f"field_{item.get('id')}"
        out[str(key)] = item.get("value")
    return out


def csat(raw: object) -> Csat | None:
    if not isinstance(raw, dict):
        return None
    score = raw.get("score")
    if isinstance(score, bool) or not isinstance(score, int) or not 1 <= score <= 5:
        return None
    comment = raw.get("body_text")
    return Csat(
        score,
        comment.strip() if isinstance(comment, str) and comment.strip() else None,
        when(raw.get("scored_datetime")),
    )


def status_of(row: Mapping[str, Any], now: datetime) -> str:
    """The Gorgias status word: `closed`, `open`, or `snoozed` for a ticket whose
    `snooze_datetime` is still ahead of `now`, whatever its status (Gorgias files a snoozed
    ticket as closed until it wakes); `STATUS_MAP` turns it into a CeDesk status. A snooze
    time already past is a ticket Gorgias has woken, so its own status stands. One that can't
    be read is taken as snoozed on an open ticket and left alone on a closed one."""
    raw_status = str(row.get("status") or "open").lower()
    if row.get("snooze_datetime"):
        until = when(row.get("snooze_datetime"))  # in the future by design: no valid_date
        if (until is None and raw_status == "open") or (until is not None and until > now):
            raw_status = "snoozed"
    return raw_status


# Message identity across modes (Gorgias plan G-8)

SYNTHETIC_PREFIX = "gx:"  # a file message with no Gorgias message id
CROSS_MODE_CONFLICT = (
    "Cross-mode conflict: this ticket's messages here and in this import can't be matched "
    "safely (Gorgias message ids on one side, an export without message ids on the other). "
    "It was left exactly as it was. Import it from a source that carries Gorgias message ids."
)


def identity_space(ids: object) -> str:
    """`none`, `real` (Gorgias message ids), `synthetic` (`gx:` ids of an export without
    them) or `mixed`, for a ticket's message ids (None and blank ids are not ids)."""
    kinds = {str(i).startswith(SYNTHETIC_PREFIX)
             for i in (ids if isinstance(ids, (list, set, tuple)) else []) if i}  # fmt: skip
    if not kinds:
        return "none"
    if len(kinds) > 1:
        return "mixed"
    return "synthetic" if True in kinds else "real"


def cross_mode_conflict(here: object, coming: object) -> bool:
    """Whether messages `coming` may not be added to a ticket whose messages `here` are in
    another identity space. A side with no messages takes either; the same space is
    matched by id; anything else would mix ids that can't be reconciled (never by text,
    never by time)."""
    a, b = identity_space(here), identity_space(coming)
    if "mixed" in (a, b):
        return True
    return a != "none" and b != "none" and a != b


def synthetic_ids(
    ticket_id: str, messages: list[tuple[datetime | None, str, str, str]]
) -> list[str]:
    """Stable ids for the messages of one ticket of an export that has no message ids, in
    export order: (time, direction, visibility, text) hashed with the ticket id and how many
    identical tuples came before it in this ticket. The same export imported again gives the
    same ids (nothing twice); two identical messages stay two; nothing is ever matched by
    text or time against messages with Gorgias ids (`cross_mode_conflict`)."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for at, direction, visibility, text in messages:
        stamp = at.isoformat() if at is not None else ""
        base = "\x1f".join((str(ticket_id), stamp, direction, visibility, " ".join(text.split())))
        n = seen.get(base, 0)
        seen[base] = n + 1
        digest = hashlib.sha256(f"{base}\x1f{n}".encode()).hexdigest()[:32]
        out.append(SYNTHETIC_PREFIX + digest)
    return out
