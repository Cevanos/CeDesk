"""Incidents (differentiator plan #6); the rules are in domain/incidents.py.

- The worker (`detect_everywhere`, every minute with the other alerts): first new tickets
  that match an active incident's topic or tag join it (each gets "Part of INC-12"), then
  groups of tickets that reached the threshold become suggested incidents, and the
  workspace's Admins and Supervisors are told. Nothing is sent to customers.
- People with `manage_incidents` (Admins and Supervisors) list, open, change, dismiss and
  resolve incidents, add or remove tickets, and send one update to every customer.
- An update and a resolve go to each ticket through the normal reply and resolve paths,
  each ticket in its own transaction (signatures, threading, suppression, SLA, CSAT and
  receipts stay as on a single ticket); one ticket that fails never stops the others,
  and the answer counts them.
- Events (`incident.created`, `incident.updated`, `incident.resolved`) go through the
  outbox; changes are audited (area `incidents`), ids and counts only.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import events, paging
from cedesk.helpdesk.domain import incidents as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.incidents import IncidentError, IncidentState
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import Status
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import incidents as repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import outbox
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.repo.incidents import Row
from cedesk.helpdesk.service import audit, messages, resolution, scope, tickets
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Invalid, NotFound, ServiceError
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.messages import MessageKind

logger = logging.getLogger("cedesk.incidents")

NOT_FOUND = "Incident not found."
CURSOR_KIND = "incident"
TICKETS_SHOWN = 200
JOIN_MAX = 500  # tickets one incident takes in one pass


def _invalid(exc: IncidentError) -> Invalid:
    return Invalid(str(exc))


async def _line(s: AsyncSession, workspace_id: UUID, ticket_id: UUID, body: str) -> None:
    await ticket_repo.insert_message(
        s,
        workspace_id=workspace_id,
        ticket_id=ticket_id,
        kind="system",
        body=body[:50_000],
        author_member_id=None,
        author_name=None,
    )


def _payload(
    event: events.Event, incident: Row, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "event": event.value,
        "incident": {
            "id": str(incident["id"]),
            "number": incident["number"],
            "label": rules.label(int(incident["number"])),
            "title": incident["title"],
            "state": incident["state"],
            "tickets": int(incident["ticket_count"]),
        },
        **(extra or {}),
    }


async def _event(
    s: AsyncSession,
    workspace_id: UUID,
    event: events.Event,
    incident_id: UUID,
    extra: Mapping[str, Any] | None = None,
) -> None:
    row = await repo.get(s, incident_id)
    assert row is not None
    await outbox.add(s, workspace_id, event.value, None, _payload(event, row, extra))


# --- Detection (the worker) ---


async def detect_workspace(sm: Sessionmaker, workspace_id: UUID) -> int:
    """One workspace, one transaction. Returns how many incidents were suggested."""
    async with workspace_session(sm, workspace_id) as s:
        threshold, window = await repo.settings(s)
        for incident in await repo.active_with_key(s):
            found = await repo.matching_new(s, incident, window, JOIN_MAX)
            added = await repo.add_tickets(s, workspace_id, incident["id"], found, None)
            for ticket_id in added:
                await _line(
                    s, workspace_id, ticket_id, f"Part of {rules.label(int(incident['number']))}"
                )
        recent = await repo.recent_tickets(s, window)
        groups = rules.spikes(recent, threshold=threshold, covered=await repo.active_keys(s))
        managers = await repo.managers(s) if groups else []
        for group in groups:
            number = await repo.next_number(s, workspace_id)
            incident_id = await repo.insert(
                s,
                workspace_id,
                number=number,
                title=group.title,
                state=IncidentState.suggested.value,
                kind=group.kind.value,
                value=group.value,
                owner_id=None,
                team_id=None,
                by=None,
            )
            ids = [UUID(t) for t in group.ticket_ids]
            added = await repo.add_tickets(s, workspace_id, incident_id, ids, None)
            label = rules.label(number)
            for ticket_id in added:
                await _line(s, workspace_id, ticket_id, f"Part of {label}")
            if managers and added:
                await message_repo.notify(
                    s,
                    workspace_id=workspace_id,
                    member_ids=managers,
                    ticket_id=added[0],
                    kind="incident",
                    body=f"{label} suggested: {group.title} in {window} minutes"[:500],
                )
            await _event(s, workspace_id, events.Event.incident_created, incident_id)
        return len(groups)


async def detect_everywhere(sm: Sessionmaker) -> int:
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    found = 0
    for ws in workspace_ids:
        try:
            found += await detect_workspace(sm, ws)
        except Exception:  # one workspace never stops the others
            logger.exception("incident detection failed", extra={"workspace_id": str(ws)})
    return found


# --- Settings (Admin) ---


@dataclass(frozen=True)
class Settings:
    threshold: int
    window_minutes: int


async def get_settings(sm: Sessionmaker, caller: Caller) -> Settings:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        return Settings(*await repo.settings(s))


async def save_settings(sm: Sessionmaker, caller: Caller, threshold: int, window: int) -> Settings:
    require(caller, Action.settings)
    try:
        rules.check_settings(threshold, window)
    except IncidentError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        before = await repo.settings(s)
        await repo.save_settings(s, caller.workspace_id, threshold, window, caller.member_id)
        if before != (threshold, window):
            await audit.record(
                s,
                caller,
                Area.incidents,
                "settings_changed",
                "Incident detection",
                detail={"threshold": threshold, "window_minutes": window},
            )
    return Settings(threshold, window)


# --- Incidents ---


@dataclass(frozen=True)
class Detail:
    incident: Row
    tickets: Sequence[Row]


@dataclass(frozen=True)
class Page:
    incidents: Sequence[Row]
    next_cursor: str | None


async def _get(s: AsyncSession, incident_id: UUID, *, lock: bool = False) -> Row:
    row = await repo.get(s, incident_id, lock=lock)
    if row is None:
        raise NotFound(NOT_FOUND)
    return row


async def _detail(s: AsyncSession, incident_id: UUID) -> Detail:
    return Detail(await _get(s, incident_id), await repo.tickets(s, incident_id, TICKETS_SHOWN))


async def list_incidents(
    sm: Sessionmaker,
    caller: Caller,
    *,
    state: IncidentState | None,
    limit: int = paging.DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page:
    require(caller, Action.manage_incidents)
    before: tuple[datetime, UUID] | None = None
    if cursor:
        try:
            before = paging.decode_time(cursor, CURSOR_KIND)
        except paging.CursorError as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = list(
            await repo.page(s, state=state.value if state else None, limit=limit, before=before)
        )
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = paging.encode_time(CURSOR_KIND, rows[-1]["created_at"], rows[-1]["id"]) if more else None
    return Page(rows, nxt)


async def get_incident(sm: Sessionmaker, caller: Caller, incident_id: UUID) -> Detail:
    require(caller, Action.manage_incidents)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await _detail(s, incident_id)


async def _check_ticket_ids(s: AsyncSession, caller: Caller, ids: Sequence[UUID]) -> list[UUID]:
    unique = list(dict.fromkeys(ids))
    if len(unique) > rules.TICKETS_MAX:
        raise Invalid(f"At most {rules.TICKETS_MAX} tickets at once.")
    for ticket_id in unique:
        await scope.check(s, caller, ticket_id, edit=True)
        if not (await ticket_repo.ticket_team(s, ticket_id))[0]:
            raise Invalid("One of the tickets doesn't exist.")
    return unique


async def _add(s: AsyncSession, caller: Caller, incident: Row, ids: Sequence[UUID]) -> list[UUID]:
    added = await repo.add_tickets(s, caller.workspace_id, incident["id"], ids, caller.member_id)
    label = rules.label(int(incident["number"]))
    for ticket_id in added:
        await _line(s, caller.workspace_id, ticket_id, f"Part of {label}")
    return added


async def create(
    sm: Sessionmaker,
    caller: Caller,
    *,
    title: str,
    ticket_ids: Sequence[UUID],
    owner_id: UUID | None,
    team_id: UUID | None,
    kind: str | None = None,
    value: str | None = None,
) -> Detail:
    """An incident opened by hand (state `open`). With `kind` and `value` (a topic or a
    tag), new matching tickets join it."""
    require(caller, Action.manage_incidents)
    try:
        clean = rules.clean_title(title)
    except IncidentError as exc:
        raise _invalid(exc) from exc
    if (kind is None) != (value is None):
        raise Invalid("Send kind and value together (a topic or a tag), or neither.")
    async with workspace_session(sm, caller.workspace_id) as s:
        ids = await _check_ticket_ids(s, caller, ticket_ids)
        number = await repo.next_number(s, caller.workspace_id)
        incident_id = await repo.insert(
            s,
            caller.workspace_id,
            number=number,
            title=clean,
            state=IncidentState.open.value,
            kind=kind,
            value=value,
            owner_id=owner_id,
            team_id=team_id,
            by=caller.member_id,
        )
        await _add(s, caller, await _get(s, incident_id), ids)
        await _event(s, caller.workspace_id, events.Event.incident_created, incident_id)
        await audit.record(
            s,
            caller,
            Area.incidents,
            "created",
            rules.label(number),
            target_id=incident_id,
            detail={"tickets": len(ids)},
        )
        return await _detail(s, incident_id)


async def change(
    sm: Sessionmaker, caller: Caller, incident_id: UUID, changes: Mapping[str, Any]
) -> Detail:
    """The keys present: title, owner_id, team_id, state (`open` or `dismissed`)."""
    require(caller, Action.manage_incidents)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _get(s, incident_id, lock=True)
        try:
            title = rules.clean_title(changes["title"]) if "title" in changes else row["title"]
            state = changes.get("state") or row["state"]
            rules.check_move(row["state"], state)
        except IncidentError as exc:
            raise _invalid(exc) from exc
        owner = changes["owner_id"] if "owner_id" in changes else row["owner_id"]
        team = changes["team_id"] if "team_id" in changes else row["team_id"]
        await repo.update(s, incident_id, title=title, state=state, owner_id=owner, team_id=team)
        if state != row["state"]:
            await repo.set_active(s, incident_id, state in rules.ACTIVE)
        changed = [
            k
            for k in ("title", "owner_id", "team_id", "state")
            if k in changes and changes[k] != row[k]
        ]
        if changed:
            await _event(
                s,
                caller.workspace_id,
                events.Event.incident_updated,
                incident_id,
                {"changes": changed},
            )
            await audit.record(
                s,
                caller,
                Area.incidents,
                "changed",
                rules.label(int(row["number"])),
                target_id=incident_id,
                detail={"changes": changed, "state": state},
            )
        return await _detail(s, incident_id)


async def add_tickets(
    sm: Sessionmaker, caller: Caller, incident_id: UUID, ticket_ids: Sequence[UUID]
) -> Detail:
    require(caller, Action.manage_incidents)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _get(s, incident_id, lock=True)
        try:
            rules.check_takes_tickets(row["state"])
        except IncidentError as exc:
            raise _invalid(exc) from exc
        ids = await _check_ticket_ids(s, caller, ticket_ids)
        added = await _add(s, caller, row, ids)
        if len(added) < len(ids):
            # Already here, or in another active incident: say which, and add nothing.
            raise Invalid(
                f"{len(ids) - len(added)} of the tickets are already in an incident. "
                "Remove them from it first."
            )
        await _event(
            s,
            caller.workspace_id,
            events.Event.incident_updated,
            incident_id,
            {"changes": ["tickets"]},
        )
        return await _detail(s, incident_id)


async def remove_ticket(
    sm: Sessionmaker, caller: Caller, incident_id: UUID, ticket_id: UUID
) -> Detail:
    require(caller, Action.manage_incidents)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _get(s, incident_id, lock=True)
        await scope.check(s, caller, ticket_id, edit=True)
        if not await repo.remove_ticket(s, incident_id, ticket_id):
            raise NotFound("That ticket isn't in this incident.")
        await _line(
            s, caller.workspace_id, ticket_id, f"Taken out of {rules.label(int(row['number']))}"
        )
        await _event(
            s,
            caller.workspace_id,
            events.Event.incident_updated,
            incident_id,
            {"changes": ["tickets"]},
        )
        return await _detail(s, incident_id)


# --- One update to every customer, and resolving ---


@dataclass
class Outcome:
    sent: int = 0
    skipped: int = 0  # erased customers, merged tickets
    failed: list[tuple[UUID, str]] = field(default_factory=list)


async def _reply_one(sm: Sessionmaker, caller: Caller, ticket_id: UUID, body: str) -> None:
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        await ticket_repo.lock_ticket(s, ticket_id)
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        if detail is None:
            raise NotFound("Ticket not found.")
        me = await ticket_repo.member_brief(s, caller.member_id)
        who = str(me["name"]) if me else "someone"
        await messages.add_message(s, caller, detail, kind=MessageKind.reply, body=body, who=who)


def _reachable(row: Row) -> bool:
    return not row["customer_erased"] and row["merged_into_id"] is None


async def send_update(
    sm: Sessionmaker,
    caller: Caller,
    incident_id: UUID,
    text: str,
    *,
    confirm: bool,
    spend: Callable[[], None] | None = None,
) -> tuple[int, Outcome | None]:
    """Without `confirm`: how many customers it would reach, nothing sent. With it: one
    public reply per ticket, the normal way. Returns (customers, outcome)."""
    require(caller, Action.manage_incidents)
    require(caller, Action.reply)
    try:
        body = rules.clean_update(text)
    except IncidentError as exc:
        raise _invalid(exc) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _get(s, incident_id)
        rows = await repo.tickets(s, incident_id, rules.TICKETS_MAX + 1)
    if len(rows) > rules.TICKETS_MAX:
        raise Invalid(f"An update reaches at most {rules.TICKETS_MAX} tickets.")
    targets = [r for r in rows if _reachable(r)]
    if not confirm:
        return len(targets), None
    if spend is not None:
        spend()
    outcome = Outcome(skipped=len(rows) - len(targets))
    for r in targets:
        try:
            await _reply_one(sm, caller, r["id"], body)
        except ServiceError as exc:
            outcome.failed.append((r["id"], exc.message))
        except Exception:
            logger.exception("incident update failed on one ticket")
            outcome.failed.append((r["id"], "Something went wrong."))
        else:
            outcome.sent += 1
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.record_update(s, incident_id, body, outcome.sent)
        await _event(
            s,
            caller.workspace_id,
            events.Event.incident_updated,
            incident_id,
            {"changes": ["customer_update"], "sent": outcome.sent},
        )
        await audit.record(
            s,
            caller,
            Area.incidents,
            "update_sent",
            rules.label(int(row["number"])),
            target_id=incident_id,
            detail={
                "sent": outcome.sent,
                "skipped": outcome.skipped,
                "failed": len(outcome.failed),
            },
        )
    return len(targets), outcome


async def resolve(
    sm: Sessionmaker,
    caller: Caller,
    incident_id: UUID,
    *,
    resolve_tickets: bool,
    final_update: str | None,
    spend: Callable[[], None] | None = None,
) -> tuple[Detail, Outcome | None, Outcome | None]:
    """Resolves the incident; with `resolve_tickets`, each open ticket through the normal
    resolve. Refused (nothing done) when some of them need a resolution receipt: those
    are resolved one by one. `final_update` goes to the customers first."""
    require(caller, Action.manage_incidents)
    if resolve_tickets:
        require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _get(s, incident_id)
        if row["state"] == IncidentState.resolved.value:
            raise Invalid("This incident is already resolved.")
        rows = await repo.tickets(s, incident_id, rules.TICKETS_MAX + 1)
        if len(rows) > rules.TICKETS_MAX:
            raise Invalid(f"Resolve at most {rules.TICKETS_MAX} tickets at once.")
        open_rows = [
            r for r in rows if r["status"] != Status.resolved.value and r["merged_into_id"] is None
        ]
        if resolve_tickets:
            setting = await resolution.load_setting(s)
            needing = [r for r in open_rows if setting.needed(r["team_id"])]
            if needing:
                word = "ticket needs" if len(needing) == 1 else "tickets need"
                raise Invalid(
                    f"{len(needing)} {word} a resolution receipt. Resolve those one by one, "
                    "or resolve the incident without its tickets."
                )
    update_outcome = None
    if final_update:
        _, update_outcome = await send_update(
            sm, caller, incident_id, final_update, confirm=True, spend=spend
        )
    resolved = None
    if resolve_tickets:
        resolved = Outcome()
        for r in open_rows:
            try:
                await tickets.resolve_ticket(sm, caller, r["id"])
            except ServiceError as exc:
                resolved.failed.append((r["id"], exc.message))
            except Exception:
                logger.exception("incident resolve failed on one ticket")
                resolved.failed.append((r["id"], "Something went wrong."))
            else:
                resolved.sent += 1
    async with workspace_session(sm, caller.workspace_id) as s:
        current = await _get(s, incident_id, lock=True)
        await repo.update(
            s,
            incident_id,
            title=current["title"],
            state=IncidentState.resolved.value,
            owner_id=current["owner_id"],
            team_id=current["team_id"],
        )
        await repo.set_active(s, incident_id, False)
        extra = {"tickets_resolved": resolved.sent if resolved else 0}
        await _event(s, caller.workspace_id, events.Event.incident_resolved, incident_id, extra)
        await audit.record(
            s,
            caller,
            Area.incidents,
            "resolved",
            rules.label(int(row["number"])),
            target_id=incident_id,
            detail=extra | {"failed": len(resolved.failed) if resolved else 0},
        )
        return await _detail(s, incident_id), update_outcome, resolved


async def for_ticket(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Row | None:
    """The active incident a ticket is in (for the ticket page): anyone who reads it."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        if not (await ticket_repo.ticket_team(s, ticket_id))[0]:
            raise NotFound("Ticket not found.")
        return await repo.ticket_incident(s, ticket_id)
