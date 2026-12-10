"""Replies drafted in advance (AI-native plan Feature 2). Pure.

A draft is written only for a ticket that waits on us (rule 1): open or pending, the
newest message from the customer, not merged, not imported, and not a Cevanos chat the
Cevanos AI still handles (one waiting to be accepted). Internal notes never go to Cevanos
(`conversation(notes=False)`); card numbers are taken out. The articles it may cite are
the ones CeDesk found and sent as candidates (D5): any other source is dropped.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from cedesk.helpdesk.domain.reports import IMPORT_SOURCES

WAIT = 60  # seconds after the customer's message: a second message in that minute joins
CANDIDATES = 5
QUERY_WORDS = 12
HIGH, MEDIUM = 0.8, 0.6
REJECT_REASONS = ("wrong_facts", "tone", "not_needed", "other")

_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)


def waits_on_us(ticket: Mapping[Any, Any], last_kind: str | None) -> str | None:
    """Why no draft is written for this ticket now (None: one is)."""
    if ticket["status"] not in ("open", "pending"):
        return "not_open"
    if last_kind != "customer":
        return "answered"
    if ticket.get("merged_into_id") is not None:
        return "merged"
    if ticket.get("source") in IMPORT_SOURCES:
        return "imported"
    if ticket.get("source") == "cevanos" and not ticket.get("accepted", True):
        return "cevanos_handling"
    return None


def last_customer(messages: Sequence[Mapping[Any, Any]]) -> Mapping[Any, Any] | None:
    """The newest message that isn't a system line, when it is the customer's
    (`messages`: oldest first)."""
    for message in reversed(messages):
        if message["kind"] == "system":
            continue
        return message if message["kind"] == "customer" else None
    return None


def candidate_query(text: str) -> str | None:
    """A Postgres tsquery matching any of the message's words (an article that answers it
    seldom has every word of it)."""
    words: list[str] = []
    for word in _WORD.findall(text.lower()):
        if word not in words:
            words.append(word)
        if len(words) >= QUERY_WORDS:
            break
    return " | ".join(words) if words else None


def band(confidence: float) -> str:
    if confidence >= HIGH:
        return "high"
    return "medium" if confidence >= MEDIUM else "low"
