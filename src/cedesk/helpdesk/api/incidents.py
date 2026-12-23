"""Incidents (differentiator plan #6): many tickets about one problem, handled once, with
one update to every affected customer. Admins and Supervisors (`manage_incidents`)."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep, within
from cedesk.helpdesk.domain import incidents as rules
from cedesk.helpdesk.domain.incidents import IncidentState
from cedesk.helpdesk.domain.paging import DEFAULT_LIMIT, MAX_LIMIT
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import incidents
from cedesk.helpdesk.service.incidents import Detail, Outcome

router = APIRouter(tags=["incidents"])


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IncidentPersonOut(BaseModel):
    id: UUID | None
    name: str | None


class IncidentOut(BaseModel):
    id: UUID
    label: str = Field(description="INC-12")
    title: str
    state: IncidentState
    kind: str | None = Field(
        description="topic, tag or intent (AI Triage): what new tickets are matched by."
    )
    value: str | None
    owner: IncidentPersonOut
    team: IncidentPersonOut
    customer_update: str | None = Field(description="The last update sent to customers.")
    updates_sent: int
    created_by_name: str | None = Field(description="null: found by CeDesk.")
    ticket_count: int
    open_ticket_count: int
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class IncidentTicketOut(BaseModel):
    id: UUID
    label: str
    subject: str
    status: str
    channel: str
    assignee_name: str | None
    customer_erased: bool = Field(description="Updates skip this customer.")
    added_at: datetime


class IncidentDetailOut(IncidentOut):
    tickets: list[IncidentTicketOut] = Field(description="Oldest first, at most 200.")


class IncidentPageOut(BaseModel):
    incidents: list[IncidentOut]
    next_cursor: str | None


def _incident(r: Any) -> dict[str, Any]:
    return {
        "id": r["id"],
        "label": rules.label(int(r["number"])),
        "owner": IncidentPersonOut(id=r["owner_id"], name=r["owner_name"]),
        "team": IncidentPersonOut(id=r["team_id"], name=r["team_name"]),
        **{
            k: r[k]
            for k in (
                "title",
                "state",
                "kind",
                "value",
                "customer_update",
                "updates_sent",
                "created_by_name",
                "ticket_count",
                "open_ticket_count",
                "created_at",
                "updated_at",
                "resolved_at",
            )
        },
    }


def _detail(d: Detail) -> IncidentDetailOut:
    return IncidentDetailOut(
        **_incident(d.incident),
        tickets=[
            IncidentTicketOut(
                label=label(int(t["number"])),
                **{
                    k: t[k]
                    for k in (
                        "id",
                        "subject",
                        "status",
                        "channel",
                        "assignee_name",
                        "customer_erased",
                        "added_at",
                    )
                },
            )
            for t in d.tickets
        ],
    )


@router.get("/incidents", response_model=IncidentPageOut, summary="Incidents, newest first")
async def list_incidents(
    caller: CallerDep,
    sm: SessionmakerDep,
    state: IncidentState | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> IncidentPageOut:
    page = await incidents.list_incidents(sm, caller, state=state, limit=limit, cursor=cursor)
    return IncidentPageOut(
        incidents=[IncidentOut(**_incident(r)) for r in page.incidents],
        next_cursor=page.next_cursor,
    )


class IncidentIn(_In):
    title: Annotated[str, Field(max_length=rules.TITLE_MAX * 2)]
    ticket_ids: list[UUID] = Field(default=[], max_length=rules.TICKETS_MAX)
    owner_id: UUID | None = None
    team_id: UUID | None = None
    kind: str | None = Field(
        default=None,
        pattern="^(topic|tag|intent)$",
        description="With value: new tickets with this topic, tag or AI intent join.",
    )
    value: Annotated[str, Field(min_length=1, max_length=60)] | None = None


@router.post(
    "/incidents",
    response_model=IncidentDetailOut,
    status_code=status.HTTP_201_CREATED,
    summary="Open an incident by hand",
)
async def create_incident(
    body: IncidentIn, caller: CallerDep, sm: SessionmakerDep
) -> IncidentDetailOut:
    return _detail(
        await incidents.create(
            sm,
            caller,
            title=body.title,
            ticket_ids=body.ticket_ids,
            owner_id=body.owner_id,
            team_id=body.team_id,
            kind=body.kind,
            value=body.value,
        )
    )


@router.get("/incidents/{incident_id}", response_model=IncidentDetailOut, summary="An incident")
async def get_incident(
    incident_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> IncidentDetailOut:
    return _detail(await incidents.get_incident(sm, caller, incident_id))


class IncidentChangeIn(_In):
    title: Annotated[str, Field(max_length=rules.TITLE_MAX * 2)] | None = None
    owner_id: UUID | None = None
    team_id: UUID | None = None
    state: IncidentState | None = Field(
        default=None, description="open or dismissed. Resolve with POST .../resolve."
    )


@router.patch(
    "/incidents/{incident_id}",
    response_model=IncidentDetailOut,
    summary="Change the title, owner or team, take it on (open) or dismiss it",
)
async def change_incident(
    incident_id: UUID, body: IncidentChangeIn, caller: CallerDep, sm: SessionmakerDep
) -> IncidentDetailOut:
    changes = body.model_dump(exclude_unset=True)
    if "state" in changes and changes["state"] is not None:
        changes["state"] = changes["state"].value
    return _detail(await incidents.change(sm, caller, incident_id, changes))


class IncidentTicketsIn(_In):
    ticket_ids: list[UUID] = Field(min_length=1, max_length=rules.TICKETS_MAX)


@router.post(
    "/incidents/{incident_id}/tickets",
    response_model=IncidentDetailOut,
    summary="Add tickets to the incident",
)
async def add_tickets(
    incident_id: UUID, body: IncidentTicketsIn, caller: CallerDep, sm: SessionmakerDep
) -> IncidentDetailOut:
    return _detail(await incidents.add_tickets(sm, caller, incident_id, body.ticket_ids))


@router.delete(
    "/incidents/{incident_id}/tickets/{ticket_id}",
    response_model=IncidentDetailOut,
    summary="Take a ticket out of the incident",
)
async def remove_ticket(
    incident_id: UUID, ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> IncidentDetailOut:
    return _detail(await incidents.remove_ticket(sm, caller, incident_id, ticket_id))


class IncidentUpdateIn(_In):
    text: Annotated[str, Field(max_length=rules.UPDATE_MAX * 2)]
    confirm: bool = Field(default=False, description="false: only count the customers.")


class IncidentFailureOut(BaseModel):
    ticket_id: UUID
    message: str


class IncidentSendOut(BaseModel):
    customers: int = Field(description="The customers it reaches (or would reach).")
    sent: int
    skipped: int = Field(description="Erased customers and merged tickets.")
    failed: list[IncidentFailureOut]


def _sent(customers: int, o: Outcome | None) -> IncidentSendOut:
    return IncidentSendOut(
        customers=customers,
        sent=o.sent if o else 0,
        skipped=o.skipped if o else 0,
        failed=[IncidentFailureOut(ticket_id=t, message=m) for t, m in (o.failed if o else [])],
    )


@router.post(
    "/incidents/{incident_id}/update",
    response_model=IncidentSendOut,
    summary="One public reply to every customer of the incident",
    description="Without confirm: the count only, nothing sent. Each ticket gets a normal "
    f"reply in its own transaction. At most {rules.TICKETS_MAX} tickets; counts against the "
    "bulk request budget (429).",
)
async def send_update(
    incident_id: UUID,
    body: IncidentUpdateIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    request: Request,
) -> IncidentSendOut:
    customers, outcome = await incidents.send_update(
        sm,
        caller,
        incident_id,
        body.text,
        confirm=body.confirm,
        spend=lambda: within(
            request.app.state.bulk_requests, str(caller.member_id), "bulk changes"
        ),
    )
    return _sent(customers, outcome)


class IncidentResolveIn(_In):
    resolve_tickets: bool = Field(description="Also resolve every open ticket of it.")
    final_update: Annotated[str, Field(max_length=rules.UPDATE_MAX * 2)] | None = Field(
        default=None, description="Sent to the customers before resolving."
    )


class IncidentResolvedOut(BaseModel):
    incident: IncidentDetailOut
    update: IncidentSendOut | None
    tickets_resolved: int
    failed: list[IncidentFailureOut]


@router.post(
    "/incidents/{incident_id}/resolve",
    response_model=IncidentResolvedOut,
    summary="Resolve the incident, and optionally its tickets",
    description="422 (nothing done) when some tickets need a resolution receipt.",
)
async def resolve_incident(
    incident_id: UUID,
    body: IncidentResolveIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    request: Request,
) -> IncidentResolvedOut:
    detail, update, resolved = await incidents.resolve(
        sm,
        caller,
        incident_id,
        resolve_tickets=body.resolve_tickets,
        final_update=body.final_update,
        spend=lambda: within(
            request.app.state.bulk_requests, str(caller.member_id), "bulk changes"
        ),
    )
    return IncidentResolvedOut(
        incident=_detail(detail),
        update=_sent(update.sent + len(update.failed), update) if update else None,
        tickets_resolved=resolved.sent if resolved else 0,
        failed=[
            IncidentFailureOut(ticket_id=t, message=m)
            for t, m in (resolved.failed if resolved else [])
        ],
    )


class TicketIncidentOut(BaseModel):
    incident: IncidentPersonOut | None = Field(
        description="The active incident the ticket is in: id and label."
    )


@router.get(
    "/tickets/{ticket_id}/incident",
    response_model=TicketIncidentOut,
    summary="The active incident this ticket is part of, if any",
)
async def ticket_incident(
    ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> TicketIncidentOut:
    found = await incidents.for_ticket(sm, caller, ticket_id)
    if found is None:
        return TicketIncidentOut(incident=None)
    return TicketIncidentOut(
        incident=IncidentPersonOut(id=found["id"], name=rules.label(int(found["number"])))
    )


class IncidentSettingsIo(_In):
    threshold: int = Field(
        ge=rules.THRESHOLD_MIN,
        le=rules.THRESHOLD_MAX,
        description="Tickets on one topic or tag that make an incident.",
    )
    window_minutes: int = Field(
        ge=rules.WINDOW_MIN, le=rules.WINDOW_MAX, description="Counted over this many minutes."
    )


@router.get(
    "/incident-settings",
    response_model=IncidentSettingsIo,
    summary="When CeDesk suggests an incident (Admin)",
)
async def get_settings(caller: CallerDep, sm: SessionmakerDep) -> IncidentSettingsIo:
    found = await incidents.get_settings(sm, caller)
    return IncidentSettingsIo(threshold=found.threshold, window_minutes=found.window_minutes)


@router.put(
    "/incident-settings",
    response_model=IncidentSettingsIo,
    summary="Change when CeDesk suggests an incident (Admin)",
)
async def save_settings(
    body: IncidentSettingsIo, caller: CallerDep, sm: SessionmakerDep
) -> IncidentSettingsIo:
    found = await incidents.save_settings(sm, caller, body.threshold, body.window_minutes)
    return IncidentSettingsIo(threshold=found.threshold, window_minutes=found.window_minutes)
