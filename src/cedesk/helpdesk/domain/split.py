"""Rules for splitting a ticket (whitespace item 18). No I/O here."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

MAX_MESSAGES = 200  # one split moves at most this many messages
SUBJECT_MAX = 200
MOVABLE = frozenset({"customer", "agent", "ai", "note"})  # a system line stays where it is


class SplitError(ValueError):
    """A split the rules refuse; the message is shown to the agent."""


@dataclass(frozen=True)
class Picked:
    id: UUID
    kind: str
    created_at: datetime


def check_selection(
    picked: Sequence[Picked], remaining_customer: int, copies: Collection[UUID]
) -> None:
    """`picked`: the messages chosen, all on the ticket. `remaining_customer`: how many
    customer messages the ticket keeps. `copies`: ids a merge made, which belong to that
    merge's undo."""
    if not picked:
        raise SplitError("Pick the messages to move.")
    if any(m.kind not in MOVABLE for m in picked):
        raise SplitError("System lines can't be moved: pick customer messages, replies or notes.")
    if any(m.id in copies for m in picked):
        raise SplitError("A message copied by a merge can't be moved. Undo the merge first.")
    if not any(m.kind == "customer" for m in picked):
        raise SplitError("Pick at least one message from the customer: the new ticket needs one.")
    if remaining_customer < 1:
        raise SplitError("The original ticket must keep at least one message from the customer.")


def default_subject(label: str, subject: str) -> str:
    return f"Split from {label}: {subject}"[:SUBJECT_MAX]
