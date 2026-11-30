"""Macros (md W18): Admins set them up; agents run them on a ticket in one click.

Running a macro is one transaction: its steps run in order, and if any step is refused
nothing is saved. It needs the right to reply (light agents can't run macros), and 409
until a handover is accepted (md C7). A team step re-routes the ticket like a team change
does (W8), unless the ticket ends up resolved.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import audit as audit_rules
from cedesk.helpdesk.domain import events
from cedesk.helpdesk.domain import macros as engine
from cedesk.helpdesk.domain import resolution as receipt_rules
from cedesk.helpdesk.domain import rules as rule_engine
from cedesk.helpdesk.domain import tickets as ticket_rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import FieldError, Priority, Status
from cedesk.helpdesk.repo import macros as repo
from cedesk.helpdesk.repo import messages as message_repo
from cedesk.helpdesk.repo import outbox
from cedesk.helpdesk.repo import rules as rule_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.repo.macros import Row
from cedesk.helpdesk.service import audit, children, idempotency, routing, scope, sla, tickets
from cedesk.helpdesk.service import resolution as receipts
from cedesk.helpdesk.service import rules as automation
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency
from cedesk.helpdesk.service.members import require
from cedesk.helpdesk.service.messages import MessageKind, add_message
from cedesk.helpdesk.service.tickets import CHANGED_BY_SOMEONE_ELSE, TicketView

TAKEN = "Another macro already has that name."
NOT_ACCEPTED = "Accept the handover first."


@dataclass(frozen=True)
class MacroView:
    row: Row
    problems: list[str]


def parse(name: str, steps: Sequence[Any]) -> tuple[str, tuple[engine.Step, ...]]:
    """A macro as an Admin sent it, checked (also used by the sandbox)."""
    name = " ".join(name.split())
    if not 1 <= len(name) <= engine.NAME_MAX:
        raise Invalid(f"A macro name is 1-{engine.NAME_MAX} characters.")
    try:
        return name, engine.parse_steps(steps)
    except engine.MacroError as exc:
        raise Invalid(str(exc)) from exc


async def _views(s: AsyncSession, rows: Sequence[Row]) -> list[MacroView]:
    types = await rule_repo.names(s, "hd_ticket_type")
    teams = await rule_repo.names(s, "hd_team")
    found = []
    for row in rows:
        try:
            problems = engine.problems(engine.parse_steps(row["steps"]), types, teams)
        except engine.MacroError:
            problems = ["Its steps no longer read; save it again."]
        found.append(MacroView(row, problems))
    return found


async def _check_team(s: AsyncSession, steps: Sequence[engine.Step]) -> None:
    types = await rule_repo.names(s, "hd_ticket_type")
    if engine.problems(steps, types, await rule_repo.names(s, "hd_team")):
        raise Invalid("A macro can only set a ticket type and team that exist.")


# Settings (Admin); the list is for everyone's Macros menu


async def list_macros(sm: Sessionmaker, caller: Caller) -> list[MacroView]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await _views(s, await repo.list_macros(s))


async def create_macro(
    sm: Sessionmaker,
    caller: Caller,
    *,
    name: str,
    steps: Sequence[Any],
    idem: Idempotency | None = None,
) -> MacroView:
    """`idem`: a repeat with the same key returns the macro the first one made."""
    require(caller, Action.settings)
    name, parsed = parse(name, steps)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            earlier = await idempotency.begin(s, caller, idem)
            if earlier is not None:
                found = await repo.get_macro(s, earlier)
                if found is None:
                    raise NotFound("The macro this key made has since been deleted.")
                return (await _views(s, [found]))[0]
            row = await create_in(s, caller, name, parsed)
            await idempotency.remember(s, caller, idem, row["id"])
            return (await _views(s, [row]))[0]
    except IntegrityError as exc:
        raise Conflict(TAKEN) from exc


async def create_in(
    s: AsyncSession, caller: Caller, name: str, parsed: Sequence[engine.Step]
) -> Row:
    """Adds a checked macro (last in order) and its audit entry, in the caller's
    transaction."""
    # A soft cap: two Admins adding at the same moment can pass it by one each.
    if await repo.count(s) >= engine.MAX_MACROS:
        raise Invalid(f"A workspace can have at most {engine.MAX_MACROS} macros.")
    await _check_team(s, parsed)
    macro_id = await repo.insert_macro(
        s,
        caller.workspace_id,
        name=name,
        steps=[engine.stored_step(x) for x in parsed],
        created_by=caller.member_id,
    )
    assert macro_id is not None
    row = await repo.get_macro(s, macro_id)
    assert row is not None
    await audit.record(
        s,
        caller,
        Area.macros,
        "created",
        f"Macro {name}",
        target_id=macro_id,
        detail={"steps": audit_rules.snapshot(row, ["steps"])["steps"]},
    )
    return row


async def change_macro(
    sm: Sessionmaker,
    caller: Caller,
    macro_id: UUID,
    *,
    name: str | None,
    steps: Sequence[Any] | None,
) -> MacroView:
    require(caller, Action.settings)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            current = await repo.get_macro(s, macro_id)
            if current is None:
                raise NotFound("Macro not found.")
            new_name, parsed = parse(
                current["name"] if name is None else name,
                current["steps"] if steps is None else steps,
            )
            row = await change_in(
                s, caller, current, new_name, parsed, check_team=steps is not None
            )
            return (await _views(s, [row]))[0]
    except IntegrityError as exc:
        raise Conflict(TAKEN) from exc


async def change_in(
    s: AsyncSession,
    caller: Caller,
    current: Row,
    name: str,
    parsed: Sequence[engine.Step],
    *,
    check_team: bool = True,
) -> Row:
    """Saves a checked macro over `current` and its audit entry, in the caller's
    transaction."""
    if check_team:
        await _check_team(s, parsed)
    await repo.update_macro(
        s, current["id"], name=name, steps=[engine.stored_step(x) for x in parsed]
    )
    row = await repo.get_macro(s, current["id"])
    assert row is not None
    await audit.record(
        s,
        caller,
        Area.macros,
        "changed",
        f"Macro {name}",
        target_id=current["id"],
        detail={"changes": audit_rules.changes(current, row, fields=("name", "steps"))},
    )
    return row


async def delete_macro(sm: Sessionmaker, caller: Caller, macro_id: UUID) -> None:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        current = await repo.get_macro(s, macro_id)
        if current is None:
            raise NotFound("Macro not found.")
        await delete_in(s, caller, current)


async def delete_in(s: AsyncSession, caller: Caller, current: Row) -> None:
    if not await repo.delete_macro(s, current["id"]):
        raise NotFound("Macro not found.")
    await audit.record(
        s,
        caller,
        Area.macros,
        "deleted",
        f"Macro {current['name']}",
        target_id=current["id"],
        detail=audit_rules.snapshot(current, ["steps"]),
    )


async def reorder_macros(
    sm: Sessionmaker, caller: Caller, macro_ids: Sequence[UUID]
) -> list[MacroView]:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        current = set(await repo.lock_macros(s))
        if set(macro_ids) != current or len(macro_ids) != len(current):
            raise Invalid("Send every macro id exactly once, in the new order.")
        await repo.reorder_macros(s, macro_ids)
        await audit.record(s, caller, Area.macros, "reordered", "Macro order")
        return await _views(s, await repo.list_macros(s))


# Running one


async def run_macro(
    sm: Sessionmaker,
    caller: Caller,
    ticket_id: UUID,
    macro_id: UUID,
    *,
    if_match: str | None = None,
    idem: Idempotency | None = None,
) -> TicketView:
    """`idem`: with an Idempotency-Key, a repeat runs nothing again (a macro can send a
    reply) and returns the ticket as it is now."""
    require(caller, Action.reply)
    try:
        expected = ticket_rules.parse_if_match(if_match) if if_match is not None else None
    except FieldError as exc:
        raise Invalid(str(exc)) from exc

    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=True)
        if await idempotency.begin(s, caller, idem) is not None:
            return await tickets.get_ticket(sm, caller, ticket_id)
        macro = await repo.get_macro(s, macro_id)
        if macro is None:
            raise NotFound("Macro not found.")
        try:
            steps = engine.parse_steps(macro["steps"])
        except engine.MacroError as exc:
            raise Invalid("This macro needs fixing in Settings first.") from exc
        if engine.changes_ticket(steps):
            require(caller, Action.change_fields)

        before = await ticket_repo.lock_ticket(s, ticket_id)
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        if before is None or detail is None:
            raise NotFound("Ticket not found.")
        if expected is not None and before["updated_at"] != expected:
            raise Conflict(CHANGED_BY_SOMEONE_ELSE)
        if not detail["accepted"]:
            raise Conflict(NOT_ACCEPTED)

        me = await ticket_repo.member_brief(s, caller.member_id)
        name = str(me["name"]) if me else "someone"
        # History lines say how the macro was run ("Neha via Claude"); the customer only
        # ever sees the member's own name.
        who = caller.acting(name)
        types = await rule_repo.names(s, "hd_ticket_type")
        teams = await rule_repo.names(s, "hd_team")
        state = rule_engine.State(
            type_id=before["type_id"],
            team_id=before["team_id"],
            priority=Priority(before["priority"]),
            status=Status(before["status"]),
            tags=tuple(before["tags"]),
        )
        done: list[str] = []
        for step in steps:
            if isinstance(step, engine.Reply | engine.Note):
                kind = MessageKind.reply if isinstance(step, engine.Reply) else MessageKind.note
                await add_message(
                    s, caller, detail, kind=kind, body=step.text, who=name, acting=who
                )
                done.append("Reply sent" if kind is MessageKind.reply else "Note added")
            else:
                state, said = rule_engine.act(step, state, types, teams)
                if said:
                    done.append(said)

        after: dict[str, Any] = {
            k: before[k] for k in ("subject", "assignee_id", "reopen_count")
        } | {
            "status": state.status.value,
            "priority": state.priority.value,
            "type_id": state.type_id,
            "team_id": state.team_id,
            "tags": list(state.tags),
        }
        after["fields"], cleared = await automation.retyped(
            s, before["type_id"], state.type_id, dict(before["fields"])
        )
        if before["status"] == Status.resolved.value and state.status is not Status.resolved:
            after["reopen_count"] += 1
        resolving = state.status is Status.resolved and before["status"] != Status.resolved.value
        if resolving:
            await children.refuse_open_children(s, ticket_id)  # all steps, or none
            # A macro can't carry a resolution receipt (plan #5): where one is required,
            # resolving through a macro is refused, as a status change or bulk change is.
            # Everything the macro did is rolled back with it.
            if (await receipts.load_setting(s)).needed(state.team_id):
                raise Invalid(receipt_rules.MACRO_NEEDS_RECEIPT)

        routed_line: str | None = None
        routed_to: UUID | None = None
        moved = state.team_id != before["team_id"]
        if moved and state.team_id is not None and state.status is not Status.resolved:
            # Re-routing replaces the assignee: taking a ticket from someone else needs the
            # same right as reassigning it (as in change_ticket).
            if before["assignee_id"] not in (None, caller.member_id):
                require(caller, Action.assign_others)
            pick = await routing.route(
                s,
                ticket_id=ticket_id,
                team_id=state.team_id,
                channel=str(before["channel"]),
                type_id=state.type_id,
            )
            routed_to = pick.agent.member_id if pick.agent else None
            after["assignee_id"] = routed_to
            routed_line = pick.line

        await ticket_repo.update_ticket(s, ticket_id, after)
        await sla.refresh(s, ticket_ids=[ticket_id])
        if resolving:
            await children.child_resolved(s, caller.workspace_id, before, who, caller.member_id)
        lines = [engine.line(str(macro["name"]), who, done), *cleared]
        lines += [routed_line] if routed_line else []
        for body in lines:
            await ticket_repo.insert_message(
                s,
                workspace_id=caller.workspace_id,
                ticket_id=ticket_id,
                kind="system",
                body=body,
                author_member_id=None,
                author_name=None,
            )
        if routed_to is not None and routed_to != caller.member_id:
            await message_repo.notify(
                s,
                workspace_id=caller.workspace_id,
                member_ids=[routed_to],
                ticket_id=ticket_id,
                kind="assigned",
                body=f"You were auto-assigned {ticket_rules.label(before['number'])}: "
                f"{after['subject']}"[:500],
            )
        final = await ticket_repo.ticket_detail(s, ticket_id)
        assert final is not None
        actor = None if routed_line else caller.member_id
        for event, extra in events.after_change(before, after, actor):
            if event is events.Event.ticket_resolved:
                extra = {**extra, "resolution": None}  # a macro never adds a receipt
            await outbox.add(
                s,
                caller.workspace_id,
                event.value,
                ticket_id,
                events.payload(event, final, extra),
            )
        await idempotency.remember(s, caller, idem, ticket_id)
    return await tickets.get_ticket(sm, caller, ticket_id)
