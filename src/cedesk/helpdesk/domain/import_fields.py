"""Custom fields from another help desk (import plan Phase 5), the rules that need no database.

A connector that knows its source's field definitions hands them over (`SourceField`, from
`field_definitions()`). `check` gives each one an outcome against the plan's compatibility
table, and against the fields the workspace already has:

| Source kind (generic) | Contact / company field | Ticket value (text, number, select only, D-10) |
|---|---|---|
| text | text | text |
| number | number | number |
| checkbox | checkbox | choice: Yes/No select, text, or skip |
| date | date | choice: text (ISO 8601), or skip |
| dropdown, at most 50 options | select | select |
| dropdown, more than 50 | choice: text, or skip | same |
| multi-select | choice: text joined with ", ", tags (tickets only), or skip | same |
| anything else | unsupported: text (if the Admin agrees), or skip | same |

Outcomes: `builtin` (a field the importer maps itself: status, subject, ...), `exact` (stored
as the table says unless the Admin skips it), `needs_choice` and `unsupported` (a run can't
start until the Admin picks one of `allowed`), `over_limit` (the workspace has no room: only
`skip`). Nothing is converted without an outcome the Admin can see (`exact`) or chose.

An existing CeDesk field with the same key is reused when its kind is the one the outcome
needs; with another kind it is never changed: the plan proposes the key `<key>_src`. A select
field that exists without some of the source's options is not changed either: values outside
its options are rejected and counted (`field_value_rejected`).

`convert` turns one value into what the approved field holds, or raises `Rejected` (the
caller counts it and keeps the value in the import note: never dropped silently).
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

from cedesk.helpdesk.domain.contact_fields import LABEL_MAX, OPTION_MAX
from cedesk.helpdesk.domain.contact_fields import MAX_FIELDS as CONTACT_MAX
from cedesk.helpdesk.domain.imports import (
    NAMES_NOW,
    NAMES_OLD,
    PLAN_CHOICES,
    PLAN_ENTITIES,
    SourceField,
    field_key,
)
from cedesk.helpdesk.domain.tickets import MAX_OPTIONS, TEXT_MAX

ENTITIES = PLAN_ENTITIES
LIMITS = {"contact": CONTACT_MAX, "company": CONTACT_MAX}  # company limit = contacts' (plan)
OUTCOMES = ("builtin", "exact", "needs_choice", "unsupported", "over_limit")
CHOICES = PLAN_CHOICES  # what an Admin may answer: keep, text, select, tags, skip
YES_NO = ("Yes", "No")

# The sources' own type names, by generic kind (Freshdesk, Zendesk; others map to "other").
_KINDS: Mapping[str, tuple[str, ...]] = {
    "text": ("text", "textarea", "email", "url", "phone", "string", "paragraph",
             "custom_text", "custom_paragraph", "custom_url", "custom_phone_number",
             "custom_email"),
    "number": ("number", "integer", "decimal", "custom_number", "custom_decimal"),
    "checkbox": ("checkbox", "boolean", "custom_checkbox"),
    "date": ("date", "datetime", "custom_date", "custom_date_time"),
    "dropdown": ("dropdown", "tagger", "select", "custom_dropdown"),
    "multiselect": ("multiselect", "multi_select", "custom_multi_select_dropdown",
                    "multi_select_dropdown"),
}  # fmt: skip
_GENERIC = {name: kind for kind, names in _KINDS.items() for name in names}
# Zendesk's system ticket fields: the importer maps them itself.
BUILTIN_KINDS = frozenset({
    "subject", "description", "status", "tickettype", "priority", "basic_priority", "group",
    "assignee", "custom_status", "brand",
})  # fmt: skip


def generic_kind(source_kind: str) -> str:
    return _GENERIC.get(source_kind.strip().lower(), "other")


@dataclass(frozen=True)
class Outcome:
    """One source field in the plan, as the dry run shows it."""

    entity: str
    source_key: str  # the key values come under (cleaned as `hd_ticket.fields` keys)
    label: str
    source_kind: str
    status: str  # one of OUTCOMES
    target_key: str  # the CeDesk field key the values go to
    target_kind: str | None  # for `exact`: the CeDesk kind
    options: tuple[str, ...] = ()
    allowed: tuple[str, ...] = ()  # choices the Admin may make
    note: str = ""
    reuse: bool = False  # a CeDesk field with this key and kind exists already

    @property
    def ref(self) -> str:
        """How the Admin's choice names it: `entity:key`."""
        return f"{self.entity}:{self.source_key}"

    def as_json(self) -> dict[str, Any]:
        return {
            "ref": self.ref, "entity": self.entity, "source_key": self.source_key,
            "label": self.label, "source_kind": self.source_kind, "status": self.status,
            "target_key": self.target_key, "target_kind": self.target_kind,
            "options": list(self.options), "allowed": list(self.allowed), "note": self.note,
            "reuse": self.reuse,
        }  # fmt: skip


@dataclass(frozen=True)
class Existing:
    """A field the workspace has: its kind and options."""

    kind: str
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    """What happens to one field's values in the run."""

    action: str  # store, skip, tags
    target_key: str
    kind: str  # text, number, checkbox, date, select (for `store`)
    options: tuple[str, ...] = ()
    create: bool = False  # a CeDesk definition is made at run start
    label: str = ""
    yes_no: bool = False  # a checkbox stored as a Yes/No select
    text_max: int = TEXT_MAX  # tickets: the import's own cut applies later (`field_cut`)


class Rejected(ValueError):
    """A value the approved field can't hold. The message names the field, never the value."""


def _options(f: SourceField) -> tuple[str, ...]:
    labels = [label.strip() for _, label in f.choices if label and label.strip()]
    return tuple(dict.fromkeys(label[:OPTION_MAX] for label in labels))


def alt_key(key: str) -> str:
    return f"{key[:36]}_src"


def _table(entity: str, kind: str, n_options: int) -> tuple[str, str | None, tuple[str, ...]]:
    """(status, CeDesk kind for `exact`, allowed choices)."""
    ticket = entity == "ticket"
    if kind in ("text", "number"):
        return "exact", kind, ("keep", "skip")
    if kind == "checkbox":
        if ticket:
            return "needs_choice", None, ("select", "text", "skip")
        return "exact", "checkbox", ("keep", "skip")
    if kind == "date":
        if ticket:
            return "needs_choice", None, ("text", "skip")
        return "exact", "date", ("keep", "skip")
    if kind == "dropdown":
        if 1 <= n_options <= MAX_OPTIONS:
            return "exact", "select", ("keep", "skip")
        return "needs_choice", None, ("text", "skip")
    if kind == "multiselect":
        return "needs_choice", None, (("text", "tags", "skip") if ticket else ("text", "skip"))
    return "unsupported", None, ("text", "skip")


def _key(f: SourceField, names: int) -> str:
    return field_key(f.key, names) or field_key(f.external_id, names) or "field"


def check(
    defs: Iterable[SourceField],
    existing: Mapping[str, Mapping[str, Existing]],
    names: int = NAMES_NOW,
) -> list[Outcome]:
    """Every source field with its outcome. `existing`: per entity, the workspace's fields by
    key (tickets: none, values are kept on the ticket; contacts and companies: their
    fields). Workspace limits are counted here, in the definitions' order. `names`: the
    run's naming rules; a field an earlier import made under its old key is that field."""
    out: list[Outcome] = []
    room = {e: LIMITS[e] - len(existing.get(e, {})) for e in LIMITS}
    seen: set[tuple[str, str]] = set()
    for f in defs:
        if f.entity not in ENTITIES:
            continue
        key = _key(f, names)
        old = _key(f, NAMES_OLD)
        if key not in existing.get(f.entity, {}) and old in existing.get(f.entity, {}):
            key = old
        if (f.entity, key) in seen:
            continue
        seen.add((f.entity, key))
        label = " ".join((f.label or key).split())[:LABEL_MAX] or key
        if f.default or f.kind.strip().lower() in BUILTIN_KINDS:
            out.append(Outcome(f.entity, key, label, f.kind, "builtin", key, None,
                               note="Mapped by the importer itself."))  # fmt: skip
            continue
        options = _options(f)
        status, kind, allowed = _table(f.entity, generic_kind(f.kind), len(options))
        target, note, reuse = key, "", False
        have = existing.get(f.entity, {})
        need = kind or "text"
        if f.entity != "ticket":
            target, note, reuse = _place(key, need, options, have)
            if not target:
                out.append(Outcome(f.entity, key, label, f.kind, "unsupported", key, None,
                                   allowed=("skip",), note=note))  # fmt: skip
                continue
            if not reuse and room[f.entity] <= 0:
                out.append(Outcome(
                    f.entity, key, label, f.kind, "over_limit", target, kind, options, ("skip",),
                    f"The workspace has {LIMITS[f.entity]} {f.entity} fields already: no room.",
                ))  # fmt: skip
                continue
            if not reuse:
                room[f.entity] -= 1
        out.append(Outcome(f.entity, key, label, f.kind, status, target, kind,
                           options if kind == "select" else (), allowed, note, reuse))  # fmt: skip
    return out


def _place(
    key: str, kind: str, options: Sequence[str], have: Mapping[str, Existing]
) -> tuple[str, str, bool]:
    """(target key, note, reuse). An empty key: neither the key nor `<key>_src` is free."""
    for n, candidate in enumerate((key, alt_key(key))):
        found = have.get(candidate)
        if found is None:
            note = "" if n == 0 else f"A field '{key}' of another kind exists: a new key is used."
            return candidate, note, False
        if found.kind == kind:
            note = "" if n == 0 else f"A field '{key}' has another kind: '{candidate}' is used."
            missing = [o for o in options if o not in found.options]
            if missing:
                note = (note + " " if note else "") + (
                    f"The existing field lacks {len(missing)} of the source's options: those "
                    "values are rejected and counted, the field isn't changed."
                )
            return candidate, note, True
    return "", f"Fields '{key}' and '{alt_key(key)}' exist with other kinds: only skip.", False


class PlanError(ValueError):
    """The message is shown to the Admin."""


def decide(outcomes: Sequence[Outcome], choices: Mapping[str, str]) -> dict[str, Decision]:
    """The decisions for a run, by `ref`. Raises PlanError naming every field still open or
    answered with a choice it doesn't allow. `builtin` fields get no decision."""
    out: dict[str, Decision] = {}
    open_: list[str] = []
    wrong: list[str] = []
    for o in outcomes:
        if o.status == "builtin":
            continue
        choice = choices.get(o.ref)
        if choice is None:
            if o.status == "exact":
                choice = "keep"
            else:
                open_.append(f"{o.label} ({o.ref})")
                continue
        if choice not in o.allowed:
            wrong.append(f"{o.label} ({o.ref}): one of {', '.join(o.allowed)}")
            continue
        out[o.ref] = _decision(o, choice)
    if open_ or wrong:
        parts = []
        if open_:
            parts.append("Decide what happens to these fields: " + ", ".join(open_[:10]))
        if wrong:
            parts.append("Not allowed: " + "; ".join(wrong[:10]))
        raise PlanError(". ".join(parts) + ".")
    return out


def _decision(o: Outcome, choice: str) -> Decision:
    found = _decision_of(o, choice)
    if o.entity == "ticket":  # ticket values stay text, cut and counted as before
        return replace(found, text_max=10**9)
    return found


def _decision_of(o: Outcome, choice: str) -> Decision:
    if choice == "skip":
        return Decision("skip", o.target_key, "text")
    if choice == "tags":
        return Decision("tags", o.target_key, "text")
    create = o.entity != "ticket" and not o.reuse
    if choice == "keep":
        assert o.target_kind is not None
        return Decision("store", o.target_key, o.target_kind, o.options, create, o.label)
    if choice == "select":  # a ticket checkbox as a Yes/No select
        return Decision("store", o.target_key, "select", YES_NO, create, o.label, yes_no=True)
    return Decision("store", o.target_key, "text", (), create, o.label)  # text


_TRUE = {"true", "1", "yes", "y", "on"}
_FALSE = {"false", "0", "no", "n", "off"}
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def convert(d: Decision, value: object) -> object:
    """One value as the decided field holds it. Raises Rejected."""
    if d.kind == "text":
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            text = ", ".join(str(v) for v in value if v is not None and str(v) != "")
        else:
            text = str(value).strip()
        if len(text) > d.text_max:
            raise Rejected(f"{d.target_key}: longer than {d.text_max} characters")
        return text
    if d.kind == "number":
        if isinstance(value, bool):
            raise Rejected(f"{d.target_key}: not a number")
        if isinstance(value, (int, float)):
            return value
        text = str(value).strip()
        if not _NUMBER.match(text):
            raise Rejected(f"{d.target_key}: not a number")
        return float(text) if "." in text else int(text)
    if d.kind == "checkbox":
        found = _bool(value)
        if found is None:
            raise Rejected(f"{d.target_key}: not true or false")
        return found
    if d.kind == "date":
        found_date = _date(value)
        if found_date is None:
            raise Rejected(f"{d.target_key}: not a date")
        return found_date
    if d.kind == "select":
        if d.yes_no:
            found = _bool(value)
            if found is None:
                raise Rejected(f"{d.target_key}: not true or false")
            return "Yes" if found else "No"
        text = str(value).strip()
        if text not in d.options:
            raise Rejected(f"{d.target_key}: not one of the field's options")
        return text
    raise Rejected(f"{d.target_key}: unknown kind")


def _bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    return True if text in _TRUE else False if text in _FALSE else None


def _date(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def tags_of(value: object) -> list[str]:
    """A multi-select's values as tag words (tickets only)."""
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    out: list[str] = []
    for item in items:
        tag = re.sub(r"[^a-z0-9_-]+", "_", str(item).strip().lower()).strip("_-")[:40]
        if tag and tag[0].isalnum() and tag not in out:
            out.append(tag)
    return out


def infer(entity: str, samples: Iterable[Mapping[str, Any]], limit: int = 50) -> list[SourceField]:
    """Definitions guessed from values when a source sends none (a Zendesk export's users and
    organizations): a key whose values are all booleans is a checkbox, all numbers a number,
    anything else text. At most `limit` keys."""
    kinds: dict[str, set[str]] = {}
    for sample in samples:
        for key, value in sample.items():
            if value is None or value == "":
                kinds.setdefault(str(key), set())
                continue
            kind = ("checkbox" if isinstance(value, bool) else
                    "number" if isinstance(value, (int, float)) else "text")  # fmt: skip
            kinds.setdefault(str(key), set()).add(kind)
            if len(kinds) > limit:
                break
    out: list[SourceField] = []
    for key, found in list(kinds.items())[:limit]:
        kind = found.pop() if len(found) == 1 else "text"
        out.append(SourceField(entity, key, key, key.replace("_", " ").strip() or key, kind))
    return out


@dataclass
class Rejections:
    """Values a run couldn't store for one record: kept as text for the import note."""

    items: list[tuple[str, str]] = field(default_factory=list)

    def add(self, key: str, value: object) -> None:
        self.items.append((key, str(value)[:200]))

    def note(self, what: str) -> str:
        lines = "; ".join(f"{k}: {v}" for k, v in self.items)
        return f"Imported {what} values CeDesk couldn't store: {lines}"[:4900]
