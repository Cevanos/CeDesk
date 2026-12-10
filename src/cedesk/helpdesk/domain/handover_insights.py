"""Every handover teaches Cevanos (AI-native plan Feature W1): the pure rules.

1. Only resolved tickets that came from Cevanos (`source='cevanos'`), resolved last week.
2. Grouped by handover reason and topic; Cevanos gets the counts and at most 5 redacted
   examples per group: no customer names, emails, phones or card numbers.
3. CeDesk never changes Cevanos: a suggestion is sent, a Cevanos Admin decides there.
4. Sending twice makes one suggestion (the Idempotency-Key is the insight's id).
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain import help_gaps

EXAMPLES_MAX = 5
GROUPS_MAX = 50
TICKETS_MAX = 2000
NO_REASON = "unknown"
NO_TOPIC = "other"
TEXT_MAX = 300


@dataclass(frozen=True)
class Handover:
    ticket_id: UUID
    reason: str | None
    topic: str | None
    subject: str
    contact_name: str | None


@dataclass(frozen=True)
class Group:
    key: str  # "g1", "g2": how Cevanos names it back
    reason: str
    topic: str
    count: int
    ticket_ids: tuple[UUID, ...]  # at most 5, newest first
    examples: tuple[str, ...]  # their redacted subjects


def _word(value: str | None, empty: str) -> str:
    cleaned = " ".join((value or "").split())[:100]
    return cleaned.lower() if cleaned else empty


def redact(text: str, name: str | None) -> str:
    """Card numbers, emails and phones (as for help-center gaps) and the customer's name."""
    text = help_gaps.subject(text)
    for part in (name or "").split():
        if len(part) >= 2:
            text = re.sub(rf"\b{re.escape(part)}\b", "[name]", text, flags=re.IGNORECASE)
    return text


def groups(handovers: Iterable[Handover]) -> list[Group]:
    """Rule 2: most handed-over first; `handovers` come newest first."""
    found: dict[tuple[str, str], list[Handover]] = {}
    for h in handovers:
        found.setdefault((_word(h.reason, NO_REASON), _word(h.topic, NO_TOPIC)), []).append(h)
    ranked = sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:GROUPS_MAX]
    return [
        Group(f"g{i}", reason, topic, len(items),
              tuple(h.ticket_id for h in items[:EXAMPLES_MAX]),
              tuple(redact(h.subject, h.contact_name) for h in items[:EXAMPLES_MAX]))
        for i, ((reason, topic), items) in enumerate(ranked, start=1)
    ]  # fmt: skip


def body(found: Sequence[Group], week: str) -> dict[str, Any]:
    return {
        "week": week,
        "groups": [{"group": g.key, "reason": g.reason, "topic": g.topic, "count": g.count,
                    "examples": list(g.examples)} for g in found],
    }  # fmt: skip


def _text(value: Any, limit: int = TEXT_MAX) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())[:limit]
    return cleaned or None


def suggestions(raw: Sequence[Any], found: Sequence[Group]) -> dict[str, dict[str, Any]]:
    """Cevanos's suggestion per group key; unknown groups and empty texts are dropped."""
    keys = {g.key for g in found}
    out: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        key = item.get("group")
        text = _text(item.get("suggestion") or item.get("text"), 1000)
        if key not in keys or key in out or text is None:
            continue
        out[str(key)] = {
            "text": text,
            "kind": _text(item.get("kind"), 40) or "knowledge",
            "article_title": _text(item.get("article_title"), 200),
        }
    return out
