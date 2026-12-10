"""A Cevanos widget chat after its ticket is resolved (built-in help desk only).

For `end_after_days` the chat stays open: a reply that needs something reopens the
ticket, a thank-you does not. Then the chat ends, and the customer's next message
starts a new conversation. None: it never ends.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

DEFAULT_DAYS = 1
MAX_DAYS = 28
MESSAGE_MAX = 1000
CHANNEL = "widget"
CHECKS_PER_RESOLVE = 2
CHECK_MAX_CHARS = 500
CHECK_CONTEXT = 6  # messages shown to the model, the new one last
CHECK_LINE_CHARS = 500
LINK_WITHIN_DAYS = 30
# Time for the resolve message to be sent before the chat can end.
GRACE = timedelta(minutes=2)

ENDED = "This chat has ended. The customer's next message starts a new one."
NO_CLOSER_LINE = "The chat can't be ended: there is no active Admin to close it as"
AI_HAS_IT_LINE = "The chat went back to the AI, so it is no longer read here"
ENDED_LINE = "The chat ended: the customer's next message starts a new one"
LATE_LINE = (
    "The customer wrote just as the chat ended. Their message is above, "
    "but a reply can no longer reach them in this chat"
)


def worth_asking(text: str) -> bool:
    """Short and not a question: the only messages the model is asked about."""
    return len(text) <= CHECK_MAX_CHARS and not any(c in text for c in "?\uff1f\u061f")


def default_message(days: int | None) -> str:
    if days == 0:
        return "We've marked this as resolved. If you need anything else, send us a new message."
    start = "We've marked this as resolved. If you still need help, just reply here"
    if days is None:
        return f"{start}."
    within = "24 hours" if days == 1 else f"{days} days"
    return f"{start} within {within}."


def ends_now(days: int | None, resolved_at: datetime, now: datetime) -> bool:
    return days is not None and now - resolved_at >= max(timedelta(days=days), GRACE)


@dataclass(frozen=True)
class Setting:
    end_after_days: int | None = DEFAULT_DAYS
    message_on: bool = False
    message: str | None = None
    updated_at: datetime | None = None
    updated_by_name: str | None = None

    @property
    def text(self) -> str:
        return self.message or default_message(self.end_after_days)
