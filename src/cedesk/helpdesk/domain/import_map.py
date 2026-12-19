"""AI import mapping (AI-native plan Feature 8). Pure.

Only names and types go to Cevanos (rule 1): the source's group names, tag names and
custom field names with a type guessed from their values; CeDesk's team names, most used
tags and ticket fields. Never ticket content.

`check` keeps only suggestions for what CeDesk offered, pointing at a real team, a valid
tag or field key; a confidence under 0.7 is marked `check` (rule 2). Nothing is applied:
the Admin sends the mapping back with the run's options, and the person always wins
(rule 3). Statuses stay fixed per source (rule 4).
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cedesk.helpdesk.domain.imports import OWN_FIELDS

CHECK_BELOW = 0.7
TAGS_MAX = 200
FIELDS_MAX = 100
# What Cevanos' mapping request takes at most; past these the rest stay for manual mapping.
GROUPS_MAX = 1000  # source groups
TEAMS_MAX = 1000  # CeDesk teams
CEDESK_FIELDS_MAX = 500  # CeDesk ticket fields
REASON_MAX = 200
_TAG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_NUMBER = re.compile(r"^-?\d+(?:[.,]\d+)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def guess_kind(values: Iterable[Any]) -> str:
    """number, boolean, date or text, from a field's values in the sample."""
    seen = [v for v in values if v not in (None, "")]
    if not seen:
        return "text"
    if all(isinstance(v, bool) or str(v).lower() in ("true", "false") for v in seen):
        return "boolean"
    if all(not isinstance(v, bool) and _NUMBER.match(str(v)) for v in seen):
        return "number"
    if all(_DATE.match(str(v)) for v in seen):
        return "date"
    return "text"


@dataclass(frozen=True)
class Offered:
    groups: frozenset[str]  # source group ids
    tags: frozenset[str]  # source tags (cleaned)
    fields: frozenset[str]  # source field keys (cleaned)
    teams: frozenset[str]  # CeDesk team ids


def _confidence(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not 0 <= raw <= 1:
        return None
    return round(float(raw), 3)


def _reason(raw: Any) -> str | None:
    return str(raw).strip()[:REASON_MAX] or None if raw is not None else None


def _entries(raw: Any) -> Sequence[Mapping[str, Any]]:
    return [e for e in raw if isinstance(e, Mapping)] if isinstance(raw, list) else []


def check(answer: Mapping[str, Any], offered: Offered) -> dict[str, list[dict[str, Any]]]:
    """The suggestions CeDesk can show; anything else is left out."""
    out: dict[str, list[dict[str, Any]]] = {"groups": [], "tags": [], "fields": []}
    seen: dict[str, set[str]] = {"groups": set(), "tags": set(), "fields": set()}
    for entry in _entries(answer.get("groups")):
        source, team = entry.get("source_id"), entry.get("team_id")
        confidence = _confidence(entry.get("confidence"))
        if source not in offered.groups or source in seen["groups"] or confidence is None:
            continue
        if team is not None and team not in offered.teams:
            continue
        seen["groups"].add(str(source))
        out["groups"].append({"source_id": source, "team_id": team, "confidence": confidence,
                              "reason": _reason(entry.get("reason")),
                              "check": confidence < CHECK_BELOW})  # fmt: skip
    for key, pattern, own in (("tags", _TAG, frozenset[str]()), ("fields", _FIELD, OWN_FIELDS)):
        allowed = offered.tags if key == "tags" else offered.fields
        targets: set[str] = set()
        for entry in _entries(answer.get(key)):
            source, target = entry.get("source"), entry.get("cedesk")
            confidence = _confidence(entry.get("confidence"))
            if source not in allowed or source in seen[key] or confidence is None:
                continue
            if target is not None and (
                not isinstance(target, str) or not pattern.match(target) or target in own
            ):
                continue
            # One field per CeDesk key: not a key another suggestion took, nor another source
            # field's own (it keeps it), or one value would be dropped on import.
            if (
                key == "fields"
                and target is not None
                and (target in targets or (target != source and target in allowed))
            ):
                continue
            if target is not None:
                targets.add(target)
            seen[key].add(str(source))
            out[key].append({"source": source, "cedesk": target, "confidence": confidence,
                             "reason": _reason(entry.get("reason")),
                             "check": confidence < CHECK_BELOW})  # fmt: skip
    return out
