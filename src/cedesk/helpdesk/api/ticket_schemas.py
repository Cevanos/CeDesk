"""Request and response bodies for tickets, ticket types and teams."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
    computed_field,
    model_validator,
)

from cedesk.helpdesk.api.schemas import Body, Email, Name
from cedesk.helpdesk.domain.routing import TEAM_MAX_OPEN
from cedesk.helpdesk.domain.tickets import Channel, FieldKind, Priority, Sentiment, Status

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Subject = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50000)]
Tag = Annotated[str, StringConstraints(max_length=60)]
FieldValue = StrictStr | StrictInt | StrictFloat | None


# Ticket types


class FieldDefIn(Body):
    key: str = Field(description="Stored on tickets: a-z, 0-9 and _, starting with a letter.")
    label: str
    kind: FieldKind
    options: list[str] = Field(default=[], description="Select fields only.")
    required: bool = False
    ai_fill: bool = Field(
        default=False,
        description="AI Triage may fill it while empty (needs Cevanos; never overwrites).",
    )


class FieldDefOut(BaseModel):
    key: str
    label: str
    kind: FieldKind
    options: list[str]
    required: bool
    ai_fill: bool = False


class TicketTypeIn(Body):
    name: Short
    fields: list[FieldDefIn] = Field(default=[], max_length=30)
    required_skill: Short | None = None
    for_customers: bool = Field(
        default=True, description="Customers can pick it in the portal and the web form."
    )


class TicketTypePatch(Body):
    name: Short | None = None
    fields: list[FieldDefIn] | None = Field(
        default=None,
        max_length=30,
        description="The whole new list: add, remove, rename or reorder fields.",
    )
    required_skill: Short | None = Field(default=None, description="null clears it.")
    for_customers: bool | None = Field(
        default=None, description="false hides it from the portal and the web form."
    )


class TicketTypeOut(BaseModel):
    id: UUID
    name: str
    fields: list[FieldDefOut]
    position: int
    required_skill: str | None
    for_customers: bool


class ReorderBody(Body):
    ids: list[UUID] = Field(max_length=500, description="Every ticket type id, in the new order.")


# Teams


class TeamIn(Body):
    name: Short
    auto_assign: bool = True
    max_open_per_agent: int = Field(default=5, ge=1, le=TEAM_MAX_OPEN)
    member_ids: list[UUID] = Field(default=[], max_length=500)


class TeamPatch(Body):
    name: Short | None = None
    auto_assign: bool | None = None
    max_open_per_agent: int | None = Field(default=None, ge=1, le=TEAM_MAX_OPEN)
    member_ids: list[UUID] | None = Field(default=None, max_length=500)


class TeamOut(BaseModel):
    id: UUID
    name: str
    auto_assign: bool
    max_open_per_agent: int
    member_ids: list[UUID]


# Tickets


class ContactIn(Body):
    email: Email
    name: Name


class TicketContactIn(ContactIn):
    company_id: UUID | None = Field(
        default=None, description="Set only when the customer has no company yet."
    )


class TicketIn(Body):
    subject: Subject
    contact: TicketContactIn
    description: Text | None = Field(default=None, description="The customer's first message.")
    priority: Priority = Priority.medium
    channel: Channel = Channel.web
    type_id: UUID | None = None
    team_id: UUID | None = None
    assignee_id: UUID | None = None
    fields: dict[str, FieldValue] = Field(default={}, max_length=30)
    tags: list[Tag] = Field(default=[], max_length=20)


class TicketPatch(Body):
    """Send only what changes. `null` clears type, team, assignee or one field."""

    subject: Subject | None = None
    status: Status | None = None
    priority: Priority | None = None
    type_id: UUID | None = None
    team_id: UUID | None = None
    assignee_id: UUID | None = None
    fields: dict[str, FieldValue] | None = Field(default=None, max_length=30)
    add_tags: list[Tag] = Field(default=[], max_length=20)
    remove_tags: list[Tag] = Field(default=[], max_length=20)
    language: str | None = Field(
        default=None, pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$",
        description="The language replies are written in, e.g. hi or en (set by hand).",
    )  # fmt: skip

    @model_validator(mode="after")
    def no_null_for_required(self) -> Self:
        for name in ("subject", "status", "priority", "fields", "language"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        return self

    def changes(self) -> dict[str, Any]:
        return self.model_dump(exclude_unset=True, mode="python")


class CompanyBrief(BaseModel):
    id: UUID
    name: str


class CompanyCard(CompanyBrief):
    member_count: int
    open_tickets: int
    total_tickets: int


class ContactOut(BaseModel):
    id: UUID
    name: str
    email: str
    vip: bool
    company_id: UUID | None = None
    company: CompanyBrief | None = None


class ContactCard(ContactOut):
    customer_since: datetime
    other_tickets: int
    csat_average: float | None = Field(
        default=None, description="Average of this customer's ratings, 1-5; null: none yet."
    )
    csat_count: int = 0
    phone: str | None = Field(default=None, description="From an import, when the source had it.")

    @computed_field(  # type: ignore[prop-decorator]
        json_schema_extra={"deprecated": True},
        description="Deprecated: the company's name, null without one. Use `company`.",
    )
    @property
    def organization(self) -> str | None:
        return self.company.name if self.company is not None else None


class CsatOut(BaseModel):
    score: int = Field(description="1-5")
    comment: str | None
    source: str = Field(description="portal or email")
    rated_at: datetime


class ResolutionOut(BaseModel):
    """A resolution receipt (differentiator plan #5): what was done and whether the
    result was checked."""

    request: str | None = Field(description="What the customer asked, in a few words.")
    action_taken: str = Field(description="What was done.")
    result: str | None = Field(
        description="The outcome; from Verify, what the app reported. Shown to the customer "
        "in the portal once verified."
    )
    verified: Literal["unverified", "agent", "shopify", "stripe"] = Field(
        description="agent: checked by the agent. shopify / stripe: read from the order or "
        "payment with Verify (never written to them)."
    )
    verified_at: datetime | None
    customer_notified: bool = Field(
        description="The customer was told: set from a reply in the 24 hours before "
        "resolving, unless the agent said otherwise."
    )
    pending_item: str | None = Field(
        description='Still waiting on, e.g. "Bank settlement". Shown to the customer in the '
        "portal while the ticket is resolved."
    )
    resolved_by: UUID | None
    resolved_by_name: str | None
    created_at: datetime
    updated_at: datetime


class ReceiptIn(Body):
    """A resolution receipt typed by the agent. Only `action_taken` is needed."""

    request: Annotated[str, StringConstraints(max_length=300)] | None = None
    action_taken: Annotated[str, StringConstraints(max_length=500)]
    result: Annotated[str, StringConstraints(max_length=300)] | None = None
    verified: Literal["unverified", "agent"] = Field(
        default="unverified", description="agent: the agent checked the result by hand."
    )
    customer_notified: bool | None = Field(
        default=None, description="Null: yes when a reply went out in the last 24 hours."
    )
    pending_item: Annotated[str, StringConstraints(max_length=200)] | None = None


class ReceiptPatch(Body):
    """Only the keys sent change."""

    request: Annotated[str, StringConstraints(max_length=300)] | None = None
    action_taken: Annotated[str, StringConstraints(max_length=500)] | None = None
    result: Annotated[str, StringConstraints(max_length=300)] | None = None
    verified: Literal["unverified", "agent"] | None = None
    customer_notified: bool | None = None
    pending_item: Annotated[str, StringConstraints(max_length=200)] | None = None


class ResolveIn(Body):
    resolution: ReceiptIn | None = Field(
        default=None,
        description="The resolution receipt. Needed when the workspace's receipts are "
        "`required` for the ticket's team (else 422); refused when receipts are `off`.",
    )


class SlaClockOut(BaseModel):
    target_minutes: int
    due_at: datetime
    stopped_at: datetime | None = Field(description="The reply or resolution; null while running.")
    state: Literal["on_track", "close", "breached", "met", "no_reply"] = Field(
        description="close: under 25% of the target left. breached stays after the reply. "
        "met: done in time. no_reply (first-reply clock only): resolved in time without any "
        "agent reply, so neither met nor breached."
    )
    minutes_left: float = Field(description="Business minutes; negative once overdue.")


class SlaOut(BaseModel):
    """The ticket's SLA, worked out when it is read (W13)."""

    policy: str | None = Field(description="The SLA policy that matched; null: priority targets.")
    current: Literal["first_reply", "resolve"] = Field(
        description="The clock the pill shows: first reply until it is replied, then resolve."
    )
    state: Literal["on_track", "close", "breached", "met"] = Field(
        description="The current clock's state, for the pill."
    )
    paused: bool = Field(
        description="Outside business hours (or a holiday) and still running. Pending does "
        "not pause."
    )
    first_reply: SlaClockOut
    resolve: SlaClockOut


class TicketRowOut(BaseModel):
    id: UUID
    number: int
    label: str = Field(description="T-1001")
    subject: str
    status: Status
    priority: Priority
    channel: Channel
    type_id: UUID | None
    type_name: str | None
    team_id: UUID | None
    team_name: str | None
    assignee_id: UUID | None
    assignee_name: str | None
    contact: ContactOut
    tags: list[str]
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    # The list chips (T10). Filled by the handover, triage, imports and ticket tools.
    accepted: bool = Field(description="false: a handover waiting for an agent to accept it.")
    topic: str | None
    sentiment: Sentiment | None
    language: str | None
    source: str | None = Field(description="cevanos, intercom, email, ... or null.")
    parent_id: UUID | None
    merged_into_id: UUID | None
    child_count: int
    waiting_since: datetime | None = Field(
        default=None,
        description="Since when the customer has waited for an answer (their first "
        "message after the last agent or AI reply); null: not waiting on us.",
    )
    jira_keys: list[str] = Field(
        default_factory=list,
        description="The Jira issues linked to the ticket (ABC-123), by key; [] for none.",
    )
    snoozed_until: datetime | None = Field(
        default=None,
        description="Snoozed: the ticket is Pending until then, when it reopens by itself "
        "(a customer reply wakes it sooner). null: not snoozed.",
    )
    sla: SlaOut | None = None
    # AI Triage (Phase 1): the state of the run and the values rules and filters read.
    triage_state: str = Field(
        default="none", description="none | pending | done | failed | held (AI Triage)."
    )
    ai_intent: str | None = Field(default=None, description="The intent key AI Triage found.")
    ai_urgency: Priority | None = Field(default=None, description="AI Triage's urgency.")
    emotion: str | None = Field(default=None, description="AI Triage's emotion.")
    emotion_intensity: float | None = None
    # AI Triage (Phase 2)
    escalated_at: datetime | None = Field(default=None, description="Escalated (C15).")
    escalation_reasons: list[str] = Field(
        default_factory=list,
        description="legal | churn | chargeback | safety | press | repeated_failure | abuse",
    )
    spam_state: str = Field(default="none", description="none | suspected | confirmed | cleared")
    spam_kind: str | None = None
    complexity: str | None = Field(default=None, description="simple | standard | complex")
    sla_risk: str | None = Field(
        default=None, description="low | medium | high: may the SLA be missed? (no AI)"
    )
    sla_risk_at: datetime | None = None
    sla_risk_factors: dict[str, Any] | None = None
    set_by: dict[str, Any] = Field(
        default_factory=dict,
        description="Who last set each field: {field: {src: person|rule|ai|routing, at, by?}}"
        " and `tags_removed` (tags a person removed). AI never changes a person's value.",
    )


class MessageFileOut(BaseModel):
    id: UUID = Field(description="GET /attachments/{id} gives a download link.")
    name: str
    size: int = Field(description="Bytes.")
    mime: str
    scan_status: str = Field(
        description="not_scanned, clean, infected, or scan_failed (could not be checked)."
    )


class MessageTranslationOut(BaseModel):
    language: str = Field(description="The language it was translated into, e.g. en.")
    text: str
    from_: str | None = Field(default=None, alias="from", serialization_alias="from",
                              description="The language Cevanos found, when it said.")  # fmt: skip


class MessageOut(BaseModel):
    id: UUID
    kind: str
    body: str
    author_member_id: UUID | None
    author_name: str | None
    created_at: datetime
    mention_ids: list[UUID] = []
    email: dict[str, Any] | None = Field(
        default=None, description="Email messages: from, to, cc, message_id."
    )
    channel_message_id: str | None = None
    sent_by_ai: bool = Field(
        default=False,
        description="Sent by the AI, or an AI draft sent unchanged: show the AI label.",
    )
    ai_action_id: UUID | None = Field(default=None, description="Its row in `GET /ai/actions`.")
    translation: MessageTranslationOut | None = Field(
        default=None,
        description="A stored translation (AI), the team's language first. The original "
        '`body` is never replaced: show the translation under it with "show original".',
    )
    recipients: dict[str, list[str]] | None = Field(
        default=None,
        description="Imported messages: who the old help desk says it was addressed to "
        "(to, cc, bcc). Never used for replies.",
    )
    attachments: list[MessageFileOut] = Field(
        default=[],
        description="Files sent with it (by the agent, or in the customer's email or chat).",
    )
    delivery: Literal["pending", "sent", "failed", "bounced"] | None = Field(
        default=None,
        description="Replies on email tickets: whether the email went out. "
        "pending: queued or retrying; sent; failed: gave up (see the ticket's system line); "
        "bounced: the customer's mail server refused it (see `delivery_reason`).",
    )
    delivery_reason: str | None = Field(
        default=None, description="bounced: the mail server's reason, as it wrote it."
    )


class TicketOut(TicketRowOut):
    company: CompanyCard | None = None
    can_edit: bool = Field(
        default=True,
        description="False: show the ticket read-only (notes still allowed), with "
        "`view_only_reason` in the banner (md A5).",
    )
    view_only_reason: str | None = Field(
        default=None, description='e.g. "Your role Billing desk can edit Billing tickets only."'
    )
    fields: dict[str, Any]
    csat: CsatOut | None = Field(
        default=None, description="The customer's rating of this ticket, if any."
    )
    resolution: ResolutionOut | None = Field(
        default=None, description="The resolution receipt, if one was given."
    )
    first_reply_at: datetime | None
    reopen_count: int
    conversation_id: str | None = Field(description="The Cevanos chat, for handovers.")
    handover: dict[str, Any] | None = Field(description="The AI summary and reason.")
    source_id: str | None
    contact: ContactCard
    reply_cc: list[str] = Field(
        default=[],
        description="Who a reply will copy (from the customer's first email that had a CC, "
        "without our own addresses or the customer). Read-only: the reply box shows it.",
    )
    messages: list[MessageOut] = Field(description="The latest 50 messages, oldest to newest.")
    older_messages_cursor: str | None = Field(
        description="Send as `cursor` to GET /tickets/{id}/messages for older messages; "
        "null when every message is shown."
    )


class Counts(BaseModel):
    open: int
    pending: int
    resolved: int
    snoozed: int = Field(default=0, description="Of the Pending ones, how many are snoozed.")
    waiting: int = Field(
        default=0, description="Unresolved tickets whose customer waits on us (`waiting=true`)."
    )


class TicketListOut(BaseModel):
    tickets: list[TicketRowOut]
    counts: Counts = Field(description="Per status, ignoring the other filters (for the tabs).")
    next_cursor: str | None = Field(
        description="Send as `cursor`, with the same filters and sort, for the next page. "
        "null on the last page."
    )


class ContactPatch(Body):
    """Send only what changes."""

    name: Name | None = None
    vip: bool | None = None
    organization: Annotated[str, StringConstraints(max_length=200)] | None = Field(
        default=None,
        json_schema_extra={"deprecated": True},
        description="Deprecated: a company name, the contact moves to the company of that name "
        "(made when new); null or blank: no company. Can't be sent with `company_id`.",
    )
    company_id: UUID | None = None

    @model_validator(mode="after")
    def no_nulls(self) -> Self:
        for name in self.model_fields_set:
            if name not in ("company_id", "organization") and getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        if "organization" in self.model_fields_set and "company_id" in self.model_fields_set:
            raise ValueError("organization and company_id can't be changed together")
        return self


class ContactProfileOut(ContactOut):
    customer_since: datetime
    ticket_count: int
    csat_average: float | None = Field(
        default=None, description="Average of this customer's ratings, 1-5; null: none yet."
    )
    csat_count: int = 0


class ContactTicketsOut(BaseModel):
    contact: ContactProfileOut
    tickets: list[TicketRowOut] = Field(description="Newest first.")
    next_cursor: str | None
