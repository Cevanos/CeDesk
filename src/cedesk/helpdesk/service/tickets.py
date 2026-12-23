"""Creating, listing, opening and changing tickets.

Every change writes a system line on the ticket ("Priority set to High by Neha").
A new ticket first runs the automation rules (W15), which may set its type, team,
priority, status and tags. A ticket that lands in a team with nobody assigned is then
auto-assigned (W8): on create, and when it moves to another team without a chosen assignee.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_triage as ai_triage_rules
from cedesk.helpdesk.domain import ai_triage_signals, events, paging
from cedesk.helpdesk.domain import bulk as bulk_rules
from cedesk.helpdesk.domain import companies as company_rules
from cedesk.helpdesk.domain import resolution as receipt_rules
from cedesk.helpdesk.domain import snooze as snooze_rules
from cedesk.helpdesk.domain import tickets as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller, normalise_email
from cedesk.helpdesk.domain.limits import Kind as LimitKind
from cedesk.helpdesk.domain.paging import CursorError
from cedesk.helpdesk.domain.permissions import Action, Scope
from cedesk.helpdesk.domain.portal import subject_from
from cedesk.helpdesk.domain.rules import Event as RuleEvent
from cedesk.helpdesk.domain.sla import TicketSla
from cedesk.helpdesk.domain.tickets import (
    Channel,
    FieldDef,
    FieldError,
    FieldKind,
    Priority,
    Sentiment,
    Sort,
    Status,
)
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import catalog, outbox
from cedesk.helpdesk.repo import companies as company_repo
from cedesk.helpdesk.repo import contacts as contact_repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import resolution as receipt_repo
from cedesk.helpdesk.repo import tickets as repo
from cedesk.helpdesk.repo.tickets import Row
from cedesk.helpdesk.service import (
    ai_draft_queue,
    ai_triage_queue,
    audit,
    children,
    followers,
    idempotency,
    limits,
    messages,
    resolved_chats,
    routing,
    sla,
    triage,
)
from cedesk.helpdesk.service import email as email_service
from cedesk.helpdesk.service import resolution as receipts
from cedesk.helpdesk.service import rules as automation
from cedesk.helpdesk.service import scope as scope_rules
from cedesk.helpdesk.service.attachments import IncomingFiles, save_incoming
from cedesk.helpdesk.service.auth import Sessionmaker, member_access
from cedesk.helpdesk.service.catalog import field_defs
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency
from cedesk.helpdesk.service.members import require

logger = logging.getLogger("cedesk.tickets")
SCOPES = rules.SCOPES
REDACTED_KINDS = ("customer", "ai")  # card numbers are removed from these chat lines


@dataclass(frozen=True)
class ChatLine:
    """A message from the chat before the handover, copied in as it was (md 7.1 point 2).
    `kind`: customer, ai (Cevanos's AI agent) or agent (a person in Cevanos)."""

    kind: str
    body: str
    author_name: str | None
    channel_message_id: str | None


HISTORY_KINDS = frozenset({"customer", "ai", "agent"})


@dataclass(frozen=True)
class NewTicket:
    subject: str
    contact_email: str
    contact_name: str
    description: str | None = None
    priority: Priority = Priority.medium
    channel: Channel = Channel.web
    type_id: UUID | None = None
    team_id: UUID | None = None
    assignee_id: UUID | None = None
    fields: Mapping[str, object] = field(default_factory=dict)
    tags: Sequence[str] = ()
    company_id: UUID | None = None  # for a contact that has none yet
    # Filled by the Cevanos handover, triage and imports (md 4.1), not by the agent API.
    conversation_id: str | None = None
    accepted: bool = True  # a handover waits for an agent to accept it
    handover: Mapping[str, Any] | None = None  # the AI summary and reason
    topic: str | None = None
    sentiment: Sentiment | None = None
    language: str | None = None
    source: str | None = None  # where it came from: "cevanos", "intercom", "email", ...
    source_id: str | None = None  # that source's id; one ticket per (source, source_id)
    to_address: str | None = None  # email: the address the customer wrote to (for rules)
    # Email in: the first message's headers (`hd_message.email`) and its Message-ID.
    first_email: Mapping[str, Any] | None = None
    first_channel_message_id: str | None = None
    # The chat so far, oldest first, saved after `description` and before rules run (so
    # text conditions read every customer line). No events: it is history, not new.
    history: Sequence[ChatLine] = ()
    # Portal and web form: the subject is the first 60 characters of `description`, made
    # after card numbers are removed (a cut through a number would keep part of it).
    subject_from_description: bool = False
    # A child ticket (X3): its parent, and the asking agent's note, saved as the first
    # message (a private note by the caller, so the customer never sees it).
    parent_id: UUID | None = None
    note: str | None = None
    # Email in: the archived ticket (md O3, its label) this one is a late answer to.
    follows: str | None = None
    # A ticket made by splitting another (item 18): its "ticket created" rules do not run
    # (the customer opened nothing) and it does not count toward the plan's tickets a month.
    # Routing and the SLA still run.
    from_split: bool = False


def _check_origin(new: NewTicket) -> None:
    if any(line.kind not in HISTORY_KINDS for line in new.history):
        raise Invalid("A chat line is from the customer, the AI or an agent.")
    if new.language is not None and not rules.LANGUAGE.match(new.language):
        raise Invalid("language is a code such as hi, en or en-IN.")
    if new.source is not None and not rules.SOURCE.match(new.source):
        raise Invalid("source uses a-z, 0-9, - or _ (max 40).")
    if new.source_id is not None and (new.source is None or not 1 <= len(new.source_id) <= 200):
        raise Invalid("source_id needs a source and 1-200 characters.")
    if new.topic is not None and not 1 <= len(new.topic) <= 60:
        raise Invalid("topic is 1-60 characters.")
    if new.conversation_id is not None and not 1 <= len(new.conversation_id) <= 100:
        raise Invalid("conversation_id is 1-100 characters.")
    if new.to_address is not None and not 3 <= len(new.to_address) <= 254:
        raise Invalid("to_address is 3-254 characters.")


@dataclass(frozen=True)
class TicketView:
    ticket: Row
    messages: Sequence[Row]  # the latest page, oldest to newest
    other_tickets: int
    older_messages_cursor: str | None = None
    sla: TicketSla | None = None
    reply_cc: Sequence[str] = ()
    resolution: Row | None = None  # the receipt (differentiator plan #5)
    company: Mapping[Any, Any] | None = None


@dataclass(frozen=True)
class TicketPage:
    tickets: Sequence[Row]
    counts: dict[str, int]
    next_cursor: str | None
    sla: Mapping[UUID, TicketSla | None] = field(default_factory=dict)


@dataclass(frozen=True)
class ContactTickets:
    contact: Row
    tickets: Sequence[Row]
    next_cursor: str | None
    sla: Mapping[UUID, TicketSla | None] = field(default_factory=dict)


CHANGED_BY_SOMEONE_ELSE = "This ticket was changed by someone else. Reload it and try again."


class Origin(Protocol):
    """Who a change comes from: a signed-in member (`Caller`) or a channel (no member)."""

    @property
    def workspace_id(self) -> UUID: ...

    @property
    def member_id(self) -> UUID | None: ...


@dataclass(frozen=True)
class ChannelOrigin:
    workspace_id: UUID
    member_id: None = None


def _invalid(exc: FieldError) -> Invalid:
    return Invalid(str(exc))


async def _who(s: AsyncSession, caller: Caller) -> str:
    me = await repo.member_brief(s, caller.member_id)
    return caller.acting(str(me["name"]) if me else "someone")


async def _type_defs(s: AsyncSession, type_id: UUID | None) -> tuple[str | None, list[FieldDef]]:
    if type_id is None:
        return None, []
    row = await catalog.get_type(s, type_id)
    if row is None:
        raise Invalid("That ticket type does not exist.")
    return str(row["name"]), field_defs(row["fields"])


async def _team_name(s: AsyncSession, team_id: UUID | None) -> str | None:
    if team_id is None:
        return None
    row = await catalog.get_team(s, team_id)
    if row is None:
        raise Invalid("That team does not exist.")
    return str(row["name"])


async def _check_assignee(
    s: AsyncSession,
    caller: Caller,
    new: UUID | None,
    current: UUID | None,
    *,
    team_id: UUID | None,
    handover: bool = False,
) -> str | None:
    """Agents may take an unassigned ticket or drop their own; moving anyone else's
    ticket, or giving one to someone else, needs `assign_others`. The assignee's role
    must be able to work on the ticket's team (A3). Returns the new name. A leave's
    `handover` skips only that right check: the checks on the new assignee stay."""
    if new == current:
        return None
    if handover and current == caller.member_id:
        pass  # a leave hands over the caller's OWN ticket, never anyone else's
    elif current not in (None, caller.member_id) or new not in (None, caller.member_id):
        require(caller, Action.assign_others)
    else:
        require(caller, Action.assign_self)
    if new is None:
        return None
    member = await repo.member_brief(s, new)
    # Live retest: "That person can't be assigned tickets." named no one and no reason.
    if member is None:
        raise Invalid("That person isn't a member of this workspace.")
    if not member["is_active"]:
        raise Invalid(f"{member['name']} is deactivated, so can't be assigned tickets.")
    access = member_access(member)
    if not access.takes_tickets:
        raise Invalid(
            f"{member['name']} can't be assigned tickets: the {access.label} role doesn't "
            "reply to customers."
        )
    if not access.edits(team_id):
        raise Invalid(
            f"{member['name']}'s role works on {access.team_name or 'another team'}'s tickets "
            "only, so they can't be given this one."
        )
    return str(member["name"])


async def _line(s: AsyncSession, caller: Origin, ticket_id: UUID, body: str) -> None:
    await repo.insert_message(
        s,
        workspace_id=caller.workspace_id,
        ticket_id=ticket_id,
        kind="system",
        body=body,
        author_member_id=None,
        author_name=None,
    )


async def _number(s: AsyncSession, ticket_id: UUID) -> int:
    row = await repo.ticket_detail(s, ticket_id)
    assert row is not None
    return int(row["number"])


async def _tell_assignee(
    s: AsyncSession,
    caller: Origin,
    ticket_id: UUID,
    member_id: UUID,
    number: int,
    subject: str,
    *,
    by: str | None = None,
) -> None:
    """The bell for whoever now holds the ticket. `by` names the person who handed it over
    by hand; without it, routing chose them. Nobody is told about their own choice. Whoever
    gets the ticket follows it from now on (plan 1.5), their own choice too."""
    await followers.follow(s, caller.workspace_id, ticket_id, [member_id])
    if member_id == caller.member_id:
        return
    what = f"{by} assigned you" if by else "You were auto-assigned"
    await message_repo.notify(
        s,
        workspace_id=caller.workspace_id,
        member_ids=[member_id],
        ticket_id=ticket_id,
        kind="assigned",
        body=f"{what} {rules.label(number)}: {subject}"[:500],
    )


async def _emit(
    s: AsyncSession,
    caller: Origin,
    ticket: Mapping[Any, Any],
    event: events.Event,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Writes the event in the caller's transaction (md 3.2 step 5)."""
    await outbox.add(
        s,
        caller.workspace_id,
        event.value,
        ticket["id"],
        events.payload(event, ticket, extra or {}),
    )


async def _view(s: AsyncSession, ticket_id: UUID, visible_team: UUID | None) -> TicketView:
    ticket = await repo.ticket_detail(s, ticket_id)
    if ticket is None:
        raise NotFound("Ticket not found.")
    newest = await repo.messages(s, ticket_id, limit=paging.DEFAULT_LIMIT + 1)
    page, older = paging.time_page(newest, paging.DEFAULT_LIMIT, "message")
    company = None
    if ticket.get("contact_company_id") is not None:
        base = await company_repo.get(s, ticket["contact_company_id"])
        if base is not None:
            opened, total = await company_repo.ticket_counts(
                s, ticket["contact_company_id"], visible_team
            )
            company = dict(base) | {"open_tickets": opened, "total_tickets": total}
    return TicketView(
        ticket=ticket,
        messages=list(reversed(page)),
        other_tickets=await repo.other_ticket_count(s, ticket["contact_id"], ticket_id),
        older_messages_cursor=older,
        sla=sla.state(ticket, await sla.config(s)),
        reply_cc=await email_service.reply_cc(s, ticket_id, str(ticket["contact_email"])),
        resolution=await receipt_repo.get(s, ticket_id),
        company=company,
    )


async def create_ticket(
    sm: Sessionmaker,
    caller: Caller,
    new: NewTicket,
    *,
    idem: Idempotency | None = None,
    handoff: bool = False,
    session: AsyncSession | None = None,
) -> TicketView:
    """`idem`: with an Idempotency-Key, a repeat returns the ticket the first one made.
    `handoff`: a child ticket for another team (X3), which a scoped role may open.
    `session`: create inside the caller's transaction (a split moves messages in it)."""
    require(caller, Action.create_ticket)
    access = caller.access
    if access.scope is not Scope.all and not handoff:
        # A scoped role (A3) opens tickets for its own team, so it can work on them.
        if new.team_id is None:
            new = replace(new, team_id=access.team_id)
        elif new.team_id != access.team_id:
            raise Invalid(
                f"Your role works on {access.team_name or 'its team'}'s tickets only. Pick "
                "that team, or open a child ticket for another team."
            )
    try:
        # A split keeps the source's tags and fields as they are (editing such a ticket is
        # allowed, so the strict checks of a new ticket would refuse some of them).
        tags = list(new.tags) if new.from_split else rules.clean_tags(new.tags)
    except FieldError as exc:
        raise _invalid(exc) from exc
    _check_origin(new)
    try:
        return await _create(sm, caller, caller, new, tags, idem=idem, session=session)
    except IntegrityError as exc:
        if "hd_ticket_source" in str(exc.orig):
            raise Conflict(f"A ticket already exists for {new.source} {new.source_id}.") from exc
        raise


async def create_from_channel(
    sm: Sessionmaker, workspace_id: UUID, new: NewTicket, *, files: IncomingFiles | None = None
) -> TicketView:
    """A ticket that arrived by itself (email in; later chat): no member, no permission
    check, no assignee given. Rules and auto-assignment run as for any new ticket.
    `files`: the ones that came with the first message (an email's attachments)."""
    if new.assignee_id is not None:
        raise Invalid("A channel can't choose the assignee.")
    try:
        tags = rules.clean_tags(new.tags)
    except FieldError as exc:
        raise _invalid(exc) from exc
    _check_origin(new)
    try:
        return await _create(sm, ChannelOrigin(workspace_id), None, new, tags, files)
    except IntegrityError as exc:
        if "hd_ticket_source" in str(exc.orig):
            raise Conflict(f"A ticket already exists for {new.source} {new.source_id}.") from exc
        raise


@asynccontextmanager
async def _use_session(
    sm: Sessionmaker, workspace_id: UUID, session: AsyncSession | None
) -> AsyncIterator[AsyncSession]:
    """The caller's open transaction when given, else a new one."""
    if session is not None:
        yield session
    else:
        async with workspace_session(sm, workspace_id) as s:
            yield s


async def _create(
    sm: Sessionmaker,
    origin: Origin,
    caller: Caller | None,
    new: NewTicket,
    tags: list[str],
    files: IncomingFiles | None = None,
    *,
    idem: Idempotency | None = None,
    session: AsyncSession | None = None,
) -> TicketView:
    """`caller` is the signed-in member, or None when a channel creates the ticket."""
    async with _use_session(sm, origin.workspace_id, session) as s:
        if caller is not None:
            made = await idempotency.begin(s, caller, idem)
            if made is not None:
                return await _view(s, made, scope_rules.visible_team(caller))
            # A cloud plan's tickets a month (md O4): only for tickets an agent or an API
            # key opens; a customer's email, chat or portal request is never refused.
            if not new.from_split:
                await limits.check(s, LimitKind.tickets_month)
        _, defs = await _type_defs(s, new.type_id)
        try:
            values = dict(new.fields) if new.from_split else rules.clean_values(defs, new.fields)
        except FieldError as exc:
            raise _invalid(exc) from exc
        team = await _team_name(s, new.team_id)
        assignee = None
        if caller is not None:
            assignee = await _check_assignee(s, caller, new.assignee_id, None, team_id=new.team_id)
            who = await _who(s, caller)
        else:
            who = f"{new.contact_name} ({new.channel.value})"
        contact_id = await repo.upsert_contact(
            s, origin.workspace_id, normalise_email(new.contact_email), new.contact_name
        )
        if new.company_id is not None:
            company = await company_repo.get(s, new.company_id)
            if company is None:
                raise NotFound("Company not found.")
            linked = await company_repo.link_if_none(s, new.company_id, contact_id)
            if linked and caller is not None:
                await audit.record(
                    s,
                    caller,
                    Area.companies,
                    "members_added",
                    f"Company {company['name']}",
                    target_id=new.company_id,
                    detail={"linked": 1},
                )
        # Card numbers out of the customer's words before anything is saved (I5), then
        # triage (I1-I4) before the rules, so a rule on sentiment sees the mood.
        cfg = await triage.config(s)
        description = triage.clean(cfg, new.description) if new.description else None
        if new.subject_from_description and description is not None:
            subject = triage.Cleaned(subject_from(description.text))
        else:
            subject = triage.clean(cfg, new.subject, triage.SUBJECT_MAX)
        # Cevanos's AI lines too: a bot that repeats the number back would keep it.
        history = [
            (line, triage.clean(cfg, line.body) if line.kind in REDACTED_KINDS else None)
            for line in new.history
        ]
        first_email, email_numbers = triage.clean_email(cfg, new.first_email)
        # Text fields the customer filled in (portal, web form) and the handover's reason.
        field_texts = {
            d.key: triage.clean(cfg, text, rules.TEXT_MAX)
            for d in defs
            if d.kind is FieldKind.text and isinstance(text := values.get(d.key), str)
        }
        values = {**values, **{k: c.text for k, c in field_texts.items()}}
        handover = dict(new.handover) if new.handover is not None else None
        handover_texts = {
            k: triage.clean(cfg, v) for k, v in (handover or {}).items() if isinstance(v, str)
        }
        if handover is not None:
            handover.update({k: c.text for k, c in handover_texts.items()})
        # One number written in the subject and the message counts once.
        removed = len(
            subject.numbers.union(
                description.numbers if description else (),
                email_numbers,
                *(c.numbers for _, c in history if c is not None),
                *(c.numbers for c in field_texts.values()),
                *(c.numbers for c in handover_texts.values()),
            )
        )
        customer_words = " ".join(
            [subject.text, description.text if description else ""]
            + [c.text for line, c in history if c is not None and line.kind == "customer"]
        )
        found = triage.for_new_ticket(cfg, customer_words)
        ticket_id = await repo.insert_ticket(
            s,
            {
                "workspace_id": origin.workspace_id,
                "number": await repo.next_number(s, origin.workspace_id),
                "subject": subject.text,
                "priority": new.priority.value,
                "type_id": new.type_id,
                "team_id": new.team_id,
                "assignee_id": new.assignee_id,
                "contact_id": contact_id,
                "channel": new.channel.value,
                "fields": values,
                "tags": tags,
                "created_by_id": origin.member_id,
                "conversation_id": new.conversation_id,
                "accepted": new.accepted,
                "handover": handover,
                "topic": new.topic or found.topic,
                "sentiment": (new.sentiment or found.sentiment).value,
                "language": new.language or found.language,
                "source": new.source,
                "source_id": new.source_id,
                "parent_id": new.parent_id,
            },
        )
        first_message: UUID | None = None
        if description:
            first_message = await repo.insert_message(
                s,
                workspace_id=origin.workspace_id,
                ticket_id=ticket_id,
                kind="customer",
                body=description.text,
                author_member_id=None,
                author_name=new.contact_name,
                email=first_email,
                channel_message_id=new.first_channel_message_id,
            )
            await save_incoming(
                s, files, workspace_id=origin.workspace_id, ticket_id=ticket_id,
                message_id=first_message,
            )  # fmt: skip
        for line, cleaned in history:
            await repo.insert_message(
                s,
                workspace_id=origin.workspace_id,
                ticket_id=ticket_id,
                kind=line.kind,
                body=cleaned.text if cleaned is not None else line.body,
                author_member_id=None,
                author_name=line.author_name,
                channel_message_id=line.channel_message_id,
            )
        if any(line.kind == "agent" for line in new.history):
            await message_repo.ticket_replied(s, ticket_id)  # a person already answered
        await _line(s, origin, ticket_id, f"Ticket created by {who}")
        if new.follows:
            await _line(s, origin, ticket_id, f"Follows archived ticket {new.follows}")
        if new.note and caller is not None:
            await repo.insert_message(
                s,
                workspace_id=origin.workspace_id,
                ticket_id=ticket_id,
                kind="note",
                body=new.note,
                author_member_id=caller.member_id,
                author_name=who,
            )
        if new.parent_id is not None:
            child_label = rules.label(await _number(s, ticket_id))
            whose = f" for {team}" if team else ""
            await _line(s, origin, new.parent_id,
                        f"Child ticket {child_label} created{whose} by {who}")  # fmt: skip
        if removed:
            await _line(s, origin, ticket_id, triage.removed_line(removed))
        if team:
            await _line(s, origin, ticket_id, f"Team set to {team} by {who}")
        if assignee:
            await _line(s, origin, ticket_id, f"Assigned to {assignee} by {who}")
            if new.assignee_id is not None:  # chosen by a person: they get a bell, as in B-24
                await _tell_assignee(
                    s, origin, ticket_id, new.assignee_id, await _number(s, ticket_id),
                    subject.text, by=who,
                )  # fmt: skip
        run = (
            None
            if new.from_split
            else await automation.apply(
                s, origin.workspace_id, ticket_id, RuleEvent.created, to_address=new.to_address
            )
        )
        team_id = run.after["team_id"] if run else new.team_id
        type_id = run.after["type_id"] if run else new.type_id
        status = run.after["status"] if run else Status.open.value
        if team_id and new.assignee_id is None and status != Status.resolved.value:
            pick = await routing.route(
                s,
                ticket_id=ticket_id,
                team_id=team_id,
                channel=new.channel.value,
                type_id=type_id,
            )
            await _line(s, origin, ticket_id, pick.line)
            if pick.agent:
                await repo.set_assignee(s, ticket_id, pick.agent.member_id)
                view = await _view(
                    s, ticket_id, (scope_rules.visible_team(caller) if caller is not None else None)
                )
                await _tell_assignee(
                    s, origin, ticket_id, pick.agent.member_id, view.ticket["number"], subject.text
                )
        if caller is not None:  # what the person chose is theirs (AI Triage precedence)
            chosen = [k for k in ("team_id", "type_id", "assignee_id") if getattr(new, k)]
            if chosen:
                await triage_repo.merge_set_by(s, ticket_id, ai_triage_rules.marks(
                    chosen, ai_triage_rules.Source.person, datetime.now(UTC),
                    by=str(caller.member_id)))  # fmt: skip
        await sla.refresh(s, ticket_ids=[ticket_id])
        view = await _view(
            s, ticket_id, (scope_rules.visible_team(caller) if caller is not None else None)
        )
        await _emit(s, origin, view.ticket, events.Event.ticket_created)
        if first_message is not None:
            await _emit(s, origin, view.ticket, events.Event.message_created,
                        events.message(first_message, "customer", None))  # fmt: skip
            if caller is None:  # from a channel: a reply draft for it (AI-native Feature 2)
                await ai_draft_queue.after_customer_message(s, origin.workspace_id, ticket_id)
            if not new.from_split:  # AI Triage in the background (never waits; imports and
                # splits never get here or are skipped)
                await ai_triage_queue.queue(
                    s, origin.workspace_id, ticket_id, ai_triage_rules.Trigger.created,
                    channel=new.channel.value, message_id=first_message,
                )  # fmt: skip
        if view.ticket["assignee_id"] is not None:
            by = origin.member_id if new.assignee_id is not None else None  # None: routing
            await _emit(s, origin, view.ticket, events.Event.assignment_changed,
                        events.assignment(None, view.ticket["assignee_id"], by))  # fmt: skip
        if caller is not None:
            await idempotency.remember(s, caller, idem, ticket_id)
        return view


async def get_ticket(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> TicketView:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope_rules.check(s, caller, ticket_id, edit=False)
        return await _view(s, ticket_id, scope_rules.visible_team(caller))


def _like(q: str) -> str:
    escaped = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


async def _page(
    s: AsyncSession,
    caller: Caller,
    *,
    status: Status | None,
    scope: str,
    priority: Priority | None,
    team_id: UUID | None,
    contact_id: UUID | None,
    company_id: UUID | None,
    q: str | None,
    sort: Sort,
    cursor: str | None,
    limit: int,
    imported: Sequence[str] | None = None,
    snoozed: bool | None = None,
    waiting: bool | None = None,
    triage: Mapping[str, Any] | None = None,
) -> tuple[Sequence[Row], str | None]:
    try:
        after = rules.decode_cursor(cursor, sort) if cursor else None
    except CursorError as exc:
        raise Invalid(str(exc)) from exc
    rows = await repo.list_tickets(
        s,
        me=caller.member_id,
        status=status.value if status else None,
        priority=priority.value if priority else None,
        team=team_id,
        contact=contact_id,
        company=company_id,
        imported=imported,
        snoozed=snoozed,
        waiting=waiting,
        visible_team=scope_rules.visible_team(caller),
        scope=scope,
        q_like=_like(q) if q else None,
        q_number=rules.number_in_query(q) if q else None,
        sort=sort.value,
        after=after,
        limit=limit + 1,
        triage=triage,
    )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        shape = rules.CURSOR_SHAPE[sort]
        keys: list[rules.CursorKey] = [
            int(last[f"k{i}"]) if kind == "int" else str(last[f"k{i}"])
            for i, kind in enumerate(shape, 1)
        ]
        next_cursor = rules.encode_cursor(sort, keys)
    return page, next_cursor


async def list_tickets(
    sm: Sessionmaker,
    caller: Caller,
    *,
    status: Status | None,
    scope: str,
    priority: Priority | None,
    team_id: UUID | None,
    company_id: UUID | None,
    q: str | None,
    sort: Sort = Sort.priority,
    cursor: str | None = None,
    limit: int = 50,
    imported: str | None = None,
    snoozed: bool | None = None,
    waiting: bool | None = None,
    triage: Mapping[str, Any] | None = None,
) -> TicketPage:
    """A page of tickets in `sort` order; pass `next_cursor` back as `cursor` for the
    next page (the same filters and sort must be sent again).

    `triage`: AI Triage filters (`ai_intent`, `topic`, `ai_urgency`, `sentiment`,
    `emotion`, `language`, `triage_state`, `type_id`), each one value or None.

    `imported`: only tickets brought from another help desk (M10): `any`, or one source.
    `snoozed`: True only snoozed tickets, False none of them (plan 1.1).
    `waiting`: True only unresolved tickets whose customer wrote last ("customer waiting
    on us", plan #2), False none of them.

    `counts` is per status (and how many are snoozed) and ignores the other filters, for
    the tabs.
    """
    require(caller, Action.read_ticket)
    try:
        # The same checks a saved view's filters pass (plan 1.2).
        f = rules.list_filters(
            status=status, scope=scope, priority=priority, team=team_id,
            company_id=company_id, q=q, sort=sort, imported=imported, snoozed=snoozed,
            waiting=waiting,
        )  # fmt: skip
    except FieldError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        rows, next_cursor = await _page(
            s,
            caller,
            status=f.status,
            scope=f.scope,
            priority=f.priority,
            team_id=f.team,
            contact_id=None,
            company_id=f.company_id,
            q=f.q,
            sort=f.sort,
            cursor=cursor,
            limit=limit,
            imported=f.sources,
            snoozed=f.snoozed,
            waiting=f.waiting,
            triage=triage,
        )
        counts = await repo.counts_by_status(s, scope_rules.visible_team(caller))
        snoozed_count = await repo.snoozed_count(s, scope_rules.visible_team(caller))
        waiting_count = await repo.waiting_count(s, scope_rules.visible_team(caller))
        cfg = await sla.config(s)
    return TicketPage(
        tickets=rows,
        counts={st.value: counts.get(st.value, 0) for st in Status}
        | {"snoozed": snoozed_count, "waiting": waiting_count},
        next_cursor=next_cursor,
        sla={r["id"]: sla.state(r, cfg) for r in rows},
    )


async def contact_tickets(
    sm: Sessionmaker,
    caller: Caller,
    contact_id: UUID,
    *,
    cursor: str | None = None,
    limit: int = 50,
) -> ContactTickets:
    """The customer card and every ticket of that customer, newest first (T19)."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        contact = await repo.get_contact(s, contact_id)
        if contact is None:
            raise NotFound("Customer not found.")
        rows, next_cursor = await _page(
            s,
            caller,
            status=None,
            scope="everyone",
            priority=None,
            team_id=None,
            contact_id=contact_id,
            company_id=None,
            q=None,
            sort=Sort.newest,
            cursor=cursor,
            limit=limit,
        )
        cfg = await sla.config(s)
    return ContactTickets(
        contact=contact,
        tickets=rows,
        next_cursor=next_cursor,
        sla={r["id"]: sla.state(r, cfg) for r in rows},
    )


async def company_tickets(
    sm: Sessionmaker,
    caller: Caller,
    company_id: UUID,
    *,
    cursor: str | None = None,
    limit: int = 50,
) -> tuple[Row, TicketPage]:
    """A company's visible live tickets, newest first."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        company = await company_repo.get(s, company_id)
        if company is None:
            raise NotFound("Company not found.")
        rows, next_cursor = await _page(
            s,
            caller,
            status=None,
            scope="everyone",
            priority=None,
            team_id=None,
            contact_id=None,
            company_id=company_id,
            q=None,
            sort=Sort.newest,
            cursor=cursor,
            limit=limit,
        )
        cfg = await sla.config(s)
    return company, TicketPage(
        tickets=rows,
        counts={},
        next_cursor=next_cursor,
        sla={row["id"]: sla.state(row, cfg) for row in rows},
    )


async def change_contact(
    sm: Sessionmaker,
    caller: Caller,
    contact_id: UUID,
    *,
    name: str | None = None,
    vip: bool | None = None,
    organization: str | None = None,
    company_id: UUID | None = None,
    set_organization: bool = False,
    set_company: bool = False,
) -> Row:
    """Edits the customer card: name and the VIP flag (T19)."""
    require(caller, Action.change_fields)
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.contact_erased(s, contact_id):
            # As notes and fields: an erased customer's card stays as the erase left it.
            raise Invalid("This customer was erased.")
        before = await repo.get_contact(s, contact_id)
        profile = await contact_repo.get(s, contact_id, lock=True)
        if profile is None:
            raise NotFound("Customer not found.")
        if set_organization:
            # The v1 `organization` text, kept for old clients: the company of that name.
            set_company, company_id = True, None
            if organization is not None and organization.strip():
                company_id = await company_repo.ensure(
                    s, caller.workspace_id, organization, cap=company_rules.MAX_COMPANIES
                )
                if company_id is None:
                    raise Conflict(
                        f"A workspace can have at most {company_rules.MAX_COMPANIES} companies."
                    )
        if set_company:
            if company_id is not None and await company_repo.get(s, company_id) is None:
                raise NotFound("Company not found.")
            await contact_repo.set_company(s, contact_id, company_id)
        if before is None or not await repo.update_contact(s, contact_id, name=name, vip=vip):
            raise NotFound("Customer not found.")
        contact = await repo.get_contact(s, contact_id)
        if contact is not None:
            if before["vip"] != contact["vip"]:  # VIP customers may have another SLA policy
                await sla.refresh(s, contact_id=contact_id)
                # Say so on every open ticket the new policy now applies to (B-10, plan 3.7.3).
                who = await _who(s, caller)
                body = (
                    f"Customer marked VIP by {who}" if contact["vip"] else f"VIP removed by {who}"
                )
                for ticket_id in await repo.open_ticket_ids(s, contact_id):
                    await _line(s, caller, ticket_id, body)
            changed = events.contact(before, contact)
            if changed is not None:
                await outbox.add(s, caller.workspace_id, changed["event"], None, changed)
    if contact is None:
        raise NotFound("Customer not found.")
    return contact


async def resolve_ticket(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    if_match: str | None = None,
    resolution: Mapping[str, Any] | None = None,
    tell_customer: bool = False,
) -> TicketView:
    """Resolves the ticket (T15), the same flow as setting the status to Resolved (T16).
    Resolving a ticket that is already resolved changes nothing.

    `resolution`: the receipt (differentiator plan #5), when the workspace asks for one.

    `change_ticket` writes the `ticket.resolved` event; CSAT (Phase 2) hooks in here."""
    require(caller, Action.reply)
    return await change_ticket(
        sm, caller, ticket_id, {"status": Status.resolved.value}, if_match=if_match,
        resolution=resolution, tell_customer=tell_customer,
    )  # fmt: skip


async def change_ticket(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    changes: Mapping[str, Any],
    *,
    if_match: str | None = None,
    resolution: Mapping[str, Any] | None = None,
    expect: Mapping[str, Any] | None = None,
    trace: dict[str, dict[str, Any]] | None = None,
    handover: str | None = None,
    quiet: bool = False,
    on_done: Callable[[AsyncSession], Awaitable[None]] | None = None,
    tell_customer: bool = False,
) -> TicketView:
    """Applies only the keys present in `changes`:
    subject, status, priority, type_id, team_id, assignee_id,
    fields (a value of None clears that field), add_tags, remove_tags,
    snooze_until (plan 1.1: a time puts the ticket in Pending until then; None ends a
    snooze and reopens it), language (the reply language, AI-native plan Feature 13).
    Bulk changes (plan 1.3) come through here too, one ticket at a time.

    With `if_match` (the ETag from reading the ticket), the change is refused with
    Conflict if anyone changed the ticket since (md 2B).

    Resolving checks the workspace's resolution receipts setting (plan #5): with
    `required` for the ticket's team, a resolve without `resolution` is refused, so a
    status change or a bulk resolve can't skip the receipt.

    Bulk undo (whitespace task 4): with `expect` ({field: value as `bulk.norm` gives it}),
    the change is refused with Conflict unless the ticket still has those values, checked
    under the row lock. `trace`, when given, is filled with the ticket's `bulk.TRACED`
    values before and after (`{"before": ..., "after": ...}`).

    Leave cover (whitespace item 23): `handover` (the reason, for the ticket line) lets the
    caller give away their OWN ticket without the `assign_others` right (the new assignee
    must still be active, take tickets and fit the ticket's team); `quiet` skips the
    assignee's bell for that hand-over (the leave sends one summary instead); `on_done` runs
    in the change's own transaction, so what it writes commits with the reassignment."""
    require(caller, Action.read_ticket)
    try:
        expected = rules.parse_if_match(if_match) if if_match is not None else None
    except FieldError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope_rules.check(s, caller, ticket_id, edit=True)
        current = await repo.lock_ticket(s, ticket_id)
        if current is None:
            raise NotFound("Ticket not found.")
        # Checked under the row lock, so two agents saving at once can't both pass.
        if expected is not None and current["updated_at"] != expected:
            raise Conflict(CHANGED_BY_SOMEONE_ELSE)
        if expect is not None and any(bulk_rules.norm(current[k]) != v for k, v in expect.items()):
            raise Conflict(bulk_rules.CHANGED_SINCE)
        new = {k: current[k] for k in ("subject", "status", "priority", "type_id", "team_id")}
        new |= {"assignee_id": current["assignee_id"], "reopen_count": current["reopen_count"]}
        new["fields"] = dict(current["fields"])
        new["tags"] = list(current["tags"])
        new["snoozed_until"] = current["snoozed_until"]
        lines: list[str] = []
        who = await _who(s, caller)

        if any(k != "assignee_id" for k in changes):
            require(caller, Action.change_fields)

        if "subject" in changes and changes["subject"] != current["subject"]:
            new["subject"] = changes["subject"]
            lines.append(f"Subject changed by {who}")

        if "status" in changes and changes["status"] != current["status"]:
            status = Status(changes["status"])
            if status is Status.resolved:
                await children.refuse_open_children(s, ticket_id)
            if current["status"] == Status.resolved.value:
                new["reopen_count"] += 1
            new["status"] = status.value
            lines.append(f"Status set to {rules.title(status.value)} by {who}")

        if "snooze_until" in changes:
            if "status" in changes:
                raise Invalid("Snoozing sets the status itself: send a status or a snooze.")
            until = changes["snooze_until"]
            if until is not None:
                if current["status"] == Status.resolved.value:
                    raise Conflict(RESOLVED_CANT_SNOOZE)
                try:
                    until = snooze_rules.check_until(until, datetime.now(UTC))
                except snooze_rules.SnoozeError as exc:
                    raise Invalid(str(exc)) from exc
                new["status"] = Status.pending.value
                new["snoozed_until"] = until
                lines.append(snooze_rules.snoozed_line(until, who))
            elif current["snoozed_until"] is not None:
                new["status"] = Status.open.value
                new["snoozed_until"] = None
                lines.append(snooze_rules.unsnoozed_line(who))
        elif new["status"] != Status.pending.value and current["snoozed_until"] is not None:
            new["snoozed_until"] = None  # the database clears it with the status
            lines.append(snooze_rules.CLEARED_LINE)

        language_changed = "language" in changes and changes["language"] != current["language"]
        if language_changed:
            if not isinstance(changes["language"], str) or not rules.LANGUAGE.match(
                changes["language"]
            ):
                raise Invalid("language is a code such as hi, en or en-IN.")
            lines.append(f"Reply language set to {changes['language']} by {who}")

        if "priority" in changes and changes["priority"] != current["priority"]:
            new["priority"] = Priority(changes["priority"]).value
            lines.append(f"Priority set to {rules.title(new['priority'])} by {who}")

        type_changed = "type_id" in changes and changes["type_id"] != current["type_id"]
        if type_changed:
            new["type_id"] = changes["type_id"]
            type_name, _ = await _type_defs(s, new["type_id"])
            lines.append(
                f"Type set to {type_name} by {who}" if type_name else f"Type cleared by {who}"
            )

        if type_changed or "fields" in changes:
            new_type, defs = await _type_defs(s, new["type_id"])
            values: dict[str, Any] = dict(current["fields"])
            dropped: dict[str, str] = {}
            try:
                if type_changed:
                    # Values that don't fit the new type are dropped, each with a line.
                    values, dropped = rules.carry_over(defs, values)
                # Only the values sent are checked, so old values never block an edit.
                for key, value in rules.clean_changes(defs, changes.get("fields") or {}).items():
                    if value is None:
                        values.pop(key, None)
                    else:
                        values[key] = value
            except FieldError as exc:
                raise _invalid(exc) from exc
            if type_changed:
                missing = rules.first_missing_required(defs, values)
                if missing:
                    raise Invalid(f"{missing.label} is required.")
                _, old_defs = await _type_defs(s, current["type_id"])
                old_labels = {d.key: d.label for d in old_defs}
                why = {
                    "missing": f"not in {new_type}" if new_type else "type cleared",
                    "invalid": f"not valid for {new_type}",
                }
                order = [d.key for d in old_defs] + sorted(set(dropped) - set(old_labels))
                for key in (k for k in order if k in dropped):
                    label = old_labels.get(key, key)
                    lines.append(f"{label} cleared by {who} ({why[dropped[key]]})")
            for d in defs:
                before, after = current["fields"].get(d.key), values.get(d.key)
                if d.key not in dropped and before != after:
                    lines.append(
                        f"{d.label} set to {after} by {who}"
                        if after is not None
                        else f"{d.label} cleared by {who}"
                    )
            new["fields"] = values

        if "team_id" in changes and changes["team_id"] != current["team_id"]:
            new["team_id"] = changes["team_id"]
            team = await _team_name(s, new["team_id"])
            lines.append(f"Team set to {team} by {who}" if team else f"Team cleared by {who}")

        if "assignee_id" in changes and changes["assignee_id"] != current["assignee_id"]:
            new["assignee_id"] = changes["assignee_id"]
            name = await _check_assignee(
                s,
                caller,
                new["assignee_id"],
                current["assignee_id"],
                team_id=new["team_id"],
                handover=handover is not None,
            )
            note = f" ({handover})" if handover else ""
            lines.append(
                f"Assigned to {name} by {who}{note}" if name else f"Unassigned by {who}{note}"
            )

        routed_to: UUID | None = None
        rerouted = False  # routing chose the assignee (an event's `by` is then null)
        moved_team = "team_id" in changes and changes["team_id"] != current["team_id"]
        # A resolved ticket keeps the person who resolved it: routing it again would hand a
        # closed ticket to someone else and spend their round-robin turn.
        resolved = new["status"] == Status.resolved.value
        if (
            moved_team
            and new["team_id"] is not None
            and "assignee_id" not in changes
            and not resolved
        ):
            # Re-routing replaces the assignee, so taking a ticket away from someone else
            # needs the same right as reassigning it directly (B1). Routing an unassigned
            # ticket, or the caller's own, is the system's choice, as on create.
            if current["assignee_id"] not in (None, caller.member_id):
                require(caller, Action.assign_others)
            pick = await routing.route(
                s,
                ticket_id=ticket_id,
                team_id=new["team_id"],
                channel=current["channel"],
                type_id=new["type_id"],
            )
            routed_to = pick.agent.member_id if pick.agent else None
            rerouted = True
            new["assignee_id"] = routed_to
            lines.append(pick.line)

        if changes.get("add_tags") or changes.get("remove_tags"):
            try:
                add = rules.clean_tags(changes.get("add_tags") or [])
                remove = set(rules.clean_tags(changes.get("remove_tags") or []))
                tags = rules.clean_tags([t for t in new["tags"] if t not in remove] + add)
            except FieldError as exc:
                raise _invalid(exc) from exc
            lines += [f"Tag {t} added by {who}" for t in tags if t not in current["tags"]]
            lines += [f"Tag {t} removed by {who}" for t in current["tags"] if t not in tags]
            new["tags"] = tags

        resolving = new["status"] == Status.resolved.value != current["status"]
        receipt = None
        if resolving:
            receipt = await receipts.check_on_resolve(s, new["team_id"], resolution)
        elif resolution is not None:
            raise Conflict(ALREADY_RESOLVED_RECEIPT)
        if lines:
            await repo.update_ticket(s, ticket_id, new)
            if language_changed:
                await repo.set_language(s, ticket_id, changes["language"])
            if (
                new["snoozed_until"] is not None
                and new["snoozed_until"] != current["snoozed_until"]
            ):
                await repo.set_snooze(s, ticket_id, new["snoozed_until"])
            await sla.refresh(s, ticket_ids=[ticket_id])
            for body in lines:
                await _line(s, caller, ticket_id, body)
            await _mark_sources(s, caller, ticket_id, current, new, rerouted=rerouted,
                                language=language_changed)  # fmt: skip
        if new["status"] != current["status"]:  # followers hear of status changes (1.5)
            await followers.tell(
                s, caller.workspace_id, ticket_id,
                status_note(current["number"], new["status"], who, new["subject"]),
                exclude=[caller.member_id],
            )  # fmt: skip
        if routed_to is not None:
            await _tell_assignee(s, caller, ticket_id, routed_to, current["number"], new["subject"])
        elif (  # handed to someone by hand: routing did not run, so tell them here (B-24)
            "assignee_id" in changes
            and new["assignee_id"] is not None
            and new["assignee_id"] != current["assignee_id"]
        ):
            if quiet:  # a leave's hand-over: one summary for the cover agent, not a bell each
                await followers.follow(s, caller.workspace_id, ticket_id, [new["assignee_id"]])
            else:
                await _tell_assignee(
                    s, caller, ticket_id, new["assignee_id"], current["number"], new["subject"],
                    by=who,
                )  # fmt: skip
        saved = None
        if receipt is not None:
            saved = await receipts.save_on_resolve(s, caller, current, receipt)
            await _line(s, caller, ticket_id, f"Resolution receipt added by {who}")
        if resolving:
            await children.child_resolved(s, caller.workspace_id, current, who, caller.member_id)
        if on_done is not None:
            await on_done(s)
        if resolving and tell_customer:
            await _tell_resolved(s, caller, ticket_id, who)
        view = await _view(s, ticket_id, scope_rules.visible_team(caller))
        if trace is not None:
            trace["before"] = {k: current[k] for k in bulk_rules.TRACED}
            trace["after"] = {k: new[k] for k in bulk_rules.TRACED}
        if lines:
            # The AI is nobody's member id: its events carry no `by` (R7).
            actor = None if rerouted or caller.ai_action_id else caller.member_id
            for event, extra in events.after_change(current, new, actor):
                if event is events.Event.ticket_resolved:
                    part = receipt_rules.webhook_part(saved, with_text=False)
                    extra = {**extra, "resolution": part}
                await _emit(s, caller, view.ticket, event, extra)
        return view


async def _tell_resolved(s: AsyncSession, caller: Caller, ticket_id: UUID, who: str) -> None:
    """The workspace's resolve message into a widget chat, as a reply from the person who
    resolved it. Never for an API key or the AI, or someone who may not reply."""
    if caller.api_key_id is not None or caller.ai_action_id is not None:
        return
    if not caller.can(Action.reply):
        return
    body = await resolved_chats.resolve_message(s, ticket_id)
    detail = await repo.ticket_detail(s, ticket_id)
    if body is None or detail is None or not detail["accepted"]:
        return
    try:
        async with s.begin_nested():
            await messages.add_chat_notice(s, caller, detail, body=body, who=who)
    except Exception:
        logger.exception("resolve message not sent", extra={"ticket_id": ticket_id})


async def _mark_sources(
    s: AsyncSession,
    caller: Caller,
    ticket_id: UUID,
    current: Mapping[Any, Any],
    new: Mapping[str, Any],
    *,
    rerouted: bool,
    language: bool,
) -> None:
    """Who set each changed field (AI Triage precedence, plan 10.1): a person, or the AI
    acting through autonomy; an assignee routing picked is `routing`. Tags a person removes
    are remembered so AI never adds them back to this ticket."""
    now = datetime.now(UTC)
    src = ai_triage_rules.Source.ai if caller.ai_action_id else ai_triage_rules.Source.person
    by = None if caller.ai_action_id else str(caller.member_id)
    moved = [k for k in ("priority", "status", "type_id", "team_id") if new[k] != current[k]]
    if language:
        moved.append("language")
    entries = ai_triage_rules.marks(moved, src, now, by=by)
    if new["assignee_id"] != current["assignee_id"]:
        who = ai_triage_rules.Source.routing if rerouted else src
        entries |= ai_triage_rules.marks(["assignee_id"], who, now,
                                         by=None if rerouted else by)  # fmt: skip
    removed: list[str] = []
    added: list[str] = []
    if src is ai_triage_rules.Source.person:
        removed = [t for t in current["tags"] if t not in new["tags"]]
        added = [t for t in new["tags"] if t not in current["tags"]]
    if src is ai_triage_rules.Source.person:
        # AI Triage C25: a person changed what AI set less than a day ago: a correction.
        for name, run_id in ai_triage_signals.edited_after(current["set_by"], moved, now):
            column = {v: k for k, v in ai_triage_signals.FEEDBACK_NAME.items()}[name]
            await triage_repo.insert_feedback(
                s, caller.workspace_id, ticket_id=ticket_id,
                run_id=UUID(run_id) if run_id else None, field=name, verdict="edited_after",
                ai_value=_short(current[column]), correct_value=_short(new[column]), note=None,
                member_id=caller.member_id,
            )  # fmt: skip
    await triage_repo.merge_set_by(s, ticket_id, entries, removed=removed, added=added)


def _short(value: Any) -> str | None:
    return None if value is None else str(value)[:200]


NOT_WAITING = "This ticket isn't waiting to be accepted."
ALREADY_RESOLVED_RECEIPT = (
    "This ticket is resolved already: change its receipt with PATCH .../resolution."
)
RESOLVED_CANT_SNOOZE = "A resolved ticket can't be snoozed. Reopen it first."


def status_note(number: int, status: str, who: str, subject: str) -> str:
    """A follower's notification when the status changed (plan 1.5)."""
    return f"{rules.label(number)} is now {rules.title(status)} ({who}): {subject}"[:500]


async def accept_ticket(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    *,
    idem: Idempotency | None = None,
    mobile: bool = False,
) -> TicketView:
    """Accept chat (md 7.1 point 3): the caller takes a handover. It is assigned to them
    (taking it from someone else needs `assign_others`), replies are allowed from now on,
    and `handover.accepted` tells the connector to take the chat over in Cevanos, so the
    customer sees that a person joined. From the mobile app (a reply on a waiting chat)
    the line is "Neha joined the chat (mobile)" (md P8)."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope_rules.check(s, caller, ticket_id, edit=True)
        made = await idempotency.begin(s, caller, idem)
        if made is not None:
            return await _view(s, made, scope_rules.visible_team(caller))
        current = await repo.lock_ticket(s, ticket_id)
        detail = await repo.ticket_detail(s, ticket_id)
        if current is None or detail is None:
            raise NotFound("Ticket not found.")
        if detail["accepted"]:
            raise Conflict(NOT_WAITING)
        who = await _who(s, caller)
        new = {"assignee_id": caller.member_id}
        if current["assignee_id"] != caller.member_id:
            await _check_assignee(
                s, caller, caller.member_id, current["assignee_id"], team_id=current["team_id"]
            )
            await repo.set_assignee(s, ticket_id, caller.member_id)
            await _line(s, caller, ticket_id, f"Assigned to {who} by {who}")
        await followers.follow(s, caller.workspace_id, ticket_id, [caller.member_id])
        await repo.set_accepted(s, ticket_id)
        line = f"{who} joined the chat (mobile)" if mobile else f"Chat accepted by {who}"
        await _line(s, caller, ticket_id, line)
        view = await _view(s, ticket_id, scope_rules.visible_team(caller))
        for event, extra in events.after_change(current, dict(current) | new, caller.member_id):
            await _emit(s, caller, view.ticket, event, extra)
        await _emit(s, caller, view.ticket, events.Event.handover_accepted,
                    {"by": str(caller.member_id)})  # fmt: skip
        # A person has the chat now: a reply draft for it (AI-native Feature 2).
        await ai_draft_queue.after_customer_message(s, caller.workspace_id, ticket_id)
        await idempotency.remember(s, caller, idem, ticket_id)
        return view
