"""Intercom records -> CeDesk's import records (Intercom plan, Phase I-1), shared by the
Intercom importers:

- `intercom.py`: the API importer, which reads the records over Intercom's REST API with the
  workspace's access token (paging, the admin directory, contact lookups, fresh file links,
  sync);
- `intercom_export.py`: the export importer, which reads the same record shapes from files
  the customer exported from Intercom (cloud-storage export), with no credential.

Pure: no I/O, no connector state. What a mapping needs from elsewhere comes in as arguments:
the admin directory (`Admins`: admin id -> (name, email), from `GET /admins` or a teammate
export), a ticket's requester and copied contacts, and the company names a contact's company
ids point to. Phase I-1 moved these functions here unchanged; Phase I-2/I-4 added the
contact's role, ids, dates and companies, data attributes and companies, and the unmatched
assignee's name (kept as historical, D-11).
"""

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from html.parser import HTMLParser
from typing import Any

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain import markdown
from cedesk.helpdesk.domain.imports import (
    Article,
    Attachment,
    Category,
    Contact,
    Csat,
    Group,
    Link,
    Message,
    Reply,
    SourceCompany,
    SourceField,
    Ticket,
)
from cedesk.helpdesk.service.imports.http import when

type Admins = Mapping[str, tuple[str | None, str | None]]  # admin id -> (name, email)

_BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre"}
_CHANNELS = {"conversation": "chat", "phone_call": "phone", "phone_switch": "phone", "push": "chat"}
_NOTE_PARTS = {"note", "note_and_reopen"}
_PUBLIC_STAFF_PARTS = {"comment", "close"}  # an admin's text in these reaches the customer
# Text sent with an assignment may have been a reply to the customer or a note for the team:
# Intercom's API doesn't say which. It is kept as a note, labelled, so internal text is never
# shown as said to the customer and a reply is still seen for what it may have been.
ASSIGNMENT_LABEL = "Sent with an assignment in Intercom (may have been a reply to the customer): "
_STAFF = {"admin", "team"}
_PRIORITY = {"priority": "high", "not_priority": "medium"}  # 2.14; 2.16+ use CeDesk's words
_SLA = {"missed": True, "hit": False}
_TICKET_STATES = {
    "submitted": "open",
    "in_progress": "open",
    "waiting_on_customer": "pending",
    "resolved": "resolved",
}
_INTERNAL_TICKETS = ("Back-office", "Tracker")  # ticket categories whose text is all internal
STATUS_MAP: Mapping[str, str] = {
    "open": "open",
    "snoozed": "pending",
    "closed": "resolved",
    **_TICKET_STATES,
}
"""Intercom's conversation states and ticket state categories -> CeDesk's statuses."""


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in _BLOCKS:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCKS:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(data)


def plain_text(html: str | None) -> str:
    """HTML to text: tags dropped, entities decoded, <br>/<p>/<li> kept as line breaks."""
    if not html:
        return ""
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in "".join(parser.out).split("\n")]
    return "\n".join(line for line in lines if line)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60]


def as_dict(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def source_id(value: object) -> str | None:
    """An Intercom id, or None for its "no one" values (0, "0", empty)."""
    return None if value in (None, 0, "0", "") else str(value)


def scalar(value: object) -> bool:
    return value is not None and isinstance(value, (str, int, float, bool))


def priority(raw: object) -> str | None:
    """2.14's `priority` / `not_priority`, or 2.16+'s none, low, medium, high, urgent."""
    word = str(raw or "").strip().lower()
    if word in ("", "none"):
        return None
    return _PRIORITY.get(word, word)


def links(raw: object) -> list[Link]:
    out: list[Link] = []
    for item in as_list(as_dict(raw).get("data")):
        data = as_dict(item)
        if data.get("id") is not None:
            out.append(Link("related", str(data["id"])))
    return out


def _size(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def attachments(raw: object) -> list[Attachment]:
    """`attachments: [{type, name, url, content_type, filesize}]`; entries without an https
    `url` are skipped."""
    out: list[Attachment] = []
    for item in as_list(raw):
        data = as_dict(item)
        url = str(data.get("url") or "")
        if not url.lower().startswith("https://"):
            continue
        name = str(data.get("name") or "") or url.rsplit("/", 1)[-1].split("?", 1)[0] or "file"
        mime = data.get("content_type")
        out.append(Attachment(name, url, _size(data.get("filesize")), str(mime) if mime else None))
    return out


CONTACT_BUILTINS: tuple[tuple[str, str, str], ...] = (
    ("intercom_role", "Intercom role", "string"),  # user | lead
    ("intercom_external_id", "Intercom external id", "string"),
    ("intercom_created_at", "Intercom created", "date"),
    ("intercom_signed_up_at", "Intercom signed up", "date"),
    ("intercom_last_seen_at", "Intercom last seen", "date"),
    ("intercom_location", "Intercom location", "string"),
)
"""What a contact has in Intercom besides its custom attributes, kept as contact fields with
these keys (each one in the field plan like any other field: the Admin can skip it)."""

_DATA_TYPES = {"string": "string", "integer": "integer", "float": "decimal",
               "boolean": "boolean", "date": "date", "datetime": "datetime"}  # fmt: skip


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _iso_date(value: object) -> str | None:
    """A Unix time (Intercom's dates) as an ISO date; None for anything else."""
    found = rules.valid_date(when(value)) if isinstance(value, int | float) else None
    return found.date().isoformat() if found else None


def contact(
    raw: object,
    companies: Mapping[str, str] | None = None,
    date_keys: frozenset[str] = frozenset(),
) -> Contact | None:
    """A contact (a user or a lead). Its custom attributes (scalars only; a date attribute
    named in `date_keys` as an ISO date) and `CONTACT_BUILTINS` become `attributes`; its
    first company (named from `companies`: company id -> name) its `organization`."""
    data = as_dict(raw)
    if data.get("id") is None:
        return None
    email = data.get("email") or None
    name = data.get("name") or email or f"Contact {data['id']}"
    phone = data.get("phone")
    attributes: dict[str, Any] = {}
    for k, v in as_dict(data.get("custom_attributes")).items():
        if str(k) in date_keys and isinstance(v, int | float) and not isinstance(v, bool):
            v = _iso_date(v)
        if scalar(v) and v is not None:
            attributes[str(k)] = v
        elif v not in (None, "", [], {}):
            rules.loss("field_value_unsupported")  # an object or a list: counted, not coerced
    role = str(data.get("role") or "").strip()
    location = as_dict(data.get("location"))
    place = ", ".join(str(location[k]) for k in ("city", "region", "country") if location.get(k))
    extras = {
        "intercom_role": role or None,
        "intercom_external_id": str(data["external_id"]) if data.get("external_id") else None,
        "intercom_created_at": _iso_date(data.get("created_at")),
        "intercom_signed_up_at": _iso_date(data.get("signed_up_at")),
        "intercom_last_seen_at": _iso_date(data.get("last_seen_at")),
        "intercom_location": place or None,
    }
    for key, value in extras.items():
        if value is not None and key not in attributes:
            attributes[key] = value
    organization = None
    for ref in as_list(as_dict(data.get("companies")).get("data")):
        cid = source_id(as_dict(ref).get("id"))
        named = (companies or {}).get(cid or "") or as_dict(ref).get("name")
        if named:
            organization = str(named)
            break
    return Contact(
        str(data["id"]),
        email,
        str(name),
        phone=str(phone) if phone else None,
        organization=organization,
        attributes=attributes,
    )


def contact_fields(attributes: object) -> list[SourceField]:
    """The contact fields of the field plan: `CONTACT_BUILTINS`, then each custom contact
    data attribute (`GET /data_attributes?model=contact`, or the same list in an export)."""
    out = [SourceField("contact", key, key, label, kind) for key, label, kind in CONTACT_BUILTINS]
    return out + data_attributes(attributes, "contact")


def data_attributes(payload: object, model: str) -> list[SourceField]:
    """Custom data attributes of `model` as field definitions. A list attribute (`options`)
    is a dropdown; `relationship` and unknown types stay as they are (the plan calls them
    unsupported: the Admin chooses text or skip, nothing is coerced unseen)."""
    out: list[SourceField] = []
    items = as_list(payload.get("data")) if isinstance(payload, Mapping) else as_list(payload)
    for raw in items:
        a = as_dict(raw)
        if not a.get("custom") or a.get("archived") or str(a.get("model") or model) != model:
            continue
        name = str(a.get("name") or "").strip()
        if not name:
            continue
        kind = str(a.get("data_type") or "")
        options = tuple(str(o) for o in as_list(a.get("options")) if str(o).strip())
        generic = "dropdown" if options and kind == "string" else _DATA_TYPES.get(kind, kind)
        label = str(a.get("label") or name)
        out.append(SourceField(model, str(a.get("id") or name), name, label, generic,
                               tuple((o, o) for o in options)))  # fmt: skip
    return out


def date_keys(fields: Sequence[SourceField]) -> frozenset[str]:
    return frozenset(f.key for f in fields if f.kind in ("date", "datetime"))


def company(raw: object, date_names: frozenset[str] = frozenset()) -> SourceCompany | None:
    """A company with its metadata. Intercom's own company fields (plan, size, website, ...)
    are kept in the description; custom attributes are the company's fields (plan)."""
    data = as_dict(raw)
    if data.get("id") is None:
        return None
    name = plain_text(str(data.get("name") or "")) or str(data.get("company_id") or data["id"])
    values: dict[str, Any] = {}
    unsupported: list[str] = []
    for k, v in as_dict(data.get("custom_attributes")).items():
        if str(k) in date_names and isinstance(v, int | float) and not isinstance(v, bool):
            v = _iso_date(v)
        if scalar(v) and v is not None:
            values[str(k)] = v
        elif v not in (None, "", [], {}):
            rules.loss("field_value_unsupported")
            unsupported.append(str(k))
    lines = [f"Intercom company id: {data['id']}"]
    if data.get("company_id"):
        lines.append(f"Company id (yours): {data['company_id']}")
    plan = as_dict(data.get("plan")).get("name")
    for label, value in (("Plan", plan), ("Industry", data.get("industry")),
                         ("Size", data.get("size")), ("Website", data.get("website")),
                         ("Monthly spend", data.get("monthly_spend")),
                         ("Users", data.get("user_count")),
                         ("Created", _iso_date(data.get("remote_created_at")))):  # fmt: skip
        if value not in (None, ""):
            lines.append(f"{label}: {value}")
    tags = [str(t.get("name")) for t in as_list(as_dict(data.get("tags")).get("tags"))
            if isinstance(t, Mapping) and t.get("name")]  # fmt: skip
    if tags:
        lines.append("Tags: " + ", ".join(tags))
    if unsupported:  # never dropped silently: named on the company
        lines.append("Not imported (objects or lists): " + ", ".join(sorted(unsupported)))
    website = str(data.get("website") or "").strip().lower()
    host = re.sub(r"^https?://", "", website).split("/", 1)[0].removeprefix("www.")
    return SourceCompany(
        external_id=str(data["id"]),
        name=name,
        domains=(host,) if host and "." in host else (),
        description="\n".join(lines),
        fields=values,
    )


def fallback_requester(record_id: str, author: Mapping[str, Any], contact_id: str) -> Contact:
    """The requester when no contact record can be had: from the opening message's author,
    unless a teammate or bot wrote it (an outbound conversation), whose name and email are
    not the customer's: then the contact id alone, with no email."""
    if str(author.get("type") or "") in (*_STAFF, "bot"):
        fallback = contact_id if contact_id and contact_id != str(author.get("id")) else ""
        return Contact(fallback or record_id, None, "Unknown")
    email = author.get("email") or None
    name = author.get("name") or email or "Unknown"
    return Contact(contact_id or record_id, email, str(name))


def csat(raw: object) -> Csat | None:
    data = as_dict(raw)
    score = data.get("rating")
    if not isinstance(score, int) or isinstance(score, bool):
        return None
    return Csat(score, data.get("remark") or None, rules.valid_date(when(data.get("created_at"))))


def admin_directory(payload: object) -> dict[str, tuple[str | None, str | None]]:
    """`GET /admins` (`{admins: [{id, name, email}]}`) -> admin id -> (name, email)."""
    return {
        str(a["id"]): (a.get("name"), a.get("email"))
        for a in as_list(as_dict(payload).get("admins"))
        if isinstance(a, Mapping) and a.get("id") is not None
    }


def assignee_name(admin_id: str | None, admins: Admins) -> str | None:
    """The assigned teammate's name, kept as historical when no CeDesk member has their email
    (`source_assignee`, D-11); "Intercom teammate <id>" when the directory doesn't know them,
    so an assignment is never lost."""
    if not admin_id:
        return None
    name, email = admins.get(admin_id, (None, None))
    if name:
        return str(name)
    return None if email else f"Intercom teammate {admin_id}"


def groups(payload: object) -> list[Group]:
    """`GET /teams` (`{teams: [{id, name}]}`) -> the teams an Admin maps to CeDesk teams."""
    return [
        Group(str(t["id"]), str(t.get("name") or t["id"]))
        for t in as_list(as_dict(payload).get("teams"))
        if isinstance(t, Mapping) and t.get("id") is not None
    ]


# Messages


def message(
    raw: Mapping[str, Any],
    part_type: str,
    at: datetime,
    admins: Admins,
    external_id: str,
    *,
    internal: bool = False,
) -> Message | None:
    """A conversation's opening message or a part. None for one with no text and no file
    (assignment, open, close and similar events). Public staff text: `comment` and `close`.
    Private text: `note` and `note_and_reopen`, and any other part with text by an admin or a
    team (away-mode assignment, snooze, `unknown`: unsure text stays internal); an
    `assignment`'s text is a note that starts with `ASSIGNMENT_LABEL`. A customer's part is
    the customer's; a bot's `comment` is a public agent message."""
    text = plain_text(raw.get("body"))
    files = attachments(raw.get("attachments"))
    if not text and not files:  # assignment, open, close and similar events carry no body
        return None
    text = text or "(attachment)"
    author = as_dict(raw.get("author"))
    kind_of = str(author.get("type") or "")
    name: str | None = author.get("name") or None
    email: str | None = author.get("email") or None
    if kind_of == "admin":
        known = admins.get(str(author.get("id")), (None, None))
        name, email = name or known[0], email or known[1]
        kind = "agent"
    elif kind_of in ("bot", "team"):
        kind, email = "agent", None
        name = name or ("Fin" if author.get("from_ai_agent") else "Bot")
    else:
        kind = "customer"
    private = part_type in _NOTE_PARTS or (
        kind_of in _STAFF and part_type not in _PUBLIC_STAFF_PARTS
    )
    if internal or private:
        kind = "note"
    if kind_of in _STAFF and part_type == "assignment":
        text = ASSIGNMENT_LABEL + text
    return Message(
        kind=kind,
        body=text,
        created_at=at,
        external_id=external_id or None,
        author_name=name,
        author_email=email,
        attachments=files,
    )


# Conversations


def conversation_messages(
    conv: Mapping[str, Any],
    parts: Sequence[Mapping[str, Any]],
    created: datetime,
    admins: Admins,
) -> list[tuple[str, Message]]:
    """A conversation's messages, each with where it is in the conversation (`source` for the
    opening message, else the part's id), in the order Intercom gives them (not sorted)."""
    src = as_dict(conv.get("source"))
    out: list[tuple[str, Message]] = []
    first = message(src, "comment", created, admins, str(src.get("id") or ""))
    if first:
        out.append(("source", first))
    for part in parts:
        at = rules.valid_date(when(part.get("created_at"))) or created
        pid = str(part.get("id") or "")
        msg = message(part, str(part.get("part_type") or ""), at, admins, pid)
        if msg:
            out.append((pid, msg))
    return out


def conversation_ticket(
    conv: Mapping[str, Any],
    messages: Sequence[Message],
    created: datetime,
    admins: Admins,
    requester: Contact,
    cc: Sequence[str],
    date_keys: frozenset[str] = frozenset(),
) -> Ticket:
    """A conversation as a ticket. `messages` oldest first; `requester` and `cc` (the other
    contacts' emails) as the importer found them; a custom attribute named in `date_keys` (a
    date conversation data attribute) as an ISO date, as a contact's is."""
    src = as_dict(conv.get("source"))
    title = plain_text(src.get("subject")) or str(conv.get("title") or "")
    if not title and messages:
        title = messages[0].body.split("\n", 1)[0]
    stats = as_dict(conv.get("statistics"))
    assignee = source_id(conv.get("admin_assignee_id"))
    sla = as_dict(conv.get("sla_applied"))
    return Ticket(
        external_id=str(conv["id"]),
        subject=title,
        status=str(conv.get("state") or "open"),
        created_at=created,
        requester=requester,
        messages=messages,
        priority=priority(conv.get("priority")),
        channel=_CHANNELS.get(str(src.get("type")), str(src.get("type") or "")) or None,
        group_id=source_id(conv.get("team_assignee_id")),
        assignee_email=admins.get(assignee, (None, None))[1] if assignee else None,
        assignee_name=assignee_name(assignee, admins),
        tags=[
            str(t["name"])
            for t in as_list(as_dict(conv.get("tags")).get("tags"))
            if isinstance(t, Mapping) and t.get("name")
        ],
        fields={
            k: _iso_date(v) or v if k in date_keys and _is_number(v) else v
            for k, v in as_dict(conv.get("custom_attributes")).items()
            if v is not None
        },
        updated_at=rules.valid_date(when(conv.get("updated_at"))),
        resolved_at=(
            rules.valid_date(when(stats.get("last_close_at")))
            if conv.get("state") == "closed"
            else None
        ),
        csat=csat(conv.get("conversation_rating")),
        cc=list(cc),
        links=links(conv.get("linked_objects")),
        sla_breached=_SLA.get(str(sla.get("sla_status") or "")),
    )


# Ticket objects


def ticket_parts(raw: Mapping[str, Any]) -> list[Any]:
    return as_list(as_dict(raw.get("ticket_parts")).get("ticket_parts"))


def ticket_is_internal(raw: Mapping[str, Any]) -> bool:
    """Back-office and tracker tickets are internal: all their text is a note."""
    kind_of = as_dict(raw.get("ticket_type"))
    category = str(raw.get("category") or kind_of.get("category") or "")
    return category in _INTERNAL_TICKETS


def ticket_messages(
    raw: Mapping[str, Any],
    created: datetime,
    admins: Admins,
    opening: tuple[str, str] | None = None,
) -> tuple[list[tuple[str | None, Message]], datetime | None]:
    """An Intercom Ticket's messages in the order Intercom gives them (not sorted), each with
    its part id (None for the description, which is no part), and when it was last resolved.
    `opening`: (source id, text) of the conversation that has this ticket's id, if any. A
    description with that same text is that opening message and takes its id, so the
    conversation and the ticket bring it once; otherwise its id is `<ticket id>-description`."""
    internal = ticket_is_internal(raw)
    tid = str(raw["id"])
    attrs = as_dict(raw.get("ticket_attributes"))
    out: list[tuple[str | None, Message]] = []
    said = plain_text(attrs.get("_default_description_"))
    ident = f"{tid}-description"
    if opening and opening[0] and said and said == opening[1]:
        ident = opening[0]
    described = message(
        {"body": attrs.get("_default_description_"), "author": {"type": "user"}},
        "comment",
        created,
        admins,
        ident,
        internal=internal,
    )
    if described:
        out.append((None, described))
    resolved_at: datetime | None = None
    for part in ticket_parts(raw):
        if not isinstance(part, Mapping):
            continue
        at = rules.valid_date(when(part.get("created_at"))) or created
        if part.get("ticket_state") == "resolved":
            resolved_at = at
        pid = str(part.get("id") or "")
        msg = message(part, str(part.get("part_type") or ""), at, admins, pid, internal=internal)
        if msg:
            out.append((pid, msg))
    return out, resolved_at


def ticket_object(
    raw: Mapping[str, Any],
    messages: Sequence[Message],
    created: datetime,
    resolved_at: datetime | None,
    admins: Admins,
    requester: Contact,
    cc: Sequence[str],
) -> Ticket:
    """An Intercom Ticket object as a ticket. It keeps its own id as the external id."""
    tid = str(raw["id"])
    attrs = as_dict(raw.get("ticket_attributes"))
    kind_of = as_dict(raw.get("ticket_type"))
    state = raw.get("ticket_state")
    word = str(as_dict(state).get("category") or (state if isinstance(state, str) else ""))
    assignee = source_id(raw.get("admin_assignee_id"))
    title = plain_text(str(attrs.get("_default_title_") or ""))
    if not title:
        title = str(kind_of.get("name") or f"Ticket {raw.get('ticket_id') or tid}")
    return Ticket(
        external_id=tid,
        subject=title,
        status=word or ("open" if raw.get("open", True) else "resolved"),
        created_at=created,
        requester=requester,
        messages=messages,
        channel=_CHANNELS.get(str(raw.get("channel")), str(raw.get("channel") or "")) or None,
        group_id=source_id(raw.get("team_assignee_id")),
        assignee_email=admins.get(assignee, (None, None))[1] if assignee else None,
        assignee_name=assignee_name(assignee, admins),
        fields={k: v for k, v in attrs.items() if not str(k).startswith("_default_") and scalar(v)},
        updated_at=rules.valid_date(when(raw.get("updated_at"))),
        resolved_at=resolved_at if word == "resolved" else None,
        ticket_type=str(kind_of.get("name") or "") or None,
        cc=list(cc),
        links=links(raw.get("linked_objects")),
    )


# Help center and macros


def article(raw: object, names: Mapping[str, str]) -> Article | None:
    """An article; its category is its collection (`parent_id`), named from `names`
    (collection id -> name), or "Collection <id>" when the name isn't known."""
    data = as_dict(raw)
    if data.get("id") is None:
        return None
    parent = data.get("parent_id")
    if parent is None:
        parents = as_list(data.get("parent_ids"))
        parent = parents[-1] if parents else None
    category = None
    if parent is not None:
        category = Category(str(parent), names.get(str(parent)) or f"Collection {parent}")
    return Article(
        external_id=str(data["id"]),
        title=str(data.get("title") or "(untitled)"),
        body=markdown.from_html(str(data.get("body") or "")),
        category=category,
        published=data.get("state") == "published",
        updated_at=rules.valid_date(when(data.get("updated_at"))),
    )


def macro(raw: object) -> Reply | None:
    """A macro as a saved reply: shortcut = slug of the name, body = `body_text` (Intercom's
    own `{{placeholder}}` form kept as it is), else the HTML body as text."""
    data = as_dict(raw)
    if data.get("id") is None:
        return None
    text = str(data.get("body_text") or "").strip() or plain_text(data.get("body"))
    if not text:
        return None
    name = str(data.get("name") or "")
    return Reply(str(data["id"]), slug(name) or f"macro-{data['id']}", rules.body(text))
