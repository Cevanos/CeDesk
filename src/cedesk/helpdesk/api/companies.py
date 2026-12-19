"""Companies and their contacts."""

from datetime import datetime
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field, StringConstraints, model_validator

from cedesk.helpdesk.api.contacts import ContactRowOut
from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.api.ticket_schemas import TicketRowOut
from cedesk.helpdesk.api.tickets import _row
from cedesk.helpdesk.domain import companies as rules
from cedesk.helpdesk.service import companies, tickets

router = APIRouter(prefix="/companies", tags=["companies"])

Cursor = Annotated[str | None, Query(max_length=400)]
Limit = Annotated[int, Query(ge=1, le=200)]
CompanyName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=rules.NAME_MAX)
]


class CompanyIn(Body):
    name: CompanyName


class CompanyPatch(Body):
    name: CompanyName | None = None

    @model_validator(mode="after")
    def name_required(self) -> Self:
        if "name" not in self.model_fields_set or self.name is None:
            raise ValueError("name is required")
        return self


class CompanyOut(BaseModel):
    id: UUID
    name: str
    member_count: int
    created_at: datetime
    updated_at: datetime
    domains: list[str] = Field(default_factory=list, description="Web domains (lower case).")
    description: str | None = None
    attributes: dict[str, Any] = Field(
        default_factory=dict, description="Custom values, keyed by company field key."
    )


class CompanyDetailOut(CompanyOut):
    open_tickets: int
    total_tickets: int


class CompanyListOut(BaseModel):
    items: list[CompanyOut]
    next_cursor: str | None


class CompanyMembersOut(BaseModel):
    members: list[ContactRowOut]
    next_cursor: str | None


class MembersIn(Body):
    contact_ids: list[UUID] = Field(min_length=1, max_length=rules.MAX_MEMBERS_PER_CALL)


class LinkedOut(BaseModel):
    linked: int


class CompanyTicketsOut(BaseModel):
    company: CompanyOut
    tickets: list[TicketRowOut]
    next_cursor: str | None


@router.get("", response_model=CompanyListOut, summary="List companies")
async def list_companies(
    caller: CallerDep,
    sm: SessionmakerDep,
    q: Annotated[str | None, Query(max_length=rules.NAME_MAX)] = None,
    cursor: Annotated[str | None, Query(max_length=2000)] = None,
    limit: Limit = 50,
) -> CompanyListOut:
    page = await companies.list_companies(sm, caller, q=q, cursor=cursor, limit=limit)
    return CompanyListOut(
        items=[CompanyOut.model_validate(dict(row)) for row in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("", response_model=CompanyOut, status_code=status.HTTP_201_CREATED)
async def create_company(body: CompanyIn, caller: CallerDep, sm: SessionmakerDep) -> CompanyOut:
    return CompanyOut.model_validate(dict(await companies.create_company(sm, caller, body.name)))


@router.get("/{company_id}", response_model=CompanyDetailOut)
async def get_company(company_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> CompanyDetailOut:
    row, opened, total = await companies.get_company(sm, caller, company_id)
    return CompanyDetailOut.model_validate(
        dict(row) | {"open_tickets": opened, "total_tickets": total}
    )


@router.patch("/{company_id}", response_model=CompanyOut)
async def rename_company(
    company_id: UUID, body: CompanyPatch, caller: CallerDep, sm: SessionmakerDep
) -> CompanyOut:
    assert body.name is not None
    return CompanyOut.model_validate(
        dict(await companies.rename_company(sm, caller, company_id, body.name))
    )


@router.delete("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_company(company_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await companies.delete_company(sm, caller, company_id)


@router.get("/{company_id}/members", response_model=CompanyMembersOut)
async def list_members(
    company_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> CompanyMembersOut:
    page = await companies.members(sm, caller, company_id, cursor=cursor, limit=limit)
    return CompanyMembersOut(
        members=[ContactRowOut.model_validate(dict(row)) for row in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("/{company_id}/members", response_model=LinkedOut)
async def add_members(
    company_id: UUID, body: MembersIn, caller: CallerDep, sm: SessionmakerDep
) -> LinkedOut:
    return LinkedOut(linked=await companies.add_members(sm, caller, company_id, body.contact_ids))


@router.delete("/{company_id}/members/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    company_id: UUID, contact_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> None:
    await companies.remove_member(sm, caller, company_id, contact_id)


@router.get("/{company_id}/tickets", response_model=CompanyTicketsOut)
async def company_tickets(
    company_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Limit = 50,
) -> CompanyTicketsOut:
    company, page = await tickets.company_tickets(
        sm, caller, company_id, cursor=cursor, limit=limit
    )
    return CompanyTicketsOut(
        company=CompanyOut.model_validate(dict(company)),
        tickets=[TicketRowOut.model_validate(_row(r, page.sla.get(r["id"]))) for r in page.tickets],
        next_cursor=page.next_cursor,
    )
