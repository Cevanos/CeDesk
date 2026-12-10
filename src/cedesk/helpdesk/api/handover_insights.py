"""Every handover teaches Cevanos (AI-native plan Feature W1): last week's handovers
grouped, each with a suggestion an Admin can send to Cevanos. Needs `manage_ai`; locked
without Cevanos. CeDesk never changes Cevanos: a Cevanos Admin decides there."""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.service import handover_insights

router = APIRouter(tags=["ai"])


class ExampleOut(BaseModel):
    id: UUID
    label: str
    subject: str


class SuggestionOut(BaseModel):
    text: str
    kind: str = Field(description='What to change in Cevanos, e.g. "knowledge".')
    article_title: str | None


class InsightOut(BaseModel):
    id: UUID
    week: date
    reason: str = Field(description='The handover reason ("unknown" when none was given).')
    topic: str = Field(description='The tickets\' topic ("other" when none).')
    count: int
    example_ticket_ids: list[UUID] = Field(description="At most 5.")
    examples: list[ExampleOut] = Field(description="The example tickets you may open.")
    suggestion: SuggestionOut | None
    state: Literal["new", "sent", "dismissed"]
    cevanos_suggestion_id: str | None = Field(description="Set once sent.")
    sent_at: datetime | None
    created_at: datetime


class InsightsOut(BaseModel):
    ai_state: str = Field(description="available, locked (no Cevanos), off, paused, no_access.")
    reason: str | None
    week: date | None = Field(description="The week shown (the newest when none was asked).")
    items: list[InsightOut] = Field(description="Most handed over first.")


def _out(found: handover_insights.InsightView) -> InsightOut:
    row: dict[str, Any] = dict(found.row)
    return InsightOut.model_validate({**row, "examples": [e.__dict__ for e in found.examples]})


@router.get(
    "/ai/handover-insights",
    response_model=InsightsOut,
    summary="Last week's Cevanos handovers, grouped, with suggestions",
    description="Needs `manage_ai`. Made once a week from resolved Cevanos tickets. `week` "
    "is a Monday (default: the newest week).",
)
async def insights(
    request: Request, caller: CallerDep, sm: SessionmakerDep, week: date | None = None
) -> InsightsOut:
    found = await handover_insights.insights(sm, request.app.state.cevanos, caller, week)
    return InsightsOut(ai_state=found.ai_state, reason=found.reason, week=found.week,
                       items=[_out(i) for i in found.items])  # fmt: skip


@router.post(
    "/ai/handover-insights/{insight_id}/send",
    response_model=InsightOut,
    summary="Send the suggestion to Cevanos (a Cevanos Admin decides)",
    description="Needs `manage_ai`. Sending again gives back the same suggestion id "
    "(Idempotency-Key = the insight's id). 409 when dismissed; locked without Cevanos.",
)
async def send(
    insight_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> InsightOut:
    row = await handover_insights.send(sm, request.app.state.cevanos, caller, insight_id)
    return _out(handover_insights.InsightView(row, []))


@router.post(
    "/ai/handover-insights/{insight_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Not useful: hide it",
    description="Needs `manage_ai`. 409 once sent.",
)
async def dismiss(insight_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await handover_insights.dismiss(sm, caller, insight_id)
