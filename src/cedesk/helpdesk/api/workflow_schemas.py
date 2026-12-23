"""Request and response bodies for the workflow settings: saved replies, rules and macros."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain.saved_replies import MAX_BODY

Shortcut = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=33),
    Field(description="What the agent types after `/`, e.g. `refund`. Stored lower-case."),
]
ReplyText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_BODY),
    Field(
        description="The text. Placeholders such as {{customer.first_name}} and "
        "{{ticket.link}} (the customer's portal page for the ticket) are filled when the "
        "reply is sent."
    ),
]


class SavedReplyIn(Body):
    shortcut: Shortcut
    body: ReplyText


class SavedReplyPatch(Body):
    shortcut: Shortcut | None = None
    body: ReplyText | None = None


class SavedReplyOut(BaseModel):
    id: UUID
    shortcut: str = Field(description="Without the slash: `refund` is typed as `/refund`.")
    body: str
    source: str = Field(
        description="default (came with the workspace), manual, calendly, or an import "
        "source such as intercom."
    )
    created_at: datetime
    updated_at: datetime


# Rules

RuleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
RuleEvent = Annotated[
    Literal[
        "created",
        "customer_replied",
        "sla_breached",
        "snooze_ended",
        "time_passed",
        "ai_triaged",
    ],
    Field(
        description="created: a new ticket. customer_replied: the customer wrote on an "
        "Open or Pending ticket. sla_breached: an open ticket's SLA clock ran out (checked "
        "once a minute; once per clock). snooze_ended: a snoozed ticket's time came and the "
        "worker reopened it. time_passed: the rule's `timer` ran out (checked once a "
        "minute; once per moment it counts from, as soon as the conditions match). "
        "ai_triaged: AI Triage stored a fresh result (with Cevanos; never in Observe, and in "
        "Suggest only when the workspace allows it); the ai_* conditions are for this one. "
        "Agent edits never run rules."
    ),
]


class RuleTimer(Body):
    """A time_passed rule's clock."""

    since: Literal["our_reply", "customer_message", "created"] = Field(
        description="our_reply: our last public reply (a person's or the AI's; automatic "
        "replies such as a rule's email never count) while the customer has not written "
        "since. customer_message: the customer's message we have not answered. created: "
        "when the ticket was made. Only moments on or after the rule was switched on count."
    )
    minutes: int = Field(
        ge=1, le=525_600, description="How long, in minutes in all (1 minute to a year)."
    )
    unit: Literal["minutes", "hours", "days"] = Field(
        default="minutes",
        description="How the editor shows it; `minutes` must be whole units of it.",
    )


PerHour = Annotated[
    int,
    Field(
        ge=1,
        le=100_000,
        description="At most this many runs in any hour, all tickets together (blocked runs "
        "are logged, not counted). Default 1000.",
    ),
]
PerDay = Annotated[
    int,
    Field(
        ge=1,
        le=1_000_000,
        description="At most this many runs in any 24 hours. Default 10000; not below the "
        "hourly limit.",
    ),
]
Conditions = Annotated[
    list[dict[str, Any]],
    Field(
        min_length=1,
        max_length=10,
        description="All must match. Each is one of: "
        '{"kind": "text_contains_any", "words": ["refund"]} (subject and customer messages, '
        'any case); {"kind": "channel_in", "channels": ["email"]}; '
        '{"kind": "to_address_contains", "text": "billing@"}; '
        '{"kind": "status_in", "statuses": ["pending"]}; '
        '{"kind": "sentiment_in", "sentiments": ["negative"]}; '
        '{"kind": "sla_in", "states": ["breached"]} (the SLA pill\'s clock: on_track, '
        "close, breached, met; not on created); "
        '{"kind": "contact_field", "key": "plan", "op": "equals", "value": "gold"} (op: '
        "equals, not_equals, is_set, not_set, contains, more_than, less_than); "
        '{"kind": "contact_vip", "value": true}; '
        '{"kind": "contact_in_segment", "segment_ids": ["..."], "negate": false}; '
        '{"kind": "time_since", "of": "customer_reply", "op": "more_than", "minutes": 2880} '
        "(of: customer_reply or agent_reply); "
        '{"kind": "snoozed", "value": true}; {"kind": "has_followers", "value": true}; '
        '{"kind": "last_reply_by", "by": ["human", "ai"]} (who wrote our last public reply '
        "that is not automatic); "
        '{"kind": "rule_ran", "rule_id": "...", "negate": false} (time_passed rules only: '
        "that time_passed rule, counting from the same kind of moment, already ran on the "
        "ticket for this same moment). "
        "GET /automation/catalog has each one's parameters.",
    ),
]
Actions = Annotated[
    list[dict[str, Any]],
    Field(
        min_length=1,
        max_length=10,
        description="Run in order. Each is one of: "
        '{"kind": "set_type", "type_id": "...", "only_if_empty": false}; '
        '{"kind": "set_team", "team_id": "..."}; '
        '{"kind": "set_priority", "priority": "high", "keep_urgent": true}; '
        '{"kind": "set_status", "status": "open"}; {"kind": "add_tag", "tag": "upset"}; '
        '{"kind": "snooze", "minutes": 1440}; {"kind": "add_follower", "member_id": "..."}; '
        '{"kind": "send_email", "body": "Hi {{customer.first_name}}, ..."}; '
        '{"kind": "call_webhook", "webhook_id": "..."} (Admins only).',
    ),
]


class RuleIn(Body):
    name: RuleName
    enabled: bool = True
    event: RuleEvent
    conditions: Conditions
    actions: Actions
    max_runs_per_hour: PerHour = 1000
    max_runs_per_day: PerDay = 10000
    timer: RuleTimer | None = Field(
        default=None, description="Required for time_passed, and only for it."
    )


class RulePatch(Body):
    name: RuleName | None = None
    enabled: bool | None = None
    event: RuleEvent | None = None
    conditions: Conditions | None = None
    actions: Actions | None = None
    max_runs_per_hour: PerHour | None = None
    max_runs_per_day: PerDay | None = None
    timer: RuleTimer | None = Field(
        default=None,
        description="Leave it out to keep it (it is dropped when the event stops being "
        "time_passed); null removes it.",
    )


class RuleOut(BaseModel):
    id: UUID
    name: str
    enabled: bool
    position: int = Field(description="Rules run in this order, lowest first.")
    event: str
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    problems: list[str] = Field(
        description="What to fix, e.g. the team it sets was deleted. Empty when fine."
    )
    max_runs_per_hour: int
    max_runs_per_day: int
    timer: dict[str, Any] | None = Field(
        default=None, description="A time_passed rule's: since, minutes, unit."
    )
    active_since: datetime | None = Field(
        default=None,
        description="Read only. When it was last switched on (or its event or timer changed "
        "while on). A time_passed rule only counts from moments on or after it.",
    )
    created_at: datetime
    updated_at: datetime


class RuleOrderBody(Body):
    ids: list[UUID] = Field(max_length=100, description="Every rule id, in the new order.")


class CustomerReplyBody(Body):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50000)]


# Macros

MacroName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Steps = Annotated[
    list[dict[str, Any]],
    Field(
        min_length=1,
        max_length=20,
        description="Run in order. Each is one of: "
        '{"kind": "reply", "text": "Hi {{customer.first_name}}, ..."} (placeholders are '
        'filled when it runs); {"kind": "note", "text": "..."}; '
        '{"kind": "set_status", "status": "resolved"}; '
        '{"kind": "set_priority", "priority": "low"}; '
        '{"kind": "set_type", "type_id": "...", "only_if_empty": false} (fields the new '
        "type lacks are cleared); "
        '{"kind": "set_team", "team_id": "..."} (re-routes the ticket); '
        '{"kind": "add_tag", "tag": "refund"}. At most one reply and one note.',
    ),
]


class MacroIn(Body):
    name: MacroName
    steps: Steps


class MacroPatch(Body):
    name: MacroName | None = None
    steps: Steps | None = None


class MacroOut(BaseModel):
    id: UUID
    name: str
    position: int = Field(description="The order in the Macros menu, lowest first.")
    steps: list[dict[str, Any]]
    problems: list[str] = Field(
        description="What to fix, e.g. the team it sets was deleted. Empty when fine."
    )
    created_at: datetime
    updated_at: datetime


class MacroOrderBody(Body):
    ids: list[UUID] = Field(max_length=100, description="Every macro id, in the new order.")
