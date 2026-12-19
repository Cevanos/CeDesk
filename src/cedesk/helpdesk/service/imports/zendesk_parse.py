"""Zendesk records -> CeDesk's import records, shared by the two Zendesk importers (import
plan Phase 3, C-2):

- `zendesk.py`: the API importer (legacy path), which reads the records over Zendesk's REST
  API with the account's credentials;
- `zendesk_export.py`: the export importer, which reads the same records from the files of a
  Zendesk "full JSON export" an Admin uploaded, with no credential at all.

A ticket, comment, user and field read either way have the same shape (Zendesk's export
writes the API's JSON), so both map them here, the same way. Pure: no I/O. What a mapping
needs to look up (users, organizations, fields) comes in a `Directory`; each importer fills
it its own way (API calls cached in memory; an index built from the export files).

The decisions are the API importer's (see `zendesk.py`'s docstring): moving them here changed
none of them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.imports import (
    Attachment,
    Contact,
    Csat,
    Link,
    Message,
    RecordFailures,
    Ticket,
)
from cedesk.helpdesk.service.imports.http import segment, when

STATUS_MAP = {
    "new": "open", "open": "open", "pending": "pending", "hold": "pending",
    "solved": "resolved", "closed": "resolved",
}  # fmt: skip
AGENT_ROLES = ("agent", "admin")
UNKNOWN_ROLE = "unknown"  # a user Zendesk returns nothing for, even with include_deleted
DELETED_USER = "Deleted user"
SYSTEM_AUTHOR = "Zendesk automation"  # a trigger's or automation's comment (author -1)
SYSTEM_USER_ID = -1
SKIPPED_STATUS = "deleted"


@dataclass(frozen=True)
class User:
    name: str
    email: str | None
    role: str
    phone: str | None = None
    organization_id: int | None = None


@dataclass(frozen=True)
class Field:
    title: str
    options: Mapping[str, str] = field(default_factory=dict)  # stored tag -> label


class Lookup[K, V](Protocol):
    def get(self, key: K, /) -> V | None: ...


@dataclass(frozen=True)
class Directory:
    """What mapping a ticket looks up. `host`: the account's (`acme.zendesk.com`), for the
    ticket's agent URL."""

    host: str
    users: Lookup[int, User]
    orgs: Lookup[int, str]
    fields: Lookup[int, Field]


def as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def obj(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def address(value: Any) -> str | None:
    """An email address from `via.source` data: a string, or an object with `address`."""
    if isinstance(value, Mapping):
        value = value.get("address")
    if isinstance(value, str) and "@" in value:
        return value.strip().lower()
    return None


def addresses(values: Any) -> list[str]:
    out: list[str] = []
    for item in values if isinstance(values, list) else []:
        found = address(item)
        if found and found not in out:
            out.append(found)
    return out


def channel(raw: str | None) -> str:
    low = (raw or "").lower()
    if low.startswith(("sunshine_conversations", "native_messaging")):
        return "chat"
    if low in ("web_widget", "help_center", "mobile", "mobile_sdk"):
        return "web"
    return rules.channel(low)


def user_of(raw: Mapping[str, Any]) -> User:
    """A Zendesk user record (`users.json`, or a line of the users export)."""
    return User(
        str(raw.get("name") or ""),
        (str(raw["email"]).strip().lower() if raw.get("email") else None),
        str(raw.get("role") or "end-user"),
        phone=str(raw["phone"]).strip() if raw.get("phone") else None,
        organization_id=as_int(raw.get("organization_id")),
    )


def field_of(raw: Mapping[str, Any]) -> Field:
    """A ticket field definition (`ticket_fields.json`): its title and option labels."""
    options = {
        str(o["value"]): str(o.get("name") or o["value"])
        for o in raw.get("custom_field_options") or []
        if isinstance(o, Mapping) and o.get("value") is not None
    }
    return Field(str(raw.get("title") or raw.get("raw_title") or raw["id"]), options)


def people(raw: Mapping[str, Any]) -> set[int]:
    """Every user id a ticket names: requester, assignee, CCs, followers."""
    out: set[int] = set()
    for key in ("requester_id", "assignee_id"):
        if uid := as_int(raw.get(key)):
            out.add(uid)
    for key in ("collaborator_ids", "email_cc_ids", "follower_ids"):
        values = raw.get(key)
        out.update(i for v in (values if isinstance(values, list) else []) if (i := as_int(v)))
    return out


def contact(d: Directory, external_id: str, user: User | None, org_id: Any = None) -> Contact:
    oid = (user.organization_id if user else None) or as_int(org_id)
    return Contact(
        external_id,
        user.email if user else None,
        (user.name if user else "") or "Unknown",
        phone=user.phone if user else None,
        organization=d.orgs.get(oid) if oid is not None else None,
    )


def emails(d: Directory, ids: Any) -> list[str]:
    out: list[str] = []
    for raw in ids if isinstance(ids, list) else []:
        uid = as_int(raw)
        user = d.users.get(uid) if uid is not None else None
        if user is not None and user.email and user.email not in out:
            out.append(user.email)
    return out


def field_values(raw: Any, fields: Lookup[int, Field]) -> dict[str, Any]:
    """Custom field values under their titles. 0 and False are values (C5); only None and ""
    are left out. A dropdown's stored tag becomes its option's label."""
    out: dict[str, Any] = {}
    for cf in raw if isinstance(raw, list) else []:
        fid = as_int(cf.get("id")) if isinstance(cf, Mapping) else None
        found = fields.get(fid) if fid is not None else None
        if found is None:
            continue
        value = cf.get("value")
        if isinstance(value, list):
            value = ", ".join(found.options.get(str(v), str(v)) for v in value)
        elif isinstance(value, str) and value in found.options:
            value = found.options[value]
        if value is None or value == "":
            continue
        out[found.title] = value
    return out


def author(
    d: Directory, raw: Mapping[str, Any], requester_id: int | None
) -> tuple[str, str | None, str | None]:
    """(kind for a public comment, author name, author email). A user the directory has
    nothing for is never made a customer silently (C14): the requester's own comment, or one
    that came in by email, is a customer's; one Zendesk itself wrote (a trigger or an
    automation) is named as Zendesk; any other is an agent's named "Deleted user"."""
    author_id = as_int(raw.get("author_id"))
    user = d.users.get(author_id) if author_id is not None else None
    if user is not None and user.role != UNKNOWN_ROLE:
        kind = "agent" if user.role in AGENT_ROLES else "customer"
        return kind, user.name or None, user.email
    via = obj(raw.get("via"))
    sender = address(obj(via.get("source")).get("from"))
    if author_id is not None and author_id == requester_id:
        return "customer", None, sender
    if str(via.get("channel") or "") == "email":
        return "customer", None, sender
    if author_id == SYSTEM_USER_ID or str(via.get("channel") or "") == "rule":
        return "agent", SYSTEM_AUTHOR, None
    return "agent", DELETED_USER, None


def attachments(raw: Any) -> list[Attachment]:
    out: list[Attachment] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue
        url = str(item.get("content_url") or "")
        if not url.startswith("https://"):
            continue
        size = item.get("size")
        out.append(
            Attachment(
                name=str(item.get("file_name") or "file"),
                url=url,
                size=size if isinstance(size, int) and not isinstance(size, bool) else None,
                mime=str(item["content_type"]) if item.get("content_type") else None,
            )
        )
    return out


def message(
    d: Directory, raw: Mapping[str, Any], fallback: datetime, requester_id: int | None
) -> Message | None:
    at = rules.first_date(when(raw.get("created_at"))) or fallback
    text = rules.body(raw.get("plain_body") or raw.get("body"))
    files = attachments(raw.get("attachments"))
    if not text and not files:
        rules.loss("message_without_text")
        return None
    kind, name, email = author(d, raw, requester_id)
    if raw.get("public") is False:
        kind = "note"
    source = obj(obj(raw.get("via")).get("source"))
    to_part, from_part = obj(source.get("to")), obj(source.get("from"))
    to = [a for a in [address(to_part.get("address"))] if a]
    to += [a for a in addresses(from_part.get("original_recipients")) if a not in to]
    return Message(
        kind=kind,
        body=text,
        created_at=at,
        external_id=str(raw["id"]) if raw.get("id") is not None else None,
        author_name=name,
        author_email=email,
        attachments=files,
        to=to,
        cc=addresses(to_part.get("email_ccs")),
    )


def csat(raw: Any) -> Csat | None:
    if not isinstance(raw, Mapping):
        return None
    score = str(raw.get("score") or "")
    if score.startswith("good"):
        return Csat(5, raw.get("comment") or None)
    if score.startswith("bad"):
        return Csat(1, raw.get("comment") or None)
    return None  # offered / unoffered


def ticket(
    d: Directory,
    raw: Mapping[str, Any],
    comments: Sequence[Mapping[str, Any]],
    failures: RecordFailures,
    solved_at: datetime | None = None,
) -> Ticket:
    tid = str(raw["id"])
    first_comment = when(comments[0].get("created_at")) if comments else None
    created = rules.dated(
        failures, "ticket", tid,
        when(raw.get("created_at")), when(raw.get("updated_at")), first_comment,
    )  # fmt: skip
    updated = when(raw.get("updated_at"))
    raw_status = str(raw.get("status") or "")
    requester_id = as_int(raw.get("requester_id"))
    requester = d.users.get(requester_id) if requester_id else None
    person = contact(d, str(requester_id or 0), requester, raw.get("organization_id"))
    messages = [m for c in comments if (m := message(d, c, created, requester_id)) is not None]
    if not messages and raw.get("description"):
        messages = [Message("customer", rules.body(raw["description"]), created)]
    assignee_id = as_int(raw.get("assignee_id"))
    assignee = d.users.get(assignee_id) if assignee_id else None
    cc = emails(d, raw.get("collaborator_ids"))
    cc += [e for e in emails(d, raw.get("email_cc_ids")) if e not in cc]
    problem = as_int(raw.get("problem_id"))
    return Ticket(
        external_id=tid,
        subject=rules.subject(raw.get("subject") or raw.get("raw_subject")),
        status=raw_status,
        created_at=created,
        requester=person,
        messages=messages,
        priority=raw.get("priority"),
        channel=channel((raw.get("via") or {}).get("channel")),
        group_id=str(raw["group_id"]) if raw.get("group_id") else None,
        assignee_email=assignee.email if assignee else None,
        assignee_name=(assignee.name or None) if assignee else None,
        tags=[str(t) for t in raw.get("tags") or []],
        fields=field_values(raw.get("custom_fields"), d.fields),
        updated_at=updated,
        resolved_at=(solved_at or updated)
        if rules.status(raw_status, STATUS_MAP) == "resolved"
        else None,
        csat=csat(raw.get("satisfaction_rating")),
        ticket_type=str(raw["type"]) if raw.get("type") else None,
        source_url=f"https://{d.host}/agent/tickets/{segment(tid)}",
        cc=cc,
        followers=emails(d, raw.get("follower_ids")),
        links=[Link("parent", str(problem))] if problem else [],
        sla_due_at=when(raw.get("due_at")),
    )


# Field definitions, companies and custom values (import plan Phase 5)


def _options(raw: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(
        (str(o["value"]), str(o.get("name") or o["value"]))
        for o in raw.get("custom_field_options") or []
        if isinstance(o, Mapping) and o.get("value") is not None
    )


def ticket_field(raw: Mapping[str, Any]) -> rules.SourceField:
    """A ticket field definition. Its key is its title: ticket values come keyed by title
    (`field_values`), and a dropdown's value is already its option's label."""
    title = str(raw.get("title") or raw.get("raw_title") or raw["id"])
    kind = str(raw.get("type") or "")
    return rules.SourceField("ticket", str(raw["id"]), title, title, kind, _options(raw),
                             default=kind in SYSTEM_FIELDS)  # fmt: skip


def custom_field(entity: str, raw: Mapping[str, Any]) -> rules.SourceField:
    """A user (contact) or organization (company) field definition, keyed by its `key`."""
    key = str(raw.get("key") or raw["id"])
    return rules.SourceField(entity, str(raw["id"]), key, str(raw.get("title") or key),
                             str(raw.get("type") or ""), _options(raw))  # fmt: skip


SYSTEM_FIELDS = frozenset({
    "subject", "description", "status", "tickettype", "priority", "basic_priority", "group",
    "assignee", "custom_status", "brand",
})  # fmt: skip


def custom_values(
    raw: object, defs: Mapping[str, rules.SourceField] | None = None
) -> dict[str, Any]:
    """`user_fields` / `organization_fields` as given, a dropdown's stored tag turned into its
    option's label when the definition is known. Empty values are left out."""
    out: dict[str, Any] = {}
    for key, value in raw.items() if isinstance(raw, Mapping) else []:
        if value is None or value == "" or value == []:
            continue
        found = (defs or {}).get(str(key))
        if found is not None and found.choices:
            labels = dict(found.choices)
            if isinstance(value, list):
                value = [labels.get(str(v), str(v)) for v in value]
            elif isinstance(value, str):
                value = labels.get(value, value)
        out[str(key)] = value
    return out


def company(
    raw: Mapping[str, Any], defs: Mapping[str, rules.SourceField] | None = None
) -> rules.SourceCompany:
    """An organization record (`organizations.json` or a line of the export)."""
    notes = "\n\n".join(
        str(raw[k]).strip() for k in ("details", "notes") if str(raw.get(k) or "").strip()
    )
    return rules.SourceCompany(
        external_id=str(raw["id"]), name=str(raw.get("name") or "").strip() or str(raw["id"]),
        domains=tuple(str(d).strip().lower() for d in raw.get("domain_names") or [] if d),
        description=notes or None,
        fields=custom_values(raw.get("organization_fields"), defs),
    )  # fmt: skip
