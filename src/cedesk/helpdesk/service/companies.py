"""Company CRUD and membership."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import audit as audit_rules
from cedesk.helpdesk.domain import companies as rules
from cedesk.helpdesk.domain import paging
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.paging import CursorError
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import companies as repo
from cedesk.helpdesk.repo.companies import Row
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service import scope as scope_rules
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.members import require

NOT_FOUND = "Company not found."
TAKEN = "A company with that name already exists."


def _name(raw: str) -> str:
    try:
        return rules.clean_name(raw)
    except rules.CompanyError as exc:
        raise Invalid(str(exc)) from exc


def _like(q: str) -> str:
    escaped = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


async def _get(s: AsyncSession, company_id: UUID) -> Row:
    row = await repo.get(s, company_id)
    if row is None:
        raise NotFound(NOT_FOUND)
    return row


@dataclass(frozen=True)
class Page:
    items: Sequence[Row]
    next_cursor: str | None


async def list_companies(
    sm: Sessionmaker,
    caller: Caller,
    *,
    q: str | None,
    cursor: str | None,
    limit: int,
) -> Page:
    require(caller, Action.read_ticket)
    after = None
    if cursor:
        try:
            raw = paging.decode(cursor)
            if len(raw) != 3 or raw[0] != "company":
                raise CursorError("This cursor belongs to another list.")
            after = (str(raw[1]), UUID(str(raw[2])))
        except (CursorError, ValueError, TypeError) as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.list_companies(
            s, q_like=_like(q.strip()) if q and q.strip() else None, after=after, limit=limit + 1
        )
    found = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = found[-1]
        next_cursor = paging.encode(["company", str(last["sort_key"]), str(last["id"])])
    return Page(found, next_cursor)


async def get_company(sm: Sessionmaker, caller: Caller, company_id: UUID) -> tuple[Row, int, int]:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _get(s, company_id)
        opened, total = await repo.ticket_counts(s, company_id, scope_rules.visible_team(caller))
        return row, opened, total


async def create_company(sm: Sessionmaker, caller: Caller, name: str) -> Row:
    require(caller, Action.change_fields)
    clean = _name(name)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.lock_names(s, caller.workspace_id)
            if await repo.find_by_name(s, clean) is not None:
                raise Conflict(TAKEN)
            if await repo.count(s) >= rules.MAX_COMPANIES:
                raise Conflict(f"A workspace can have at most {rules.MAX_COMPANIES} companies.")
            company_id = await repo.insert(s, caller.workspace_id, clean)
            await audit.record(
                s,
                caller,
                Area.companies,
                "created",
                f"Company {clean}",
                target_id=company_id,
                detail={"name": clean},
            )
            return await _get(s, company_id)
    except IntegrityError as exc:
        raise Conflict(TAKEN) from exc


async def rename_company(sm: Sessionmaker, caller: Caller, company_id: UUID, name: str) -> Row:
    require(caller, Action.manage_contacts)
    clean = _name(name)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            before = await _get(s, company_id)
            await repo.lock_names(s, caller.workspace_id)
            if await repo.find_by_name(s, clean) not in (None, company_id):
                raise Conflict(TAKEN)
            await repo.rename(s, company_id, clean)
            row = await _get(s, company_id)
            changed = audit_rules.changes({"name": before["name"]}, {"name": row["name"]})
            if changed:
                await audit.record(
                    s,
                    caller,
                    Area.companies,
                    "renamed",
                    f"Company {row['name']}",
                    target_id=company_id,
                    detail={"changes": changed},
                )
            return row
    except IntegrityError as exc:
        raise Conflict(TAKEN) from exc


async def delete_company(sm: Sessionmaker, caller: Caller, company_id: UUID) -> None:
    require(caller, Action.manage_contacts)
    async with workspace_session(sm, caller.workspace_id) as s:
        before = await _get(s, company_id)
        members = await repo.delete(s, company_id)
        await audit.record(
            s,
            caller,
            Area.companies,
            "deleted",
            f"Company {before['name']}",
            target_id=company_id,
            detail={"members_unlinked": members},
        )


async def members(
    sm: Sessionmaker,
    caller: Caller,
    company_id: UUID,
    *,
    cursor: str | None,
    limit: int,
) -> Page:
    require(caller, Action.read_ticket)
    after = None
    if cursor:
        try:
            raw = paging.decode(cursor)
            if len(raw) != 2 or raw[0] != "company_member":
                raise CursorError("This cursor belongs to another list.")
            after = UUID(str(raw[1]))
        except (CursorError, ValueError, TypeError) as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await _get(s, company_id)
        rows = await repo.members(
            s, company_id, after=after, limit=limit + 1,
            visible_team=scope_rules.visible_team(caller),
        )  # fmt: skip
    found = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = paging.encode(["company_member", str(found[-1]["id"])])
    return Page(found, next_cursor)


async def add_members(
    sm: Sessionmaker, caller: Caller, company_id: UUID, contact_ids: Sequence[UUID]
) -> int:
    try:
        return await _add_members(sm, caller, company_id, contact_ids)
    except IntegrityError:
        raise Conflict("Companies changed while this ran. Try again.") from None


async def _add_members(
    sm: Sessionmaker, caller: Caller, company_id: UUID, contact_ids: Sequence[UUID]
) -> int:
    require(caller, Action.change_fields)
    ids = list(dict.fromkeys(contact_ids))
    if not ids:
        raise Invalid("Send at least one contact id.")
    if len(ids) > rules.MAX_MEMBERS_PER_CALL:
        raise Invalid(f"At most {rules.MAX_MEMBERS_PER_CALL} contacts at a time.")
    async with workspace_session(sm, caller.workspace_id) as s:
        company = await _get(s, company_id)
        contacts = await repo.contacts_for_link(s, ids)
        if len(contacts) != len(ids):
            raise NotFound("Customer not found.")
        if any(row["erased_at"] is not None for row in contacts):
            raise Conflict("An erased customer can't belong to a company.")
        linked = await repo.link(s, company_id, ids)
        await audit.record(
            s,
            caller,
            Area.companies,
            "members_added",
            f"Company {company['name']}",
            target_id=company_id,
            detail={"linked": linked},
        )
        return linked


async def remove_member(
    sm: Sessionmaker, caller: Caller, company_id: UUID, contact_id: UUID
) -> None:
    require(caller, Action.change_fields)
    async with workspace_session(sm, caller.workspace_id) as s:
        company = await _get(s, company_id)
        contacts = await repo.contacts_for_link(s, [contact_id])
        if not contacts:
            raise NotFound("Customer not found.")
        if not await repo.unlink(s, company_id, contact_id):
            raise NotFound("Customer is not a member of this company.")
        await audit.record(
            s,
            caller,
            Area.companies,
            "members_removed",
            f"Company {company['name']}",
            target_id=company_id,
            detail={"contact_id": str(contact_id)},
        )
