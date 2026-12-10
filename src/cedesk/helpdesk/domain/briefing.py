"""Today briefing (AI-native plan Feature 1): what needs this person, in order. Pure.

The list is built from CeDesk data only (rule 3), so it loads while Cevanos is down; only
the one-sentence summary needs Cevanos. Items come only from what the person can act on
(rule 1: the service asks with their rights and team).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

MAX_ITEMS = 50
PAGE = 20
REFRESH_SECONDS = 600  # the summary is written again at most every 10 minutes
SLA_CLOSE = 0.25  # under a quarter of the time left
LOW = 0.6  # a draft under this confidence needs a careful look


class Rank:
    """Rule 2: money approvals → SLA breached → SLA close → low-confidence drafts → AI
    proposals → incidents → failed AI actions → other drafts."""

    approval = 1
    sla_breached = 2
    sla_close = 3
    draft_low = 4
    proposal = 5
    incident = 6
    ai_failed = 7
    draft = 8


@dataclass(frozen=True)
class Button:
    label: str
    method: str
    path: str


@dataclass(frozen=True)
class Item:
    kind: str
    id: UUID
    ticket_id: UUID | None
    title: str
    why: str
    rank: int
    at: datetime
    actions: tuple[Button, ...] = field(default_factory=tuple)


def ranked(items: Iterable[Item]) -> list[Item]:
    """Most urgent first; within a rank the oldest first. At most MAX_ITEMS, each id once."""
    seen: set[tuple[str, UUID]] = set()
    found: list[Item] = []
    for item in sorted(items, key=lambda i: (i.rank, i.at, str(i.id))):
        if (item.kind, item.id) in seen:
            continue
        seen.add((item.kind, item.id))
        found.append(item)
    return found[:MAX_ITEMS]


def page(items: list[Item], cursor: str | None) -> tuple[list[Item], str | None]:
    try:
        start = max(0, int(cursor)) if cursor else 0
    except ValueError:
        start = 0
    end = start + PAGE
    return items[start:end], (str(end) if end < len(items) else None)


def sla_close(due: datetime, created: datetime, now: datetime) -> bool:
    total = (due - created).total_seconds()
    left = (due - now).total_seconds()
    return total > 0 and 0 <= left < total * SLA_CLOSE


def facts(numbers: dict[str, Any]) -> dict[str, int]:
    """The numbers Cevanos gets for the sentence: counts only, never ticket content."""
    keys = ("handled", "solved_alone", "handed_over", "drafts_ready", "auto_actions", "undone")
    return {k: int(numbers.get(k) or 0) for k in keys}
