"""SLA settings (md W9-W12). Everyone signed in can read them (the ticket pill explains
itself with them); only an Admin changes them: targets per priority, the ordered policies,
business hours and holidays. Every change works out each open ticket's SLA again."""

from datetime import date, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field, StringConstraints

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain.sla import Policy
from cedesk.helpdesk.domain.sla_settings import (
    MAX_MINUTES,
    MAX_POLICIES,
    NAME_MAX,
    POLICY_CHANNELS,
    PRIORITIES,
    reads_as,
)
from cedesk.helpdesk.service import sla, sla_outcomes
from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.sla import Previewed, Settings

router = APIRouter(tags=["sla"])

Minutes = Annotated[int, Field(ge=1, le=MAX_MINUTES)]
PriorityName = Literal["urgent", "high", "medium", "low"]


class TargetOut(BaseModel):
    priority: PriorityName
    first_reply_minutes: int
    resolve_minutes: int
    reads_as: str = Field(description="The sentence under the row, e.g. 'Urgent tickets get ...'")
    is_default: bool = Field(description="true: never changed by an Admin.")


class TargetIn(Body):
    priority: PriorityName
    first_reply_minutes: Minutes
    resolve_minutes: Minutes


class TargetsIn(Body):
    targets: list[TargetIn] = Field(min_length=1, max_length=4)


class PolicyOut(BaseModel):
    position: int = Field(description="First enabled match wins, from 1.")
    name: str
    enabled: bool
    vip_only: bool
    channels: list[str] = Field(description="Empty: every channel.")
    priorities: list[str] = Field(description="Empty: every priority.")
    first_reply_minutes: int | None = Field(description="null: the priority target.")
    resolve_minutes: int | None = Field(description="null: the priority target.")
    calendar_id: UUID | None = Field(
        default=None, description="The extra calendar its tickets use; null: the default one."
    )


class HolidayOut(BaseModel):
    id: UUID
    day: date
    name: str


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)]


class PolicyIn(Body):
    name: Name
    enabled: bool = True
    vip_only: bool = Field(default=False, description="Only tickets from VIP customers.")
    channels: list[str] = Field(
        default=[], max_length=len(POLICY_CHANNELS),
        description=f"Empty: every channel. Any of: {', '.join(POLICY_CHANNELS)}.",
    )  # fmt: skip
    priorities: list[PriorityName] = Field(default=[], max_length=4, description="Empty: all.")
    first_reply_minutes: Minutes | None = Field(default=None, description="null: priority target.")
    resolve_minutes: Minutes | None = Field(default=None, description="null: priority target.")
    calendar_id: UUID | None = Field(
        default=None,
        description="An extra calendar (see GET /sla). null: the default calendar. 422 if it "
        "doesn't exist.",
    )


class PoliciesIn(Body):
    policies: list[PolicyIn] | None = Field(
        max_length=MAX_POLICIES,
        description="The whole list in order: the first enabled match wins. The last one must "
        "be on and have no conditions (Default). null: back to the three built-in policies.",
    )


class CalendarIn(Body):
    timezone: str = Field(max_length=64, description="IANA name, e.g. Asia/Kolkata.")
    days: list[int] = Field(min_length=1, max_length=7, description="ISO: 1 Monday ... 7 Sunday.")
    opens: time
    closes: time
    always_open: bool = Field(default=False, description="24/7: days, hours and holidays ignored.")


class HolidayIn(Body):
    day: date
    name: Name
    calendar_id: UUID | None = Field(
        default=None, description="The extra calendar it belongs to; null: the default calendar."
    )


class HolidayPatch(Body):
    day: date | None = None
    name: Name | None = None


class CalendarOut(BaseModel):
    timezone: str
    days: list[int] = Field(description="ISO weekdays: 1 Monday ... 7 Sunday.")
    opens: time
    closes: time
    always_open: bool = Field(description="24/7: every minute counts, holidays too.")
    holidays: list[HolidayOut]
    is_default: bool


class ExtraCalendarIn(CalendarIn):
    name: Name = Field(description="Unique per workspace, ignoring case. Not 'Default'.")


class ExtraCalendarOut(BaseModel):
    id: UUID
    name: str
    timezone: str
    days: list[int] = Field(description="ISO weekdays: 1 Monday ... 7 Sunday.")
    opens: time
    closes: time
    always_open: bool
    holidays: list[HolidayOut]
    used_by_policies: list[str] = Field(description="Names of the policies that use it.")


class SlaSettingsOut(BaseModel):
    targets: list[TargetOut]
    policies: list[PolicyOut]
    policies_are_default: bool
    calendar: CalendarOut
    calendars: list[ExtraCalendarOut] = Field(
        description="The extra calendars, by name. The default one is `calendar`."
    )
    affected_open_tickets: int | None = Field(
        default=None,
        description="Only with preview=true: how many open tickets' deadlines the change would "
        "move. Nothing was saved, and everything else here is the settings as they are now. "
        "Results already recorded for resolved tickets don't change.",
    )


def _out(settings: Settings, affected: int | None = None) -> SlaSettingsOut:
    cfg = settings.config
    cal = cfg.calendar
    return SlaSettingsOut(
        affected_open_tickets=affected,
        targets=[
            TargetOut(
                priority=p,
                first_reply_minutes=cfg.targets[p].first_reply_minutes,
                resolve_minutes=cfg.targets[p].resolve_minutes,
                reads_as=reads_as(p, cfg.targets[p]),
                is_default=p not in settings.saved_targets,
            )
            for p in PRIORITIES
        ],
        policies=[
            PolicyOut(
                position=i,
                name=p.name,
                enabled=p.enabled,
                vip_only=p.vip_only,
                channels=sorted(p.channels),
                priorities=sorted(p.priorities),
                first_reply_minutes=p.first_reply_minutes,
                resolve_minutes=p.resolve_minutes,
                calendar_id=None if p.calendar is None else UUID(p.calendar),
            )
            for i, p in enumerate(cfg.policies, 1)
        ],
        policies_are_default=not settings.custom_policies,
        calendar=CalendarOut(
            timezone=cal.timezone,
            days=sorted(cal.days),
            opens=cal.start,
            closes=cal.end,
            always_open=cal.always_open,
            holidays=[HolidayOut(id=h.id, day=h.day, name=h.name) for h in settings.holidays],
            is_default=not settings.custom_calendar,
        ),
        calendars=[
            ExtraCalendarOut(
                id=e.id,
                name=str(e.calendar.name),
                timezone=e.calendar.timezone,
                days=sorted(e.calendar.days),
                opens=e.calendar.start,
                closes=e.calendar.end,
                always_open=e.calendar.always_open,
                holidays=[HolidayOut(id=h.id, day=h.day, name=h.name) for h in e.holidays],
                used_by_policies=list(e.used_by),
            )
            for e in settings.extra_calendars
        ],
    )


Preview = Annotated[
    bool,
    Query(description="true: only count the open tickets that would move; nothing is saved."),
]


def _result(result: Settings | Previewed) -> SlaSettingsOut:
    if isinstance(result, Previewed):
        return _out(result.settings, result.affected_open_tickets)
    return _out(result)


@router.get("/sla", response_model=SlaSettingsOut, summary="SLA targets, policies and hours")
async def read_sla(caller: CallerDep, sm: SessionmakerDep) -> SlaSettingsOut:
    return _out(await sla.read_settings(sm, caller))


@router.put(
    "/sla/targets",
    response_model=SlaSettingsOut,
    summary="Admin: change the first-reply and resolve targets per priority",
    description="Only the priorities sent change. The first reply can't be due after the "
    "resolution (422). Every open ticket's SLA is worked out again.",
)
async def set_targets(body: TargetsIn, caller: CallerDep, sm: SessionmakerDep) -> SlaSettingsOut:
    targets: dict[str, tuple[int, int]] = {
        t.priority: (t.first_reply_minutes, t.resolve_minutes) for t in body.targets
    }
    if len(targets) != len(body.targets):
        raise Invalid("Each priority once.")
    return _out(await sla.set_targets(sm, caller, targets))


@router.put(
    "/sla/policies",
    response_model=SlaSettingsOut,
    summary="Admin: save the ordered SLA policies (on/off, order, conditions, targets)",
    description="Send the whole list. 422 when a name repeats, a target is out of range, "
    "the last policy has a condition or is off, or another policy matches every ticket.",
)
async def set_policies(
    body: PoliciesIn, caller: CallerDep, sm: SessionmakerDep, preview: Preview = False
) -> SlaSettingsOut:
    policies = None
    if body.policies is not None:
        policies = [
            Policy(
                name=p.name, enabled=p.enabled, vip_only=p.vip_only,
                channels=frozenset(p.channels), priorities=frozenset(p.priorities),
                first_reply_minutes=p.first_reply_minutes, resolve_minutes=p.resolve_minutes,
                calendar=None if p.calendar_id is None else str(p.calendar_id),
            )
            for p in body.policies
        ]  # fmt: skip
        if any(len(set(p.channels)) != len(p.channels) for p in body.policies):
            raise Invalid("Each channel once.")
    return _result(await sla.set_policies(sm, caller, policies, preview=preview))


@router.put(
    "/sla/calendar",
    response_model=SlaSettingsOut,
    summary="Admin: business hours (days, hours, time zone) or 24/7",
    description="Hours are the same each working day, closing after opening (no overnight "
    "shifts). 422 for an unknown time zone.",
)
async def set_calendar(
    body: CalendarIn, caller: CallerDep, sm: SessionmakerDep, preview: Preview = False
) -> SlaSettingsOut:
    return _result(
        await sla.set_calendar(
            sm,
            caller,
            timezone=body.timezone,
            days=body.days,
            opens=body.opens,
            closes=body.closes,
            always_open=body.always_open,
            preview=preview,
        )
    )


@router.post(
    "/sla/calendars",
    response_model=SlaSettingsOut,
    status_code=status.HTTP_201_CREATED,
    summary="Admin: add an extra business-hours calendar",
    description="It affects no ticket until a policy uses it. At most 10 extra calendars.",
    responses={409: {"description": "Name taken, or 10 calendars already"}},
)
async def create_calendar(
    body: ExtraCalendarIn, caller: CallerDep, sm: SessionmakerDep
) -> SlaSettingsOut:
    return _out(
        await sla.create_calendar(
            sm,
            caller,
            name=body.name,
            timezone=body.timezone,
            days=body.days,
            opens=body.opens,
            closes=body.closes,
            always_open=body.always_open,
        )
    )


@router.put(
    "/sla/calendars/{calendar_id}",
    response_model=SlaSettingsOut,
    summary="Admin: change an extra calendar",
    description="Open tickets whose policy uses it get new deadlines. Use preview=true to "
    "see how many first.",
    responses={404: {"description": "No such calendar"}, 409: {"description": "Name taken"}},
)
async def change_calendar(
    calendar_id: UUID,
    body: ExtraCalendarIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    preview: Preview = False,
) -> SlaSettingsOut:
    return _result(
        await sla.change_calendar(
            sm,
            caller,
            calendar_id,
            name=body.name,
            timezone=body.timezone,
            days=body.days,
            opens=body.opens,
            closes=body.closes,
            always_open=body.always_open,
            preview=preview,
        )
    )


@router.delete(
    "/sla/calendars/{calendar_id}",
    response_model=SlaSettingsOut,
    summary="Admin: delete an extra calendar nobody uses",
    responses={404: {"description": "No such calendar"}, 409: {"description": "A policy uses it"}},
)
async def delete_calendar(
    calendar_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> SlaSettingsOut:
    return _out(await sla.delete_calendar(sm, caller, calendar_id))


@router.post(
    "/holidays",
    response_model=SlaSettingsOut,
    status_code=status.HTTP_201_CREATED,
    summary="Admin: add a holiday (the SLA clock doesn't run that day)",
    description="201 when added. With preview=true: 200, nothing is added.",
    responses={
        404: {"description": "No such calendar"},
        409: {"description": "Already a holiday on that day"},
    },
)
async def add_holiday(
    body: HolidayIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    preview: Preview = False,
) -> SlaSettingsOut:
    if preview:
        response.status_code = status.HTTP_200_OK  # nothing was created
    return _result(
        await sla.add_holiday(
            sm, caller, body.day, body.name, calendar_id=body.calendar_id, preview=preview
        )
    )


@router.patch(
    "/holidays/{holiday_id}",
    response_model=SlaSettingsOut,
    summary="Admin: rename a holiday or move it to another day",
    responses={404: {"description": "No such holiday"}, 409: {"description": "Day taken"}},
)
async def change_holiday(
    holiday_id: UUID,
    body: HolidayPatch,
    caller: CallerDep,
    sm: SessionmakerDep,
    preview: Preview = False,
) -> SlaSettingsOut:
    return _result(
        await sla.change_holiday(
            sm, caller, holiday_id, day=body.day, name=body.name, preview=preview
        )
    )


@router.delete(
    "/holidays/{holiday_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Admin: remove a holiday",
    responses={404: {"description": "No such holiday"}},
)
async def remove_holiday(holiday_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await sla.remove_holiday(sm, caller, holiday_id)


# "Why this SLA?" (whitespace task 5)


class SlaOwnerOut(BaseModel):
    assignee_id: UUID | None
    assignee_name: str | None
    team_id: UUID | None
    team_name: str | None


class SlaReplyOut(BaseModel):
    kind: str = Field(description="agent: the reply that stopped the first-reply clock.")
    author: str | None
    at: datetime


class SlaHolidayOut(BaseModel):
    day: date
    name: str


class SlaCalendarOut(BaseModel):
    name: str | None = Field(
        default=None,
        description="The extra calendar the clock ran on; null: the default calendar (and "
        "results recorded before calendars were added).",
    )
    timezone: str
    days: list[int] = Field(description="ISO weekdays, 1 (Monday) to 7 (Sunday).")
    opens: str
    closes: str
    always_open: bool
    holidays: list[SlaHolidayOut] = Field(
        description="Holidays inside the clock's span that paused it."
    )


class SlaHandoverOut(BaseModel):
    reason: str = Field(description="Why the ticket changed hands: leave cover.")
    from_name: str | None
    to_name: str | None = Field(description="null: it was left unassigned.")
    at: datetime
    minutes_left: float = Field(
        description="Business minutes left to the deadline when it was handed over."
    )
    inherited_late: bool = Field(
        description="Less than a quarter of the target was left: the receiver inherited a "
        "ticket that was nearly late. Information only; no count changes."
    )


class SlaClockOut(BaseModel):
    state: Literal["on_track", "close", "breached", "met", "no_reply"]
    source: Literal["recorded", "live"] = Field(
        description="recorded: kept when it happened, so later settings changes don't "
        "change it. live: worked out now, with today's SLA settings."
    )
    policy: str | None = Field(description="null: no policy matched; priority targets.")
    target_minutes: int
    started_at: datetime
    due_at: datetime
    stopped_at: datetime | None
    used_minutes: float = Field(description="Business minutes counted to the stop (or now).")
    paused_minutes: float = Field(
        description="Minutes not counted in that span: closed hours, closed days, holidays."
    )
    calendar: SlaCalendarOut
    owner: SlaOwnerOut | None = Field(
        description="Who had the ticket at the deadline (breached) or the stop; live: now."
    )
    reply: SlaReplyOut | None
    recorded_at: datetime | None
    handover: SlaHandoverOut | None = Field(
        default=None,
        description="Set when a leave handed the ticket over while this clock ran.",
    )


class SlaExplanationOut(BaseModel):
    first_reply: SlaClockOut
    resolve: SlaClockOut


@router.get(
    "/tickets/{ticket_id}/sla-explanation",
    response_model=SlaExplanationOut,
    summary="Why this SLA: both clocks of one ticket, spelled out",
    description="For managers (the reports right) on tickets they can open: the outcome, "
    "the policy and target, the deadline and stop, business time used and paused, the "
    "holidays in the window, the owner at the deadline or stop, and the qualifying reply. "
    "Results are recorded when they happen; a clock without a record is worked out live.",
    responses={
        403: {"description": "No reports right"},
        404: {"description": "No such ticket, one the caller can't open, or no SLA yet"},
    },
)
async def sla_explanation(
    ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> SlaExplanationOut:
    first, resolve = await sla_outcomes.explanation(sm, caller, ticket_id)
    return SlaExplanationOut.model_validate(
        {
            "first_reply": first.__dict__,
            "resolve": resolve.__dict__,
        }
    )
