"""The "ask or tell" box (AI-native plan Feature 6). Pure.

Cevanos only turns the sentence into an **intent**; it never gets ticket or customer data
(rule 1). The intent is checked here before CeDesk does anything with it, and CeDesk then
runs it with the person's own rights and team scope (rule 2):

- `search`: a ticket filter (`Filter`): status, priority, team, assignee (a member, `me`
  or `none`), tag, VIP, waiting on us, older than some hours.
- `question`: a report definition, as the report builder takes it (domain/report_defs.py).
- `change`: a filter and one change (`Change`): assign, team, priority, add or remove a
  tag, status pending or resolved. Always a proposal first; at most 200 tickets; the same
  person confirms it (rule 3), and each changed ticket gets an action with Undo (rule 4).
- Anything else (`unclear`, `refused`): CeDesk says it can't, and does nothing. Ids must be
  ones CeDesk offered in `names`; an unknown key, kind or value refuses the whole answer.

`numbers_in` / `invented`: a phrased answer may only use numbers CeDesk worked out (or that
were in the question); otherwise CeDesk's own plain sentence is shown (rule 5).
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain import report_defs as defs
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.tickets import TAG, Priority, Status

TEXT_MAX = 500
CHANGE_MAX = 200
SHOWN = 50
PER_MINUTE = 30
PROPOSAL_TTL = timedelta(minutes=30)
KEEP_DAYS = 30
OLDER_MAX_HOURS = 24 * 365

TYPES = ("search", "question", "change")
FILTER_KEYS = (
    "status", "priority", "team_id", "assignee", "tag", "vip", "waiting", "older_than_hours",
)  # fmt: skip
CHANGE_KEYS = ("assignee_id", "team_id", "priority", "add_tag", "remove_tag", "status")
CHANGE_STATUSES = ("pending", "resolved")

SCHEMA: dict[str, Any] = {
    "types": {
        "search": "{type, filter}",
        "question": "{type, report: {metric, group_by, filters, range}}",
        "change": "{type, filter, change}",
        "unclear": "{type, reason}: the sentence asks for something else",
    },
    "filter": {
        "status": [s.value for s in Status], "priority": [p.value for p in Priority],
        "team_id": "a team id from names", "assignee": "a member id from names, me or none",
        "tag": "a tag", "vip": "true or false", "waiting": "true: the customer wrote last",
        "older_than_hours": f"1 to {OLDER_MAX_HOURS}",
    },
    "change": {
        "assignee_id": "a member id from names, or null to unassign",
        "team_id": "a team id from names", "priority": [p.value for p in Priority],
        "add_tag": "a tag", "remove_tag": "a tag", "status": list(CHANGE_STATUSES),
        "rule": "exactly one key",
    },
    "report": {
        "metric": list(defs.METRICS), "group_by": list(defs.GROUP_BYS),
        "filters": list(defs.FILTER_KEYS), "range": list(defs.PRESET_RANGES),
    },
}  # fmt: skip

CANT = (
    "I can search tickets, answer questions from your reports, or change tickets "
    "(assign, team, priority, tag, status). I can't do that."
)


class BadIntent(ValueError):
    """The AI's answer can't be used: nothing is done with it."""


@dataclass(frozen=True)
class Names:
    teams: frozenset[str]
    members: frozenset[str]


@dataclass(frozen=True)
class Filter:
    status: Status | None = None
    priority: Priority | None = None
    team_id: UUID | None = None
    assignee: str | None = None  # a member id, "me" or "none"
    tag: str | None = None
    vip: bool | None = None
    waiting: bool | None = None
    older_than_hours: int | None = None

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in FILTER_KEYS:
            value = getattr(self, key)
            if value is not None:
                out[key] = str(value) if isinstance(value, UUID | Status | Priority) else value
        return out

    def list_filter(self) -> dict[str, Any] | None:
        """The same filter as `GET /tickets` query parameters, when the list can show it
        (None: it uses something the list has no filter for)."""
        if self.tag is not None or self.vip is not None or self.older_than_hours is not None:
            return None
        if self.assignee not in (None, "me", "none"):
            return None
        out: dict[str, Any] = {}
        if self.status is not None:
            out["status"] = self.status.value
        if self.priority is not None:
            out["priority"] = self.priority.value
        if self.team_id is not None:
            out["team_id"] = str(self.team_id)
        if self.assignee is not None:
            out["scope"] = "mine" if self.assignee == "me" else "unassigned"
        if self.waiting is not None:
            out["waiting"] = self.waiting
        return out


@dataclass(frozen=True)
class Change:
    kind: Kind
    key: str  # one of CHANGE_KEYS
    value: Any  # JSON form
    keys: frozenset[str]  # what the action log keeps before and after

    def stored(self) -> dict[str, Any]:
        return {self.key: self.value}

    def ticket_changes(self) -> dict[str, Any]:
        """For tickets.change_ticket, JSON form (ids as text)."""
        if self.key == "add_tag":
            return {"add_tags": [self.value]}
        if self.key == "remove_tag":
            return {"remove_tags": [self.value]}
        return {self.key: self.value}


@dataclass(frozen=True)
class Intent:
    type: str  # search, question, change, unclear or refused
    filter: Filter | None = None
    report: defs.Definition | None = None
    change: Change | None = None
    reason: str | None = None

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.filter is not None:
            out["filter"] = self.filter.stored()
        if self.report is not None:
            out["report"] = self.report.stored()
        if self.change is not None:
            out["change"] = {"kind": self.change.kind.value, **self.change.stored()}
        if self.reason is not None:
            out["reason"] = self.reason
        return out


def check_text(text: str) -> str:
    sentence = " ".join(text.split())
    if not 1 <= len(sentence) <= TEXT_MAX:
        raise BadIntent(f"Type 1-{TEXT_MAX} characters.")
    return sentence


def _mapping(raw: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise BadIntent(f"`{what}` is not an object.")
    return raw


def _id(value: Any, allowed: frozenset[str], what: str) -> UUID:
    if not isinstance(value, str) or value not in allowed:
        raise BadIntent(f"`{what}` is not one CeDesk offered.")
    return UUID(value)


def _tag(value: Any) -> str:
    if not isinstance(value, str) or not TAG.match(value.strip().lower()):
        raise BadIntent("`tag` is not a tag.")
    return value.strip().lower()


def _bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise BadIntent(f"`{what}` is true or false.")
    return value


def _one_of[E: (Status, Priority)](kind: type[E], value: Any, what: str) -> E:
    try:
        return kind(value)
    except ValueError:
        raise BadIntent(f"`{what}` is not one of {', '.join(m.value for m in kind)}.") from None


def parse_filter(raw: Any, names: Names) -> Filter:
    found = _mapping(raw if raw is not None else {}, "filter")
    unknown = set(found) - set(FILTER_KEYS)
    if unknown:
        raise BadIntent(f"Can't filter on {', '.join(sorted(unknown))}.")
    args: dict[str, Any] = {}
    for key, value in found.items():
        if value is None:
            continue
        if key == "status":
            args[key] = _one_of(Status, value, key)
        elif key == "priority":
            args[key] = _one_of(Priority, value, key)
        elif key == "team_id":
            args[key] = _id(value, names.teams, key)
        elif key == "assignee":
            args[key] = value if value in ("me", "none") else str(_id(value, names.members, key))
        elif key == "tag":
            args[key] = _tag(value)
        elif key in ("vip", "waiting"):
            args[key] = _bool(value, key)
        else:
            if isinstance(value, bool) or not isinstance(value, int):
                raise BadIntent("`older_than_hours` is a whole number.")
            if not 1 <= value <= OLDER_MAX_HOURS:
                raise BadIntent(f"`older_than_hours`: 1 to {OLDER_MAX_HOURS}.")
            args[key] = value
    return Filter(**args)


_KINDS = {
    "assignee_id": Kind.assign, "team_id": Kind.route, "priority": Kind.priority,
    "add_tag": Kind.tag, "remove_tag": Kind.tag,
}  # fmt: skip
_LOG_KEYS = {
    Kind.assign: frozenset({"assignee_id"}), Kind.route: frozenset({"team_id", "assignee_id"}),
    Kind.priority: frozenset({"priority"}), Kind.tag: frozenset({"tags"}),
    Kind.pending: frozenset({"status"}), Kind.close: frozenset({"status"}),
}  # fmt: skip


def parse_change(raw: Any, names: Names) -> Change:
    found = _mapping(raw, "change")
    if len(found) != 1:
        raise BadIntent("A change is exactly one of " + ", ".join(CHANGE_KEYS) + ".")
    key, value = next(iter(found.items()))
    if key not in CHANGE_KEYS:
        raise BadIntent(f"Can't change {key}.")
    if key == "assignee_id":
        value = None if value is None else str(_id(value, names.members, key))
    elif key == "team_id":
        value = str(_id(value, names.teams, key))
    elif key == "priority":
        value = _one_of(Priority, value, key).value
    elif key in ("add_tag", "remove_tag"):
        value = _tag(value)
    else:
        if value not in CHANGE_STATUSES:
            raise BadIntent("`status`: pending or resolved.")
    kind = (Kind.pending if value == "pending" else Kind.close) if key == "status" else _KINDS[key]
    return Change(kind, key, value, _LOG_KEYS[kind])


def parse_intent(raw: Mapping[str, Any], names: Names) -> Intent:
    """Cevanos's answer as an intent CeDesk may run; never raises: what can't be used is
    `refused` (asks for something the box doesn't do) or `unclear`."""
    kind = raw.get("type")
    if kind == "unclear":
        return Intent("unclear", reason=CANT)
    if kind not in TYPES:
        return Intent("refused", reason=CANT)
    try:
        if kind == "search":
            return Intent("search", filter=parse_filter(raw.get("filter"), names))
        if kind == "question":
            try:
                report = defs.parse(_mapping(raw.get("report"), "report"))
            except defs.DefinitionError as exc:
                raise BadIntent(str(exc)) from None
            return Intent("question", report=report)
        return Intent(
            "change", filter=parse_filter(raw.get("filter"), names),
            change=parse_change(raw.get("change"), names),
        )  # fmt: skip
    except BadIntent as exc:
        return Intent("unclear", reason=f"CeDesk couldn't use the AI's answer: {exc}")


# Phrasing a report's numbers (rule 5)

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def _forms(value: float | int) -> set[str]:
    if isinstance(value, float) and not value.is_integer():
        return {f"{value:.1f}", f"{value:.2f}".rstrip("0").rstrip("."), str(round(value)),
                f"{value:.0f}"}  # fmt: skip
    return {str(int(value))}


def numbers_in(values: Iterable[float | int | None], *texts: str) -> set[str]:
    """Every number the sentence may use: the report's values and counts, and those in the
    question and the range."""
    allowed: set[str] = set()
    for value in values:
        if value is not None:
            allowed |= _forms(value)
    for text in texts:
        allowed |= {n.replace(",", ".") for n in _NUMBER.findall(text)}
    return allowed


def invented(sentence: str, allowed: set[str]) -> bool:
    """True when the sentence has a number CeDesk didn't work out."""
    return any(n.replace(",", ".") not in allowed for n in _NUMBER.findall(sentence))


def plain_answer(label: str, unit: str, total: float | int | None, period: str) -> str:
    """CeDesk's own sentence, when the AI's can't be shown."""
    if total is None:
        return f"{label}: no data {period}."
    shown = f"{total:.1f}" if isinstance(total, float) and not total.is_integer() else total
    units = {"minutes": " minutes", "percent": "%", "score": ""}.get(unit, "")
    return f"{label}: {shown}{units} {period}."
