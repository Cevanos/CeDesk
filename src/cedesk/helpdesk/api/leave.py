"""Planned leave with ticket cover (whitespace item 23)."""

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain.leave import CoverMode, LeaveScope
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import leave

router = APIRouter(tags=["leave"])

DATES = (
    "Whole days in the business-hours time zone (else the workspace's, else UTC); the last "
    "day is included. A leave can start today, not in the past, lasts at most 365 days and "
    "cannot overlap another of the same person."
)


class LeaveIn(Body):
    from_date: date
    to_date: date
    cover_mode: CoverMode = Field(
        description="`agent`: the tickets go to `cover_member_id`. `team`: each is routed "
        "across the agent's team by skill and capacity. `none`: only the status changes."
    )
    cover_member_id: UUID | None = Field(default=None, description="With `cover_mode` `agent`.")
    scope: LeaveScope | None = Field(
        default=None,
        description="`due`: tickets that need attention before the leave ends (SLA due or "
        "overdue, or a snooze ending inside it). `all`: every unresolved ticket. Default: "
        "`due` for a leave of up to 3 days, else `all`.",
    )


class LeaveOut(BaseModel):
    id: UUID
    member_id: UUID
    member_name: str
    starts_at: datetime
    ends_at: datetime
    scope: LeaveScope
    cover_mode: CoverMode
    cover_member_id: UUID | None
    cover_name: str | None
    status: str = Field(
        description="scheduled, activating (tickets are still being handed over), active, "
        "ended (also an early end) or cancelled (before it started)."
    )
    moved_count: int = Field(description="Tickets handed to someone so far.")
    unassigned_count: int = Field(description="Tickets nobody could take; they wait unassigned.")
    failed_count: int = Field(
        description="Tickets that could not be moved: they stay with the agent."
    )
    created_by_name: str | None


class PreviewTicket(BaseModel):
    id: UUID
    label: str
    subject: str
    status: str
    sla_due_at: datetime | None
    snoozed_until: datetime | None


class CandidateOut(BaseModel):
    member_id: UUID
    name: str
    status: str
    open: int = Field(description="Their open tickets now.")
    capacity: int = Field(description="The sum of their channel limits.")
    after: int = Field(description="What they would carry if they took everything handed over.")


class LeavePreviewOut(BaseModel):
    member_id: UUID
    member_name: str
    starts_at: datetime
    ends_at: datetime
    days: int
    scope: LeaveScope = Field(description="The scope used: the one asked for, else the default.")
    open_count: int
    pending_count: int = Field(description="Pending tickets, snoozed ones included.")
    total: int = Field(description="Every unresolved ticket of theirs.")
    overdue: int = Field(description="Already past their SLA due time.")
    due_in_window: int = Field(
        description="SLA due from now until the leave ends. Due, not breached: a risk."
    )
    needs_attention: int = Field(
        description="SLA due before the leave ends (overdue included), or a snooze ending "
        "inside it: what `due` hands over."
    )
    to_move: int = Field(description="What the chosen scope would hand over.")
    tickets: list[PreviewTicket] = Field(description="The first tickets it would hand over.")
    candidates: list[CandidateOut] = Field(
        description="Who could cover: active agents who take tickets and are not on leave then."
    )
    free_slots: int = Field(
        description="What the available agents could still take: an estimate for `team`."
    )


def _out(row: object) -> LeaveOut:
    return LeaveOut.model_validate(dict(row))  # type: ignore[call-overload]


@router.get(
    "/agents/{member_id}/leave-preview",
    response_model=LeavePreviewOut,
    summary="What a leave would hand over, before it is confirmed",
    description=(
        "Your own leave, or anyone's with the right to assign tickets to others. An estimate: "
        "which tickets move is worked out again when the leave starts. " + DATES
    ),
)
async def leave_preview(
    member_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    from_date: Annotated[date, Query()],
    to_date: Annotated[date, Query()],
    scope: Annotated[LeaveScope | None, Query()] = None,
) -> LeavePreviewOut:
    p = await leave.preview(sm, caller, member_id, from_date, to_date, scope)
    return LeavePreviewOut(
        member_id=p.member_id,
        member_name=p.member_name,
        starts_at=p.starts_at,
        ends_at=p.ends_at,
        days=p.days,
        scope=p.scope,
        open_count=p.open_count,
        pending_count=p.pending_count,
        total=p.total,
        overdue=p.overdue,
        due_in_window=p.due_in_window,
        needs_attention=p.needs_attention,
        to_move=p.to_move,
        tickets=[
            PreviewTicket(
                id=t["id"],
                label=label(t["number"]),
                subject=t["subject"],
                status=t["status"],
                sla_due_at=t["sla_due_at"],
                snoozed_until=t["snoozed_until"],
            )
            for t in p.tickets
        ],
        candidates=[CandidateOut(**c.__dict__) for c in p.candidates],
        free_slots=p.free_slots,
    )


@router.post(
    "/agents/{member_id}/leave",
    response_model=LeaveOut,
    status_code=status.HTTP_201_CREATED,
    summary="Plan a leave",
    description=(
        "Your own leave, or anyone's with the right to assign tickets to others. At the start "
        "the agent's status becomes Offline and tickets are handed over in batches by the "
        "worker; at the end the status comes back and tickets stay where they are. Not "
        "available to API keys. 409 when it overlaps another leave. " + DATES
    ),
)
async def schedule_leave(
    member_id: UUID, body: LeaveIn, caller: CallerDep, sm: SessionmakerDep
) -> LeaveOut:
    return _out(
        await leave.schedule(
            sm,
            caller,
            member_id,
            from_date=body.from_date,
            to_date=body.to_date,
            cover_mode=body.cover_mode,
            cover_member_id=body.cover_member_id,
            scope=body.scope,
        )
    )


@router.get(
    "/agents/{member_id}/leave",
    response_model=list[LeaveOut],
    summary="A member's leaves that are planned or going on",
)
async def list_leaves(member_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> list[LeaveOut]:
    return [_out(r) for r in await leave.list_leaves(sm, caller, member_id)]


@router.delete(
    "/agents/{member_id}/leave/{leave_id}",
    response_model=LeaveOut,
    summary="Cancel a leave, or end one that has started now",
    description=(
        "Before it starts it is cancelled. After, it ends now: the status comes back (when "
        "still Offline) and tickets already handed over stay where they are. 409 when it is "
        "over already."
    ),
)
async def end_leave(
    member_id: UUID, leave_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> LeaveOut:
    return _out(await leave.end(sm, caller, member_id, leave_id))
