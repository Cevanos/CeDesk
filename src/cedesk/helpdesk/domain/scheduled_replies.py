"""Pure rules for replies that are kept until a future send time."""

from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.placeholders import PLACEHOLDER

MIN_AHEAD = timedelta(minutes=1)
MAX_AHEAD = timedelta(days=30)
MAX_PER_TICKET = 10
MAX_PER_AUTHOR = 100
PRUNE_AFTER = timedelta(days=30)


class ReplyStatus(StrEnum):
    scheduled = "scheduled"
    sent = "sent"
    cancelled = "cancelled"
    failed = "failed"
    returned = "returned"


ACTIVE = (ReplyStatus.scheduled, ReplyStatus.returned)  # still waiting to be sent or edited


class RuleError(ValueError):
    """A scheduled-reply input or transition breaks one of its rules."""


def check_send_at(send_at: datetime, now: datetime) -> None:
    if send_at.tzinfo is None or send_at.utcoffset() is None:
        raise RuleError("`send_at` must include a time zone.")
    if send_at < now + MIN_AHEAD:
        raise RuleError("Schedule a reply at least 1 minute from now.")
    if send_at > now + MAX_AHEAD:
        raise RuleError("Schedule a reply at most 30 days from now.")


def check_counts(ticket_count: int, author_count: int) -> None:
    if ticket_count >= MAX_PER_TICKET:
        raise RuleError(f"A ticket can have at most {MAX_PER_TICKET} active scheduled replies.")
    if author_count >= MAX_PER_AUTHOR:
        raise RuleError(f"You can have at most {MAX_PER_AUTHOR} active scheduled replies.")


def check_placeholders(body: str) -> None:
    for match in PLACEHOLDER.finditer(body):
        key = match.group(1)
        if key not in {"customer.name", "customer.first_name", "agent.name"} and not key.startswith(
            "fields."
        ):
            raise RuleError(f"Unknown reply placeholder `{{{{{key}}}}}`.")


def may_manage(caller: Caller, author_id: UUID) -> bool:
    return caller.member_id == author_id or caller.can(Action.settings)
