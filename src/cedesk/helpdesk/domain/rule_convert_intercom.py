"""Intercom workflows -> CeDesk rule drafts (Intercom plan I-7). No database, no HTTP.

Input: what Intercom's `GET /export/workflows/{id}` returns (API 2.18, the customer's own
token, outside CeDesk; there is no endpoint that lists workflows):
`{export_version, exported_at, app_id, workflow: {id, title, description, trigger_type,
state (live|draft|paused), target_channels, preferred_devices, targeting, snapshot,
attributes, embedded_rules, created_at, updated_at}}`.

Intercom documents that envelope only: `targeting`, `snapshot`, `attributes` and
`embedded_rules` are "objects" with no documented keys (checked 15 Dec 2026). So nothing is
assumed about them beyond the shapes below, which the converter recognises exactly; every
other step, condition or action is refused with its reason, never approximated:

- trigger `inbound_conversation` (the only trigger Intercom's example shows) -> event
  `created`; any other trigger is refused;
- a condition is a predicate `{attribute, comparison, value}` (alone, or in an `and` group;
  an `or` group only when every predicate tests the same thing):
  channel (`conversation.source.type`, `source.type`, `conversation.channel`) `eq`;
  state (`conversation.state`) `eq`; the first message's text (`conversation.source.body`,
  `message.body`) `contains`; a contact attribute (`contact.custom_attributes.<key>`,
  `user.custom_attributes.<key>`) `eq|ne|contains|known|unknown`, when CeDesk has that
  contact field;
- an action is `{type, ...}`: `add_tag`/`tag` (`tag_name` or `name`); `assign` /
  `assign_conversation` to a team (`assignee_type: team`, `assignee_id`; named from the
  team list in the file); `set_priority`/`mark_priority` (`priority: true|false|<word>`);
  `close`/`close_conversation`.

Conditions come from `targeting` (its `predicates`) and each embedded rule's `predicates`
(or `conditions`); actions from each embedded rule's `actions` and the snapshot's `steps`.
A snapshot with anything else (paths, branches, waits, bots, Fin, messages, custom actions)
makes the workflow refused, each part named. A draft always carries a review note: the
export's inner format is undocumented, so an Admin compares it with the workflow before
switching it on. Drafts are only ever saved DISABLED (`sandbox.add_drafts`).
"""

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

from cedesk.helpdesk.domain import rule_convert
from cedesk.helpdesk.domain import rules as engine
from cedesk.helpdesk.domain.rule_convert import Cannot, Targets
from cedesk.helpdesk.domain.rule_model import Draft, Refused, has_credential
from cedesk.helpdesk.domain.tickets import TAG

KIND = "workflow"
REVIEW = (
    "Intercom doesn't document the inside of its workflow export: compare this draft with "
    "the workflow in Intercom before switching it on."
)
_TRIGGERS = {"inbound_conversation": "created"}
_CHANNELS = {"conversation": "chat", "chat": "chat", "messenger": "chat", "email": "email",
             "phone_call": "phone", "phone": "phone"}  # fmt: skip
_CHANNEL_KEYS = ("conversation.source.type", "source.type", "conversation.channel")
_STATE_KEYS = ("conversation.state", "state")
_STATES = {"open": "open", "snoozed": "pending", "closed": "resolved"}
_TEXT_KEYS = ("conversation.source.body", "message.body", "conversation.initial_message.body")
_CONTACT_PREFIXES = ("contact.custom_attributes.", "user.custom_attributes.")
_CONTACT_OPS = {"eq": "equals", "ne": "not_equals", "contains": "contains",
                "known": "is_set", "unknown": "not_set"}  # fmt: skip
_PRIORITY_WORDS = {"true": "high", "priority": "high", "high": "high", "urgent": "urgent",
                   "low": "low", "medium": "medium", "normal": "medium"}  # fmt: skip
_TAG_ACTIONS = ("add_tag", "tag", "tag_conversation")
_ASSIGN_ACTIONS = ("assign", "assign_conversation")
_PRIORITY_ACTIONS = ("set_priority", "mark_priority")
_CLOSE_ACTIONS = ("close", "close_conversation")
_KNOWN_STEP_KEYS = ("steps",)
_UNSUPPORTED_WORDS = {
    "fin": "Fin (AI agent) answers", "bot": "bot replies", "custom_action": "custom actions",
    "webhook": "webhooks", "wait": "waits", "delay": "delays", "branch": "branches",
    "path": "branching paths", "send_message": "messages sent by the workflow",
    "reply": "messages sent by the workflow", "collect": "data collection from customers",
    "snooze": "snoozing", "apply_sla": "SLA policies", "handover": "handovers",
}  # fmt: skip


def _s(value: Any) -> str:
    return rule_convert._s(value)


def workflow_of(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """The workflow of an export envelope (or a bare workflow)."""
    inner = raw.get("workflow")
    return inner if isinstance(inner, Mapping) else raw


def convert(raw: Mapping[str, Any], targets: Targets) -> Draft | Refused:
    wf = workflow_of(raw)
    source_id = _s(wf.get("id"))
    title = _s(wf.get("title")) or f"Intercom workflow {source_id}"
    active = _s(wf.get("state")) == "live"
    reasons: list[str] = []
    notes: list[str] = [REVIEW]
    trigger = _s(wf.get("trigger_type"))
    event = _TRIGGERS.get(trigger)
    if event is None:
        reasons.append(f"Its trigger '{trigger or 'none'}' has no CeDesk event the converter "
                       "knows (only 'inbound_conversation', a new conversation).")  # fmt: skip
    if has_credential({"targeting": wf.get("targeting"), "snapshot": wf.get("snapshot"),
                       "rules": wf.get("embedded_rules")}):  # fmt: skip
        reasons.append("It contains a credential, which is never copied.")

    conditions: list[dict[str, Any]] = []
    for group in _predicate_groups(wf):
        _try(lambda g=group: conditions.extend(_group(g, targets, notes)), reasons)
    channels = [_CHANNELS.get(_s(c)) for c in wf.get("target_channels") or []]
    if channels and all(channels) and not any(c.get("kind") == "channel_in" for c in conditions):
        conditions.append({"kind": "channel_in", "channels": sorted({c for c in channels if c})})
    elif channels and not all(channels):
        reasons.append(
            "It targets channels CeDesk has no channel for: "
            + ", ".join(_s(c) for c in wf.get("target_channels") or [])
            + "."
        )
    if not conditions and not reasons:
        conditions.append({"kind": "status_in", "statuses": ["open", "pending", "resolved"]})
        notes.append("It has no condition the converter read, so the draft matches any ticket.")

    actions: list[dict[str, Any]] = []
    for a in _actions(wf, reasons):
        _try(lambda a=a: actions.extend(_action(a, targets)), reasons)
    if not actions and not reasons:
        reasons.append("It has no action the converter can read (its steps are in the "
                       "export's undocumented snapshot).")  # fmt: skip
    if reasons or event is None:
        return Refused(source_id, title, active, list(dict.fromkeys(reasons)))
    try:
        engine.parse_rule(uuid4(), title[: engine.NAME_MAX] or "x", event, conditions, actions,
                          None)  # fmt: skip
    except engine.RuleError as exc:
        return Refused(source_id, title, active, [str(exc)])
    return Draft(source_id, title, active, event, conditions, actions,
                 list(dict.fromkeys(notes)))  # fmt: skip


def _try(step: Any, reasons: list[str]) -> None:
    try:
        step()
    except Cannot as exc:
        reasons.append(str(exc))


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []


def _predicate_groups(wf: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    out: list[Mapping[str, Any]] = []
    targeting = wf.get("targeting")
    if isinstance(targeting, Mapping) and targeting:
        out.append(targeting)
    for rule in _mappings(wf.get("embedded_rules")):
        found = rule.get("predicates", rule.get("conditions"))
        if found:
            out.append({"type": rule.get("type") or "and", "predicates": found})
    return out


def _group(g: Mapping[str, Any], targets: Targets, notes: list[str]) -> list[dict[str, Any]]:
    """An `and`/`or` group (or one predicate) as CeDesk conditions (raises Cannot)."""
    if "attribute" in g:
        return [_predicate(g, targets, notes)]
    preds = g.get("predicates")
    if not isinstance(preds, list) or not preds:
        names = ", ".join(sorted(str(k) for k in g)) or "nothing"
        raise Cannot(f"Its audience or conditions ({names}) are in a form the converter doesn't "
                     "read.")  # fmt: skip
    kind = _s(g.get("type")) or "and"
    parts = [p for p in preds if isinstance(p, Mapping)]
    if len(parts) != len(preds):
        raise Cannot("A condition in it isn't an object.")
    if kind == "and":
        out: list[dict[str, Any]] = []
        for p in parts:
            out += _group(p, targets, notes)
        return out
    if kind != "or":
        raise Cannot(f"A '{kind}' group of conditions has no CeDesk equivalent.")
    found = [_predicate(p, targets, notes) if "attribute" in p else None for p in parts]
    kinds = {f["kind"] for f in found if f}
    keys = {"text_contains_any": "words", "channel_in": "channels", "status_in": "statuses"}
    if None in found or len(kinds) != 1 or (one := kinds.pop()) not in keys:
        raise Cannot("Its 'or' group mixes different conditions, which CeDesk can't combine.")
    merged = list(dict.fromkeys(v for f in found if f for v in f[keys[one]]))
    return [{"kind": one, keys[one]: merged}]


def _predicate(p: Mapping[str, Any], targets: Targets, notes: list[str]) -> dict[str, Any]:
    attr, op, value = _s(p.get("attribute")), _s(p.get("comparison")), p.get("value")
    if attr in _CHANNEL_KEYS:
        channel = _CHANNELS.get(_s(value))
        if op != "eq" or channel is None:
            raise Cannot(f"Channel '{op} {_s(value)}' has no CeDesk channel.")
        return {"kind": "channel_in", "channels": [channel]}
    if attr in _STATE_KEYS:
        status = _STATES.get(_s(value))
        if op != "eq" or status is None:
            raise Cannot(f"State '{op} {_s(value)}' has no CeDesk status.")
        return {"kind": "status_in", "statuses": [status]}
    if attr in _TEXT_KEYS:
        words = [w.lower() for w in _s(value).split() if w]
        if op != "contains" or not words:
            raise Cannot(f"Message text '{op}' has no CeDesk equivalent (only 'contains').")
        notes.append("CeDesk checks the words in the subject and the customer's messages.")
        return {"kind": "text_contains_any", "words": list(dict.fromkeys(words))}
    for prefix in _CONTACT_PREFIXES:
        if attr.startswith(prefix):
            key = attr[len(prefix) :]
            mapped = _CONTACT_OPS.get(op)
            if mapped is None or key not in targets.contact_fields:
                raise Cannot(f"The contact attribute '{key}' ({op}) can't be matched to a "
                             "CeDesk contact field.")  # fmt: skip
            out: dict[str, Any] = {"kind": "contact_field", "key": key, "op": mapped}
            if mapped not in ("is_set", "not_set"):
                out["value"] = _s(value)
            return out
    raise Cannot(f"The condition on '{attr or 'nothing'}' has no CeDesk equivalent.")


def _actions(wf: Mapping[str, Any], reasons: list[str]) -> list[Mapping[str, Any]]:
    out: list[Mapping[str, Any]] = []
    for rule in _mappings(wf.get("embedded_rules")):
        out += _mappings(rule.get("actions"))
    snapshot = wf.get("snapshot")
    if isinstance(snapshot, Mapping) and snapshot:
        other = sorted(str(k) for k, v in snapshot.items()
                       if k not in _KNOWN_STEP_KEYS and v not in (None, "", [], {}))  # fmt: skip
        if other:
            reasons.append(
                "Its workflow steps hold parts the converter can't read: " + ", ".join(other) + "."
            )
        out += _mappings(snapshot.get("steps"))
    return out


def _action(a: Mapping[str, Any], targets: Targets) -> list[dict[str, Any]]:
    kind = _s(a.get("type") or a.get("action_type")).lower()
    if has_credential(a):
        raise Cannot(f"The step '{kind}' contains a credential, which is never copied.")
    if kind in _TAG_ACTIONS:
        tag = _s(a.get("tag_name") or a.get("name") or a.get("value")).lower()
        if not tag or not TAG.match(tag):
            raise Cannot(f"The tag '{tag}' isn't a valid CeDesk tag.")
        return [{"kind": "add_tag", "tag": tag}]
    if kind in _ASSIGN_ACTIONS:
        if _s(a.get("assignee_type")) != "team":
            raise Cannot("It assigns to a teammate; CeDesk rules assign to teams only.")
        team_id = _s(a.get("assignee_id"))
        name = targets.groups.get(team_id)
        team = targets.teams.get(name.lower()) if name else None
        if team is None:
            raise Cannot(f"No CeDesk team is named like the Intercom team '{name or team_id}'.")
        return [{"kind": "set_team", "team_id": str(team)}]
    if kind in _PRIORITY_ACTIONS:
        word = _s(a.get("priority", a.get("value", True))).lower()
        priority = _PRIORITY_WORDS.get(word)
        if priority is None:
            raise Cannot(f"Setting the priority to '{word}' has no CeDesk equivalent.")
        return [{"kind": "set_priority", "priority": priority, "keep_urgent": False}]
    if kind in _CLOSE_ACTIONS:
        return [{"kind": "set_status", "status": "resolved"}]
    for word, what in _UNSUPPORTED_WORDS.items():
        if word in kind:
            raise Cannot(f"CeDesk rules can't do {what} (step '{kind}').")
    raise Cannot(f"The step '{kind or 'unnamed'}' has no CeDesk equivalent.")


def teams_of(value: Any) -> dict[str, str]:
    """Team id -> name from a saved team list (`GET /teams`: `{"teams": [...]}`) or a list."""
    items: Sequence[Any] = value.get("teams") or [] if isinstance(value, Mapping) else value
    out: dict[str, str] = {}
    for t in items if isinstance(items, list) else []:
        if isinstance(t, Mapping) and t.get("id") is not None and t.get("name"):
            out[str(t["id"])] = str(t["name"])
    return out
