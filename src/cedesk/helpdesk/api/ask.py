"""The "ask or tell" box (AI-native plan Feature 6)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep, SettingsDep
from cedesk.helpdesk.domain import ask as rules
from cedesk.helpdesk.service import ask

router = APIRouter(tags=["ai"])


class AskIn(BaseModel):
    text: str = Field(description=f"1-{rules.TEXT_MAX} characters.")


class AskTicketOut(BaseModel):
    id: UUID
    number: int
    subject: str
    status: str
    priority: str
    team_id: UUID | None
    assignee_id: UUID | None
    created_at: datetime


class AskOut(BaseModel):
    id: UUID
    type: str = Field(description="search, question, change, unclear or refused.")
    message: str | None = Field(
        description="question: the answer; unclear or refused: why nothing was done."
    )
    filter: dict[str, Any] | None = Field(description="search and change: the ticket filter.")
    list_filter: dict[str, Any] | None = Field(
        description="search: the same filter as GET /tickets parameters, when the list has it."
    )
    count: int | None = Field(description="search and change: how many tickets match.")
    tickets: list[AskTicketOut] = Field(description="The newest 50 of them.")
    report: dict[str, Any] | None = Field(
        description="question: the report definition and its numbers (total, groups)."
    )
    phrased_by_ai: bool = Field(
        description="question: False when CeDesk's own sentence is shown (the AI's used a "
        "number CeDesk didn't work out, or phrasing failed)."
    )
    change: dict[str, Any] | None = Field(description="change: `{kind, <key>: <value>}`.")
    proposal_id: UUID | None = Field(
        description="change: confirm with POST /ask/{proposal_id}/confirm (None: no tickets)."
    )
    reversible: bool = Field(description="change: every changed ticket can be undone.")


class FailedOut(BaseModel):
    ticket_id: UUID
    code: str
    message: str


class ConfirmedOut(BaseModel):
    done: int = Field(description="Tickets changed; each has an action with Undo.")
    unchanged: int = Field(description="Tickets that already had the value.")
    failed: list[FailedOut]
    action_ids: list[UUID]


@router.post(
    "/ask",
    response_model=AskOut,
    summary="Ask a question or say what to change, in plain words",
    description="Locked without Cevanos (409 `cevanos_not_connected`); the AI gate applies "
    "(409 off, 503 paused, 402, 429). 30 a minute per person (429). Cevanos only turns the "
    "sentence into an intent: it gets the team and member names, never ticket or customer "
    "data. CeDesk runs the intent with your own rights and team scope: a search; a report "
    "question (needs `reports`); or a change (needs `bulk_edit` and that change's right; "
    "at most 200 tickets, else 422), which waits for Confirm.",
    responses={
        403: {"description": "Your role can't do what the sentence asks"},
        422: {"description": "Empty or too long, or more than 200 tickets to change"},
        429: {"description": "More than 30 a minute"},
    },
)
async def post_ask(
    body: AskIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    settings: SettingsDep,
) -> AskOut:
    found = await ask.ask(
        sm, request.app.state.cevanos, caller, text=body.text,
        report_timeout_ms=settings.report_timeout_seconds * 1000,
        slots=request.app.state.report_slots,
    )  # fmt: skip
    return AskOut(
        id=found.id, type=found.type, message=found.message, filter=found.filter,
        list_filter=found.list_filter, count=found.count,
        tickets=[AskTicketOut.model_validate(dict(t)) for t in found.tickets],
        report=found.report, phrased_by_ai=found.phrased_by_ai, change=found.change,
        proposal_id=found.proposal_id, reversible=found.reversible,
    )  # fmt: skip


@router.post(
    "/ask/{proposal_id}/confirm",
    response_model=ConfirmedOut,
    summary="Carry out a change the box proposed",
    description="Never locked (no AI call). Only the person who asked, within 30 minutes "
    "(410 after), once (409). Each ticket is changed as you, through the ticket's own rules; "
    "each changed one gets an entry in the AI action log (feature `ask`) with Undo. "
    "Tickets that fail are listed with the reason.",
    responses={
        404: {"description": "No such proposal of yours"},
        409: {"description": "Confirmed already"},
        410: {"description": "Older than 30 minutes"},
    },
)
async def confirm_ask(proposal_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> ConfirmedOut:
    found = await ask.confirm(sm, caller, proposal_id)
    return ConfirmedOut(
        done=found.done, unchanged=found.unchanged,
        failed=[FailedOut.model_validate(f) for f in found.failed], action_ids=found.action_ids,
    )  # fmt: skip
