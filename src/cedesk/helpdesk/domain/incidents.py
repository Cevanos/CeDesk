"""Proactive issue detection (differentiator plan #6): many tickets about one problem
become one incident, handled once, with one update to every affected customer. Pure rules.

- Detection (the worker, every 10 minutes): per workspace, tickets created in the last
  `window` minutes are counted by triage topic (not the general one) and by tag. A group
  that reaches `threshold` tickets, and that no open or suggested incident covers yet,
  becomes a `suggested` incident with those tickets. Admins and Supervisors are told.
  AI Triage (Phase 2, C22) adds a third key, the AI intent, counted last: tickets a topic
  or tag group already took are not counted again, so without AI nothing changes.
  Nothing goes to customers by itself.
- States: `suggested` (found by the worker), `open` (someone took it on), `resolved`,
  `dismissed` (not a real incident). Only suggested and open incidents take tickets; a
  ticket is in at most one of them.
- While an incident is open or suggested, a new ticket that matches its topic or tag is
  added to it, with the internal line "Part of INC-12".
- An update to customers goes to every linked ticket as a normal public reply (at most
  2,000 tickets; tickets of erased customers are skipped), only with `confirm`.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from cedesk.helpdesk.domain.triage import GENERAL

THRESHOLD_DEFAULT = 10
THRESHOLD_MIN = 3
THRESHOLD_MAX = 1_000
WINDOW_DEFAULT = 60  # minutes
WINDOW_MIN = 10
WINDOW_MAX = 24 * 60
DETECT_EVERY_SECONDS = 600
TICKETS_MAX = 2_000  # tickets an update or a resolve reaches
TITLE_MAX = 200
UPDATE_MAX = 10_000
GROUP_TICKETS_MAX = 500  # tickets a detected group starts with


class IncidentState(StrEnum):
    suggested = "suggested"
    open = "open"
    resolved = "resolved"
    dismissed = "dismissed"


ACTIVE = (IncidentState.suggested.value, IncidentState.open.value)


class Kind(StrEnum):
    topic = "topic"
    tag = "tag"
    intent = "intent"  # AI Triage (C22)


class IncidentError(ValueError):
    """A sentence for the person."""


def label(number: int) -> str:
    return f"INC-{number}"


@dataclass(frozen=True)
class Group:
    kind: Kind
    value: str
    ticket_ids: tuple[str, ...]  # newest first, as counted

    @property
    def title(self) -> str:
        what = {Kind.topic: "topic", Kind.tag: "tag", Kind.intent: "request"}[self.kind]
        return f"{len(self.ticket_ids)} tickets about {what} “{self.value}”"[:TITLE_MAX]


def spikes(
    tickets: Iterable[Mapping[Any, Any]],
    *,
    threshold: int,
    covered: Iterable[tuple[str, str]] = (),
) -> list[Group]:
    """The groups that reached `threshold`. `tickets`: id, topic and tags of the tickets
    created in the window, newest first. `covered`: (kind, value) of the active incidents,
    never suggested again. Topic groups first, then tags, each by size, biggest first. A
    ticket counts for the first group that takes it only, so the same tickets never make
    two incidents (a topic and a tag)."""
    taken = {(k, v.lower()) for k, v in covered}
    by_topic: dict[str, list[str]] = {}
    by_tag: dict[str, list[str]] = {}
    by_intent: dict[str, list[str]] = {}
    for t in tickets:
        tid = str(t["id"])
        topic = t.get("topic")
        if isinstance(topic, str) and topic and topic != GENERAL:
            by_topic.setdefault(topic, []).append(tid)
        tags = t.get("tags") or ()
        assert isinstance(tags, Sequence)
        for tag in dict.fromkeys(str(x) for x in tags):
            by_tag.setdefault(tag, []).append(tid)
        intent = t.get("ai_intent")
        if isinstance(intent, str) and intent:
            by_intent.setdefault(intent, []).append(tid)
    found: list[Group] = []
    claimed: set[str] = set()  # a ticket starts in one incident only
    for kind, groups in ((Kind.topic, by_topic), (Kind.tag, by_tag), (Kind.intent, by_intent)):
        ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        for value, all_ids in ranked:
            ids = [i for i in all_ids if i not in claimed]
            if len(ids) >= threshold and (kind.value, value.lower()) not in taken:
                kept = ids[:GROUP_TICKETS_MAX]
                found.append(Group(kind, value, tuple(kept)))
                taken.add((kind.value, value.lower()))
                claimed.update(kept)
    return found


def matches(
    incident_kind: str | None,
    incident_value: str | None,
    topic: str | None,
    tags: Sequence[str],
    intent: str | None = None,
) -> bool:
    """A new ticket belongs to an active incident with its topic or one of its tags."""
    if not incident_kind or not incident_value:
        return False
    if incident_kind == Kind.topic.value:
        return topic == incident_value
    if incident_kind == Kind.intent.value:
        return intent == incident_value
    return incident_value.lower() in {t.lower() for t in tags}


def check_settings(threshold: int, window: int) -> tuple[int, int]:
    if not THRESHOLD_MIN <= threshold <= THRESHOLD_MAX:
        raise IncidentError(
            f"An incident needs between {THRESHOLD_MIN} and {THRESHOLD_MAX} tickets."
        )
    if not WINDOW_MIN <= window <= WINDOW_MAX:
        raise IncidentError(f"Count tickets over {WINDOW_MIN} to {WINDOW_MAX} minutes.")
    return threshold, window


def clean_title(title: str | None) -> str:
    text = " ".join((title or "").split())
    if not text:
        raise IncidentError("Give the incident a title.")
    if len(text) > TITLE_MAX:
        raise IncidentError(f"A title can be at most {TITLE_MAX} characters.")
    return text


def clean_update(text: str | None) -> str:
    body = (text or "").strip()
    if not body:
        raise IncidentError("Write the update for the customers.")
    if len(body) > UPDATE_MAX:
        raise IncidentError(f"An update can be at most {UPDATE_MAX} characters.")
    return body


# Which state changes a PATCH may make; resolving has its own route.
_MOVES = {
    IncidentState.suggested.value: {IncidentState.open.value, IncidentState.dismissed.value},
    IncidentState.open.value: {IncidentState.dismissed.value},
    IncidentState.dismissed.value: {IncidentState.open.value},
    IncidentState.resolved.value: {IncidentState.open.value},
}


def check_move(current: str, new: str) -> None:
    if new == current:
        return
    if new == IncidentState.resolved.value:
        raise IncidentError("Resolve an incident with its resolve action.")
    if new not in _MOVES.get(current, set()):
        raise IncidentError(f"An incident that is {current} can't become {new}.")


def check_takes_tickets(state: str) -> None:
    if state not in ACTIVE:
        raise IncidentError(f"This incident is {state}. Reopen it to change its tickets.")
