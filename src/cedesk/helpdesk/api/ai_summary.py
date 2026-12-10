"""Weekly report summary (AI-native plan Feature 7)."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.service import ai_summary

router = APIRouter(tags=["reports"])


class PeriodOut(BaseModel):
    from_: date = Field(alias="from")
    to: date


class SummaryOut(BaseModel):
    ai_state: str = Field(
        description="The feature for you: available, locked (no Cevanos), off, paused, "
        "no_access. Locked or off: `text` and `suggestion` are hidden; reports work as before."
    )
    reason: str | None
    period: PeriodOut
    state: str = Field(
        description="waiting (being made), ready, not_enough_data (no Cevanos call), failed "
        "(no answer within 24 hours)."
    )
    text: str | None = Field(description="At most 2000 characters; every number is CeDesk's.")
    suggestion: str | None = Field(description="One fix, pointing at a number of the summary.")
    numbers: dict[str, Any] = Field(description="What CeDesk worked out and sent.")
    created_at: datetime
    updated_at: datetime


class RegenerateOut(BaseModel):
    job_id: UUID | None = Field(description="None: already being made, or too little data.")
    state: str = Field(description="waiting or not_enough_data.")


class SettingIn(BaseModel):
    day: int = Field(description="1 Monday .. 7 Sunday.")
    hour: int = Field(description="0-23, in the workspace's time zone.")


class SettingOut(SettingIn):
    timezone: str


@router.get(
    "/reports/ai-summary",
    response_model=SummaryOut,
    response_model_by_alias=True,
    summary="The weekly AI summary (default: the newest)",
    description="Needs `reports` and a role that sees every team (403 otherwise). `week`: "
    "any day of the week wanted (Monday to Sunday, the workspace's time zone). 404 when there "
    "is none for that week yet.",
)
async def get_summary(
    request: Request, caller: CallerDep, sm: SessionmakerDep, week: date | None = None
) -> SummaryOut:
    found = await ai_summary.card(sm, request.app.state.cevanos, caller, week)
    return SummaryOut(
        ai_state=found.ai_state, reason=found.reason,
        period=PeriodOut.model_validate({"from": found.period_start, "to": found.period_end}),
        state=found.state, text=found.text, suggestion=found.suggestion, numbers=found.numbers,
        created_at=found.created_at, updated_at=found.updated_at,
    )  # fmt: skip


@router.post(
    "/reports/ai-summary/regenerate",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RegenerateOut,
    summary="Make last week's summary again (at most once an hour)",
    description="Locked without Cevanos (409 `cevanos_not_connected`); the AI gate applies. "
    "429 within an hour of the last time.",
)
async def regenerate(request: Request, caller: CallerDep, sm: SessionmakerDep) -> RegenerateOut:
    job, state = await ai_summary.regenerate(sm, request.app.state.cevanos, caller)
    return RegenerateOut(job_id=job, state=state)


@router.get("/reports/ai-summary/settings", response_model=SettingOut,
            summary="When the weekly summary is made")  # fmt: skip
async def get_setting(caller: CallerDep, sm: SessionmakerDep) -> SettingOut:
    found = await ai_summary.setting(sm, caller)
    return SettingOut(day=found.day, hour=found.hour, timezone=found.timezone)


@router.put("/reports/ai-summary/settings", response_model=SettingOut,
            summary="Change when the weekly summary is made (manage_ai)")  # fmt: skip
async def put_setting(body: SettingIn, caller: CallerDep, sm: SessionmakerDep) -> SettingOut:
    found = await ai_summary.save_setting(sm, caller, day=body.day, hour=body.hour)
    return SettingOut(day=found.day, hour=found.hour, timezone=found.timezone)
