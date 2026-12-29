"""Automation rules (md W15, W16, 6.3) and thank-you detection (W17). No database here.

A rule runs on one event:
- `created`: a new ticket, before auto-assignment, so a rule can pick the team.
- `customer_replied`: the customer wrote on an Open or Pending ticket. (Agent edits never
  run rules, so a rule can't undo what an agent just chose.)
- `sla_breached`: an open ticket's SLA clock ran out (the worker, once a minute; once per
  clock, with the breach alert), e.g. to raise the priority or move it to another team.
- `snooze_ended`: a snoozed ticket's time came and the worker reopened it (plan 5.1).
- `time_passed`: a set time passed since a moment on the ticket (the rule's `timer`):
  our last public reply while the customer has not written since (`our_reply`), the
  customer's unanswered message (`customer_message`) or the ticket's creation
  (`created`). The worker looks once a minute and runs the rule once per moment, as
  soon as its conditions match (service/timers.py). Only moments on or after the rule
  was switched on count. Automatic replies (a rule's email, the auto-close notice)
  never move the moment, so a reminder can't restart its own clock.

Every condition must match (AND); inside one condition, any listed value matches (OR).
Every enabled rule that matches runs, in order, and later rules see what earlier rules
changed. Each one that runs writes "Rule applied: <name> → <what it did>".

Stored as JSON:
    conditions: [{"kind": "text_contains_any", "words": ["refund"]},
                 {"kind": "channel_in", "channels": ["email"]},
                 {"kind": "to_address_contains", "text": "billing@"},
                 {"kind": "status_in", "statuses": ["pending"]},
                 {"kind": "sentiment_in", "sentiments": ["negative"]},
                 {"kind": "sla_in", "states": ["breached"]}]
`sla_in` reads the clock the ticket's SLA pill shows (first reply, then resolution):
on_track, close (under 25% left), breached or met. Not on `created` (the clock only just
started).
Plan 5.1 adds (the contact is the ticket's customer):
                 {"kind": "contact_field", "key": "plan", "op": "equals", "value": "gold"}
                    op: equals, not_equals, is_set, not_set, contains (text), more_than,
                    less_than (numbers and dates); the value is checked against the field
                 {"kind": "contact_vip", "value": true}
                 {"kind": "contact_in_segment", "segment_ids": ["..."], "negate": false}
                 {"kind": "time_since", "of": "customer_reply", "op": "more_than",
                  "minutes": 2880}  (of: customer_reply, agent_reply; none yet counts
                  from when the ticket was made)
                 {"kind": "snoozed", "value": true}
                 {"kind": "has_followers", "value": true}
Time-passed rules add:
                 {"kind": "last_reply_by", "by": ["human", "ai"]}  (who wrote our last
                  public reply that is not automatic; the AI: sent by the AI, or a
                  Cevanos chat's AI)
                 {"kind": "rule_ran", "rule_id": "...", "negate": false}  (that rule, a
                  time-passed rule counting from the same kind of moment, already ran
                  on this ticket for this same moment)
    timer:      {"since": "our_reply", "minutes": 1440, "unit": "hours"}  (minutes in
                 all, 1 minute to a year; `unit` is how it is shown and must divide it)
    actions:    [{"kind": "set_type", "type_id": "...", "only_if_empty": false},
                 {"kind": "set_team", "team_id": "..."},
                 {"kind": "set_priority", "priority": "high", "keep_urgent": true},
                 {"kind": "set_status", "status": "open"},
                 {"kind": "add_tag", "tag": "upset"},
Plan 5.1 adds (each one's side effect is done by the service, in the same transaction):
                 {"kind": "snooze", "minutes": 1440}  (Pending until then; not on a
                  resolved ticket)
                 {"kind": "add_follower", "member_id": "..."}  (active, sees the ticket)
                 {"kind": "send_email", "body": "Hi {{customer.first_name}}, ..."}  (a
                  reply from the workspace, sent the way replies are)
                 {"kind": "call_webhook", "webhook_id": "..."}  (one of the workspace's
                  webhooks: signed, retried and logged like its other deliveries)]
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import cached_property
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain.sla import RULE_SLA_STATES, SlaState
from cedesk.helpdesk.domain.tickets import (
    LANGUAGE,
    MAX_TAGS,
    TAG,
    Channel,
    Priority,
    Sentiment,
    Status,
    title,
)

MAX_RULES = 100
MAX_PARTS = 10  # conditions, and actions, per rule
MAX_WORDS = 50
MAX_WORD = 100
NAME_MAX = 80
TEXT_READ_MAX = 200_000  # characters of a ticket that text conditions read
EMAIL_MAX = 5000  # an automatic email's text
NOTE_MAX = 200  # notify_supervisors' note
MAX_MINUTES = 525_600  # a year: snooze and time_since
MAX_SEGMENTS = 10  # in one contact_in_segment condition
VALUE_MAX = 500  # a contact_field condition's value as text

# md 6.4: a reply that is only a thank-you keeps a resolved ticket resolved. The whole
# message must be the thank-you: "thanks, but it is still broken" reopens the ticket.
_THANKS_LEAD = r"(?:(?:ok(?:ay)?|great|cool|perfect|got\s+it|done|noted|sure)[\s,.!]+)?"
_THANKS_CORE = (
    r"(?:thanks|thank\s*(?:you|u)|thanku|thx|tnx|tq|ty|many\s+thanks|"
    r"dhanyavaa?d|dhanyawaa?d|shukriya|shukria|धन्यवाद|शुक्रिया)"
)
_THANKS_TAIL = r"(?:[\s,]+(?:so\s+much|very\s+much|a\s+lot|again|sir|ma'?am|bro|ji))*"
# Emoji, also with a skin tone (U+1F3FB-1F3FF) or the emoji style mark (U+FE0F).
_EMOJI = "[🙏👍😊🙂☺❤\ufe0f\U0001f3fb-\U0001f3ff]"
_THANKS_END = rf"(?:[\s.,!]|:-?\)|:-?D|{_EMOJI})*"
THANKS_ONLY = re.compile(
    rf"^\s*{_THANKS_LEAD}{_THANKS_CORE}{_THANKS_TAIL}{_THANKS_END}$", re.IGNORECASE
)
_EMOJI_ONLY = re.compile(rf"^\s*{_EMOJI}(?:\s|{_EMOJI})*$")


def is_thanks_only(body: str) -> bool:
    return bool(THANKS_ONLY.match(body) or _EMOJI_ONLY.match(body))


class RuleError(ValueError):
    pass


class Event(StrEnum):
    created = "created"
    customer_replied = "customer_replied"
    sla_breached = "sla_breached"
    snooze_ended = "snooze_ended"
    time_passed = "time_passed"
    ai_triaged = "ai_triaged"  # AI Triage stored a fresh result (never in Observe)


EVENTS_TEXT = "created, customer_replied, sla_breached, snooze_ended, time_passed or ai_triaged"


# Timers (time_passed rules)


class Anchor(StrEnum):
    """What a time-passed rule counts from."""

    our_reply = "our_reply"  # our last public reply, while the customer hasn't written since
    customer_message = "customer_message"  # the customer's unanswered message
    created = "created"  # the ticket's creation


class TimeUnit(StrEnum):
    minutes = "minutes"
    hours = "hours"
    days = "days"


UNIT_MINUTES: Mapping[TimeUnit, int] = {
    TimeUnit.minutes: 1,
    TimeUnit.hours: 60,
    TimeUnit.days: 1440,
}
ANCHOR_TEXT: Mapping[Anchor, str] = {
    Anchor.our_reply: "our last reply",
    Anchor.customer_message: "the customer's unanswered message",
    Anchor.created: "the ticket was created",
}


@dataclass(frozen=True)
class Timer:
    since: Anchor
    minutes: int  # in all
    unit: TimeUnit = TimeUnit.minutes  # how it is shown

    @property
    def amount(self) -> int:
        return self.minutes // UNIT_MINUTES[self.unit]


def parse_timer(raw: object) -> Timer:
    if not isinstance(raw, Mapping):
        raise RuleError("`timer` is an object: since, minutes and unit.")
    try:
        since = Anchor(str(raw.get("since")))
    except ValueError as exc:
        raise RuleError("`timer.since` is our_reply, customer_message or created.") from exc
    try:
        unit = TimeUnit(str(raw.get("unit", TimeUnit.minutes.value)))
    except ValueError as exc:
        raise RuleError("`timer.unit` is minutes, hours or days.") from exc
    minutes = raw.get("minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise RuleError("`timer.minutes` is a whole number of minutes.")
    if not 1 <= minutes <= MAX_MINUTES:
        raise RuleError(f"`timer.minutes` is 1-{MAX_MINUTES} (a year).")
    if minutes % UNIT_MINUTES[unit]:
        raise RuleError(f"`timer.minutes` must be whole {unit.value} for that unit.")
    return Timer(since, minutes, unit)


def stored_timer(timer: Timer) -> dict[str, Any]:
    return {"since": timer.since.value, "minutes": timer.minutes, "unit": timer.unit.value}


def due_at(anchor_at: datetime, timer: Timer) -> datetime:
    """When the time has passed: from then on (`>=`) the rule may run."""
    return anchor_at + timedelta(minutes=timer.minutes)


def timer_line(rule: "Rule", done: Sequence[str]) -> str:
    """The ticket's system line for a time-passed rule that ran."""
    assert rule.timer is not None
    what = " · ".join(done) if done else "nothing to change"
    return f"Rule applied: {rule.name} ({timer_text(rule.timer)}) → {what}"


class TimerState(StrEnum):
    """Where a time-passed rule stands on one ticket now ("why didn't it run?")."""

    ineligible = "ineligible"  # resolved, merged or imported: never
    no_moment = "no_moment"  # nothing to count from now
    before_active = "before_active"  # the moment is older than the rule's active_since
    not_due = "not_due"
    ran = "ran"  # it already ran (or was given up) for this moment
    due = "due"  # due: it runs as soon as its conditions match


@dataclass(frozen=True)
class TimerCheck:
    state: TimerState
    reason: str
    anchor_at: datetime | None = None
    due_at: datetime | None = None


def _at(at: datetime) -> str:
    return (
        at.strftime("%Y-%m-%d %H:%M UTC")
        if at.tzinfo is None
        else (at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"))
    )


def check_timer(
    timer: Timer,
    *,
    anchor_at: datetime | None,
    customer_waiting: bool,
    active_since: datetime | None,
    now: datetime,
    resolved: bool,
    merged: bool,
    imported: bool,
    ran: str | None,
) -> TimerCheck:
    """`customer_waiting`: the customer wrote after our last reply (why `our_reply` has
    nothing to count from). `ran`: the state of this rule's run for the moment (done,
    cancelled or failed), None when it has none."""
    if resolved:
        return TimerCheck(TimerState.ineligible, "The ticket is resolved.")
    if merged:
        return TimerCheck(TimerState.ineligible, "The ticket was merged into another one.")
    if imported:
        return TimerCheck(TimerState.ineligible, "Imported tickets never run timer rules.")
    if anchor_at is None:
        if timer.since is Anchor.our_reply:
            reason = (
                "The customer wrote after our last reply."
                if customer_waiting
                else "There is no reply from us to count from yet."
            )
        else:
            reason = "No customer message is waiting for an answer."
        return TimerCheck(TimerState.no_moment, reason)
    due = due_at(anchor_at, timer)
    if active_since is None:
        return TimerCheck(TimerState.before_active, "The rule is switched off.", anchor_at, due)
    if anchor_at < active_since:
        return TimerCheck(
            TimerState.before_active,
            f"The rule only counts from moments on or after {_at(active_since)} (when it was "
            f"switched on); this one is {_at(anchor_at)}.",
            anchor_at, due,
        )  # fmt: skip
    if ran is not None:
        said = "Already ran" if ran == "done" else f"Already handled ({ran})"
        return TimerCheck(
            TimerState.ran, f"{said} for this moment ({_at(anchor_at)}).", anchor_at, due
        )
    if now < due:
        return TimerCheck(TimerState.not_due, f"Not due yet: due at {_at(due)}.", anchor_at, due)
    return TimerCheck(TimerState.due, f"Due since {_at(due)}.", anchor_at, due)


def timer_text(timer: Timer) -> str:
    """`3 minutes after our last reply`, `1 day after the ticket was created`."""
    amount = timer.amount
    unit = timer.unit.value if amount != 1 else timer.unit.value[:-1]
    joiner = "since" if timer.since is Anchor.created else "after"
    return f"{amount} {unit} {joiner} {ANCHOR_TEXT[timer.since]}"


# Conditions


@dataclass(frozen=True)
class TextContainsAny:
    words: tuple[str, ...]  # lower-case; matched anywhere in the subject + customer messages


@dataclass(frozen=True)
class ChannelIn:
    channels: frozenset[Channel]


@dataclass(frozen=True)
class ToAddressContains:
    text: str  # lower-case, e.g. "billing@"


@dataclass(frozen=True)
class StatusIn:
    statuses: frozenset[Status]


@dataclass(frozen=True)
class SentimentIn:
    sentiments: frozenset[Sentiment]


@dataclass(frozen=True)
class SlaIn:
    states: frozenset[SlaState]


class FieldOp(StrEnum):
    equals = "equals"
    not_equals = "not_equals"
    is_set = "is_set"
    not_set = "not_set"
    contains = "contains"  # text: any case
    more_than = "more_than"  # numbers, and dates (later than)
    less_than = "less_than"


_VALUELESS = frozenset({FieldOp.is_set, FieldOp.not_set})


@dataclass(frozen=True)
class ContactFieldIs:
    """A contact field's value. The key and value are checked against the workspace's
    contact fields by the service when the rule is saved."""

    key: str
    op: FieldOp
    value: str | int | float | bool | None = None


@dataclass(frozen=True)
class ContactVip:
    value: bool


@dataclass(frozen=True)
class ContactInSegment:
    segment_ids: frozenset[UUID]  # in any of them (with negate: in none of them)
    negate: bool = False


class Since(StrEnum):
    customer_reply = "customer_reply"
    agent_reply = "agent_reply"


class Compare(StrEnum):
    more_than = "more_than"
    less_than = "less_than"


@dataclass(frozen=True)
class TimeSince:
    of: Since
    op: Compare
    minutes: int


@dataclass(frozen=True)
class Snoozed:
    value: bool


@dataclass(frozen=True)
class HasFollowers:
    value: bool


class ReplyBy(StrEnum):
    human = "human"
    ai = "ai"


@dataclass(frozen=True)
class LastReplyBy:
    """Who wrote our last public reply that is not automatic."""

    by: frozenset[ReplyBy]


@dataclass(frozen=True)
class RuleRan:
    """Time-passed rules only: that rule already ran on this ticket for the same moment."""

    rule_id: UUID
    negate: bool = False


# AI Triage (Phase 1). The `ai_*` conditions read what AI Triage stored on the ticket (only
# with Cevanos); the six ticket conditions after them work in every workspace.

AI_FIELDS = ("intent", "category", "urgency", "sentiment", "emotion", "language", "type",
             "team", "tags")  # fmt: skip
CONFIDENCE_MAX_TEXT = "between 0 and 1"
MAX_VALUES = 50


@dataclass(frozen=True)
class AiIntentIn:
    keys: frozenset[str]
    negate: bool = False
    min_confidence: float | None = None


@dataclass(frozen=True)
class AiCategoryIn:
    """The topic, when AI Triage set it."""

    topics: frozenset[str]
    negate: bool = False


@dataclass(frozen=True)
class AiUrgencyIn:
    urgencies: frozenset[Priority]
    min_confidence: float | None = None


@dataclass(frozen=True)
class AiEmotionIn:
    emotions: frozenset[str]
    min_intensity: float | None = None


@dataclass(frozen=True)
class AiConfidence:
    field: str  # one of AI_FIELDS
    op: Compare
    value: float


@dataclass(frozen=True)
class AiNoReplyNeeded:
    value: bool


@dataclass(frozen=True)
class TopicIn:
    topics: frozenset[str]
    negate: bool = False


@dataclass(frozen=True)
class LanguageIn:
    codes: frozenset[str]
    negate: bool = False


@dataclass(frozen=True)
class PriorityIn:
    priorities: frozenset[Priority]
    negate: bool = False


@dataclass(frozen=True)
class TypeIn:
    type_ids: frozenset[UUID]
    negate: bool = False


@dataclass(frozen=True)
class TeamIn:
    team_ids: frozenset[UUID]
    negate: bool = False


@dataclass(frozen=True)
class TagIn:
    tags: frozenset[str]
    all: bool = False  # every tag, not any one


# AI Triage (Phase 2, plan C15-C24). `sla_risk_in` needs no AI (CeDesk works it out).
ESCALATION_REASONS = (
    "legal", "churn", "chargeback", "safety", "press", "repeated_failure", "abuse",
)  # fmt: skip
COMPLEXITY = ("simple", "standard", "complex")
SLA_RISKS = ("low", "medium", "high")
CHANGED_FIELDS = ("intent", "category", "urgency", "sentiment", "emotion", "language",
                  "type_id", "suggested_team_id", "complexity")  # fmt: skip


@dataclass(frozen=True)
class AiEscalation:
    """Escalated (any reason, or one of `reasons`)."""

    reasons: frozenset[str] = frozenset()


@dataclass(frozen=True)
class AiSpam:
    """AI Triage suspects spam (not yet decided by a person)."""

    value: bool = True


@dataclass(frozen=True)
class AiMissingInfo:
    """The checklist has items the customer has not given."""

    value: bool = True


@dataclass(frozen=True)
class AiComplexityIn:
    values: frozenset[str]


@dataclass(frozen=True)
class AiSensitiveData:
    value: bool = True


@dataclass(frozen=True)
class AiTriageChanged:
    """The latest run changed one of these (any, when empty)."""

    fields: frozenset[str] = frozenset()


@dataclass(frozen=True)
class AiReopened:
    """The latest run was for the customer reopening the ticket."""

    value: bool = True


@dataclass(frozen=True)
class AiResolvable:
    """C29: the latest run found a ticket AI can resolve (sure enough, nothing in the way)."""

    value: bool = True


@dataclass(frozen=True)
class SlaRiskIn:
    risks: frozenset[str]


AI_CONDITIONS = (AiIntentIn, AiCategoryIn, AiUrgencyIn, AiEmotionIn, AiConfidence,
                 AiNoReplyNeeded, AiEscalation, AiSpam, AiMissingInfo, AiComplexityIn,
                 AiSensitiveData, AiTriageChanged, AiReopened, AiResolvable)  # fmt: skip


Condition = (
    TextContainsAny
    | ChannelIn
    | ToAddressContains
    | StatusIn
    | SentimentIn
    | SlaIn
    | ContactFieldIs
    | ContactVip
    | ContactInSegment
    | TimeSince
    | Snoozed
    | HasFollowers
    | LastReplyBy
    | RuleRan
    | AiIntentIn
    | AiCategoryIn
    | AiUrgencyIn
    | AiEmotionIn
    | AiConfidence
    | AiNoReplyNeeded
    | AiEscalation
    | AiSpam
    | AiMissingInfo
    | AiComplexityIn
    | AiSensitiveData
    | AiTriageChanged
    | AiReopened
    | AiResolvable
    | SlaRiskIn
    | TopicIn
    | LanguageIn
    | PriorityIn
    | TypeIn
    | TeamIn
    | TagIn
)


# Actions


@dataclass(frozen=True)
class SetType:
    type_id: UUID
    only_if_empty: bool = False  # leave a type an earlier rule or person already set


@dataclass(frozen=True)
class SetTeam:
    team_id: UUID


@dataclass(frozen=True)
class SetPriority:
    priority: Priority
    keep_urgent: bool = False  # "not if Urgent": never lowers an Urgent ticket


@dataclass(frozen=True)
class SetStatus:
    status: Status


@dataclass(frozen=True)
class AddTag:
    tag: str


Change = SetType | SetTeam | SetPriority | SetStatus | AddTag
CHANGES = (SetType, SetTeam, SetPriority, SetStatus, AddTag)  # what macros may use too


@dataclass(frozen=True)
class Snooze:
    minutes: int


@dataclass(frozen=True)
class AddFollower:
    member_id: UUID


@dataclass(frozen=True)
class SendEmail:
    body: str  # placeholders filled when it is sent


@dataclass(frozen=True)
class CallWebhook:
    webhook_id: UUID


@dataclass(frozen=True)
class NotifySupervisors:
    """AI Triage, Phase 2 (C15): the team's Supervisors (else the Admins) get a
    notification; at most once per ticket a day, however often the rule matches."""

    note: str = ""


@dataclass(frozen=True)
class MarkEscalated:
    """AI Triage, Phase 2 (C15, plan 7.x): a rule sets the escalation flag, with the same
    once-a-day notification as AI Triage's. A reason a person cleared stays cleared."""

    reason: str


Action = Change | Snooze | AddFollower | SendEmail | CallWebhook | NotifySupervisors | MarkEscalated
REPEATABLE = (AddTag, AddFollower)  # may appear more than once in a rule

# What an action asks the service to do besides changing the ticket's fields.
Effect = Snooze | AddFollower | SendEmail | CallWebhook | NotifySupervisors | MarkEscalated
OUTWARD = (SendEmail, Snooze)  # can make the next event (a customer's answer, a wake-up)


@dataclass(frozen=True)
class Rule:
    id: UUID
    name: str
    event: Event
    conditions: tuple[Condition, ...]
    actions: tuple[Action, ...]
    timer: Timer | None = None  # time_passed rules only


@dataclass(frozen=True)
class Facts:
    """What conditions look at."""

    text: str  # subject + every customer message
    channel: Channel
    to_address: str | None  # the address the customer wrote to (email tickets)
    sentiment: Sentiment | None
    sla: SlaState | None = None  # the pill's clock; only worked out when a rule asks
    # Plan 5.1. The contact's: VIP, attribute values, and which of the segments the rules
    # name it is in (only those are worked out).
    contact_vip: bool = False
    attributes: Mapping[str, object] = field(default_factory=dict)
    segments: frozenset[UUID] = frozenset()
    now: datetime | None = None
    created_at: datetime | None = None  # the ticket's
    last_customer_at: datetime | None = None
    last_agent_at: datetime | None = None
    # Time-passed rules: the moment this run counts from, who wrote our last reply, and
    # which of the rules `rule_ran` names already ran for that moment.
    anchor_at: datetime | None = None
    last_reply_by: ReplyBy | None = None
    rules_ran: frozenset[UUID] = frozenset()
    # AI Triage: the ticket's topic and language (any source), and what AI Triage stored
    # (only when a fresh result was applied; None otherwise).
    topic: str | None = None
    topic_by_ai: bool = False
    language: str | None = None
    ai_intent: str | None = None
    ai_urgency: str | None = None
    emotion: str | None = None
    emotion_intensity: float | None = None
    ai_confidences: Mapping[str, float] = field(default_factory=dict)
    ai_no_reply_needed: bool | None = None
    # AI Triage, Phase 2 (the ticket's columns and its latest applied run)
    escalation_reasons: frozenset[str] = frozenset()
    escalated: bool = False
    spam_state: str = "none"
    complexity: str | None = None
    sla_risk: str | None = None
    ai_missing_info: bool = False
    ai_sensitive: bool = False
    ai_changed: frozenset[str] = frozenset()
    ai_trigger: str | None = None
    ai_resolvable: bool = False  # Phase 3 (C29)
    # Which words of the text conditions are in `text`, when they were looked up at once
    # (`words_in`); a word not looked up is searched for when a condition asks.
    looked_up: frozenset[str] = frozenset()
    said: frozenset[str] = frozenset()

    @cached_property
    def _lower(self) -> str:
        return self.text.lower()

    def says_any(self, words: Iterable[str]) -> bool:
        return any(w in self.said if w in self.looked_up else w in self._lower for w in words)


def read_part(text: str) -> str:
    """What text conditions read of a ticket: all of it, or the start and the end of a very
    long one (`TEXT_READ_MAX` characters; a customer can write without end)."""
    if len(text) <= TEXT_READ_MAX:
        return text
    half = TEXT_READ_MAX // 2
    return f"{text[:half]} {text[-half:]}"


def words_in(text: str, words: Iterable[str]) -> frozenset[str]:
    lower = text.lower()
    return frozenset(w for w in words if w in lower)


@dataclass(frozen=True)
class Member:
    """Someone an automation may add as a follower: active. `only_team` is set when their
    role sees only one team's tickets."""

    name: str
    only_team: UUID | None = None


@dataclass(frozen=True)
class Targets:
    """Names of what actions point at (for the lines), and only what exists now: ticket
    types, teams, active members, turned-on webhooks (by a label that is not the URL)."""

    types: Mapping[UUID, str] = field(default_factory=dict)
    teams: Mapping[UUID, str] = field(default_factory=dict)
    members: Mapping[UUID, Member] = field(default_factory=dict)
    webhooks: Mapping[UUID, str] = field(default_factory=dict)


@dataclass(frozen=True)
class State:
    """What actions change. Conditions on status see the current state."""

    type_id: UUID | None
    team_id: UUID | None
    priority: Priority
    status: Status
    tags: tuple[str, ...]
    snoozed: bool = False
    followers: frozenset[UUID] = frozenset()
    effects: tuple[Effect, ...] = ()  # for the service to do, in order


@dataclass(frozen=True)
class Applied:
    rule: Rule
    done: tuple[str, ...]  # "Type Refund", "Team Billing", ... one per action that ran


# Reading and checking the stored JSON


def _list(raw: Mapping[str, Any], key: str) -> list[Any]:
    value = raw.get(key)
    if not isinstance(value, list) or not value:
        raise RuleError(f"`{key}` must be a non-empty list.")
    return value


def _enums[E: StrEnum](raw: Mapping[str, Any], key: str, enum: type[E]) -> frozenset[E]:
    try:
        return frozenset(enum(v) for v in _list(raw, key))
    except ValueError as exc:
        allowed = ", ".join(e.value for e in enum)
        raise RuleError(f"`{key}` values must be from: {allowed}.") from exc


def _text(value: Any, what: str, max_len: int = MAX_WORD) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuleError(f"{what} must be text.")
    text = " ".join(value.split()).lower()
    if len(text) > max_len:
        raise RuleError(f"{what} is at most {max_len} characters.")
    return text


def _uuid(value: Any, what: str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise RuleError(f"{what} must be an id.") from exc


def _flag(raw: Mapping[str, Any], key: str) -> bool:
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise RuleError(f"`{key}` is true or false.")
    return value


def parse_condition(raw: Mapping[str, Any]) -> Condition:
    kind = raw.get("kind")
    if kind == "text_contains_any":
        words = _list(raw, "words")
        if len(words) > MAX_WORDS:
            raise RuleError(f"At most {MAX_WORDS} words in one condition.")
        cleaned = tuple(dict.fromkeys(_text(w, "Each word") for w in words))
        return TextContainsAny(cleaned)
    if kind == "channel_in":
        return ChannelIn(_enums(raw, "channels", Channel))
    if kind == "to_address_contains":
        return ToAddressContains(_text(raw.get("text"), "The address text", 254))
    if kind == "status_in":
        return StatusIn(_enums(raw, "statuses", Status))
    if kind == "sentiment_in":
        return SentimentIn(_enums(raw, "sentiments", Sentiment))
    if kind == "sla_in":
        states = _enums(raw, "states", SlaState)
        if not states <= RULE_SLA_STATES:
            raise RuleError(
                "A rule can't test for 'no_reply': it only applies to resolved tickets."
            )
        return SlaIn(states)
    if kind == "contact_field":
        return _contact_field(raw)
    if kind == "contact_vip":
        return ContactVip(_bool(raw, "value"))
    if kind == "contact_in_segment":
        ids = _list(raw, "segment_ids")
        if len(ids) > MAX_SEGMENTS:
            raise RuleError(f"At most {MAX_SEGMENTS} segments in one condition.")
        return ContactInSegment(
            frozenset(_uuid(v, "Each segment id") for v in ids), _flag(raw, "negate")
        )
    if kind == "time_since":
        try:
            of = Since(str(raw.get("of")))
        except ValueError as exc:
            raise RuleError("`of` is customer_reply or agent_reply.") from exc
        try:
            op = Compare(str(raw.get("op")))
        except ValueError as exc:
            raise RuleError("`op` is more_than or less_than.") from exc
        return TimeSince(of, op, _minutes(raw))
    if kind == "snoozed":
        return Snoozed(_bool(raw, "value"))
    if kind == "has_followers":
        return HasFollowers(_bool(raw, "value"))
    if kind == "last_reply_by":
        return LastReplyBy(_enums(raw, "by", ReplyBy))
    if kind == "rule_ran":
        return RuleRan(_uuid(raw.get("rule_id"), "rule_id"), _flag(raw, "negate"))
    found = _parse_triage(kind, raw)
    if found is not None:
        return found
    raise RuleError(f"A condition kind is one of: {', '.join(CONDITION_KINDS)}.")


CONDITION_KINDS = (
    "text_contains_any", "channel_in", "to_address_contains", "status_in", "sentiment_in",
    "sla_in", "contact_field", "contact_vip", "contact_in_segment", "time_since", "snoozed",
    "has_followers", "last_reply_by", "rule_ran", "ai_intent_in", "ai_category_in",
    "ai_urgency_in", "ai_emotion_in", "ai_confidence", "ai_no_reply_needed", "topic_in",
    "language_in", "priority_in", "type_in", "team_in", "tag_in", "ai_escalation", "ai_spam",
    "ai_missing_info", "ai_complexity_in", "ai_sensitive_data", "ai_triage_changed",
    "ai_reopened", "sla_risk_in", "ai_resolvable",
)  # fmt: skip


def _keys(raw: Mapping[str, Any], key: str, what: str, max_len: int = 80) -> frozenset[str]:
    values = _list(raw, key)
    if len(values) > MAX_VALUES:
        raise RuleError(f"At most {MAX_VALUES} values in one condition.")
    out: set[str] = set()
    for v in values:
        if not isinstance(v, str) or not v.strip() or len(v.strip()) > max_len:
            raise RuleError(f"Each {what} is text of 1-{max_len} characters.")
        out.add(v.strip())
    return frozenset(out)


def _share(raw: Mapping[str, Any], key: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise RuleError(f"`{key}` is a number {CONFIDENCE_MAX_TEXT}.")
    return float(value)


def _parse_triage(kind: object, raw: Mapping[str, Any]) -> Condition | None:
    if kind == "ai_intent_in":
        return AiIntentIn(_keys(raw, "intents", "intent key", 40), _flag(raw, "negate"),
                          _share(raw, "min_confidence"))  # fmt: skip
    if kind == "ai_category_in":
        return AiCategoryIn(_keys(raw, "topics", "topic"), _flag(raw, "negate"))
    if kind == "ai_urgency_in":
        return AiUrgencyIn(_enums(raw, "urgencies", Priority), _share(raw, "min_confidence"))
    if kind == "ai_emotion_in":
        return AiEmotionIn(_keys(raw, "emotions", "emotion", 40), _share(raw, "min_intensity"))
    if kind == "ai_confidence":
        name = raw.get("field")
        if name not in AI_FIELDS:
            raise RuleError(f"`field` is one of: {', '.join(AI_FIELDS)}.")
        try:
            op = Compare(str(raw.get("op")))
        except ValueError as exc:
            raise RuleError("`op` is more_than or less_than.") from exc
        value = _share(raw, "value")
        if value is None:
            raise RuleError(f"`value` is a number {CONFIDENCE_MAX_TEXT}.")
        return AiConfidence(str(name), op, value)
    if kind == "ai_no_reply_needed":
        return AiNoReplyNeeded(_bool(raw, "value"))
    if kind == "ai_escalation":
        reasons = _keys(raw, "reasons", "reason", 40) if raw.get("reasons") else frozenset()
        if not reasons <= set(ESCALATION_REASONS):
            raise RuleError(f"`reasons`: any of {', '.join(ESCALATION_REASONS)}.")
        return AiEscalation(reasons)
    if kind == "ai_spam":
        return AiSpam(_bool_or(raw, "value", True))
    if kind == "ai_missing_info":
        return AiMissingInfo(_bool_or(raw, "value", True))
    if kind == "ai_sensitive_data":
        return AiSensitiveData(_bool_or(raw, "value", True))
    if kind == "ai_reopened":
        return AiReopened(_bool_or(raw, "value", True))
    if kind == "ai_resolvable":
        return AiResolvable(_bool_or(raw, "value", True))
    if kind == "ai_complexity_in":
        values = _keys(raw, "values", "complexity", 20)
        if not values or not values <= set(COMPLEXITY):
            raise RuleError(f"`values`: any of {', '.join(COMPLEXITY)}.")
        return AiComplexityIn(values)
    if kind == "ai_triage_changed":
        fields = _keys(raw, "fields", "field", 40) if raw.get("fields") else frozenset()
        if not fields <= set(CHANGED_FIELDS):
            raise RuleError(f"`fields`: any of {', '.join(CHANGED_FIELDS)}.")
        return AiTriageChanged(fields)
    if kind == "sla_risk_in":
        risks = _keys(raw, "risks", "risk", 10)
        if not risks or not risks <= set(SLA_RISKS):
            raise RuleError(f"`risks`: any of {', '.join(SLA_RISKS)}.")
        return SlaRiskIn(risks)
    if kind == "topic_in":
        return TopicIn(_keys(raw, "topics", "topic"), _flag(raw, "negate"))
    if kind == "language_in":
        codes = _keys(raw, "languages", "language code", 20)
        if not all(LANGUAGE.match(c) for c in codes):
            raise RuleError("Each language is a code such as en, es or pt-BR.")
        return LanguageIn(frozenset(c.lower() for c in codes), _flag(raw, "negate"))
    if kind == "priority_in":
        return PriorityIn(_enums(raw, "priorities", Priority), _flag(raw, "negate"))
    if kind == "type_in":
        ids = _list(raw, "type_ids")
        return TypeIn(frozenset(_uuid(v, "Each type id") for v in ids[:MAX_VALUES]),
                      _flag(raw, "negate"))  # fmt: skip
    if kind == "team_in":
        ids = _list(raw, "team_ids")
        return TeamIn(frozenset(_uuid(v, "Each team id") for v in ids[:MAX_VALUES]),
                      _flag(raw, "negate"))  # fmt: skip
    if kind == "tag_in":
        tags = _keys(raw, "tags", "tag", 50)
        return TagIn(frozenset(t.lower() for t in tags), _flag(raw, "all"))
    return None


ACTION_KINDS = (
    "set_type", "set_team", "set_priority", "set_status", "add_tag", "snooze", "add_follower",
    "send_email", "call_webhook", "notify_supervisors", "mark_escalated",
)  # fmt: skip


def _bool(raw: Mapping[str, Any], key: str) -> bool:
    value = raw.get(key)
    if not isinstance(value, bool):
        raise RuleError(f"`{key}` is true or false.")
    return value


def _bool_or(raw: Mapping[str, Any], key: str, default: bool) -> bool:
    return default if raw.get(key) is None else _bool(raw, key)


def _minutes(raw: Mapping[str, Any]) -> int:
    value = raw.get("minutes")
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_MINUTES:
        raise RuleError(f"`minutes` is a whole number from 1 to {MAX_MINUTES}.")
    return value


def _contact_field(raw: Mapping[str, Any]) -> ContactFieldIs:
    key = raw.get("key")
    if not isinstance(key, str) or not re.match(r"^[a-z][a-z0-9_]{0,39}$", key):
        raise RuleError("`key` is a contact field's key.")
    try:
        op = FieldOp(str(raw.get("op")))
    except ValueError as exc:
        raise RuleError(f"`op` is one of: {', '.join(o.value for o in FieldOp)}.") from exc
    value = raw.get("value")
    if op in _VALUELESS:
        return ContactFieldIs(key, op)
    if value is None or isinstance(value, list | dict) or value == "":
        raise RuleError(f"A contact_field condition with {op.value} needs a value.")
    if isinstance(value, str):
        value = value.strip()
        if len(value) > VALUE_MAX:
            raise RuleError(f"A value is at most {VALUE_MAX} characters.")
    if op is FieldOp.contains and not isinstance(value, str):
        raise RuleError("contains takes text.")
    if op in (FieldOp.more_than, FieldOp.less_than) and (
        isinstance(value, bool) or not isinstance(value, int | float | str)
    ):
        raise RuleError(f"{op.value} takes a number or a date.")
    return ContactFieldIs(key, op, value)


def parse_action(raw: Mapping[str, Any]) -> Action:
    kind = raw.get("kind")
    if kind == "set_type":
        return SetType(_uuid(raw.get("type_id"), "type_id"), _flag(raw, "only_if_empty"))
    if kind == "set_team":
        return SetTeam(_uuid(raw.get("team_id"), "team_id"))
    if kind == "set_priority":
        try:
            priority = Priority(str(raw.get("priority")))
        except ValueError as exc:
            raise RuleError("priority is urgent, high, medium or low.") from exc
        return SetPriority(priority, _flag(raw, "keep_urgent"))
    if kind == "set_status":
        try:
            status = Status(str(raw.get("status")))
        except ValueError as exc:
            raise RuleError("status is open, pending or resolved.") from exc
        return SetStatus(status)
    if kind == "add_tag":
        tag = str(raw.get("tag") or "").strip().lower().replace(" ", "-")
        if not TAG.match(tag):
            raise RuleError("A tag is 1-40 letters, digits, - or _.")
        return AddTag(tag)
    if kind == "snooze":
        return Snooze(_minutes(raw))
    if kind == "add_follower":
        return AddFollower(_uuid(raw.get("member_id"), "member_id"))
    if kind == "send_email":
        body = raw.get("body")
        if not isinstance(body, str) or not body.strip():
            raise RuleError("send_email needs its text (`body`).")
        if len(body.strip()) > EMAIL_MAX:
            raise RuleError(f"An automatic email is at most {EMAIL_MAX} characters.")
        return SendEmail(body.strip())
    if kind == "call_webhook":
        return CallWebhook(_uuid(raw.get("webhook_id"), "webhook_id"))
    if kind == "notify_supervisors":
        note = raw.get("note") or ""
        if not isinstance(note, str) or len(note.strip()) > NOTE_MAX:
            raise RuleError(f"`note` is text of at most {NOTE_MAX} characters.")
        return NotifySupervisors(note.strip())
    if kind == "mark_escalated":
        reason = raw.get("reason")
        if reason not in ESCALATION_REASONS:
            raise RuleError(f"`reason`: one of {', '.join(ESCALATION_REASONS)}.")
        return MarkEscalated(str(reason))
    raise RuleError(f"An action kind is one of: {', '.join(ACTION_KINDS)}.")


def parse_rule(
    rule_id: UUID,
    name: str,
    event: str,
    conditions: Sequence[Mapping[str, Any]],
    actions: Sequence[Mapping[str, Any]],
    timer: object = None,
) -> Rule:
    try:
        when = Event(event)
    except ValueError as exc:
        raise RuleError(f"event is {EVENTS_TEXT}.") from exc
    if when is Event.time_passed and timer is None:
        raise RuleError("A time_passed rule needs a `timer`.")
    if when is not Event.time_passed and timer is not None:
        raise RuleError("Only a time_passed rule has a `timer`.")
    parsed_timer = parse_timer(timer) if timer is not None else None
    if not 1 <= len(conditions) <= MAX_PARTS:
        raise RuleError(f"A rule has 1-{MAX_PARTS} conditions.")
    if not 1 <= len(actions) <= MAX_PARTS:
        raise RuleError(f"A rule has 1-{MAX_PARTS} actions.")
    parsed_actions = tuple(parse_action(a) for a in actions)
    kinds = [type(a) for a in parsed_actions if not isinstance(a, REPEATABLE)]
    if len(kinds) != len(set(kinds)):
        raise RuleError(
            "Each action kind appears once per rule (add_tag and add_follower may repeat)."
        )
    parsed_conditions = tuple(parse_condition(c) for c in conditions)
    check_conditions(when, parsed_conditions)
    return Rule(rule_id, name.strip(), when, parsed_conditions, parsed_actions, parsed_timer)


def check_conditions(when: Event, conditions: Sequence[Condition]) -> None:
    """What can't be asked on this event (a flow's condition steps too)."""
    if when is Event.created and any(isinstance(c, SlaIn) for c in conditions):
        raise RuleError("A new ticket's SLA has only just started: use sla_in on a reply "
                        "or on sla_breached.")  # fmt: skip
    if when is Event.created and any(isinstance(c, AI_CONDITIONS) for c in conditions):
        raise RuleError("AI Triage runs after a ticket is created: use the AI conditions "
                        "on ai_triaged (When AI Triage finishes).")  # fmt: skip
    if when is not Event.time_passed and any(isinstance(c, RuleRan) for c in conditions):
        raise RuleError("rule_ran is only for time_passed rules (it asks about the same "
                        "moment the timer counts from).")  # fmt: skip


def rules_named(conditions: Sequence[Condition]) -> frozenset[UUID]:
    """The rules `rule_ran` conditions ask about."""
    return frozenset(c.rule_id for c in conditions if isinstance(c, RuleRan))


def needs_sla(rules: Sequence[Rule]) -> bool:
    """Whether any rule reads the SLA (worked out only then)."""
    return any(isinstance(c, SlaIn) for r in rules for c in r.conditions)


def segments_named(conditions: Sequence[Condition]) -> frozenset[UUID]:
    """The segments these conditions ask about (only those are worked out)."""
    return frozenset(
        s for c in conditions if isinstance(c, ContactInSegment) for s in c.segment_ids
    )


def stored_condition(c: Condition) -> dict[str, Any]:
    """The JSON kept in the database: checked and in one fixed shape."""
    if isinstance(c, TextContainsAny):
        return {"kind": "text_contains_any", "words": list(c.words)}
    if isinstance(c, ChannelIn):
        return {"kind": "channel_in", "channels": sorted(x.value for x in c.channels)}
    if isinstance(c, ToAddressContains):
        return {"kind": "to_address_contains", "text": c.text}
    if isinstance(c, StatusIn):
        return {"kind": "status_in", "statuses": sorted(x.value for x in c.statuses)}
    if isinstance(c, SlaIn):
        return {"kind": "sla_in", "states": sorted(x.value for x in c.states)}
    if isinstance(c, ContactFieldIs):
        out: dict[str, Any] = {"kind": "contact_field", "key": c.key, "op": c.op.value}
        if c.op not in _VALUELESS:
            out["value"] = c.value
        return out
    if isinstance(c, ContactVip):
        return {"kind": "contact_vip", "value": c.value}
    if isinstance(c, ContactInSegment):
        return {
            "kind": "contact_in_segment",
            "segment_ids": sorted(str(x) for x in c.segment_ids),
            "negate": c.negate,
        }
    if isinstance(c, TimeSince):
        return {"kind": "time_since", "of": c.of.value, "op": c.op.value, "minutes": c.minutes}
    if isinstance(c, Snoozed):
        return {"kind": "snoozed", "value": c.value}
    if isinstance(c, HasFollowers):
        return {"kind": "has_followers", "value": c.value}
    if isinstance(c, LastReplyBy):
        return {"kind": "last_reply_by", "by": sorted(x.value for x in c.by)}
    if isinstance(c, RuleRan):
        return {"kind": "rule_ran", "rule_id": str(c.rule_id), "negate": c.negate}
    if isinstance(c, SentimentIn):
        return {"kind": "sentiment_in", "sentiments": sorted(x.value for x in c.sentiments)}
    found = _stored_triage(c)
    assert found is not None
    return found


def _stored_triage(c: Condition) -> dict[str, Any] | None:
    if isinstance(c, AiIntentIn):
        out: dict[str, Any] = {"kind": "ai_intent_in", "intents": sorted(c.keys),
                               "negate": c.negate}  # fmt: skip
        if c.min_confidence is not None:
            out["min_confidence"] = c.min_confidence
        return out
    if isinstance(c, AiCategoryIn):
        return {"kind": "ai_category_in", "topics": sorted(c.topics), "negate": c.negate}
    if isinstance(c, AiUrgencyIn):
        out = {"kind": "ai_urgency_in", "urgencies": sorted(x.value for x in c.urgencies)}
        if c.min_confidence is not None:
            out["min_confidence"] = c.min_confidence
        return out
    if isinstance(c, AiEmotionIn):
        out = {"kind": "ai_emotion_in", "emotions": sorted(c.emotions)}
        if c.min_intensity is not None:
            out["min_intensity"] = c.min_intensity
        return out
    if isinstance(c, AiConfidence):
        return {"kind": "ai_confidence", "field": c.field, "op": c.op.value, "value": c.value}
    if isinstance(c, AiNoReplyNeeded):
        return {"kind": "ai_no_reply_needed", "value": c.value}
    if isinstance(c, AiEscalation):
        return {"kind": "ai_escalation", "reasons": sorted(c.reasons)}
    if isinstance(c, AiSpam):
        return {"kind": "ai_spam", "value": c.value}
    if isinstance(c, AiMissingInfo):
        return {"kind": "ai_missing_info", "value": c.value}
    if isinstance(c, AiSensitiveData):
        return {"kind": "ai_sensitive_data", "value": c.value}
    if isinstance(c, AiReopened):
        return {"kind": "ai_reopened", "value": c.value}
    if isinstance(c, AiResolvable):
        return {"kind": "ai_resolvable", "value": c.value}
    if isinstance(c, AiComplexityIn):
        return {"kind": "ai_complexity_in", "values": sorted(c.values)}
    if isinstance(c, AiTriageChanged):
        return {"kind": "ai_triage_changed", "fields": sorted(c.fields)}
    if isinstance(c, SlaRiskIn):
        return {"kind": "sla_risk_in", "risks": sorted(c.risks)}
    if isinstance(c, TopicIn):
        return {"kind": "topic_in", "topics": sorted(c.topics), "negate": c.negate}
    if isinstance(c, LanguageIn):
        return {"kind": "language_in", "languages": sorted(c.codes), "negate": c.negate}
    if isinstance(c, PriorityIn):
        return {"kind": "priority_in", "priorities": sorted(x.value for x in c.priorities),
                "negate": c.negate}  # fmt: skip
    if isinstance(c, TypeIn):
        return {"kind": "type_in", "type_ids": sorted(str(x) for x in c.type_ids),
                "negate": c.negate}  # fmt: skip
    if isinstance(c, TeamIn):
        return {"kind": "team_in", "team_ids": sorted(str(x) for x in c.team_ids),
                "negate": c.negate}  # fmt: skip
    if isinstance(c, TagIn):
        return {"kind": "tag_in", "tags": sorted(c.tags), "all": c.all}
    return None


def stored_action(a: Action) -> dict[str, Any]:
    if isinstance(a, SetType):
        return {"kind": "set_type", "type_id": str(a.type_id), "only_if_empty": a.only_if_empty}
    if isinstance(a, SetTeam):
        return {"kind": "set_team", "team_id": str(a.team_id)}
    if isinstance(a, SetPriority):
        return {"kind": "set_priority", "priority": a.priority.value, "keep_urgent": a.keep_urgent}
    if isinstance(a, SetStatus):
        return {"kind": "set_status", "status": a.status.value}
    if isinstance(a, Snooze):
        return {"kind": "snooze", "minutes": a.minutes}
    if isinstance(a, AddFollower):
        return {"kind": "add_follower", "member_id": str(a.member_id)}
    if isinstance(a, SendEmail):
        return {"kind": "send_email", "body": a.body}
    if isinstance(a, CallWebhook):
        return {"kind": "call_webhook", "webhook_id": str(a.webhook_id)}
    if isinstance(a, NotifySupervisors):
        return {"kind": "notify_supervisors", "note": a.note}
    if isinstance(a, MarkEscalated):
        return {"kind": "mark_escalated", "reason": a.reason}
    return {"kind": "add_tag", "tag": a.tag}


# Running


def matches(condition: Condition, facts: Facts, state: State) -> bool:
    if isinstance(condition, TextContainsAny):
        return facts.says_any(condition.words)
    if isinstance(condition, ChannelIn):
        return facts.channel in condition.channels
    if isinstance(condition, ToAddressContains):
        return facts.to_address is not None and condition.text in facts.to_address.lower()
    if isinstance(condition, StatusIn):
        return state.status in condition.statuses
    if isinstance(condition, SlaIn):
        return facts.sla is not None and facts.sla in condition.states
    if isinstance(condition, ContactFieldIs):
        return field_matches(condition, facts.attributes.get(condition.key))
    if isinstance(condition, ContactVip):
        return facts.contact_vip is condition.value
    if isinstance(condition, ContactInSegment):
        inside = bool(condition.segment_ids & facts.segments)
        return inside is not condition.negate
    if isinstance(condition, TimeSince):
        return _since_matches(condition, facts)
    if isinstance(condition, Snoozed):
        return state.snoozed is condition.value
    if isinstance(condition, HasFollowers):
        return bool(state.followers) is condition.value
    if isinstance(condition, LastReplyBy):
        return facts.last_reply_by is not None and facts.last_reply_by in condition.by
    if isinstance(condition, RuleRan):
        return (condition.rule_id in facts.rules_ran) is not condition.negate
    if isinstance(condition, SentimentIn):
        return facts.sentiment is not None and facts.sentiment in condition.sentiments
    found = _matches_triage(condition, facts, state)
    assert found is not None
    return found


def _confident(facts: Facts, name: str, at_least: float | None) -> bool:
    if at_least is None:
        return True
    value = facts.ai_confidences.get(name)
    return value is not None and value >= at_least


def _matches_triage(condition: Condition, facts: Facts, state: State) -> bool | None:
    """None: not an AI Triage or ticket condition."""
    if isinstance(condition, AiIntentIn):
        if facts.ai_intent is None:
            return False  # no AI result: neither in nor "not in" matches
        inside = facts.ai_intent in condition.keys
        return inside is not condition.negate and _confident(
            facts, "intent", condition.min_confidence
        )
    if isinstance(condition, AiCategoryIn):
        if not facts.topic_by_ai or facts.topic is None:
            return False
        return (facts.topic in condition.topics) is not condition.negate
    if isinstance(condition, AiUrgencyIn):
        return (
            facts.ai_urgency is not None
            and Priority(facts.ai_urgency) in condition.urgencies
            and _confident(facts, "urgency", condition.min_confidence)
        )
    if isinstance(condition, AiEmotionIn):
        if facts.emotion is None or facts.emotion not in condition.emotions:
            return False
        if condition.min_intensity is None:
            return True
        return facts.emotion_intensity is not None and (
            facts.emotion_intensity >= condition.min_intensity
        )
    if isinstance(condition, AiConfidence):
        value = facts.ai_confidences.get(condition.field)
        if value is None:
            return False
        if condition.op is Compare.more_than:
            return value > condition.value
        return value < condition.value
    if isinstance(condition, AiNoReplyNeeded):
        return facts.ai_no_reply_needed is not None and (
            facts.ai_no_reply_needed is condition.value
        )
    if isinstance(condition, AiEscalation):
        if not facts.escalated:
            return False
        return not condition.reasons or bool(condition.reasons & facts.escalation_reasons)
    if isinstance(condition, AiSpam):
        return (facts.spam_state == "suspected") is condition.value
    if isinstance(condition, AiMissingInfo):
        return facts.ai_missing_info is condition.value
    if isinstance(condition, AiSensitiveData):
        return facts.ai_sensitive is condition.value
    if isinstance(condition, AiReopened):
        return (facts.ai_trigger == "reopen") is condition.value
    if isinstance(condition, AiResolvable):
        return facts.ai_resolvable is condition.value
    if isinstance(condition, AiComplexityIn):
        return facts.complexity in condition.values
    if isinstance(condition, AiTriageChanged):
        if not facts.ai_changed:
            return False
        return not condition.fields or bool(condition.fields & facts.ai_changed)
    if isinstance(condition, SlaRiskIn):
        return facts.sla_risk in condition.risks
    if isinstance(condition, TopicIn):
        return (facts.topic in condition.topics) is not condition.negate
    if isinstance(condition, LanguageIn):
        code = (facts.language or "").lower()
        inside = code in condition.codes or code.split("-")[0] in condition.codes
        return inside is not condition.negate
    if isinstance(condition, PriorityIn):
        return (state.priority in condition.priorities) is not condition.negate
    if isinstance(condition, TypeIn):
        return (state.type_id in condition.type_ids) is not condition.negate
    if isinstance(condition, TeamIn):
        return (state.team_id in condition.team_ids) is not condition.negate
    if isinstance(condition, TagIn):
        have = {t.lower() for t in state.tags}
        return condition.tags <= have if condition.all else bool(condition.tags & have)
    return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def field_matches(c: ContactFieldIs, value: object) -> bool:
    """A missing or empty value matches only not_set (and not_equals)."""
    empty = value is None or value == ""
    if c.op is FieldOp.is_set:
        return not empty
    if c.op is FieldOp.not_set:
        return empty
    if c.op is FieldOp.not_equals:
        return empty or not _same(value, c.value)
    if empty:
        return False
    if c.op is FieldOp.equals:
        return _same(value, c.value)
    if c.op is FieldOp.contains:
        return str(c.value).lower() in str(value).lower()
    # more_than / less_than: dates (YYYY-MM-DD) compare as text, numbers as numbers.
    if isinstance(value, str) and isinstance(c.value, str) and _ISO_DAY.match(value):
        return value > c.value if c.op is FieldOp.more_than else value < c.value
    mine, theirs = _number(value), _number(c.value)
    if mine is None or theirs is None:
        return False
    return mine > theirs if c.op is FieldOp.more_than else mine < theirs


_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _same(value: object, wanted: object) -> bool:
    if isinstance(value, bool) or isinstance(wanted, bool):
        return value is wanted
    if isinstance(value, str) and isinstance(wanted, str):
        return value.lower() == wanted.lower()
    mine, theirs = _number(value), _number(wanted)
    return mine is not None and mine == theirs


def _since_matches(c: TimeSince, facts: Facts) -> bool:
    last = facts.last_customer_at if c.of is Since.customer_reply else facts.last_agent_at
    last = last or facts.created_at
    if last is None or facts.now is None:
        return False
    gone = facts.now - last
    limit = timedelta(minutes=c.minutes)
    return gone > limit if c.op is Compare.more_than else gone < limit


def act(
    action: Action,
    state: State,
    types: Mapping[UUID, str],
    teams: Mapping[UUID, str],
    targets: Targets | None = None,
) -> tuple[State, str | None]:
    """The new state and what to say about it; None when the action could not run or
    changed nothing (the ticket already had that value). The plan 5.1 actions add an
    effect for the service to carry out."""
    if isinstance(
        action, Snooze | AddFollower | SendEmail | CallWebhook | NotifySupervisors | MarkEscalated
    ):
        return _effect(action, state, targets or Targets())
    if isinstance(action, SetType):
        if action.type_id not in types or action.type_id == state.type_id:
            return state, None
        if action.only_if_empty and state.type_id is not None:
            return state, None
        return replace(state, type_id=action.type_id), f"Type {types[action.type_id]}"
    if isinstance(action, SetTeam):
        if action.team_id not in teams or action.team_id == state.team_id:
            return state, None
        return replace(state, team_id=action.team_id), f"Team {teams[action.team_id]}"
    if isinstance(action, SetPriority):
        if action.priority is state.priority:
            return state, None
        if action.keep_urgent and state.priority is Priority.urgent:
            return state, None
        return replace(state, priority=action.priority), f"Priority {title(action.priority)}"
    if isinstance(action, SetStatus):
        if action.status is state.status:
            return state, None
        return replace(state, status=action.status), f"Status {title(action.status)}"
    if action.tag in state.tags or len(state.tags) >= MAX_TAGS:
        return state, None
    return replace(state, tags=(*state.tags, action.tag)), f"Tag {action.tag}"


def minutes_text(minutes: int) -> str:
    """`90` -> `1 h 30 min`, `2880` -> `2 days`."""
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    if days:
        parts.append(f"{days} day" + ("s" if days != 1 else ""))
    if hours:
        parts.append(f"{hours} h")
    if mins:
        parts.append(f"{mins} min")
    return " ".join(parts)


def _effect(
    action: Snooze | AddFollower | SendEmail | CallWebhook | NotifySupervisors | MarkEscalated,
    state: State,
    targets: Targets,
) -> tuple[State, str | None]:
    if isinstance(action, Snooze):
        if state.status is Status.resolved:
            return state, None  # a resolved ticket can't be snoozed
        changed = replace(
            state, status=Status.pending, snoozed=True, effects=(*state.effects, action)
        )
        return changed, f"Snoozed for {minutes_text(action.minutes)}"
    if isinstance(action, AddFollower):
        member = targets.members.get(action.member_id)
        if member is None or action.member_id in state.followers:
            return state, None
        if member.only_team is not None and member.only_team != state.team_id:
            return state, None  # their role can't see this ticket
        changed = replace(
            state,
            followers=state.followers | {action.member_id},
            effects=(*state.effects, action),
        )
        return changed, f"Follower {member.name}"
    if isinstance(action, SendEmail):
        return replace(state, effects=(*state.effects, action)), "Email to the customer"
    if isinstance(action, NotifySupervisors):
        return replace(state, effects=(*state.effects, action)), "Supervisors notified"
    if isinstance(action, MarkEscalated):
        return replace(state, effects=(*state.effects, action)), f"Escalated ({action.reason})"
    label = targets.webhooks.get(action.webhook_id)
    if label is None:
        return state, None  # deleted or turned off
    return replace(state, effects=(*state.effects, action)), f"Webhook {label}"


def matched(rule: Rule, facts: Facts, state: State) -> bool:
    return all(matches(c, facts, state) for c in rule.conditions)


def apply_actions(
    actions: Sequence[Action], state: State, targets: Targets
) -> tuple[State, list[str]]:
    """Every action in order; what each one that did something says."""
    done: list[str] = []
    for action in actions:
        state, said = act(action, state, targets.types, targets.teams, targets)
        if said:
            done.append(said)
    return state, done


@dataclass(frozen=True)
class Explained:
    """Test mode (plan 5.5): each condition and whether it matched, then what each action
    would say (None: it would change nothing)."""

    conditions: list[tuple[dict[str, Any], bool, str]]  # condition, matched, why
    matched: bool
    actions: list[tuple[dict[str, Any], str | None]]
    state: State


def _name(value: object) -> str:
    return str(getattr(value, "value", value))


def _span(delta: timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 2880:
        return f"{minutes // 60} h"
    return f"{minutes // 1440} days"


def why(condition: Condition, facts: Facts, state: State) -> str:
    """What the ticket actually has, in a few plain words, for test mode ("the ticket is
    not snoozed"). Says the fact, not the verdict, so it reads right for a pass or a fail."""
    if isinstance(condition, TextContainsAny):
        hit = facts.says_any(condition.words)
        return "the message has one of the words" if hit else "the message has none of the words"
    if isinstance(condition, ChannelIn):
        return f"the channel is {_name(facts.channel)}"
    if isinstance(condition, ToAddressContains):
        return f"the customer wrote to {facts.to_address or 'no address'}"
    if isinstance(condition, StatusIn):
        return f"the ticket is {_name(state.status)}"
    if isinstance(condition, SlaIn):
        return f"the SLA is {_name(facts.sla) if facts.sla is not None else 'not running'}"
    if isinstance(condition, ContactFieldIs):
        value = facts.attributes.get(condition.key)
        shown = "empty" if value is None or value == "" else str(value)
        return f"the customer's {condition.key} is {shown}"
    if isinstance(condition, ContactVip):
        return "the customer is VIP" if facts.contact_vip else "the customer is not VIP"
    if isinstance(condition, ContactInSegment):
        inside = bool(condition.segment_ids & facts.segments)
        return "the customer is in those segments" if inside else "the customer is not in them"
    if isinstance(condition, TimeSince):
        last = (
            facts.last_customer_at if condition.of is Since.customer_reply else facts.last_agent_at
        )
        last = last or facts.created_at
        who = "customer" if condition.of is Since.customer_reply else "agent"
        if last is None or facts.now is None:
            return f"there is no {who} reply time to count from"
        return f"{_span(facts.now - last)} since the last {who} reply"
    if isinstance(condition, Snoozed):
        return "the ticket is snoozed" if state.snoozed else "the ticket is not snoozed"
    if isinstance(condition, HasFollowers):
        return "the ticket has followers" if state.followers else "the ticket has no followers"
    if isinstance(condition, LastReplyBy):
        if facts.last_reply_by is None:
            return "there is no reply from us yet"
        who = "the AI" if facts.last_reply_by is ReplyBy.ai else "a person"
        return f"our last reply was by {who}"
    if isinstance(condition, RuleRan):
        if condition.rule_id in facts.rules_ran:
            return "that rule already ran for this moment"
        return "that rule has not run for this moment"
    if isinstance(condition, SentimentIn):
        shown = _name(facts.sentiment) if facts.sentiment is not None else "unknown"
        return f"the sentiment is {shown}"
    found = _why_triage(condition, facts, state)
    assert found is not None
    return found


def _pct(value: float | None) -> str:
    return "unknown" if value is None else f"{round(value * 100)}%"


def _why_triage(condition: Condition, facts: Facts, state: State) -> str | None:
    if isinstance(condition, AiIntentIn):
        if facts.ai_intent is None:
            return "no AI Triage result yet for this ticket"
        return (f"AI Triage says the intent is {facts.ai_intent} "
                f"({_pct(facts.ai_confidences.get('intent'))} sure)")  # fmt: skip
    if isinstance(condition, AiCategoryIn):
        if not facts.topic_by_ai:
            return "AI Triage has not set the topic"
        return f"AI Triage set the topic to {facts.topic}"
    if isinstance(condition, AiUrgencyIn):
        if facts.ai_urgency is None:
            return "no AI urgency for this ticket"
        return (f"AI Triage says the urgency is {facts.ai_urgency} "
                f"({_pct(facts.ai_confidences.get('urgency'))} sure)")  # fmt: skip
    if isinstance(condition, AiEmotionIn):
        if facts.emotion is None:
            return "no AI emotion for this ticket"
        return f"AI Triage says the customer is {facts.emotion}"
    if isinstance(condition, AiConfidence):
        return (f"the AI is {_pct(facts.ai_confidences.get(condition.field))} sure of the "
                f"{condition.field}")  # fmt: skip
    if isinstance(condition, AiEscalation):
        return (f"escalated: {', '.join(sorted(facts.escalation_reasons)) or 'yes'}"
                if facts.escalated else "not escalated")  # fmt: skip
    if isinstance(condition, AiSpam):
        return f"spam: {facts.spam_state}"
    if isinstance(condition, AiMissingInfo):
        return "information is missing" if facts.ai_missing_info else "nothing is missing"
    if isinstance(condition, AiSensitiveData):
        return "sensitive data found" if facts.ai_sensitive else "no sensitive data found"
    if isinstance(condition, AiReopened):
        return f"the last AI Triage run was for: {facts.ai_trigger or 'none'}"
    if isinstance(condition, AiResolvable):
        return "AI can resolve it" if facts.ai_resolvable else "AI can't resolve it alone"
    if isinstance(condition, AiComplexityIn):
        return f"the complexity is {facts.complexity or 'not set'}"
    if isinstance(condition, AiTriageChanged):
        return f"AI Triage changed: {', '.join(sorted(facts.ai_changed)) or 'nothing'}"
    if isinstance(condition, SlaRiskIn):
        return f"the SLA risk is {facts.sla_risk or 'not worked out'}"
    if isinstance(condition, AiNoReplyNeeded):
        if facts.ai_no_reply_needed is None:
            return "AI Triage did not say whether a reply is needed"
        return (
            "AI Triage says no reply is needed"
            if facts.ai_no_reply_needed
            else "AI Triage says a reply is needed"
        )
    if isinstance(condition, TopicIn):
        return f"the topic is {facts.topic or 'not set'}"
    if isinstance(condition, LanguageIn):
        return f"the language is {facts.language or 'unknown'}"
    if isinstance(condition, PriorityIn):
        return f"the priority is {_name(state.priority)}"
    if isinstance(condition, TypeIn):
        return "the ticket has a type" if state.type_id else "the ticket has no type"
    if isinstance(condition, TeamIn):
        return "the ticket has a team" if state.team_id else "the ticket has no team"
    if isinstance(condition, TagIn):
        return f"the ticket's tags are {', '.join(state.tags) or 'none'}"
    return None


def explain(rule: Rule, facts: Facts, state: State, targets: Targets) -> Explained:
    checks = [
        (stored_condition(c), matches(c, facts, state), why(c, facts, state))
        for c in rule.conditions
    ]
    ok = all(m for _, m, _ in checks)
    would: list[tuple[dict[str, Any], str | None]] = []
    if ok:
        for action in rule.actions:
            state, said = act(action, state, targets.types, targets.teams, targets)
            would.append((stored_action(action), said))
    return Explained(checks, ok, would, state)


# Rule checks: what every enabled rule did on a ticket for one event


class CheckOutcome(StrEnum):
    ran = "ran"  # it changed something
    no_change = "no_change"  # it matched; there was nothing to change
    blocked = "blocked"  # it matched; a safeguard stopped it
    no_match = "no_match"  # its conditions didn't match


WHY_MAX = 200
REASON_MAX = 300


def check_entry(
    rule: Rule,
    order: int,
    outcome: CheckOutcome,
    *,
    reason: str | None = None,
    facts: Facts | None = None,
    state: State | None = None,
) -> dict[str, Any]:
    """One rule's line in a rule check. For `no_match`, the conditions that failed, each
    with the same plain-words fact test mode shows (`why`), against the facts and the
    state the decision was made on."""
    failed = []
    if outcome is CheckOutcome.no_match:
        assert facts is not None and state is not None
        failed = [
            {"condition": stored_condition(c)["kind"], "why": why(c, facts, state)[:WHY_MAX]}
            for c in rule.conditions
            if not matches(c, facts, state)
        ]
    return {
        "rule_id": str(rule.id), "name": rule.name, "order": order, "outcome": outcome.value,
        "reason": reason[:REASON_MAX] if reason else None, "failed": failed,
    }  # fmt: skip


def run(
    rules: Sequence[Rule],
    event: Event,
    facts: Facts,
    state: State,
    *,
    types: Mapping[UUID, str],
    teams: Mapping[UUID, str],
    targets: Targets | None = None,
) -> tuple[State, list[Applied]]:
    """Runs the enabled rules (pass them in order) for one event. A rule whose type or
    team was deleted still runs its other actions. Returns the final state and, per rule
    that changed something, what it did. (The service runs rules one by one, with the
    safeguards between them; the sandbox uses this.)"""
    targets = targets or Targets(types, teams)
    applied: list[Applied] = []
    for rule in rules:
        if rule.event is not event:
            continue
        if not matched(rule, facts, state):
            continue
        state, done = apply_actions(rule.actions, state, targets)
        if done:  # a rule that matched but found nothing to change writes no line
            applied.append(Applied(rule, tuple(done)))
    return state, applied


def line(applied: Applied) -> str:
    """The ticket's system line for one rule that ran."""
    what = " · ".join(applied.done) if applied.done else "nothing to change"
    return f"Rule applied: {applied.rule.name} → {what}"


def problems(
    rule: Rule,
    types: Mapping[UUID, str],
    teams: Mapping[UUID, str],
    known: "Known | None" = None,
) -> list[str]:
    """What an Admin should fix: actions that point at a deleted type or team (and,
    given `known`, a member, webhook, segment or contact field that is gone)."""
    return (
        action_problems(rule.actions, types, teams, known)
        + (condition_problems(rule.conditions, known) if known else [])
        + (rule_ran_problems(rule, known.timers) if known else [])
    )


@dataclass(frozen=True)
class Known:
    """What exists now, for `problems`: active members, webhooks (on or off: an Admin
    may turn one off for a while), segments and contact fields by key."""

    members: frozenset[UUID] = frozenset()
    webhooks: frozenset[UUID] = frozenset()
    segments: frozenset[UUID] = frozenset()
    fields: frozenset[str] = frozenset()
    # The rules `rule_ran` names: what each counts from (None: not a time_passed rule).
    timers: Mapping[UUID, Anchor | None] = field(default_factory=dict)


def rule_ran_problems(rule: Rule, timers: Mapping[UUID, Anchor | None]) -> list[str]:
    """A `rule_ran` must name another time_passed rule that counts from the same kind of
    moment; otherwise it can never be true for the same moment."""
    found = []
    for c in rule.conditions:
        if not isinstance(c, RuleRan):
            continue
        if c.rule_id == rule.id:
            found.append("rule_ran can't name the rule itself.")
        elif c.rule_id not in timers:
            found.append("The rule its rule_ran condition names was deleted.")
        elif timers[c.rule_id] is None:
            found.append("The rule its rule_ran condition names is not a time_passed rule.")
        elif rule.timer is not None and timers[c.rule_id] is not rule.timer.since:
            found.append("The rule its rule_ran condition names counts from a different moment.")
    return found


def action_problems(
    actions: Sequence[Action],
    types: Mapping[UUID, str],
    teams: Mapping[UUID, str],
    known: Known | None = None,
) -> list[str]:
    found = []
    for action in actions:
        if isinstance(action, SetType) and action.type_id not in types:
            found.append("Its ticket type was deleted.")
        if isinstance(action, SetTeam) and action.team_id not in teams:
            found.append("Its team was deleted.")
        if known is None:
            continue
        if isinstance(action, AddFollower) and action.member_id not in known.members:
            found.append("The follower it adds was removed or deactivated.")
        if isinstance(action, CallWebhook) and action.webhook_id not in known.webhooks:
            found.append("Its webhook was deleted.")
    return found


def condition_problems(conditions: Sequence[Condition], known: Known | None) -> list[str]:
    if known is None:
        return []
    found = []
    for c in conditions:
        if isinstance(c, ContactInSegment) and not c.segment_ids <= known.segments:
            found.append("A segment it checks was deleted.")
        if isinstance(c, ContactFieldIs) and c.key not in known.fields:
            found.append(f"The contact field {c.key} was deleted.")
    return found
