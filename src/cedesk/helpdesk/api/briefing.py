"""Today briefing (AI-native Feature 1) and rules in plain words (Feature 5)."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.service import briefing, rules_from_text

router = APIRouter()


class ButtonOut(BaseModel):
    label: str
    method: str
    path: str


class ItemOut(BaseModel):
    kind: str = Field(description="approval, sla, draft, proposal, incident or ai_failed.")
    id: UUID
    ticket_id: UUID | None
    title: str
    why: str
    rank: int = Field(description="1 most urgent (money approvals) … 8 (other drafts).")
    actions: list[ButtonOut]


class SinceOut(BaseModel):
    handled: int
    solved_alone: int
    handed_over: int
    drafts_ready: int
    auto_actions: int
    undone: int


class BriefingOut(BaseModel):
    state: str = Field(
        description="ok, or why there is no AI sentence: not_connected, down, off, "
        "credits_exhausted, daily_cap, no_access ... The list is there either way."
    )
    built_at: datetime | None
    summary: str | None = Field(description="One sentence about the last 24 hours.")
    since: SinceOut = Field(description="The last 24 hours.")
    needs_you: list[ItemOut] = Field(description="Most urgent first; only what you can act on.")
    next_cursor: str | None


@router.get(
    "/briefing",
    response_model=BriefingOut,
    tags=["ai"],
    summary="Today: what needs you, and one sentence about the last day",
    description="The list comes from CeDesk data, so it loads while Cevanos is down. The "
    "sentence is written again at most every 10 minutes.",
)
async def get_briefing(
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    team_id: UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=20)] = None,
) -> BriefingOut:
    found = await briefing.today(sm, request.app.state.cevanos, caller, team_id=team_id,
                                 cursor=cursor)  # fmt: skip
    return BriefingOut(
        state=found.state, built_at=found.built_at, summary=found.summary,
        since=SinceOut(**found.since), next_cursor=found.next_cursor,
        needs_you=[ItemOut(kind=i.kind, id=i.id, ticket_id=i.ticket_id, title=i.title,
                           why=i.why, rank=i.rank,
                           actions=[ButtonOut(**b.__dict__) for b in i.actions])
                   for i in found.needs_you],
    )  # fmt: skip


class FromTextIn(BaseModel):
    text: str = Field(min_length=1, max_length=rules_from_text.TEXT_MAX)
    event: str | None = Field(
        default=None, description="created, customer_replied, sla_breached or snooze_ended."
    )
    include_resolved: bool = Field(
        default=False,
        description="The replay also tries tickets that are resolved now (off: it skips them).",
    )


class FromTextOut(BaseModel):
    rule: dict[str, Any] = Field(description="For the rule builder. Not saved.")
    explanation: str
    unsure: list[str]
    problems: list[str] = Field(description="Empty when the rule passes every check.")
    replay_id: UUID | None = Field(description="Last week's tickets, as GET /replays/{id}.")
    replay_note: str | None
    confidence: float


@router.post(
    "/rules/from-text",
    response_model=FromTextOut,
    tags=["automation"],
    summary="Describe a rule in plain words",
    description="Needs `settings`. Returns a draft rule for the builder and starts a replay on "
    "last week's tickets (when it passes the checks). Nothing is saved.",
)
async def rule_from_text(
    body: FromTextIn, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> FromTextOut:
    found = await rules_from_text.compose(sm, request.app.state.cevanos, caller, text=body.text,
                                          event=body.event,
                                          include_resolved=body.include_resolved)  # fmt: skip
    return FromTextOut(**found.__dict__)
