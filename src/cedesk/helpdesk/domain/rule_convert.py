"""Zendesk triggers, automations and SLA policies -> CeDesk rule drafts (whitespace item 05).
No database, no HTTP.

A trigger becomes a draft only when EVERY condition and action maps exactly; otherwise it is
`Refused` with every reason found (never half a rule). An automation becomes a `time_passed`
draft only when its one timer is "hours since created" (is / greater than, calendar hours)
and every other condition and action maps; it always carries review notes (Zendesk checks
hourly; CeDesk counts only moments after the draft is switched on). Any other automation,
and every SLA policy (saved live only), is described for the report (`ReportOnly`).
An action holding a credential (webhook auth, token in a URL) is never copied. The result
types live in `rule_model` (Phase 7) and are re-exported here.

Field names are Zendesk's REST names (conditions and actions reference): `update_type`
(Create | Change, no operator), `comment_is_public`, `subject_includes_word`, `via_id`,
`status`, `current_tags` (adds tags) vs `set_tags` (replaces them), `notification_user`
(a [recipient, subject, body] array), and so on.
"""

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.rule_model import Draft, Refused, ReportOnly, has_credential, redacted
from cedesk.helpdesk.domain.tickets import TAG, Status

NAME_MAX = engine.NAME_MAX

# Zendesk channel ids (via_id) that have a CeDesk channel. Anything else is not converted.
_CHANNELS = {
    "0": "web", "4": "email", "5": "api", "29": "chat", "33": "phone", "34": "phone",
    "35": "phone", "48": "web",
}  # fmt: skip
# Zendesk status -> CeDesk status. `hold` has no equivalent.
_STATUS = {
    "new": "open", "open": "open", "pending": "pending", "solved": "resolved",
    "closed": "resolved",
}  # fmt: skip
_PRIORITY = {"low": "low", "normal": "medium", "high": "high", "urgent": "urgent"}
_FIELD_OPS = {
    "is": "equals", "is_not": "not_equals", "present": "is_set", "not_present": "not_set",
    "includes": "contains",
}  # fmt: skip
_UNSUPPORTED = {
    "priority": "the ticket's priority",
    "type": "the ticket's type",
    "group_id": "the ticket's group",
    "assignee_id": "the assignee",
    "requester_id": "who the requester is",
    "requester_role": "the requester's role",
    "organization_id": "the requester's organization",
    "current_tags": "the ticket's tags",
    "recipient": "the receiving address",
    "ticket_form_id": "the ticket form",
    "brand_id": "the brand",
}  # fmt: skip
_PLACEHOLDERS = {
    "ticket.requester.first_name": "customer.first_name",
    "ticket.requester.name": "customer.name",
}  # fmt: skip
# These patterns read text from a file an Admin uploads. Each is linear: no two parts that
# can match the same characters stand next to each other (`*+` never gives anything back).
_BRACES = re.compile(r"\{\{([^{}]*+)\}\}")
_TAG_NAMES = (
    "a|abbr|b|blockquote|br|div|em|font|h[1-6]|hr|i|img|li|ol|p|pre|span|strong|"
    "table|tbody|td|th|thead|tr|u|ul"
)
_HTML = re.compile(rf"</?(?:{_TAG_NAMES})(?:\s[^<>]*+|/)?>", re.IGNORECASE)
_LINK_OPEN = re.compile(r"<a\b(?P<attrs>[^<>]*+)>", re.IGNORECASE)
_LINK_CLOSE = re.compile(r"</a\s*+>", re.IGNORECASE)
_HREF = re.compile(r"\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+))", re.IGNORECASE)
_IMG = re.compile(r"<img\b(?P<attrs>[^<>]*)/?>", re.IGNORECASE)
_ALT = re.compile(r"\balt\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+))", re.IGNORECASE)
_BREAK = re.compile(
    r"<br\s*+/?>|<hr(?:\s[^<>]*+|/)?>|</(?:p|div|li|tr|h[1-6]|ul|ol)\s*>",
    re.IGNORECASE,
)
_CELL = re.compile(r"</t[dh]\s*>", re.IGNORECASE)
_LI = re.compile(r"<li(?:\s[^<>]*+)?>", re.IGNORECASE)
_BLANKS = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")
_WORDS = re.compile(r'"([^"]+)"|(\S+)')
# An email action longer than this (HTML included) is refused before it is read: far more
# than any real one, whose text may be at most `rules.EMAIL_MAX`.
EMAIL_SOURCE_MAX = 100_000
_ALL_STATUSES = sorted(s.value for s in Status)


@dataclass(frozen=True)
class Targets:
    """What the converter looks names up in."""

    groups: Mapping[str, str]  # Zendesk group id -> group name
    teams: Mapping[str, UUID]  # lower-case CeDesk team name -> id
    types: Mapping[str, UUID]  # lower-case CeDesk ticket type name -> id
    contact_fields: frozenset[str]  # keys of the workspace's contact fields


__all__ = [
    "Cannot", "Draft", "Refused", "ReportOnly", "Targets", "convert_automation",
    "convert_trigger", "email_action",
]  # fmt: skip


class _Cannot(Exception):
    pass


Cannot = _Cannot  # for the other converters (rule_convert_freshdesk)


def email_action(subject: str, body: str, notes: list[str]) -> dict[str, Any]:
    """An email to the customer as a CeDesk `send_email` action (raises `Cannot`)."""
    return _email(["requester_id", subject, body], notes)


def _s(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value).strip()


# Triggers


def convert_trigger(raw: Mapping[str, Any], targets: Targets) -> Draft | Refused:
    source_id = _s(raw.get("id"))
    title = _s(raw.get("title") or raw.get("raw_title")) or f"Zendesk trigger {source_id}"
    active = raw.get("active") is not False
    reasons: list[str] = []
    notes: list[str] = []
    conds = raw.get("conditions")
    conds = conds if isinstance(conds, Mapping) else {}
    all_ = [c for c in conds.get("all") or [] if isinstance(c, Mapping)]
    any_ = [c for c in conds.get("any") or [] if isinstance(c, Mapping)]

    event, rest = _event(all_, reasons)
    if event == "customer_replied":
        notes.append("CeDesk runs this only while the ticket is Open or Pending (Zendesk also on "
                     "Solved tickets).")  # fmt: skip
    if any(c.get("field") in ("update_type", "comment_is_public") for c in any_):
        reasons.append("It tests the kind of update inside an 'any' list.")
    converted: list[dict[str, Any]] = []
    for c in rest:
        _try(lambda c=c: converted.append(_condition(c, targets, notes)), reasons)
    if any_:
        if rest:
            reasons.append("It uses both 'all' and 'any' conditions; Zendesk does not say how.")
        else:
            _try(lambda: converted.append(_any(any_, targets, notes)), reasons)
    if not converted and not reasons:
        converted.append({"kind": "status_in", "statuses": _ALL_STATUSES})
        notes.append("It has no condition, so the draft matches a ticket in any status.")

    actions: list[dict[str, Any]] = []
    for a in [x for x in raw.get("actions") or [] if isinstance(x, Mapping)]:
        _try(lambda a=a: actions.extend(_action(a, targets, notes)), reasons)
    if not actions and not reasons:
        reasons.append("It has no action.")
    if reasons or event is None:
        return Refused(source_id, title, active, reasons)
    try:
        engine.parse_rule(uuid4(), title[:NAME_MAX] or "x", event, converted, actions)
    except engine.RuleError as exc:
        return Refused(source_id, title, active, [str(exc)])
    return Draft(source_id, title, active, event, converted, actions, list(dict.fromkeys(notes)))


def _try(step: Any, reasons: list[str]) -> None:
    try:
        step()
    except _Cannot as exc:
        reasons.append(str(exc))


def _event(
    all_: Sequence[Mapping[str, Any]], reasons: list[str]
) -> tuple[str | None, list[Mapping[str, Any]]]:
    """The CeDesk event a trigger maps to, and the conditions left after it."""
    update = [c for c in all_ if c.get("field") == "update_type"]
    public = [c for c in all_ if c.get("field") == "comment_is_public"]
    requester = [
        c for c in all_
        if c.get("field") == "requester_id" and _s(c.get("value")) == "current_user"
        and _s(c.get("operator")) == "is"
    ]  # fmt: skip
    for tests, label in ((update, "update-type"), (public, "comment-visibility")):
        for test in tests:
            op = _s(test.get("operator"))
            if op not in ("", "is"):
                reasons.append(f"Its {label} test uses '{op}', which CeDesk can't match.")
                return None, [
                    c for c in all_ if c.get("field") not in ("update_type", "comment_is_public")
                ]
    kind = _s(update[0].get("value")) if len(update) == 1 else ""
    if kind == "Create":
        used = update
        event: str | None = "created"
    elif (
        kind == "Change" and len(public) == 1 and _s(public[0].get("value")) == "true" and requester
    ):
        used = [*update, *public, *requester[:1]]
        event = "customer_replied"
    else:
        reasons.append(
            "It fires on every update. CeDesk runs a rule when a ticket is created or when the "
            "requester replies, so only those triggers convert."
        )
        return None, [c for c in all_ if c.get("field") not in ("update_type", "comment_is_public")]
    return event, [c for c in all_ if not any(c is u for u in used)]


def _condition(c: Mapping[str, Any], targets: Targets, notes: list[str]) -> dict[str, Any]:
    name, op, value = _s(c.get("field")), _s(c.get("operator")), c.get("value")
    if name in ("subject_includes_word", "comment_includes_word"):
        if op != "includes":
            raise _Cannot(f"'{name} {op}' has no CeDesk equivalent (only 'includes').")
        matches = _WORDS.findall(_s(value))
        stray = any(not phrase and word.strip('"') != word for phrase, word in matches)
        words = [
            cleaned.lower() for phrase, word in matches if (cleaned := phrase or word.strip('"'))
        ]
        if not words:
            raise _Cannot(f"'{name}' has no words.")
        notes.append("CeDesk checks the words in the subject and the customer's messages together.")
        if any(phrase for phrase, _word in matches):
            notes.append("A quoted phrase is matched as written.")
        if stray:
            notes.append("A stray quote mark was ignored.")
        return {"kind": "text_contains_any", "words": list(dict.fromkeys(words))}
    if name == "via_id":
        channel = _CHANNELS.get(_s(value))
        if op != "is" or channel is None:
            raise _Cannot(f"Channel '{op} {_s(value)}' has no CeDesk channel.")
        return {"kind": "channel_in", "channels": [channel]}
    if name == "status":
        source_status = _s(value)
        status = _STATUS.get(source_status)
        if op != "is" or status is None:
            raise _Cannot(f"Status '{op} {_s(value)}' has no CeDesk equivalent.")
        _status_note(source_status, notes)
        return {"kind": "status_in", "statuses": [status]}
    if name.startswith("user.custom_fields."):
        key = name.split(".", 2)[2]
        mapped = _FIELD_OPS.get(op)
        if mapped is None or key not in targets.contact_fields:
            raise _Cannot(
                f"The requester field '{key}' can't be matched to a CeDesk contact field."
            )
        out: dict[str, Any] = {"kind": "contact_field", "key": key, "op": mapped}
        if mapped not in ("is_set", "not_set"):
            out["value"] = _s(value)
        return out
    what = _UNSUPPORTED.get(name)
    if what:
        raise _Cannot(f"CeDesk rules can't test {what}.")
    raise _Cannot(f"The condition '{name}' has no CeDesk equivalent.")


def _any(any_: Sequence[Mapping[str, Any]], targets: Targets, notes: list[str]) -> dict[str, Any]:
    """An 'any' list becomes ONE condition (CeDesk's OR sits inside a condition), so every
    entry must test the same thing."""
    fields = {_s(c.get("field")) for c in any_}
    parts = [_condition(c, targets, notes) for c in any_]
    kinds = {p["kind"] for p in parts}
    if len(fields) != 1 or len(kinds) != 1:
        raise _Cannot("Its 'any' list mixes different conditions, which CeDesk can't combine.")
    kind = kinds.pop()
    keys = {"text_contains_any": "words", "channel_in": "channels", "status_in": "statuses"}
    if kind not in keys:
        raise _Cannot("Its 'any' list can't be turned into one CeDesk condition.")
    merged = list(dict.fromkeys(v for p in parts for v in p[keys[kind]]))
    return {"kind": kind, keys[kind]: merged}


def _action(a: Mapping[str, Any], targets: Targets, notes: list[str]) -> list[dict[str, Any]]:
    name, value = _s(a.get("field")), a.get("value")
    if has_credential(a):
        raise _Cannot(f"The action '{name}' contains a credential, which is never copied.")
    if name == "status":
        source_status = _s(value)
        status = _STATUS.get(source_status)
        if status is None:
            raise _Cannot(f"Setting the status to '{_s(value)}' has no CeDesk equivalent.")
        _status_note(source_status, notes)
        return [{"kind": "set_status", "status": status}]
    if name == "priority":
        priority = _PRIORITY.get(_s(value))
        if priority is None:
            raise _Cannot(f"Setting the priority to '{_s(value)}' has no CeDesk equivalent.")
        return [{"kind": "set_priority", "priority": priority, "keep_urgent": False}]
    if name == "current_tags":
        tags = _s(value).lower().split()
        if not tags:
            raise _Cannot("It adds no tags.")
        for tag in tags:
            if not TAG.match(tag):
                raise _Cannot(f"The tag '{tag}' isn't a valid CeDesk tag.")
        return [{"kind": "add_tag", "tag": t} for t in dict.fromkeys(tags)]
    if name in ("set_tags", "remove_tags"):
        raise _Cannot(f"'{name}' replaces or removes tags; CeDesk rules can only add them.")
    if name == "group_id":
        group = targets.groups.get(_s(value))
        team = targets.teams.get(group.lower()) if group else None
        if team is None:
            raise _Cannot(f"No CeDesk team is named like the Zendesk group '{group or _s(value)}'.")
        return [{"kind": "set_team", "team_id": str(team)}]
    if name == "type":
        found = targets.types.get(_s(value).lower())
        if found is None:
            raise _Cannot(f"No CeDesk ticket type is named '{_s(value)}'.")
        return [{"kind": "set_type", "type_id": str(found), "only_if_empty": False}]
    if name == "notification_user":
        return [_email(value, notes)]
    raise _Cannot(f"The action '{name}' has no CeDesk equivalent.")


def _email(value: Any, notes: list[str]) -> dict[str, Any]:
    if not isinstance(value, Sequence) or isinstance(value, str) or len(value) != 3:
        raise _Cannot("An email action isn't in the expected [recipient, subject, body] shape.")
    recipient, _subject, body = (_s(v) for v in value)
    if recipient != "requester_id":
        raise _Cannot("It emails someone other than the requester.")
    if len(body) > EMAIL_SOURCE_MAX:
        raise _Cannot(f"The email is longer than {EMAIL_SOURCE_MAX:,} characters.")
    if "{%" in body:
        raise _Cannot("The email uses template logic ({% %}) that CeDesk doesn't support.")
    unknown = sorted({p.strip() for p in _BRACES.findall(body)} - _PLACEHOLDERS.keys())
    if unknown:
        raise _Cannot(
            "The email uses placeholders CeDesk doesn't have: " + ", ".join(unknown) + "."
        )
    text = _BRACES.sub(lambda m: "{{" + _PLACEHOLDERS[m.group(1).strip()] + "}}", body)
    if _HTML.search(text):
        text, had_link = _links(text)
        text = _IMG.sub(lambda match: _plain_image(match, notes), text)
        text = _LI.sub("\n- ", text)
        text = _CELL.sub("\t", text)
        text = _BREAK.sub("\n", text)
        text = html.unescape(_HTML.sub("", text))
        text = _BLANKS.sub("\n\n", text).strip()
        if had_link:
            notes.append(
                "The email's HTML formatting was removed; links are written as text (address)."
            )
        else:
            notes.append("The email's HTML formatting was removed.")
    else:
        text = html.unescape(text)
    notes.append("The email's subject is not kept (CeDesk replies keep the ticket's subject).")
    return {"kind": "send_email", "body": text}


def _links(text: str) -> tuple[str, bool]:
    """Each `<a ...>text</a>` as `_plain_link` writes it, and whether there was one. A link
    with no end is left as it is, and so is every one after it (none of them has an end)."""
    out: list[str] = []
    at = 0
    while (start := _LINK_OPEN.search(text, at)) is not None:
        end = _LINK_CLOSE.search(text, start.end())
        if end is None:
            break
        out += [text[at : start.start()],
                _plain_link(start.group("attrs"), text[start.end() : end.start()])]  # fmt: skip
        at = end.end()
    return "".join([*out, text[at:]]), at > 0


def _plain_image(match: re.Match[str], notes: list[str]) -> str:
    found = _ALT.search(match.group("attrs"))
    alt = next((value for value in found.groups() if value is not None), "") if found else ""
    if alt:
        return alt
    notes.append("An image was removed.")
    return ""


def _plain_link(attrs: str, text: str) -> str:
    found = _HREF.search(attrs)
    if found is None:
        return text
    url = next(value for value in found.groups() if value is not None)
    label = _HTML.sub("", text).strip()
    if html.unescape(label) == html.unescape(url):
        return label
    return f"{label} ({url})" if label else url


def _status_note(status: str, notes: list[str]) -> None:
    if status == "closed":
        notes.append("Zendesk 'closed' is treated as resolved.")
    elif status == "new":
        notes.append("Zendesk 'new' is treated as open.")


# Names


def fit_name(title: str, taken: set[str]) -> str:
    """A rule name of at most 80 characters that no name in `taken` (lower-case) has;
    `taken` gets the result."""
    base = (title.strip() or "Zendesk trigger")[:NAME_MAX].rstrip()
    name, n = base, 1
    while name.lower() in taken:
        n += 1
        suffix = f" ({n})"
        name = base[: NAME_MAX - len(suffix)].rstrip() + suffix
    taken.add(name.lower())
    return name


# Automations and SLA policies: described, not converted

_TIME = {
    "NEW": "created",
    "OPEN": "opened",
    "PENDING": "set to pending",
    "SOLVED": "solved",
    "assigned_at": "assigned",
    "updated_at": "updated",
    "requester_updated_at": "updated by the requester",
    "assignee_updated_at": "updated by the assignee",
    "due_date": "past its due date",
    "until_due_date": "before its due date",
}
_COMPARE = {
    "is": "exactly", "greater_than": "more than", "less_than": "less than",
    "is_business_hours": "exactly (business hours)",
    "greater_than_business_hours": "more than (business hours)",
    "less_than_business_hours": "less than (business hours)",
}  # fmt: skip


def _line(c: Mapping[str, Any]) -> str:
    name, op, value = _s(c.get("field")), _s(c.get("operator")), _s(c.get("value"))
    if name in _TIME:
        return f"{_COMPARE.get(op, op)} {value} hours since the ticket was {_TIME[name]}"
    return f"{name} {op} {value}".strip()[:160]


def summarize_automation(raw: Mapping[str, Any]) -> ReportOnly:
    raw_conditions = raw.get("conditions")
    conds: Mapping[str, Any] = raw_conditions if isinstance(raw_conditions, Mapping) else {}
    lines = [
        "when " + _line(c) for c in conds.get("all") or [] if isinstance(c, Mapping)
    ] + [
        "or " + _line(c) for c in conds.get("any") or [] if isinstance(c, Mapping)
    ] + [
        f"then {_s(a.get('field'))}: {_s(redacted(a).get('value'))}"[:160]
        for a in raw.get("actions") or [] if isinstance(a, Mapping)
    ]  # fmt: skip
    return ReportOnly(
        "automation", _s(raw.get("id")), _s(raw.get("title")), raw.get("active") is not False,
        lines, "Zendesk runs this every hour. Rebuild it with a Workflow wait step.",
    )  # fmt: skip


# Automations: a time_passed draft where the timer maps exactly

HOURS_MAX = engine.MAX_MINUTES // 60
_EXACT_TIMER = "NEW"  # Zendesk "Hours since created"
_TIMER_OPS = ("is", "greater_than")


def convert_automation(raw: Mapping[str, Any], targets: Targets) -> Draft | ReportOnly:
    """A Zendesk automation as a disabled `time_passed` draft counting from the ticket's
    creation, or (anything else) the plain-words report with every reason it isn't one."""
    report = summarize_automation(raw)
    reasons: list[str] = []
    notes: list[str] = []
    conds = raw.get("conditions")
    conds = conds if isinstance(conds, Mapping) else {}
    all_ = [c for c in conds.get("all") or [] if isinstance(c, Mapping)]
    if any(isinstance(c, Mapping) for c in conds.get("any") or []):
        reasons.append("It uses 'any' conditions together with a timer.")
    timers = [c for c in all_ if _s(c.get("field")) in _TIME]
    minutes = _automation_timer(timers, reasons)
    converted: list[dict[str, Any]] = []
    for c in all_:
        if not any(c is t for t in timers):
            _try(lambda c=c: converted.append(_condition(c, targets, notes)), reasons)
    actions: list[dict[str, Any]] = []
    for a in [x for x in raw.get("actions") or [] if isinstance(x, Mapping)]:
        _try(lambda a=a: actions.extend(_action(a, targets, notes)), reasons)
    if not actions and not reasons:
        reasons.append("It has no action.")
    if not converted and not reasons:
        converted.append({"kind": "status_in", "statuses": _ALL_STATUSES})
        notes.append("It has no condition besides the timer, so the draft matches a ticket in "
                     "any status.")  # fmt: skip
    timer = {"since": "created", "minutes": minutes, "unit": "hours"} if minutes else None
    if not reasons and timer is not None:
        try:
            engine.parse_rule(
                uuid4(), report.title[:NAME_MAX] or "x", "time_passed", converted, actions, timer
            )
        except engine.RuleError as exc:
            reasons.append(str(exc))
    if reasons or timer is None:
        lines = [*report.lines, *(f"not converted: {r}" for r in dict.fromkeys(reasons))]
        return ReportOnly(report.kind, report.source_id, report.title, report.active, lines,
                          report.hint)  # fmt: skip
    notes += [
        "Zendesk checks automations once an hour; CeDesk runs the draft once per ticket, as "
        "soon as the time has passed.",
        "CeDesk counts only tickets created after the draft is switched on; Zendesk also "
        "acted on older tickets.",
    ]
    title = report.title or f"Zendesk automation {report.source_id}"
    return Draft(report.source_id, title, report.active, "time_passed", converted, actions,
                 list(dict.fromkeys(notes)), timer)  # fmt: skip


def _automation_timer(timers: Sequence[Mapping[str, Any]], reasons: list[str]) -> int | None:
    """Minutes of the one exact timer, or None with the reason."""
    if len(timers) != 1:
        reasons.append("It needs exactly one 'hours since' condition to become a timer.")
        return None
    name, op, value = (_s(timers[0].get(k)) for k in ("field", "operator", "value"))
    if name != _EXACT_TIMER:
        reasons.append(f"CeDesk can't count from when the ticket was {_TIME[name]}.")
        return None
    if op not in _TIMER_OPS:
        reasons.append(f"The timer uses '{op}'; only calendar hours 'is' or 'more than' map.")
        return None
    if not value.isdigit() or not 1 <= int(value) <= HOURS_MAX:
        reasons.append(f"The timer's hours '{value}' are not a whole number from 1 to "
                       f"{HOURS_MAX}.")  # fmt: skip
        return None
    return int(value) * 60


_SLA_USED = {"first_reply_time": "first reply", "total_resolution_time": "resolve"}


def summarize_sla(raw: Mapping[str, Any]) -> ReportOnly:
    raw_filter = raw.get("filter")
    flt: Mapping[str, Any] = raw_filter if isinstance(raw_filter, Mapping) else {}
    lines = [
        "applies when " + _line(c)
        for key in ("all", "any")
        for c in flt.get(key) or [] if isinstance(c, Mapping)
    ]  # fmt: skip
    for m in raw.get("policy_metrics") or []:
        if not isinstance(m, Mapping):
            continue
        minutes = m.get("target")
        if minutes is None and m.get("target_in_seconds") is not None:
            minutes = int(m["target_in_seconds"]) // 60
        metric = _s(m.get("metric"))
        hours = " (business hours)" if m.get("business_hours") else ""
        use = _SLA_USED.get(metric)
        tail = f" -> CeDesk {use} target" if use else " -> no CeDesk equivalent"
        lines.append(f"{metric} for {_s(m.get('priority'))}: {minutes} minutes{hours}{tail}")
    return ReportOnly(
        "sla_policy", _s(raw.get("id")), _s(raw.get("title")), True, lines,
        "Enter the first reply and resolve targets on the SLA page (use ?preview=true).",
    )  # fmt: skip
