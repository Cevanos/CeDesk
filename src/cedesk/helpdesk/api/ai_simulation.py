"""Test autonomy before switching it on (AI-native plan Feature W2)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import RowMapping

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.domain import simulation as rules
from cedesk.helpdesk.service import ai_simulation

router = APIRouter(tags=["ai"])


class SimulateIn(BaseModel):
    settings: dict[str, Any] = Field(
        description='The levels to test, per kind: `{"tag": {"level": "automatic", '
        '"limits": {"min_confidence": 0.9}}}`. Kinds not given are tested at their saved '
        "level."
    )
    days: int = Field(default=rules.DAYS_DEFAULT, description=f"1 to {rules.DAYS_MAX}.")


class SimulationCountersOut(BaseModel):
    checked: int = Field(description="Stored AI actions looked at.")
    would_execute: int = Field(description="Would have run by themselves.")
    would_ask: int = Field(description="Would have waited for a person (Ask first).")
    would_suggest: int
    would_off: int
    blocked: int = Field(description="Stopped by the safety checks, whatever the level.")
    skipped: int = Field(description="Their ticket is gone.")
    later_edited: int = Field(description="Of the would-execute ones: a person edited it.")
    later_rejected: int = Field(description="Of the would-execute ones: a person rejected it.")
    later_undone: int = Field(description="Of the would-execute ones: a person undid it.")
    by_kind: dict[str, dict[str, int]] = Field(description="The same counts per kind.")


class SimulationOut(BaseModel):
    id: UUID
    state: str = Field(description="queued, running, done, failed or cancelled.")
    mode: str = Field(description="history: stored AI actions only, no Cevanos call.")
    settings: dict[str, Any] = Field(description="Every kind's tested level and limits.")
    period_start: datetime
    period_end: datetime
    counters: SimulationCountersOut
    samples: list[dict[str, Any]] = Field(
        description="Up to 200 that would run by themselves or wait for a person: action_id, "
        "ticket_id, ticket_number, kind, was, would, lowered (why not automatic), later."
    )
    error: str | None
    created_by_name: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class StartedOut(BaseModel):
    id: UUID


def _out(row: RowMapping) -> SimulationOut:
    counters = rules.Tally.of(row["counters"], []).counters
    return SimulationOut(
        id=row["id"], state=row["state"], mode=row["mode"], settings=row["settings"],
        period_start=row["period_start"], period_end=row["period_end"],
        counters=SimulationCountersOut.model_validate(counters), samples=list(row["samples"]),
        error=row["error"], created_by_name=row["created_by_name"],
        created_at=row["created_at"], started_at=row["started_at"],
        finished_at=row["finished_at"],
    )  # fmt: skip


@router.post(
    "/ai/autonomy/simulate",
    response_model=StartedOut,
    status_code=202,
    summary="Test autonomy settings on the last days' AI actions",
    description="Needs `manage_ai`. Runs the AI actions already stored through the proposed "
    "levels and limits: no Cevanos call, no credits, nothing changed or sent. Locked without "
    "Cevanos (409 `cevanos_not_connected`) and while AI is off (409 `ai_off`). One test per "
    "workspace at a time (409).",
    responses={
        403: {"description": "Needs `manage_ai`"},
        409: {"description": "Locked, AI off, or a test is already running"},
        422: {"description": "A bad kind, level, limit or number of days"},
    },
)
async def simulate(
    body: SimulateIn, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> StartedOut:
    row = await ai_simulation.start(
        sm, request.app.state.cevanos, caller, settings=body.settings, days=body.days
    )
    return StartedOut(id=row["id"])


@router.get(
    "/ai/simulations/{simulation_id}",
    response_model=SimulationOut,
    summary="An autonomy test and its counts",
    description="Needs `manage_ai`. Never locked. The counts grow while it runs.",
)
async def get_simulation(
    simulation_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> SimulationOut:
    return _out(await ai_simulation.get(sm, caller, simulation_id))


@router.post(
    "/ai/simulations/{simulation_id}/cancel",
    response_model=SimulationOut,
    summary="Stop an autonomy test",
    description="Needs `manage_ai`. Never locked. 409 when it has already finished.",
)
async def cancel_simulation(
    simulation_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> SimulationOut:
    return _out(await ai_simulation.cancel(sm, caller, simulation_id))
