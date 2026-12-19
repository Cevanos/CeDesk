"""Contacts (feature-gap plan phase 2): the list and search (2.1), one contact, private
notes (2.2), attribute values (2.3) and the activity timeline (2.7).

- Everyone who reads tickets reads contacts (a Light agent too: read-only, plus notes,
  as on tickets). Erased customers (md S11) are left out of the list.
- Notes: anyone with `private_note` adds one; its author changes or deletes it, and so
  does a role with `manage_contacts` (Admins).
- Attribute values: the right to change ticket fields (`change_fields`), as the
  customer's name and VIP flag. Checked against the workspace's contact fields.
- Adding a customer by hand (without a ticket): `change_fields` too; the email is the key.
- Changing a customer's email: `merge_contacts`, as whoever holds the address gets the
  customer's portal access.
- Audit entries name the contact by id and hold no customer words: a note's text and an
  attribute's value never go into the log (it can't be changed later, md S11).
- The timeline's ticket items follow the caller's team scope (a team-only role sees only
  its team's tickets there), as the customer's ticket list does.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import campaigns as campaign_rules
from cedesk.helpdesk.domain import companies as company_rules
from cedesk.helpdesk.domain import contact_fields as field_rules
from cedesk.helpdesk.domain import contacts as rules
from cedesk.helpdesk.domain import paging
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.contact_fields import ContactField, ContactFieldKind
from cedesk.helpdesk.domain.contacts import ContactFilters, ContactSort
from cedesk.helpdesk.domain.paging import CursorError
from cedesk.helpdesk.domain.permissions import Action, Scope
from cedesk.helpdesk.domain.portal import normalise_email
from cedesk.helpdesk.repo import campaigns as campaign_repo
from cedesk.helpdesk.repo import companies as company_repo
from cedesk.helpdesk.repo import contact_fields as field_repo
from cedesk.helpdesk.repo import contacts as repo
from cedesk.helpdesk.repo import portal as portal_repo
from cedesk.helpdesk.repo.contacts import Row
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service import scope as scope_rules
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Forbidden, Invalid, NotFound
from cedesk.helpdesk.service.members import require

NOT_FOUND = "Customer not found."
NOTE_NOT_FOUND = "Note not found."
TEAM_LIMITED = "Your role is limited to one team, so it can't change a customer's email."
WRONG_ADDRESS = "Not sent: the customer's old address was wrong."
EMAIL_CHANGED = "The customer's email address changed."
EMAIL_RACE = "This customer or address changed just now. Reload and try again."
# The person's own choice (or an Admin's about them) follows them to a new address; a
# bounce is about the old address only.
CARRIED_SUPPRESSIONS = ("unsubscribed", "complaint", "manual")
LATEST_NOTES = 5


def contact_target(contact_id: UUID) -> str:
    """How the audit log names a customer: by id only (md S11)."""
    return f"Customer {contact_id}"


async def fields(s: AsyncSession) -> list[ContactField]:
    return [
        ContactField(
            key=str(r["key"]),
            label=str(r["label"]),
            kind=ContactFieldKind(r["kind"]),
            options=tuple(r["options"] or ()),
        )
        for r in await field_repo.all_fields(s)
    ]


def _like(q: str) -> str:
    escaped = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def query_filters(f: ContactFilters) -> dict[str, Any]:
    """The checked filters as the repo takes them."""
    return {
        "vip": f.vip,
        "has_open": f.has_open,
        "created_from": f.created_from,
        "created_to": f.created_to,
        "attrs": f.attribute_json(),
        "q_like": _like(f.q) if f.q else None,
    }


def check_filters(
    defs: Sequence[ContactField],
    *,
    q: str | None,
    sort: ContactSort,
    vip: bool | None,
    has_open: bool | None,
    created_from: date | None,
    created_to: date | None,
    attr: Sequence[str],
) -> ContactFilters:
    try:
        attributes = rules.parse_attribute_params(attr)
        return rules.list_filters(
            defs,
            q=q,
            sort=sort,
            vip=vip,
            has_open=has_open,
            created_from=created_from,
            created_to=created_to,
            attributes=attributes,
        )
    except rules.ContactError as exc:
        raise Invalid(str(exc)) from exc


@dataclass(frozen=True)
class ContactPage:
    contacts: Sequence[Row]
    next_cursor: str | None


def _cursor_key(sort: ContactSort, row: Row) -> str | int:
    value = row["sort_key"]
    if sort is ContactSort.tickets:
        return int(value)
    if sort is ContactSort.recent:
        return value.isoformat()  # type: ignore[no-any-return]
    return str(value)


async def page(
    s: AsyncSession, f: ContactFilters, *, cursor: str | None, limit: int
) -> ContactPage:
    """One page of the contacts matching `f`, in its sort order."""
    after: tuple[Any, UUID] | None = None
    if cursor:
        try:
            key, row_id = rules.decode_cursor(cursor, f.sort)
        except CursorError as exc:
            raise Invalid(str(exc)) from exc
        after = (datetime.fromisoformat(str(key)) if f.sort is ContactSort.recent else key, row_id)
    rows = await repo.list_contacts(
        s, filters=query_filters(f), sort=f.sort.value, after=after, limit=limit + 1
    )
    found = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = found[-1]
        next_cursor = rules.encode_cursor(f.sort, _cursor_key(f.sort, last), last["id"])
    return ContactPage(found, next_cursor)


async def list_contacts(
    sm: Sessionmaker,
    caller: Caller,
    *,
    q: str | None = None,
    sort: ContactSort = ContactSort.name,
    vip: bool | None = None,
    has_open: bool | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    attr: Sequence[str] = (),
    cursor: str | None = None,
    limit: int = 50,
) -> ContactPage:
    """Contacts matching every filter given; pass `next_cursor` back as `cursor` with the
    same filters and sort for the next page."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        f = check_filters(
            await fields(s),
            q=q,
            sort=sort,
            vip=vip,
            has_open=has_open,
            created_from=created_from,
            created_to=created_to,
            attr=attr,
        )
        return await page(s, f, cursor=cursor, limit=limit)


@dataclass(frozen=True)
class ContactDetail:
    contact: Row
    fields: list[ContactField]
    notes: Sequence[Row]


async def _get(s: AsyncSession, contact_id: UUID, *, lock: bool = False) -> Row:
    row = await repo.get(s, contact_id, lock=lock)
    if row is None:
        raise NotFound(NOT_FOUND)
    return row


async def get_contact(sm: Sessionmaker, caller: Caller, contact_id: UUID) -> ContactDetail:
    """The contact, the workspace's contact fields (for showing its attributes) and its
    newest notes."""
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        contact = await _get(s, contact_id)
        latest = await repo.notes(s, contact_id, after=None, limit=LATEST_NOTES)
        return ContactDetail(contact, await fields(s), latest)


async def set_attributes(
    sm: Sessionmaker, caller: Caller, contact_id: UUID, changes: Mapping[str, object]
) -> ContactDetail:
    """Sets (or with null / "" clears) the values given; the others stay."""
    require(caller, Action.change_fields)
    async with workspace_session(sm, caller.workspace_id) as s:
        contact = await _get(s, contact_id, lock=True)
        if contact["erased_at"] is not None:
            raise Invalid("This customer was erased.")
        defs = await fields(s)
        try:
            cleaned = field_rules.clean_changes(defs, changes)
        except field_rules.ContactFieldError as exc:
            raise Invalid(str(exc)) from exc
        values = dict(contact["attributes"] or {})
        for key, value in cleaned.items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        changed = sorted(
            k
            for k in set(values) | set(contact["attributes"] or {})
            if values.get(k) != (contact["attributes"] or {}).get(k)
        )
        if changed:
            await repo.set_attributes(s, contact_id, values)
            # Which fields changed, never their values (customer data, md S11).
            await audit.record(
                s,
                caller,
                Area.contacts,
                "attributes_changed",
                contact_target(contact_id),
                target_id=contact_id,
                detail={"fields": changed},
            )
        latest = await repo.notes(s, contact_id, after=None, limit=LATEST_NOTES)
        return ContactDetail(await _get(s, contact_id), defs, latest)


# ---- adding a customer by hand ------------------------------------------------------

EXISTS = "A customer with this email already exists."


def _exists(contact_id: object | None) -> Conflict:
    if contact_id is None:
        return Conflict(EXISTS)
    return Conflict(
        EXISTS, details=[{"field": "email", "message": EXISTS, "contact_id": str(contact_id)}]
    )


async def create_contact(
    sm: Sessionmaker,
    caller: Caller,
    *,
    email: str,
    name: str | None = None,
    phone: str | None = None,
    organization: str | None = None,
    company_id: UUID | None = None,
    vip: bool = False,
    attributes: Mapping[str, object] | None = None,
    note: str | None = None,
) -> ContactDetail:
    """A customer added without a ticket. The address is the key: one already in use (also
    as an address merged into another customer) is a 409 naming that customer. Nothing is
    sent to the customer."""
    require(caller, Action.change_fields)
    address = normalise_email(email)
    if address is None:
        raise Invalid("Enter a valid email address.")
    if address.endswith(rules.ERASED_DOMAIN):
        raise Invalid("This address can't be used.")
    try:
        clean_name = rules.clean_name(name) if name and name.strip() else None
        clean_phone = rules.clean_optional(phone, "Phone", rules.PHONE_MAX)
    except rules.ContactError as exc:
        raise Invalid(str(exc)) from exc
    text = None
    if note is not None and note.strip():
        require(caller, Action.private_note)
        text = _body(note)
    async with workspace_session(sm, caller.workspace_id) as s:
        if company_id is not None and await company_repo.get(s, company_id) is None:
            raise NotFound("Company not found.")
        if company_id is None and organization is not None and organization.strip():
            # The v1 `organization` text, kept for old clients: the company of that name.
            company_id = await company_repo.ensure(
                s, caller.workspace_id, organization, cap=company_rules.MAX_COMPANIES
            )
            if company_id is None:
                raise Conflict(
                    f"A workspace can have at most {company_rules.MAX_COMPANIES} companies."
                )
        defs = await fields(s)
        try:
            cleaned = field_rules.clean_changes(defs, attributes or {})
        except field_rules.ContactFieldError as exc:
            raise Invalid(str(exc)) from exc
        values = {k: v for k, v in cleaned.items() if v is not None}
        found = (await repo.by_emails(s, [address])).get(address)
        if found is not None:
            raise _exists(found["id"])
        contact_id = await repo.create_contact(
            s,
            caller.workspace_id,
            email=address,
            name=clean_name or rules.default_name(address),
            phone=clean_phone,
            company_id=company_id,
            vip=vip,
            attributes=values,
        )
        if contact_id is None:  # an email or ticket for it made the contact just now
            raced = (await repo.by_emails(s, [address])).get(address)
            raise _exists(raced["id"] if raced is not None else None)
        if text is not None:
            await repo.insert_note(s, caller.workspace_id, contact_id, caller.member_id, text)
        # Ids and which fields were set; never a value (customer data, md S11).
        await audit.record(
            s,
            caller,
            Area.contacts,
            "created",
            contact_target(contact_id),
            target_id=contact_id,
            detail={
                "vip": vip,
                "phone": clean_phone is not None,
                "company_id": str(company_id) if company_id is not None else None,
                "fields": sorted(values),
                "note": text is not None,
            },
        )
        latest = await repo.notes(s, contact_id, after=None, limit=LATEST_NOTES)
        return ContactDetail(await _get(s, contact_id), defs, latest)


async def change_email(
    sm: Sessionmaker, caller: Caller, contact_id: UUID, *, email: str, keep_old_address: bool
) -> ContactDetail:
    """Gives the customer another main address. `keep_old_address`: they moved, so mail
    from the old one still finds them and queued emails go out as written; otherwise it was
    wrong, is dropped, and emails still waiting go to the new one. Their portal sign-ins
    end, and campaign emails still waiting are skipped. Not for a team-limited role: the
    address opens all the customer's tickets in the portal, other teams' too."""
    require(caller, Action.merge_contacts)
    if caller.access.scope is not Scope.all:
        raise Forbidden(TEAM_LIMITED)
    address = normalise_email(email)
    if address is None:
        raise Invalid("Enter a valid email address.")
    if address.endswith(rules.ERASED_DOMAIN):
        raise Invalid("This address can't be used.")
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            old = str((await _get(s, contact_id))["email"])
            # The portal's sign-in takes these locks before it touches the contact, so
            # they come first here too.
            for one in sorted({old, address}):
                await portal_repo.lock_email(s, caller.workspace_id, one)
            contact = await _get(s, contact_id, lock=True)
            if contact["erased_at"] is not None:
                raise Invalid("This customer was erased.")
            if contact["email"] != old:
                raise Conflict(EMAIL_RACE)
            if address != old:
                await _move_email(s, caller, contact_id, old, address, keep_old_address)
            latest = await repo.notes(s, contact_id, after=None, limit=LATEST_NOTES)
            return ContactDetail(await _get(s, contact_id), await fields(s), latest)
    except IntegrityError as exc:  # a ticket or an email made a contact with it just now
        raise Conflict(EMAIL_RACE) from exc


async def _move_email(
    s: AsyncSession, caller: Caller, contact_id: UUID, old: str, new: str, keep_old: bool
) -> None:
    ws = caller.workspace_id
    found = (await repo.by_emails(s, [new])).get(new)
    if found is not None and found["id"] != contact_id:
        raise _exists(found["id"])
    await repo.delete_alias(s, contact_id, new)  # one of their own addresses, now the main one
    await repo.set_email(s, contact_id, new)
    if keep_old:
        await repo.add_alias(s, ws, contact_id, old)
    else:
        await repo.expire_survey_links(s, contact_id)
        await repo.redirect_ticket_emails(s, contact_id, old, new, WRONG_ADDRESS)
    await repo.end_portal_access(s, contact_id, old)
    old_hash = campaign_rules.email_hash(ws, old)
    for entry in await campaign_repo.suppressions_for_hashes(s, [old_hash]):
        if entry["reason"] in CARRIED_SUPPRESSIONS:
            await campaign_repo.suppress(
                s,
                ws,
                email_hash=campaign_rules.email_hash(ws, new),
                email=new,
                reason=entry["reason"],
                source=entry["source"],
                campaign_id=entry["campaign_id"],
                created_by=entry["created_by"],
            )
    await campaign_repo.skip_queued(s, contact_id, EMAIL_CHANGED)
    # Never an address (customer data, md S11).
    await audit.record(
        s,
        caller,
        Area.contacts,
        "email_changed",
        contact_target(contact_id),
        target_id=contact_id,
        detail={"kept_old": keep_old},
    )


# ---- notes ----------------------------------------------------------------------------


def can_change_note(caller: Caller, note: Row) -> bool:
    """The author (while they still may write notes), or Admins (`manage_contacts`)."""
    if caller.can(Action.manage_contacts):
        return True
    return note["author_id"] == caller.member_id and caller.can(Action.private_note)


def _body(raw: str) -> str:
    try:
        return rules.clean_note(raw)
    except rules.ContactError as exc:
        raise Invalid(str(exc)) from exc


async def list_notes(
    sm: Sessionmaker, caller: Caller, contact_id: UUID, *, cursor: str | None, limit: int
) -> tuple[Sequence[Row], str | None]:
    """Newest first."""
    require(caller, Action.read_ticket)
    after = None
    if cursor:
        try:
            after = paging.decode_time(cursor, "contact_note")
        except CursorError as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await _get(s, contact_id)
        rows = await repo.notes(s, contact_id, after=after, limit=limit + 1)
    found, next_cursor = paging.time_page(rows, limit, "contact_note")
    return found, next_cursor


async def add_note(sm: Sessionmaker, caller: Caller, contact_id: UUID, body: str) -> Row:
    require(caller, Action.private_note)
    text = _body(body)
    async with workspace_session(sm, caller.workspace_id) as s:
        contact = await _get(s, contact_id)
        if contact["erased_at"] is not None:
            raise Invalid("This customer was erased.")
        note_id = await repo.insert_note(s, caller.workspace_id, contact_id, caller.member_id, text)
        await audit.record(
            s,
            caller,
            Area.contacts,
            "note_added",
            contact_target(contact_id),
            target_id=contact_id,
            detail={"note_id": str(note_id)},
        )
        row = await repo.note(s, contact_id, note_id)
    assert row is not None
    return row


async def _note_to_change(s: AsyncSession, caller: Caller, contact_id: UUID, note_id: UUID) -> Row:
    note = await repo.note(s, contact_id, note_id)
    if note is None:
        raise NotFound(NOTE_NOT_FOUND)
    if not can_change_note(caller, note):
        raise Forbidden("Only the note's author or an Admin can change it.")
    return note


async def change_note(
    sm: Sessionmaker, caller: Caller, contact_id: UUID, note_id: UUID, body: str
) -> Row:
    require(caller, Action.read_ticket)
    text = _body(body)
    async with workspace_session(sm, caller.workspace_id) as s:
        before = await _note_to_change(s, caller, contact_id, note_id)
        if before["body"] != text:
            await repo.update_note(s, note_id, text)
            await audit.record(
                s,
                caller,
                Area.contacts,
                "note_changed",
                contact_target(contact_id),
                target_id=contact_id,
                detail={"note_id": str(note_id)},
            )
        row = await repo.note(s, contact_id, note_id)
    assert row is not None
    return row


async def delete_note(sm: Sessionmaker, caller: Caller, contact_id: UUID, note_id: UUID) -> None:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        before = await _note_to_change(s, caller, contact_id, note_id)
        await repo.delete_note(s, note_id)
        await audit.record(
            s,
            caller,
            Area.contacts,
            "note_deleted",
            contact_target(contact_id),
            target_id=contact_id,
            detail={"note_id": str(note_id), "author_id": str(before["author_id"])},
        )


# ---- timeline -------------------------------------------------------------------------


async def timeline(
    sm: Sessionmaker,
    caller: Caller,
    contact_id: UUID,
    *,
    kinds: Sequence[str] | None,
    cursor: str | None,
    limit: int,
) -> tuple[Sequence[Row], str | None]:
    """Everything that happened with this customer, newest first."""
    require(caller, Action.read_ticket)
    unknown = sorted(set(kinds or ()) - set(rules.TIMELINE_KINDS))
    if unknown:
        raise Invalid("kind is one of: " + ", ".join(rules.TIMELINE_KINDS) + ".")
    after = None
    if cursor:
        try:
            after = rules.decode_timeline(cursor)
        except CursorError as exc:
            raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        await _get(s, contact_id)
        rows = await repo.timeline(
            s,
            contact_id,
            visible_team=scope_rules.visible_team(caller),
            kinds=list(kinds) if kinds else None,
            after=after,
            limit=limit + 1,
        )
    found = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = found[-1]
        next_cursor = rules.encode_timeline(last["at"], last["kind"], last["id"])
    return found, next_cursor
