"""Rules worth adding, from what people did after AI Triage (C32). Pure, no AI.

Weekly, per workspace: for each AI intent with at least MIN_TICKETS triaged tickets in
the last WINDOW_DAYS, the share of them where a person (not AI, a rule or routing) set
the same team, priority or type. Above MIN_SHARE it becomes a suggested rule: "When AI
Triage finishes, if the intent is X, set Y". An Admin sees it with a replay preview and
accepts or dismisses it; nothing is ever created by itself, and an accepted rule starts
off (the Admin turns it on).

Tags are not mined: CeDesk records who set a field (`set_by`), not who added a tag.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

WINDOW_DAYS = 90
MIN_TICKETS = 20
MIN_SHARE = 0.7  # more than this share
EVERY_DAYS = 7
FIELDS = ("team", "priority", "type")
_ACTION = {"team": ("set_team", "team_id"), "priority": ("set_priority", "priority"),
           "type": ("set_type", "type_id")}  # fmt: skip


@dataclass(frozen=True)
class Suggestion:
    intent: str
    field: str
    value: str
    share: float
    tickets: int  # how many tickets of the intent were counted


def pick(rows: Iterable[Mapping[Any, Any]]) -> list[Suggestion]:
    """Rows of (intent, field, value, n: tickets where a person set it, total: tickets
    of the intent) -> the suggestions, the strongest first; one per intent and field."""
    best: dict[tuple[str, str], Suggestion] = {}
    for r in rows:
        total, n = int(r["total"]), int(r["n"])
        if r["field"] not in FIELDS or total < MIN_TICKETS or not r["value"]:
            continue
        share = n / total
        if share <= MIN_SHARE:
            continue
        found = Suggestion(str(r["intent"]), str(r["field"]), str(r["value"]),
                           round(share, 4), total)  # fmt: skip
        key = (found.intent, found.field)
        if key not in best or best[key].share < share:
            best[key] = found
    return sorted(best.values(), key=lambda x: (-x.share, x.intent, x.field))


def draft(intent: str, field: str, value: str, label: str | None = None) -> dict[str, Any]:
    """The rule as POST /rules (and POST /rules/replay) take it."""
    kind, key = _ACTION[field]
    shown = label or value
    return {
        "name": f"AI intent {intent}: {field} {shown}"[:80],
        "event": "ai_triaged",
        "conditions": [{"kind": "ai_intent_in", "intents": [intent]}],
        "actions": [{"kind": kind, key: value}],
    }
