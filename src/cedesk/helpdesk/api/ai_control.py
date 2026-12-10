"""Controls for Cevanos AI (AI-native plan G2 to G7, feature A, feature 4): usage and limits,
the off switch and guardrails, health, the action log and Undo, autonomy. **Never locked**
(rule R11): they work whether or not Cevanos is connected, so an Admin can always see what
the AI did, stop it, and undo it."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.reports import FormatQuery
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain import ai_runtime, guardrails, report_csv
from cedesk.helpdesk.domain.report_csv import Table
from cedesk.helpdesk.service import ai_admin, ai_learning

router = APIRouter(tags=["ai"])

_NEVER_LOCKED = "Works whether or not Cevanos is connected."


# Usage and limits (G2)


class AiSettingsOut(BaseModel):
    off: bool = Field(description="AI switched off for the workspace (`PUT /ai/off`).")
    off_reason: str | None
    off_at: datetime | None
    daily_cap: int = Field(description="AI calls a day (UTC) for the whole workspace; 0: none.")
    feature_caps: dict[str, int] = Field(
        description="A lower daily cap for single features, by key (`GET /me` `ai_features`), "
        'e.g. {"draft": 50}.'
    )
    updated_at: datetime | None
    learning_enabled: bool = Field(
        default=False,
        description="Learning from edits (AI): agents' edits of AI drafts are kept and sent "
        "with new draft requests. Off by default.",
    )


class AiSettingsIn(Body):
    daily_cap: int = Field(ge=0, le=ai_runtime.CAP_MAX)
    feature_caps: dict[str, int] = Field(default_factory=dict)
    learning_enabled: bool | None = Field(
        default=None,
        description="Leave out to keep it. Turning it on needs Cevanos (409 "
        "`cevanos_not_connected`); off always works. Audited.",
    )


def _settings_out(found: ai_admin.Settings) -> AiSettingsOut:
    return AiSettingsOut(**found.__dict__)


@router.get(
    "/ai/settings",
    response_model=AiSettingsOut,
    summary="AI limits and the off switch's state",
    description="Needs `reports` or `manage_ai`. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't see AI settings"}},
)
async def get_ai_settings(caller: CallerDep, sm: SessionmakerDep) -> AiSettingsOut:
    return _settings_out(await ai_admin.settings(sm, caller))


@router.put(
    "/ai/settings",
    response_model=AiSettingsOut,
    summary="Set the AI daily caps (manage_ai)",
    description="The whole workspace's daily cap and per-feature caps (all sent each time). "
    "Over a cap, AI calls are 429 `ai_daily_cap` until midnight UTC; reads of Cevanos's "
    "stores are never capped. Audited. " + _NEVER_LOCKED,
    responses={
        403: {"description": "Needs `manage_ai` (Admins, or a custom role with `ai`)"},
        422: {"description": "An unknown feature key or a cap out of range"},
    },
)
async def put_ai_settings(
    body: AiSettingsIn, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> AiSettingsOut:
    if body.learning_enabled is not None:  # checked first: a 409 changes nothing
        await ai_learning.set_learning(sm, request.app.state.cevanos, caller,
                                       body.learning_enabled)  # fmt: skip
    found = await ai_admin.save_caps(
        sm, caller, daily_cap=body.daily_cap, feature_caps=body.feature_caps
    )
    return _settings_out(found)


class UsageDayOut(BaseModel):
    day: date
    feature: str
    calls: int
    failed: int
    credits: Decimal = Field(description="As Cevanos reported them; 0 when it reports none.")


class UsageOut(BaseModel):
    from_: date = Field(alias="from", serialization_alias="from")
    to: date
    days: list[UsageDayOut]
    today_calls: int
    daily_cap: int
    today_by_feature: dict[str, int]
    feature_caps: dict[str, int]
    credits_remaining: Decimal | None = Field(
        description="The last balance Cevanos reported (null until it reports one)."
    )
    credits_checked_at: datetime | None

    model_config = {"populate_by_name": True}


@router.get(
    "/ai/usage",
    response_model=UsageOut,
    summary="AI calls per day and feature",
    description="Default: the last 30 days (UTC days), at most a year. Reads of Cevanos's "
    "stores are not counted (they spend no credits). Needs `reports` or `manage_ai`. "
    + _NEVER_LOCKED,
    responses={
        403: {"description": "The role can't see AI usage"},
        422: {"description": "A bad period"},
    },
)
async def ai_usage(
    caller: CallerDep,
    sm: SessionmakerDep,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    fmt: FormatQuery = "json",
) -> UsageOut | Response:
    found = await ai_admin.usage(sm, caller, start=start, end=end)
    if fmt == "csv":
        table = Table(
            "AI usage",
            ("Day", "Feature", "Calls", "Failed", "Credits"),
            [
                (d.day.isoformat(), d.feature, d.calls, d.failed, float(d.credits))
                for d in found.days
            ],
        )
        body = report_csv.render(
            "CeDesk AI usage",
            [("From", found.start.isoformat()), ("To", found.end.isoformat())],
            [table],
        )
        name = f"cedesk-ai-usage-{found.start.isoformat()}-{found.end.isoformat()}.csv"
        return Response(
            content=body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
    return UsageOut(
        from_=found.start,
        to=found.end,
        days=[UsageDayOut(**d.__dict__) for d in found.days],
        today_calls=found.today_calls,
        daily_cap=found.daily_cap,
        today_by_feature=found.today_by_feature,
        feature_caps=found.feature_caps,
        credits_remaining=found.credits_remaining,
        credits_checked_at=found.credits_checked_at,
    )


# The off switch and guardrails (G4), health (G5)


class AiOffIn(Body):
    off: bool
    reason: str | None = Field(default=None, max_length=300)


@router.get(
    "/ai/off",
    response_model=AiSettingsOut,
    summary="Is AI switched off?",
    description="Needs `reports` or `manage_ai`. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't see AI settings"}},
)
async def get_ai_off(caller: CallerDep, sm: SessionmakerDep) -> AiSettingsOut:
    return _settings_out(await ai_admin.settings(sm, caller))


@router.put(
    "/ai/off",
    response_model=AiSettingsOut,
    summary="Switch every AI feature off, or back on",
    description="Off: every AI route answers 409 `ai_off`, queued AI work is cancelled, and "
    "`GET /me` shows each feature `off`; tickets, replies, the action log and Undo work as "
    "usual. Admins and Supervisors may switch AI off; only `manage_ai` switches it back on. "
    "Audited. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't switch AI off (or on)"}},
)
async def put_ai_off(body: AiOffIn, caller: CallerDep, sm: SessionmakerDep) -> AiSettingsOut:
    return _settings_out(await ai_admin.set_off(sm, caller, off=body.off, reason=body.reason))


class GuardrailsBody(Body):
    link_hosts: list[str] = Field(
        default_factory=list,
        description="Hosts AI replies may link to, besides the help center (subdomains too).",
    )
    block_words: list[str] = Field(
        default_factory=list, description="An AI reply with one of these is refused."
    )
    never_vip: bool = Field(default=True, description="VIP customers always get a person.")
    never_negative: bool = Field(default=True, description="Upset customers always get a person.")
    never_first_contact: bool = Field(
        default=True, description="A customer's first ticket always gets a person."
    )
    max_reopens: int = Field(
        default=2, ge=0, le=100, description="Reopened more often: a person handles it."
    )
    max_amount: Decimal | None = Field(
        default=None, description="The largest amount the AI may propose (null: none)."
    )
    currency: str | None = Field(default=None, description="With `max_amount`, e.g. USD.")


def _guardrails_out(found: guardrails.Guardrails) -> GuardrailsBody:
    return GuardrailsBody.model_validate(guardrails.dump(found))


@router.get(
    "/ai/guardrails",
    response_model=GuardrailsBody,
    summary="AI safety settings",
    description="What every AI answer is checked against before CeDesk uses it. Needs "
    "`reports` or `manage_ai`. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't see AI settings"}},
)
async def get_guardrails(caller: CallerDep, sm: SessionmakerDep) -> GuardrailsBody:
    return _guardrails_out(await ai_admin.guardrails(sm, caller))


@router.put(
    "/ai/guardrails",
    response_model=GuardrailsBody,
    summary="Change the AI safety settings (manage_ai)",
    description="All settings are sent each time. Audited. " + _NEVER_LOCKED,
    responses={
        403: {"description": "Needs `manage_ai`"},
        422: {"description": "A bad host, word, limit or currency"},
    },
)
async def put_guardrails(
    body: GuardrailsBody, caller: CallerDep, sm: SessionmakerDep
) -> GuardrailsBody:
    values = body.model_dump(mode="json")
    return _guardrails_out(await ai_admin.save_guardrails(sm, caller, values))


class AiHealthOut(BaseModel):
    state: str = Field(description="As `GET /me` `ai_state`.")
    health: str = Field(description="`ok`, `down` (Cevanos not answering) or `credits_exhausted`.")
    since: datetime | None
    reason: str | None = Field(description="Cevanos's last error, short (no customer text).")
    next_check_at: datetime | None = Field(description="When CeDesk checks Cevanos again.")
    credits_remaining: Decimal | None
    credits_checked_at: datetime | None


@router.get(
    "/ai/health",
    response_model=AiHealthOut,
    summary="Cevanos, as CeDesk sees it",
    description="Needs `reports` or `manage_ai`. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't see AI settings"}},
)
async def get_health(request: Request, caller: CallerDep, sm: SessionmakerDep) -> AiHealthOut:
    found = await ai_admin.health(sm, request.app.state.cevanos, caller)
    return AiHealthOut(**found.__dict__)
