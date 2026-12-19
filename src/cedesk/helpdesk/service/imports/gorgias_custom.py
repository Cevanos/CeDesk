"""Gorgias Support custom exports: recognising their files and reading their rows (Gorgias
plan §24). Part of the `gorgias-export-v1` format (`gorgias_export.py`), not a second
importer: the same source (`gorgias`), ids, account guard and writer.

Gorgias Support makes a custom export on request and lists what it may hold (tickets with
their messages, message ids and bodies, ticket fields, Help Center articles with SEO data,
agents, customers with notes, integrations, tags, macros), but publishes **no file layout**.
So nothing here assumes one: every kind of data is recognised by the columns a file has,
through lists of accepted names (`ROLES`), never by the file's name, and every column is
optional except the one or two a kind can't do without. A real export that names a column
differently needs a name added to `ROLES`, not a redesign.

What a file is (`classify`), in order (the standard view, drill-down and macro exports are
recognised first, by `gorgias_export.kind_of`, and are unchanged):

| Kind | Needs | Used for |
|---|---|---|
| messages | a ticket id and a message body | messages (and the ticket columns on the same rows) |
| ticket_tags | a ticket id and a tag, nothing else | the tickets' tags |
| tickets | a ticket id and a subject, a date, a link or a customer | tickets |
| fields | a field name and a field type | the field plan (Phase 5) |
| integrations | an integration id, name, type or address | reported only |
| articles | a title and a content | Help Center articles, as drafts |
| macros | an id, a name and a reply text | saved replies |
| agents | an email with a role, a bio or an agent id | message authors, assignees |
| customers | an email or a customer id, with a name, notes or a customer id | contacts |
| tags | a tag name only | reported only (tags live on tickets) |

**Messages are written only when the export says who wrote them and who could see them**
(`message_kind`). Who wrote it: a direction or sender-type column, a from-agent flag, the
sender being one of the export's agents (by id or email), or the sender's email being the
ticket's customer's. Who could see it: a public flag, a visibility word, an internal flag, or
the channel `internal-note` (Gorgias's channel for internal notes). A customer's message is
public (customers can't write internal notes); an agent's message needs a visibility, or it
is quarantined: it could be an internal note and is never shown as a public reply. An
internal note is never inferred. Anything unclear is quarantined: counted, noted on its
ticket, never written.

NEEDS_REAL_GORGIAS_EXPORT_SAMPLE (kept off or fallback-safe until a real export is seen):
- which column names Gorgias Support really uses (the aliases are the documented data names
  and the API's field names);
- how attachments are listed and laid out in the ZIP: a message's attachment cell is split on
  new lines and `;` and each entry is matched only to a file that is really in the upload (by
  its path, or by a file name found once); anything else is kept as a link, never fetched;
- the date format and time zone (ISO only; no time zone is read as UTC and counted);
- whether customer and ticket field columns can be told apart (the field list's object type,
  when given; else ticket);
- the values of a direction or visibility column beyond the obvious words below (others are
  quarantined).
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

NEEDS_SAMPLE = "NEEDS_REAL_GORGIAS_EXPORT_SAMPLE"


def norm(header: object) -> str:
    """A column name compared without case, BOM, underscores, hyphens or extra spaces."""
    text = str(header or "").replace("﻿", "").strip().lower()
    return " ".join(re.sub(r"[_\-]+", " ", text).split())


# Accepted column names (normalised) per role, by kind.
TICKET_ROLES: Mapping[str, tuple[str, ...]] = {
    "ticket_id": ("ticket id", "ticketid"),
    "url": ("ticket url", "a link to the ticket", "link to the ticket", "ticket link"),
    "subject": ("subject", "ticket subject"),
    "created": ("created time", "creation date", "created", "created at", "created datetime",
                "ticket created", "ticket created at", "created date", "ticket created time"),
    "closed": ("closed time", "closed date", "closed", "closed at", "closed datetime",
               "ticket closed", "ticket closed at", "ticket closed time"),
    "channel": ("channel", "initial channel", "ticket channel"),
    "status": ("status", "ticket status"),
    "priority": ("priority", "ticket priority"),
    "csat": ("csat score", "survey score", "satisfaction score", "csat"),
    "survey_date": ("survey date", "survey replied date", "csat date", "survey replied at",
                    "survey scored at"),
    "csat_comment": ("survey comment", "csat comment"),
    "frt": ("first response time",),
    "resolution": ("resolution time",),
    "chat_page": ("page where a chat was initiated", "page where the chat was initiated",
                  "chat page", "chat initiated page", "chat origin page",
                  "chat started on page"),
    "tags": ("tags", "ticket tags"),
    "assignee_email": ("assignee email", "assignee user email"),
    "assignee_name": ("assignee name", "assignee user name", "assignee"),
    "assignee_id": ("assignee id", "assignee user id"),
    "customer_email": ("customer email", "requester email"),
    "customer_name": ("customer name", "requester name"),
    "customer_id": ("customer id", "requester id"),
    "integration_name": ("integration name", "last used integration name"),
    "integration_type": ("integration type", "last used integration type"),
    "integration_id": ("integration id",),
    "integration_address": ("integration address",),
}  # fmt: skip
MESSAGE_ROLES: Mapping[str, tuple[str, ...]] = {
    "message_id": ("message id", "messageid"),
    "body": ("message body text", "message body", "message text", "body text", "body",
             "message", "text", "message content", "content"),
    "body_html": ("message body html", "body html", "html body"),
    "at": ("message created time", "message created", "message created at", "message date",
           "message created datetime", "message sent", "message sent at", "sent datetime",
           "sent at", "message time", "message timestamp", "timestamp"),
    "sequence": ("message position", "position", "sequence", "message sequence",
                 "message number", "message order", "order"),
    "from_agent": ("from agent", "is from agent", "sent by agent"),
    "sender_type": ("sender type", "author type", "sender role", "author role", "from type",
                    "direction", "message direction"),
    "public": ("public", "is public", "message public"),
    "visibility": ("visibility", "message visibility"),
    "internal": ("internal", "is internal", "internal note", "is internal note", "private",
                 "is private"),
    "message_channel": ("message channel", "via", "message via"),
    "sender_email": ("sender email", "author email", "from email", "from address",
                     "sender address"),
    "sender_name": ("sender name", "author name", "from name", "sender"),
    "sender_id": ("sender id", "author id", "sender user id"),
    "attachments": ("attachments", "attachment", "attachment names", "attachment urls",
                    "files", "file names"),
}  # fmt: skip
CUSTOMER_ROLES: Mapping[str, tuple[str, ...]] = {
    "customer_id": ("customer id", "id", "customer"),
    "email": ("email", "customer email", "email address"),
    "name": ("name", "customer name", "full name"),
    "notes": ("note", "notes", "customer note", "customer notes"),
    "phone": ("phone", "phone number", "customer phone"),
}  # fmt: skip
AGENT_ROLES: Mapping[str, tuple[str, ...]] = {
    "agent_id": ("agent id", "user id", "id"),
    "email": ("email", "agent email", "user email"),
    "name": ("name", "agent name", "user name", "full name"),
    "role": ("role", "agent role", "user role"),
    "bio": ("bio", "agent bio", "user bio"),
}  # fmt: skip
MACRO_ROLES: Mapping[str, tuple[str, ...]] = {
    "id": ("id", "macro id"),
    "name": ("name", "macro name"),
    "body": ("body text", "macro body", "response text", "macro text", "reply text", "body"),
    "tags": ("tags", "macro tags"),
    "actions": ("actions", "macro actions"),
}  # fmt: skip
ARTICLE_ROLES: Mapping[str, tuple[str, ...]] = {
    "id": ("article id", "id"),
    "title": ("title", "article title"),
    "content": ("content", "article content", "article body", "body", "body html", "html"),
    "url": ("url", "article url", "link", "article link"),
    "seo_title": ("seo title", "meta title", "seo meta title"),
    "seo_description": ("seo description", "meta description", "seo meta description"),
    "category": ("category", "category name", "article category"),
    "locale": ("locale", "language"),
    "status": ("status", "article status"),
}  # fmt: skip
FIELD_ROLES: Mapping[str, tuple[str, ...]] = {
    "id": ("field id", "id"),
    "name": ("field name", "field label", "name", "label"),
    "type": ("field type", "data type", "type"),
    "entity": ("object type", "entity", "object", "applies to", "field object"),
    "choices": ("choices", "options", "values", "dropdown values", "field options"),
}  # fmt: skip
INTEGRATION_ROLES: Mapping[str, tuple[str, ...]] = {
    "id": ("integration id", "id"),
    "name": ("integration name", "name"),
    "type": ("integration type", "type"),
    "address": ("integration address", "address"),
}  # fmt: skip
TAG_ROLES: Mapping[str, tuple[str, ...]] = {
    "ticket_id": ("ticket id", "ticketid"),
    "tag": ("tag", "tag name", "tags", "name"),
}  # fmt: skip
FIELD_ONLY = ("field name", "field label", "field type", "data type", "field id")
INTEGRATION_ONLY = ("integration id", "integration name", "integration type",
                    "integration address")  # fmt: skip
TICKET_SIGNS = ("subject", "created", "closed", "url", "customer_email", "customer_id")


def resolve(
    header: Sequence[str], roles: Mapping[str, tuple[str, ...]], taken: set[str] | None = None
) -> dict[str, str]:
    """role -> the header's own column key (lower case, as rows are keyed), for every role
    whose accepted names the header has (the first accepted name found wins). A column is
    given to one role only."""
    by_norm: dict[str, str] = {}
    for h in header:
        key = str(h or "").replace("﻿", "").strip().lower()
        if key:
            by_norm.setdefault(norm(key), key)
    used = set(taken or ())
    out: dict[str, str] = {}
    for role, names in roles.items():
        for name in names:
            found = by_norm.get(name)
            if found is not None and found not in used:
                out[role] = found
                used.add(found)
                break
    return out


def _has(header: Sequence[str], names: Sequence[str]) -> bool:
    keys = {norm(h) for h in header}
    return any(n in keys for n in names)


def classify(header: Sequence[str]) -> tuple[str | None, dict[str, str]]:
    """The custom-export kind of a header row and its resolved columns (role -> key), or
    (None, {}) for a layout not recognised (reported as not used, never read)."""
    if not header:
        return None, {}
    ids = resolve(header, {"ticket_id": TICKET_ROLES["ticket_id"]})
    if ids:
        messages = resolve(header, MESSAGE_ROLES, set(ids.values()))
        if "body" in messages or "body_html" in messages:
            taken = set(ids.values()) | set(messages.values())
            ticket = resolve(header, TICKET_ROLES, taken)
            if "subject" not in ticket:
                # A file of messages only (no ticket subject): its bare date and channel
                # columns are the message's [NEEDS_REAL_GORGIAS_EXPORT_SAMPLE].
                if "at" not in messages and "created" in ticket:
                    messages["at"] = ticket.pop("created")
                if "message_channel" not in messages and "channel" in ticket:
                    messages["message_channel"] = ticket.pop("channel")
            return "messages", {**ids, **messages, **ticket}
        ticket = resolve(header, TICKET_ROLES)
        tags = resolve(header, TAG_ROLES)
        if set(ticket) <= {"ticket_id", "tags"} and "tag" in tags and len(header) == 2:
            return "ticket_tags", tags
        if any(r in ticket for r in TICKET_SIGNS):
            return "tickets", ticket
        return None, {}
    if _has(header, FIELD_ONLY):
        cols = resolve(header, FIELD_ROLES)
        if "name" in cols and "type" in cols:
            return "fields", cols
    if _has(header, INTEGRATION_ONLY):
        return "integrations", resolve(header, INTEGRATION_ROLES)
    article = resolve(header, ARTICLE_ROLES)
    if "title" in article and "content" in article:
        return "articles", article
    macro = resolve(header, MACRO_ROLES)
    if {"id", "name", "body"} <= set(macro):
        return "macros", macro
    agent = resolve(header, AGENT_ROLES)
    if "email" in agent and ({"role", "bio"} & set(agent)
                             or _has(header, ("agent id", "agent email"))):  # fmt: skip
        return "agents", agent
    customer = resolve(header, CUSTOMER_ROLES)
    if ("email" in customer or "customer_id" in customer) and (
        {"name", "notes"} & set(customer) or _has(header, ("customer id", "customer email"))
    ):
        return "customers", customer
    tag = resolve(header, {"tag": TAG_ROLES["tag"]})
    if tag and len(header) <= 3:
        return "tags", tag
    return None, {}


def extras(header: Sequence[str], cols: Mapping[str, str]) -> list[str]:
    """The header's columns no role took (lower case), in order."""
    used = set(cols.values())
    out: list[str] = []
    for h in header:
        key = str(h or "").replace("﻿", "").strip().lower()
        if key and key not in used and key not in out:
            out.append(key)
    return out


# Who wrote a message and who could see it: only what the export says.

TRUE = frozenset({"true", "yes", "y", "1", "t"})
FALSE = frozenset({"false", "no", "n", "0", "f"})
AGENT_WORDS = frozenset({"agent", "user", "outbound", "outgoing", "from agent", "staff",
                         "admin", "teammate", "helpdesk"})  # fmt: skip
CUSTOMER_WORDS = frozenset({"customer", "inbound", "incoming", "from customer", "end user",
                            "enduser", "contact", "client", "requester"})  # fmt: skip
PRIVATE_WORDS = frozenset({"private", "internal", "internal note", "internal-note", "note",
                           "hidden", "not public"})  # fmt: skip
PUBLIC_WORDS = frozenset({"public", "external", "visible"})
NOTE_CHANNEL = "internal-note"


def truth(raw: str | None) -> bool | None:
    text = (raw or "").strip().lower()
    if text in TRUE:
        return True
    if text in FALSE:
        return False
    return None


def direction(
    row: Mapping[str, str], cols: Mapping[str, str], agent_ids: set[str],
    agent_emails: set[str], customer_email: str,
) -> str | None:  # fmt: skip
    """`customer`, `agent` or None (not said)."""
    said = truth(row.get(cols.get("from_agent", ""), ""))
    if said is not None:
        return "agent" if said else "customer"
    word = norm(row.get(cols.get("sender_type", ""), ""))
    if word in AGENT_WORDS:
        return "agent"
    if word in CUSTOMER_WORDS:
        return "customer"
    if word:
        return None  # a word we don't know: never guessed
    sender_id = (row.get(cols.get("sender_id", ""), "") or "").strip()
    email = (row.get(cols.get("sender_email", ""), "") or "").strip().lower()
    if (sender_id and sender_id in agent_ids) or (email and email in agent_emails):
        return "agent"
    if email and customer_email and email == customer_email:
        return "customer"
    return None


def public(row: Mapping[str, str], cols: Mapping[str, str]) -> bool | None:
    """True (public), False (internal) or None (not said). Answers that disagree: None."""
    found: set[bool] = set()
    said = truth(row.get(cols.get("public", ""), ""))
    if said is not None:
        found.add(said)
    word = norm(row.get(cols.get("visibility", ""), ""))
    if word in PUBLIC_WORDS or word.replace(" ", "-") in PUBLIC_WORDS:
        found.add(True)
    elif word in PRIVATE_WORDS or word.replace(" ", "-") in PRIVATE_WORDS:
        found.add(False)
    internal = truth(row.get(cols.get("internal", ""), ""))
    if internal is not None:
        found.add(not internal)
    channel = (row.get(cols.get("message_channel", ""), "") or "").strip().lower()
    if channel == NOTE_CHANNEL:
        found.add(False)
    return found.pop() if len(found) == 1 else None


def message_kind(who: str | None, seen: bool | None) -> tuple[str | None, str | None]:
    """(kind, None) or (None, the loss key it is quarantined under)."""
    if seen is False:
        return ("note", None) if who != "customer" else (None, "message_visibility_unknown")
    if who is None:
        return None, "message_direction_unknown"
    if who == "customer":
        return "customer", None  # customers can't write internal notes
    if seen is True:
        return "agent", None
    return None, "message_visibility_unknown"  # could be an internal note: never public


def attachment_entries(raw: str) -> list[str]:
    """The entries of an attachment cell: one per line or `;` [NEEDS_REAL_GORGIAS_EXPORT_SAMPLE:
    the real separator]."""
    out: list[str] = []
    for part in re.split(r"[\r\n;]+", raw or ""):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def message_id(raw: str) -> str | None:
    """A Gorgias message id as the API importer keeps it (`str(id)`): digits, with a
    spreadsheet's `.0` dropped. Anything else is kept as given."""
    text = (raw or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+\.0+", text):
        return text.split(".", 1)[0]
    return text[:200]


def as_json_cols(cols: Mapping[str, Any]) -> dict[str, str]:
    return {str(k): str(v) for k, v in cols.items()}
