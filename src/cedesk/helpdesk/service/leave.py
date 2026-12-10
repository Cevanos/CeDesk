"""Planned leave with ticket cover (whitespace item 23).

An agent plans a leave, or someone with the right to assign tickets plans it for them.
Before confirming, a preview says what the leave would hand over (counts, what is due or
overdue, the most urgent tickets, and what each possible cover agent would carry). At the
start the worker (`run_everywhere`) sets the agent Offline and hands tickets over in
batches; at the end it puts the status back. A customer's reply on a ticket whose owner is
on leave is routed in `service/customer_replies.py`.

Which tickets move is the choice of whoever plans the leave (`scope`), never of the
people receiving them, and it is worked out when the leave starts, not when it is planned.
Tickets are not given back when the leave ends.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import leave as rules
from cedesk.helpdesk.domain import ticket_tools as time_rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.bulk import norm
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import leave as repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import routing as routing_repo
from cedesk.helpdesk.repo import ticket_tools as time_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.repo.leave import Row
from cedesk.helpdesk.service import audit, routing, tickets
from cedesk.helpdesk.service.auth import Sessionmaker, caller_for_member, member_access
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound
from cedesk.helpdesk.service.members import require

logger = logging.getLogger("cedesk.leave")

PEOPLE_ONLY = "A leave belongs to a person, so an API key can't plan it."
OVER = "That leave is over already."


@dataclass(frozen=True)
class Candidate:
    member_id: UUID
    name: str
    status: str
    open: int
    capacity: int
    after: int  # what they would carry if they took everything this leave hands over


@dataclass(frozen=True)
class Preview:
    member_id: UUID
    member_name: str
    starts_at: datetime
    ends_at: datetime
    days: int
    scope: rules.LeaveScope
    open_count: int
    pending_count: int
    total: int
    overdue: int
    due_in_window: int
    needs_attention: int
    to_move: int  # what the chosen scope would hand over
    tickets: Sequence[Row]
    candidates: Sequence[Candidate]
    free_slots: int  # what the available agents could still take: an estimate for `team`


def _now() -> datetime:
    return datetime.now(UTC)


def _people_only(caller: Caller) -> None:
    if caller.api_key_id is not None:
        raise Forbidden(PEOPLE_ONLY)


def _may_manage(caller: Caller, member_id: UUID) -> None:
    """Your own leave: anyone who takes tickets. Someone else's: the right to assign
    tickets to others (Supervisor, Admin), or the settings right."""
    _people_only(caller)
    if member_id == caller.member_id:
        if not caller.access.takes_tickets:
            raise Forbidden("Your role takes no tickets, so it has no leave to plan.")
        return
    if not (caller.can(Action.assign_others) or caller.can(Action.settings)):
        raise Forbidden("Only a supervisor or an admin can plan another person's leave.")


async def _member(s: AsyncSession, member_id: UUID, what: str) -> Row:
    member = await ticket_repo.member_brief(s, member_id)
    if member is None:
        raise NotFound("Member not found.")
    if not member["is_active"]:
        raise Invalid(f"{member['name']} is deactivated, so can't {what}.")
    if not member_access(member).takes_tickets:
        raise Invalid(f"{member['name']}'s role takes no tickets, so they can't {what}.")
    return member


async def _window(s: AsyncSession, from_date: date, to_date: date, now: datetime) -> rules.Window:
    tz = rules.zone(await repo.workspace_timezone(s))
    try:
        return rules.window(from_date, to_date, tz, now)
    except rules.LeaveError as exc:
        raise Invalid(str(exc)) from exc


def _capacity(agent: Mapping[Any, Any]) -> int:
    return sum(int(agent[f"cap_{c}"]) for c in agent["channels"])


async def preview(
    sm: Sessionmaker,
    caller: Caller,
    member_id: UUID,
    from_date: date,
    to_date: date,
    scope: rules.LeaveScope | None,
    now: datetime | None = None,
) -> Preview:
    """What this leave would hand over, for the screen before the person confirms."""
    _may_manage(caller, member_id)
    now = now or _now()
    async with workspace_session(sm, caller.workspace_id) as s:
        member = await _member(s, member_id, "plan a leave")
        win = await _window(s, from_date, to_date, now)
        chosen = scope or rules.default_scope(win.days)
        counts = await repo.ticket_counts(s, member_id, win.starts_at, win.ends_at, now)
        to_move = int(
            counts["total"] if chosen is rules.LeaveScope.all else counts["needs_attention"]
        )
        listed = await repo.urgent_tickets(
            s,
            member_id,
            everything=chosen is rules.LeaveScope.all,
            starts_at=win.starts_at,
            ends_at=win.ends_at,
            limit=rules.PREVIEW_TICKETS,
        )
        away = await repo.members_on_leave(s, win.starts_at, win.ends_at)
        candidates: list[Candidate] = []
        for agent in await routing_repo.agents(s):
            if (
                agent["id"] == member_id
                or not agent["is_active"]
                or not agent["takes_tickets"]
                or agent["id"] in away
            ):
                continue
            open_now = sum(int(n) for n in agent["open_by_channel"].values())
            candidates.append(
                Candidate(
                    member_id=agent["id"],
                    name=str(agent["name"]),
                    status=str(agent["status"]),
                    open=open_now,
                    capacity=_capacity(agent),
                    after=open_now + to_move,
                )
            )
        free = sum(max(0, c.capacity - c.open) for c in candidates if c.status == "available")
        return Preview(
            member_id=member_id,
            member_name=str(member["name"]),
            starts_at=win.starts_at,
            ends_at=win.ends_at,
            days=win.days,
            scope=chosen,
            open_count=int(counts["open_count"]),
            pending_count=int(counts["pending_count"]),
            total=int(counts["total"]),
            overdue=int(counts["overdue"]),
            due_in_window=int(counts["due_in_window"]),
            needs_attention=int(counts["needs_attention"]),
            to_move=to_move,
            tickets=listed,
            candidates=candidates,
            free_slots=free,
        )


async def schedule(
    sm: Sessionmaker,
    caller: Caller,
    member_id: UUID,
    *,
    from_date: date,
    to_date: date,
    cover_mode: rules.CoverMode,
    cover_member_id: UUID | None,
    scope: rules.LeaveScope | None,
    now: datetime | None = None,
) -> Row:
    _may_manage(caller, member_id)
    try:
        rules.check_cover(cover_mode, cover_member_id)
    except rules.LeaveError as exc:
        raise Invalid(str(exc)) from exc
    now = now or _now()
    async with workspace_session(sm, caller.workspace_id) as s:
        member = await _member(s, member_id, "plan a leave")
        win = await _window(s, from_date, to_date, now)
        # The leaver and the cover agent are locked together, in one order, so two leaves
        # that name each other cannot both pass the checks below.
        for locked in sorted({member_id, *([cover_member_id] if cover_member_id else [])}):
            await repo.lock_member(s, locked)
        if await repo.overlaps(s, member_id, win.starts_at, win.ends_at):
            raise Conflict(f"{member['name']} already has a leave on those days.")
        named = await repo.covering(s, member_id, win.starts_at, win.ends_at)
        if named is not None:
            raise Conflict(
                f"{member['name']} is the named cover for {named['member_name']}'s leave then."
            )
        if cover_member_id is not None:
            if cover_member_id == member_id:
                raise Invalid("Someone can't cover their own leave.")
            cover = await _member(s, cover_member_id, "cover a leave")
            if cover_member_id in await repo.members_on_leave(s, win.starts_at, win.ends_at):
                raise Invalid(f"{cover['name']} is on leave then too.")
        chosen = scope or rules.default_scope(win.days)
        leave_id = await repo.insert(
            s,
            caller.workspace_id,
            member_id=member_id,
            starts_at=win.starts_at,
            ends_at=win.ends_at,
            scope=chosen.value,
            cover_mode=cover_mode.value,
            cover_member_id=cover_member_id,
            created_by=caller.member_id,
        )
        await audit.record(
            s,
            caller,
            Area.routing,
            "leave_scheduled",
            str(member["name"]),
            target_id=member_id,
            detail={
                "from": from_date.isoformat(),
                "to": to_date.isoformat(),
                "scope": chosen.value,
                "cover_mode": cover_mode.value,
            },
        )
        row = await repo.get(s, leave_id)
        assert row is not None
        return row


async def list_leaves(sm: Sessionmaker, caller: Caller, member_id: UUID) -> Sequence[Row]:
    """A member's leaves that are planned or going on."""
    _people_only(caller)
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        if await ticket_repo.member_brief(s, member_id) is None:
            raise NotFound("Member not found.")
        return await repo.list_for_member(s, member_id)


async def _restore_status(s: AsyncSession, workspace_id: UUID, leave: Mapping[Any, Any]) -> None:
    """The status the member had before, unless something else changed it since."""
    saved = leave["saved_status"]
    if saved and saved != "offline":
        if await repo.agent_status(s, leave["member_id"]) == "offline":
            await routing_repo.save_state(s, workspace_id, leave["member_id"], {"status": saved})


async def end(
    sm: Sessionmaker, caller: Caller, member_id: UUID, leave_id: UUID, now: datetime | None = None
) -> Row:
    """Cancels a leave that has not started, or ends one that has, now. Tickets already
    handed over stay where they are."""
    _may_manage(caller, member_id)
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.lock_member(s, member_id)
        leave = await repo.lock(s, leave_id)
        if leave is None or leave["member_id"] != member_id:
            raise NotFound("Leave not found.")
        if leave["status"] == rules.Status.scheduled.value:
            await repo.set_status(s, leave_id, rules.Status.cancelled.value)
            action = "leave_cancelled"
        elif leave["status"] in rules.RUNNING:
            if leave["status"] == rules.Status.activating.value:
                await _notify_summaries(s, caller.workspace_id, leave)
            await _restore_status(s, caller.workspace_id, leave)
            await repo.set_status(s, leave_id, rules.Status.ended.value)
            action = "leave_ended"
        else:
            raise Conflict(OVER)
        await audit.record(
            s, caller, Area.routing, action, str(leave["member_name"]), target_id=member_id
        )
        row = await repo.get(s, leave_id)
        assert row is not None
        return row


# --- The worker ---


async def _start(sm: Sessionmaker, workspace_id: UUID, leave_id: UUID, now: datetime) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        leave = await repo.lock(s, leave_id)
        if leave is None or leave["status"] != rules.Status.scheduled.value:
            return False
        if leave["starts_at"] > now:
            return False
        saved = await repo.agent_status(s, leave["member_id"])
        await routing_repo.save_state(s, workspace_id, leave["member_id"], {"status": "offline"})
        await _stop_timer(s, workspace_id, leave["member_id"])
        following = (
            rules.Status.active
            if leave["cover_mode"] == rules.CoverMode.none.value
            else rules.Status.activating
        )
        await repo.set_status(s, leave_id, following.value, saved_status=saved)
        return True


async def _stop_timer(s: AsyncSession, workspace_id: UUID, member_id: UUID) -> None:
    """The leaver's running timer ends with their last day at work: its time is logged (the
    work was real). One that ran over 12 hours was forgotten and its real minutes are not
    known, so it is dropped without an entry, as it would otherwise block their first Start."""
    await time_repo.lock_timer(s, member_id)
    timer = await time_repo.get_timer(s, member_id)
    if timer is None:
        return
    if not time_rules.timer_is_stale(timer["elapsed_seconds"]):
        await time_repo.insert_time(
            s,
            workspace_id,
            ticket_id=timer["ticket_id"],
            member_id=member_id,
            minutes=time_rules.timer_minutes(timer["elapsed_seconds"]),
            note="Timer stopped when the leave started",
            billable=False,
        )
    await time_repo.delete_timer(s, member_id)


async def _usable_cover(s: AsyncSession, leave: Mapping[Any, Any]) -> Row | None:
    """The named cover agent, while they can still take tickets and are not on leave
    themselves (a leave planned later may have put them there)."""
    if leave["cover_mode"] != rules.CoverMode.agent.value or leave["cover_member_id"] is None:
        return None
    member = await ticket_repo.member_brief(s, leave["cover_member_id"])
    if member is None or not member["is_active"] or not member_access(member).takes_tickets:
        return None
    if await repo.running_for_member(s, member["id"]) is not None:
        return None
    return member


async def _route(
    sm: Sessionmaker, workspace_id: UUID, ticket: Mapping[Any, Any], leaver_teams: Sequence[UUID]
) -> UUID | None:
    """Whoever routing picks for the ticket in its team (the leaver's first team when it
    has none); nobody when nobody is free. The leaver is Offline by now, so is skipped."""
    team_id = ticket["team_id"] or (leaver_teams[0] if leaver_teams else None)
    if team_id is None:
        return None
    async with workspace_session(sm, workspace_id) as s:
        pick = await routing.route(
            s,
            ticket_id=ticket["id"],
            team_id=team_id,
            channel=str(ticket["channel"]),
            type_id=ticket["type_id"],
        )
    return pick.agent.member_id if pick.agent else None


async def _hand_over(
    sm: Sessionmaker,
    workspace_id: UUID,
    caller: Caller,
    leave: Mapping[Any, Any],
    ticket: Mapping[Any, Any],
    cover: Row | None,
    leaver_teams: Sequence[UUID],
) -> UUID | None:
    """Moves one ticket and records the move in the same transaction; returns who got it
    (None: left unassigned). The named cover agent first; when they cannot take this ticket
    (a role for another team), or there is none, routing picks. Raises Conflict when someone
    changed the ticket since the batch was read (a reassignment is never overwritten)."""
    expect = {"assignee_id": norm(leave["member_id"]), "status": ticket["status"]}

    def record(target: UUID | None) -> Callable[[AsyncSession], Awaitable[None]]:
        async def on_done(s: AsyncSession) -> None:
            await repo.record_move(
                s,
                workspace_id,
                leave_id=leave["id"],
                ticket_id=ticket["id"],
                from_member_id=leave["member_id"],
                to_member_id=target,
            )

        return on_done

    if cover is not None:
        try:
            await tickets.change_ticket(
                sm,
                caller,
                ticket["id"],
                {"assignee_id": cover["id"]},
                handover=rules.HANDOVER_NOTE,
                quiet=True,
                expect=expect,
                on_done=record(cover["id"]),
            )
            return cover["id"]  # type: ignore[no-any-return]
        except Invalid:
            pass
    target = await _route(sm, workspace_id, ticket, leaver_teams)
    await tickets.change_ticket(
        sm,
        caller,
        ticket["id"],
        {"assignee_id": target},
        handover=rules.HANDOVER_NOTE,
        quiet=True,
        expect=expect,
        on_done=record(target),
    )
    return target


# SQLSTATE classes that pass by themselves: connection (08), serialization and deadlock
# (40), resources (53), the server's state (55), operator intervention such as a timeout (57).
TRANSIENT_CLASSES = frozenset({"08", "40", "53", "55", "57"})


def _transient(exc: BaseException) -> bool:
    """An error of the database or the connection that a later pass is likely to get past.
    Anything that belongs to the ticket (a refusal by row security or a trigger, bad data,
    a constraint) is not: retrying it would stall the batch on that ticket for ever."""
    if isinstance(exc, OSError):
        return True
    if isinstance(exc, DBAPIError):
        if exc.connection_invalidated:
            return True
        code = str(getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None) or "")
        return not code or code[:2] in TRANSIENT_CLASSES  # no code: the connection itself
    return False


async def _still_ours(
    sm: Sessionmaker, workspace_id: UUID, leave: Mapping[Any, Any], ticket: Mapping[Any, Any]
) -> bool:
    """The ticket is still the leaver's and still in the status the batch read."""
    async with workspace_session(sm, workspace_id) as s:
        now = await repo.owner_and_status(s, ticket["id"])
    return (
        now is not None
        and now["assignee_id"] == leave["member_id"]
        and now["status"] == ticket["status"]
    )


async def _record_failure(
    sm: Sessionmaker, workspace_id: UUID, leave: Mapping[Any, Any], ticket: Mapping[Any, Any]
) -> None:
    """A ticket that could not be moved is kept in the list as failed, so it is not tried
    again and the planner hears of it. If the row cannot be written, this ticket is skipped
    for this pass (the rest of the batch goes on) and tried again in the next."""
    try:
        async with workspace_session(sm, workspace_id) as s:
            await repo.record_move(
                s,
                workspace_id,
                leave_id=leave["id"],
                ticket_id=ticket["id"],
                from_member_id=leave["member_id"],
                to_member_id=None,
                failed=True,
            )
    except Exception:
        logger.exception(
            "recording a failed hand-over failed",
            extra={"workspace_id": workspace_id, "ticket_id": ticket["id"]},
        )


async def _hand_over_batch(sm: Sessionmaker, workspace_id: UUID, leave_id: UUID) -> int:
    """One batch of a leave's hand-over. The leave row stays locked for the batch (a lock
    that lets the moves record themselves), so a second worker waits and then sees what is
    left. Returns how many tickets were placed."""
    async with workspace_session(sm, workspace_id) as s:
        leave = await repo.lock(s, leave_id)
        if leave is None or leave["status"] != rules.Status.activating.value:
            return 0
        leaver = await ticket_repo.member_brief(s, leave["member_id"])
        todo = await repo.tickets_to_move(
            s,
            leave["member_id"],
            leave_id,
            everything=leave["scope"] == rules.LeaveScope.all.value,
            starts_at=leave["starts_at"],
            ends_at=leave["ends_at"],
            limit=rules.BATCH,
        )
        if leaver is None or not todo:
            await _complete(s, workspace_id, leave)
            return 0
        cover = await _usable_cover(s, leave)
        leaver_teams = await repo.teams_of(s, leave["member_id"])
        caller = caller_for_member(workspace_id, leaver)
        placed = 0
        for ticket in todo:
            try:
                await _hand_over(sm, workspace_id, caller, leave, ticket, cover, leaver_teams)
                placed += 1
            except Conflict:
                # Someone changed the ticket since the batch was read (a reassignment is
                # never overwritten): leave it be. If it is still the leaver's, in the
                # status we expected, the conflict has another cause that no retry
                # will clear: record it as failed so it cannot stall the batch for ever.
                if await _still_ours(sm, workspace_id, leave, ticket):
                    logger.warning(
                        "a ticket could not be handed over for a leave",
                        extra={"workspace_id": workspace_id, "ticket_id": ticket["id"]},
                    )
                    await _record_failure(sm, workspace_id, leave, ticket)
            except Exception as exc:
                if _transient(exc):
                    raise  # the database or the connection, not this ticket: next pass retries
                logger.exception(
                    "handing a ticket over for a leave failed",
                    extra={"workspace_id": workspace_id, "ticket_id": ticket["id"]},
                )
                await _record_failure(sm, workspace_id, leave, ticket)
        return placed


async def _notify_summaries(s: AsyncSession, workspace_id: UUID, leave: Mapping[Any, Any]) -> None:
    """Each person who received tickets hears once, with the count. Whoever planned the
    leave hears of tickets nobody could take, and of ones that could not be moved."""
    name = str(leave["member_name"])
    for row in await repo.move_summary(s, leave["id"]):
        n = int(row["n"])
        noun, verb = ("ticket", "was") if n == 1 else ("tickets", "were")
        if row["failed"]:
            who = leave["created_by"]
            body = (
                f"{n} {noun} of {name}'s leave could not be handed over. "
                f"{'It is' if n == 1 else 'They are'} still with {name}."
            )
        elif row["to_member_id"] is None:
            who = leave["created_by"]
            body = (
                f"{n} {noun} of {name}'s leave could not be handed over: nobody was free. "
                f"{'It waits' if n == 1 else 'They wait'} unassigned."
            )
        else:
            who = row["to_member_id"]
            body = f"{n} {noun} {verb} handed to you while {name} is on leave"
        if who is not None:
            await message_repo.notify(
                s,
                workspace_id=workspace_id,
                member_ids=[who],
                ticket_id=row["first_ticket_id"],
                kind="assigned",
                body=body[:500],
            )


async def _complete(s: AsyncSession, workspace_id: UUID, leave: Mapping[Any, Any]) -> None:
    """The hand-over is done: the leave is active and the summaries go out."""
    await _notify_summaries(s, workspace_id, leave)
    await repo.set_status(s, leave["id"], rules.Status.active.value)


async def _end(sm: Sessionmaker, workspace_id: UUID, leave_id: UUID, now: datetime) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        leave = await repo.lock(s, leave_id)
        if leave is None or leave["ends_at"] > now:
            return False
        if leave["status"] == rules.Status.scheduled.value:  # never started
            await repo.set_status(s, leave_id, rules.Status.cancelled.value)
            return True
        if leave["status"] in rules.RUNNING:
            if leave["status"] == rules.Status.activating.value:
                await _notify_summaries(s, workspace_id, leave)
            await _restore_status(s, workspace_id, leave)
            await repo.set_status(s, leave_id, rules.Status.ended.value)
            return True
        return False


async def _run_workspace(sm: Sessionmaker, workspace_id: UUID, now: datetime) -> int:
    handled = 0
    async with workspace_session(sm, workspace_id) as s:
        starting = [r["id"] for r in await repo.due_to_start(s, now)]
    for leave_id in starting:
        try:
            handled += int(await _start(sm, workspace_id, leave_id, now))
        except Exception:
            logger.exception(
                "starting a leave failed",
                extra={"workspace_id": workspace_id, "leave_id": leave_id},
            )
    async with workspace_session(sm, workspace_id) as s:
        activating = [r["id"] for r in await repo.activating(s)]
    for leave_id in activating:
        try:
            handled += await _hand_over_batch(sm, workspace_id, leave_id)
        except Exception:
            logger.exception(
                "handing over for a leave failed",
                extra={"workspace_id": workspace_id, "leave_id": leave_id},
            )
    async with workspace_session(sm, workspace_id) as s:
        ending = [r["id"] for r in await repo.due_to_end(s, now)]
    for leave_id in ending:
        try:
            handled += int(await _end(sm, workspace_id, leave_id, now))
        except Exception:
            logger.exception(
                "ending a leave failed",
                extra={"workspace_id": workspace_id, "leave_id": leave_id},
            )
    return handled


async def run_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Starts, hands over for and ends leaves in every workspace. Returns how much was done."""
    now = now or _now()
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    handled = 0
    for workspace_id in workspace_ids:
        try:
            handled += await _run_workspace(sm, workspace_id, now)
        except Exception:
            logger.exception("leave pass failed", extra={"workspace_id": workspace_id})
    return handled


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """Deletes leaves, and their move records, a year after they ended."""
    now = now or _now()
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    removed = 0
    for workspace_id in workspace_ids:
        try:
            async with workspace_session(sm, workspace_id) as s:
                removed += await repo.prune(s, now - rules.KEEP_AFTER)
        except Exception:
            logger.exception("pruning leaves failed", extra={"workspace_id": workspace_id})
    return removed
