"""Freshdesk automation rules -> CeDesk rule drafts (import plan Phase 7). No database, no
HTTP.

Freshdesk returns its rules per automation type (`GET /api/v2/automations/{type}/rules`):
1 ticket creation, 3 hourly (time based), 4 ticket updates. A rule has `name`, `active`,
`conditions` (condition sets: `name`, `match_type` all|any, `properties`: resource_type,
field_name, operator, value), `operator` (how the sets combine), `actions` (`field_name`,
`value`, email fields) and, for type 4, `performer` and `events`.

Like the Zendesk converter, a rule becomes a DISABLED draft only when every part maps
exactly; otherwise it is `Refused` with every reason. Nothing is guessed:
- type 1 -> event `created`;
- type 3 -> `time_passed` from the ticket's creation, only for one "hours since created"
  condition (always with review notes);
- type 4 -> `customer_replied` only for "Reply is sent" by the requester (review notes);
  every other update event is refused.
The field and operator names follow Freshdesk's API documentation; they were not checked
against a live account (Cannot verify live). An unknown name is refused, never mapped.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal
from uuid import uuid4

from cedesk.helpdesk.domain import rule_convert
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.rule_convert import Cannot, Targets
from cedesk.helpdesk.domain.rule_model import Draft, Refused, has_credential
from cedesk.helpdesk.domain.tickets import TAG

RuleType = Literal["ticket_creation", "hourly", "ticket_update"]
TYPE_IDS: Mapping[RuleType, int] = {"ticket_creation": 1, "hourly": 3, "ticket_update": 4}
TYPE_TEXT: Mapping[RuleType, str] = {
    "ticket_creation": "ticket creation rule",
    "hourly": "hourly rule",
    "ticket_update": "ticket update rule",
}

_STATUS = {"2": "open", "3": "pending", "4": "resolved", "5": "resolved"}
_PRIORITY = {"1": "low", "2": "medium", "3": "high", "4": "urgent"}
_CHANNEL = {"1": "email", "2": "web", "3": "phone", "7": "chat"}
_TEXT = ("subject", "description", "subject_or_description")
_TEXT_OPS = ("contains", "contains_any_of", "is", "in")
_IN_OPS = ("is", "in", "is_any_of")
_FIELD_OPS = {"is": "equals", "is_not": "not_equals", "contains": "contains"}
_TIMER = "hours_since_created"
_TIMER_OPS = ("greater_than", "is")
_REQUESTER = 2  # performer type: the requester


def _s(value: Any) -> str:
    return rule_convert._s(value)


def _values(value: Any) -> list[str]:
    if isinstance(value, list | tuple):
        return [_s(v) for v in value if _s(v)]
    return [_s(value)] if _s(value) else []


def convert(kind: RuleType, raw: Mapping[str, Any], targets: Targets) -> Draft | Refused:
    source_id = _s(raw.get("id"))
    title = _s(raw.get("name")) or f"Freshdesk {TYPE_TEXT[kind]} {source_id}"
    active = raw.get("active") is not False
    reasons: list[str] = []
    notes: list[str] = []
    props = _properties(raw, reasons)
    timer: dict[str, Any] | None = None
    if kind == "ticket_creation":
        event = "created"
    elif kind == "hourly":
        event = "time_passed"
        found = [p for p in props if _s(p.get("field_name")) == _TIMER]
        sets = _sets(raw)
        if found and len(props) > 1 and any(_s(x.get("match_type")) == "any" for x in sets):
            # "older than N hours OR ..." can't be a timer that ANDs its conditions.
            reasons.append("Its timer sits in a match-any set with other conditions; a CeDesk "
                           "timer requires all of them.")  # fmt: skip
        props = [p for p in props if not any(p is f for f in found)]
        timer = _timer(found, reasons)
        notes += [
            "Freshdesk checks hourly rules once an hour; CeDesk runs the draft once per "
            "ticket, as soon as the time has passed.",
            "CeDesk counts only tickets created after the draft is switched on; Freshdesk "
            "also acted on older tickets.",
        ]
    else:
        event = "customer_replied"
        _update_event(raw, reasons, notes)

    converted: list[dict[str, Any]] = []
    sets = _sets(raw)
    if len(sets) == 1 and _s(sets[0].get("match_type")) == "any" and len(props) > 1:
        _try(lambda: converted.append(_any(props, targets, notes)), reasons)
    else:
        for p in props:
            _try(lambda p=p: converted.append(_condition(p, targets, notes)), reasons)
    if not converted and not reasons:
        converted.append({"kind": "status_in", "statuses": ["open", "pending", "resolved"]})
        notes.append("It has no condition, so the draft matches a ticket in any status.")

    actions: list[dict[str, Any]] = []
    for a in [x for x in raw.get("actions") or [] if isinstance(x, Mapping)]:
        _try(lambda a=a: actions.extend(_action(a, targets, notes)), reasons)
    if not actions and not reasons:
        reasons.append("It has no action.")
    if reasons:
        return Refused(source_id, title, active, list(dict.fromkeys(reasons)))
    try:
        engine.parse_rule(uuid4(), title[: engine.NAME_MAX] or "x", event, converted, actions,
                          timer)  # fmt: skip
    except engine.RuleError as exc:
        return Refused(source_id, title, active, [str(exc)])
    return Draft(source_id, title, active, event, converted, actions,
                 list(dict.fromkeys(notes)), timer)  # fmt: skip


def _try(step: Any, reasons: list[str]) -> None:
    try:
        step()
    except Cannot as exc:
        reasons.append(str(exc))


def _sets(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    conds = raw.get("conditions")
    return [c for c in conds or [] if isinstance(c, Mapping)] if isinstance(conds, list) else []


def _properties(raw: Mapping[str, Any], reasons: list[str]) -> list[Mapping[str, Any]]:
    sets = _sets(raw)
    if len(sets) > 1:
        reasons.append(
            f"It combines {len(sets)} condition sets ({_s(raw.get('operator')) or 'and/or'}); "
            "CeDesk rules have one set."
        )
    out: list[Mapping[str, Any]] = []
    for one in sets:
        match = _s(one.get("match_type")) or "all"
        if match not in ("all", "any"):
            reasons.append(f"Its condition set matches '{match}', which CeDesk can't.")
        out += [p for p in one.get("properties") or [] if isinstance(p, Mapping)]
    return out


def _timer(found: Sequence[Mapping[str, Any]], reasons: list[str]) -> dict[str, Any] | None:
    if len(found) != 1:
        reasons.append("An hourly rule needs exactly one 'hours since created' condition to "
                       "become a CeDesk timer.")  # fmt: skip
        return None
    op, value = _s(found[0].get("operator")), _values(found[0].get("value"))
    if op not in _TIMER_OPS:
        reasons.append(f"The timer uses '{op}'; only 'is' or 'greater than' hours map.")
        return None
    hours = value[0] if len(value) == 1 else ""
    if not hours.isdigit() or not 1 <= int(hours) <= engine.MAX_MINUTES // 60:
        reasons.append(f"The timer's hours '{', '.join(value)}' are not one whole number.")
        return None
    return {"since": "created", "minutes": int(hours) * 60, "unit": "hours"}


def _update_event(raw: Mapping[str, Any], reasons: list[str], notes: list[str]) -> None:
    performer = raw.get("performer")
    who = _s(performer.get("type")) if isinstance(performer, Mapping) else ""
    events = [e for e in raw.get("events") or [] if isinstance(e, Mapping)]
    names = [_s(e.get("field_name")) for e in events]
    if names == ["reply_sent"] and who == str(_REQUESTER):
        notes.append("CeDesk runs it when the customer replies on an Open or Pending ticket.")
        return
    shown = ", ".join(n for n in names if n) or "none"
    reasons.append(
        f"It runs on update events ({shown}) by performer '{who or 'any'}'. CeDesk runs a rule "
        "when a ticket is created or the customer replies, so only 'Reply is sent' by the "
        "requester converts."
    )


def _condition(p: Mapping[str, Any], targets: Targets, notes: list[str]) -> dict[str, Any]:
    resource = _s(p.get("resource_type")) or "ticket"
    name, op, values = _s(p.get("field_name")), _s(p.get("operator")), _values(p.get("value"))
    if resource == "contact":
        mapped = _FIELD_OPS.get(op)
        key = name.removeprefix("cf_")
        if mapped is None or key not in targets.contact_fields or len(values) > 1:
            raise Cannot(f"The contact field '{name}' can't be matched to a CeDesk contact field.")
        out: dict[str, Any] = {"kind": "contact_field", "key": key, "op": mapped}
        out["value"] = values[0] if values else ""
        return out
    if resource != "ticket":
        raise Cannot(f"CeDesk rules can't test the {resource or 'unknown'} '{name}'.")
    if name in _TEXT:
        if op not in _TEXT_OPS:
            raise Cannot(f"'{name} {op}' has no CeDesk equivalent (only 'contains').")
        words = list(dict.fromkeys(v.lower() for v in values))
        if not words:
            raise Cannot(f"'{name}' has no words.")
        if op == "is":  # an exact test would become "appears anywhere": never broadened
            raise Cannot(
                f"'{name} is' (an exact match) has no CeDesk equivalent (only 'contains')."
            )
        notes.append("CeDesk checks the words in the subject and the customer's messages together.")
        return {"kind": "text_contains_any", "words": words}
    if name == "status":
        found = [_STATUS.get(v) for v in values]
        if op not in _IN_OPS or not values or None in found:
            raise Cannot(f"Status '{op} {', '.join(values)}' has no CeDesk equivalent.")
        if "5" in values:
            notes.append("Freshdesk 'Closed' is treated as resolved.")
        return {"kind": "status_in", "statuses": list(dict.fromkeys(s for s in found if s))}
    if name == "source":
        found = [_CHANNEL.get(v) for v in values]
        if op not in _IN_OPS or not values or None in found:
            raise Cannot(f"Source '{op} {', '.join(values)}' has no CeDesk channel.")
        return {"kind": "channel_in", "channels": list(dict.fromkeys(c for c in found if c))}
    raise Cannot(f"CeDesk rules can't test the ticket's '{name}'.")


def _any(props: Sequence[Mapping[str, Any]], targets: Targets, notes: list[str]) -> dict[str, Any]:
    """A match-any set becomes ONE condition (CeDesk's OR sits inside a condition)."""
    parts = [_condition(p, targets, notes) for p in props]
    kinds = {p["kind"] for p in parts}
    keys = {"text_contains_any": "words", "channel_in": "channels", "status_in": "statuses"}
    kind = kinds.pop() if len(kinds) == 1 else ""
    if kind not in keys:
        raise Cannot("Its 'any' set mixes different conditions, which CeDesk can't combine.")
    return {"kind": kind, keys[kind]: list(dict.fromkeys(v for p in parts for v in p[keys[kind]]))}


def _action(a: Mapping[str, Any], targets: Targets, notes: list[str]) -> list[dict[str, Any]]:
    name, value = _s(a.get("field_name")), a.get("value")
    if has_credential(a):
        raise Cannot(f"The action '{name}' contains a credential, which is never copied.")
    if name == "priority":
        priority = _PRIORITY.get(_s(value))
        if priority is None:
            raise Cannot(f"Setting the priority to '{_s(value)}' has no CeDesk equivalent.")
        return [{"kind": "set_priority", "priority": priority, "keep_urgent": False}]
    if name == "status":
        status = _STATUS.get(_s(value))
        if status is None:
            raise Cannot(f"Setting the status to '{_s(value)}' has no CeDesk equivalent.")
        if _s(value) == "5":
            notes.append("Freshdesk 'Closed' is treated as resolved.")
        return [{"kind": "set_status", "status": status}]
    if name == "add_tag":
        tags = [t.lower() for v in _values(value) for t in v.split(",") if t.strip()]
        tags = [t.strip() for t in tags]
        if not tags:
            raise Cannot("It adds no tags.")
        for tag in tags:
            if not TAG.match(tag):
                raise Cannot(f"The tag '{tag}' isn't a valid CeDesk tag.")
        return [{"kind": "add_tag", "tag": t} for t in dict.fromkeys(tags)]
    if name == "group_id":
        group = targets.groups.get(_s(value))
        team = targets.teams.get(group.lower()) if group else None
        if team is None:
            raise Cannot(
                f"No CeDesk team is named like the Freshdesk group '{group or _s(value)}'."
            )
        return [{"kind": "set_team", "team_id": str(team)}]
    if name == "ticket_type":
        found = targets.types.get(_s(value).lower())
        if found is None:
            raise Cannot(f"No CeDesk ticket type is named '{_s(value)}'.")
        return [{"kind": "set_type", "type_id": str(found), "only_if_empty": False}]
    if name == "send_email_to_requester":
        return [rule_convert.email_action(_s(a.get("email_subject")), _s(a.get("email_body")),
                                          notes)]  # fmt: skip
    if name == "trigger_webhook":
        raise Cannot("It calls an outside address; rebuild it with a CeDesk webhook.")
    raise Cannot(f"The action '{name}' has no CeDesk equivalent.")
