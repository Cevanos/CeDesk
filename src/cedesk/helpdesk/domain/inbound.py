"""Reading an incoming email (md C8, 7.4) with no database or network: the addresses,
the threading headers, the visible text (without the quoted history), the attached
files, the ticket label in the subject, and whether it is an automatic email that must not
make a ticket."""

import contextlib
import hashlib
import html
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr

from cedesk.helpdesk.domain.attachments import ReceivedFile
from cedesk.helpdesk.domain.email import normalise_address

TEXT_MAX = 50_000
SUBJECT_MAX = 200
NAME_MAX = 120
MAX_IDS = 20

_ID = re.compile(r"<[^<>\s]{1,250}>")
_LABEL = re.compile(r"\[T-(\d{1,9})\]")
_TAG = re.compile(r"<[^>]*>")
_BLOCK = re.compile(r"<(br|/p|/div|/li|/tr|/h[1-6])\b[^>]*>", re.IGNORECASE)
_HIDDEN = re.compile(r"<(script|style|head)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
# Where a mail client starts the quoted earlier messages.
_QUOTE_START = (
    re.compile(r"^on\b.{0,300}\bwrote:\s*$", re.IGNORECASE),  # Gmail, Apple Mail
    re.compile(r"^-{2,}\s*original message\s*-{2,}\s*$", re.IGNORECASE),  # Outlook
    re.compile(r"^_{10,}\s*$"),  # Outlook web
    re.compile(r"^from:\s.+$", re.IGNORECASE),  # a forwarded/quoted header block
)


class InboundError(Exception):
    """The email can't be read; it is dropped."""


@dataclass(frozen=True)
class Inbound:
    message_id: str
    from_address: str
    from_name: str
    to: list[str]
    cc: list[str]
    subject: str
    text: str
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    auto: bool = False  # an auto-reply, bounce or mailing-list email
    files: tuple[ReceivedFile, ...] = ()

    def stored(self) -> dict[str, object]:
        """What goes in `hd_message.email`."""
        return {
            "message_id": self.message_id,
            "from": self.from_address,
            "to": self.to,
            "cc": self.cc,
            "subject": self.subject,
            "in_reply_to": self.in_reply_to,
            "references": self.references,
        }

    def thread_ids(self) -> list[str]:
        """Message-IDs this email answers, the most direct first."""
        ids = [self.in_reply_to] if self.in_reply_to else []
        ids += [r for r in reversed(self.references) if r not in ids]
        return ids[:MAX_IDS]


def ids_in(value: str | None) -> list[str]:
    return _ID.findall(value or "")


def _addresses(values: list[str]) -> list[str]:
    seen: list[str] = []
    for _, raw in getaddresses(values):
        address = normalise_address(raw)
        if address and address not in seen:
            seen.append(address)
    return seen[:20]


def html_to_text(value: str) -> str:
    value = _HIDDEN.sub("", value)
    value = _BLOCK.sub("\n", value)
    value = html.unescape(_TAG.sub("", value))
    lines = [line.strip() for line in value.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def visible_text(text: str) -> str:
    """The new part of a reply: cut at the first quoted-history marker, and drop trailing
    '>' lines. Falls back to the whole text when that would leave nothing."""
    lines = text.replace("\r\n", "\n").split("\n")
    cut = len(lines)
    for i, line in enumerate(lines):
        joined = line.strip()
        pair = f"{joined} {lines[i + 1].strip()}" if i + 1 < len(lines) else joined
        if any(p.match(joined) or (p is _QUOTE_START[0] and p.match(pair))
               for p in _QUOTE_START):  # fmt: skip
            if i > 0:  # a header block at the very top is the content of a forward
                cut = i
                break
    kept = lines[:cut]
    while kept and (not kept[-1].strip() or kept[-1].lstrip().startswith(">")):
        kept.pop()
    result = "\n".join(kept).strip()
    return result or text.strip()


def ticket_number(subject: str) -> int | None:
    """The number in a '[T-1001]' label we put in our replies' subjects."""
    found = _LABEL.search(subject)
    return int(found.group(1)) if found else None


# A reply to an email the old help desk sent before the switch to CeDesk: it has neither
# our '[T-1001]' label nor reply headers CeDesk knows (an importer brings messages, not the
# old help desk's Message-IDs). It is matched to the customer's imported ticket by
# subject (`match_subject`). First the reply's subject, then the same without what help
# desks add around it, one piece at a time, against the imported subject as it is
# ("[Acme] Re: Where is my order [#1234]" -> "where is my order"). Then both without their
# tags, unless the numbers in the tags say they are different orders or tickets.
_PREFIX_WORDS = r"(?:re|aw|sv|vs|antw|antwort|ref|rif|res|r|tr|wg|fw|fwd|enc|rv)"
_COUNT = r"(?:\[\d{1,3}\]|\(\d{1,3}\))"
_REPLY_PREFIX = re.compile(rf"^\s*{_PREFIX_WORDS}\s*{_COUNT}?\s*[:\uff1a]\s*", re.IGNORECASE)
# The same prefix when it counts replies, anywhere: its number is not a ticket or order one.
_REPLY_COUNT = re.compile(rf"\b{_PREFIX_WORDS}\s*{_COUNT}\s*[:\uff1a]", re.IGNORECASE)
_ADDED = (  # a tag at either end, and the old help desk's acknowledgement wording
    re.compile(r"^\s*[\[(][^\[\]()]{1,80}[\])]\s*"),
    re.compile(r"\s*[\[(][^\[\]()]{1,80}[\])]\s*$"),
    re.compile(r"^\s*ticket received\s*-\s*", re.IGNORECASE),
)


def base_subject(subject: str) -> str:
    """The subject without reply/forward prefixes, folded. Empty when nothing is left."""
    text = subject
    for _ in range(20):  # a handful of prefixes at most; bounded all the same
        before = text
        text = _REPLY_PREFIX.sub("", text, count=1)
        if text == before:
            break
    return " ".join(text.split()).casefold()


def reply_subjects(subject: str) -> list[str]:
    """What the thread's first subject may be, the closest to the reply's subject first."""
    found: dict[str, None] = {}
    level = [subject]
    for _ in range(8):  # pieces added around a subject; bounded all the same
        found.update(dict.fromkeys(b for b in map(base_subject, level) if b))
        stripped = (p.sub("", base_subject(text), count=1) for text in level for p in _ADDED)
        level = [text for text in dict.fromkeys(stripped) if text and text not in found]
        if not level:
            break
    return list(found)


def _numbers(subject: str, core: str) -> frozenset[str]:
    """The numbers in the tags taken off `subject` to leave `core`, not those that count
    replies ("Re[2]:")."""
    found = Counter(re.findall(r"\d+", _REPLY_COUNT.sub(" ", subject)))
    return frozenset(found - Counter(re.findall(r"\d+", core)))


def match_subject(
    reply: str, subjects: Sequence[str], source_ids: Sequence[str] = ()
) -> int | None:
    """Which ticket the reply answers: `subjects` newest first, `source_ids` the old help
    desk's ticket numbers in the same order.

    Only tickets whose subject is one the reply carries, or equals it once both lose what
    help desks add. One whose tags carry another number than the reply's is left out. The
    rest rank by: the whole subject equal; the reply names the ticket's number as "#N";
    more numbers shared;
    closer wording; newest. None when nothing is left, or when the best ones are told
    apart only by numbers the reply doesn't have."""
    wanted = reply_subjects(reply)
    if not wanted:
        return None
    core = min(wanted, key=len)
    ours = _numbers(wanted[0], core)
    named = ours & frozenset(re.findall(r"#\s*(\d+)", wanted[0]))  # "#24", not "[Store 24]"
    ranked: list[tuple[tuple[bool, bool, int], int, int, frozenset[str]]] = []
    for i, (subject, source_id) in enumerate(
        zip(subjects, source_ids or [""] * len(subjects), strict=True)
    ):
        base = base_subject(subject)
        if not base or (base not in wanted and min(reply_subjects(base), key=len) != core):
            continue
        theirs = _numbers(base, core)
        own = source_id in named
        another = bool(ours - theirs) and bool(theirs - ours)
        if another and not own:
            continue
        evidence = (base != wanted[0], not own, -len(ours & theirs))
        closeness = wanted.index(base) if base in wanted else len(wanted)
        ranked.append((evidence, closeness, i, theirs))
    if not ranked:
        return None
    evidence, closeness, found, _ = min(ranked, key=lambda r: r[:3])
    unsure = closeness == len(wanted) and len({r[3] for r in ranked if r[0] == evidence}) > 1
    return None if unsure else found


def is_reply(email: Inbound) -> bool:
    """It answers something: reply headers, or a "Re:"-like subject. A new email from a
    customer is a new question, never matched by subject."""
    return bool(email.thread_ids()) or bool(_REPLY_PREFIX.match(email.subject))


def _is_auto(msg: EmailMessage, sender: str) -> bool:
    auto_submitted = str(msg.get("Auto-Submitted", "no")).strip().lower()
    precedence = str(msg.get("Precedence", "")).strip().lower()
    local = sender.split("@", 1)[0]
    return (
        auto_submitted != "no"
        or precedence in ("bulk", "junk", "list", "auto_reply")
        or any(
            h in msg
            for h in ("X-Autoreply", "X-Autorespond", "List-Id", "X-Auto-Response-Suppress")
        )
        or local in ("mailer-daemon", "postmaster", "noreply", "no-reply", "donotreply")
        or msg.get_content_type() == "multipart/report"
    )


def _files(msg: EmailMessage) -> list[ReceivedFile]:
    """The attached files, in order. Not the text we read as the body, and not the small
    pictures shown inside the text (logos in signatures), which have a Content-ID."""
    body = msg.get_body(preferencelist=("plain", "html"))
    found: list[ReceivedFile] = []

    def visit(part: EmailMessage) -> None:
        if part is body:
            return
        kind = part.get_content_type()
        disposition = part.get_content_disposition()
        name = part.get_filename()
        if kind == "message/rfc822":  # a forwarded email, kept whole
            if disposition == "attachment" or name:
                inner = part.get_payload(0)
                if isinstance(inner, EmailMessage):
                    found.append(ReceivedFile(name or "forwarded-email.eml", kind,
                                              inner.as_bytes()))  # fmt: skip
            return
        if part.is_multipart():
            for sub in part.iter_parts():
                if isinstance(sub, EmailMessage):
                    visit(sub)
            return
        inline_picture = disposition != "attachment" and "Content-ID" in part
        if (disposition == "attachment" or name) and not inline_picture:
            data = part.get_payload(decode=True)
            if isinstance(data, bytes):
                found.append(ReceivedFile(name or "file", kind, data))

    # A broken part stops the search; the files read before it are kept, and the text
    # of the email still makes its message.
    with contextlib.suppress(Exception):
        visit(msg)
    return found


def _body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, ValueError):  # an unknown charset or broken encoding
        payload = part.get_payload(decode=True)
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
    if not isinstance(content, str):
        return ""
    return html_to_text(content) if part.get_content_type() == "text/html" else content


def parse(raw: bytes) -> Inbound:
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
    except Exception as exc:  # the parser is lenient; this is only for the truly broken
        raise InboundError("Not an email.") from exc
    if not isinstance(msg, EmailMessage):
        raise InboundError("Not an email.")
    try:
        name, raw_from = parseaddr(str(msg.get("From", "")))
        to_values = [str(v) for v in msg.get_all("To", [])]
        cc_values = [str(v) for v in msg.get_all("Cc", [])]
        subject = " ".join(str(msg.get("Subject", "")).split())
        message_ids = ids_in(str(msg.get("Message-ID", "")))
        in_reply_to = ids_in(str(msg.get("In-Reply-To", "")))
        references = ids_in(" ".join(str(v) for v in msg.get_all("References", [])))
    except Exception as exc:  # a header the parser can't decode
        raise InboundError("The email's headers can't be read.") from exc
    sender = normalise_address(raw_from)
    if sender is None:
        raise InboundError("The email has no sender address.")
    # Without a Message-ID, one made from the content still spots a second delivery.
    message_id = (
        message_ids[0]
        if message_ids
        else (f"<{hashlib.sha256(raw).hexdigest()[:40]}@cedesk.no-message-id>")
    )
    text = visible_text(_body(msg))[:TEXT_MAX].strip() or "(no text)"
    return Inbound(
        message_id=message_id,
        from_address=sender,
        from_name=" ".join(name.split())[:NAME_MAX] or sender.split("@", 1)[0][:NAME_MAX],
        to=_addresses(to_values),
        cc=_addresses(cc_values),
        subject=subject[:SUBJECT_MAX],
        text=text,
        in_reply_to=in_reply_to[0] if in_reply_to else None,
        references=references[-MAX_IDS:],
        auto=_is_auto(msg, sender),
        files=tuple(_files(msg)),
    )
