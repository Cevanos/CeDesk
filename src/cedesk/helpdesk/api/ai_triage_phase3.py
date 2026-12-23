"""AI Triage, Phase 3 routes (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C26-C33).

Everything here suggests; nothing changes a ticket. Locked without Cevanos like the rest
of AI Triage (the agent and macro suggestions that need no AI call show nothing while
AI Triage is off). Rights: reading a ticket for its suggestions, assigning others for
agent suggestions, the rules right for suggested rules, the AI right for backfills.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, Field

from cedesk.cevanos_client import Cevanos
from cedesk.helpdesk.api.ai_provider import own_keys
from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.service import (
    agent_recommend,
    ai_triage_assist,
    rule_suggestions,
    similar_tickets,
    triage_backfill,
)

router = APIRouter(tags=["ai triage"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    403: {"description": "The role can't do this"},
    404: {"description": "No such ticket, or another team's"},
}


def _cevanos(request: Request) -> Cevanos | None:
    found: Cevanos | None = getattr(request.app.state, "cevanos", None)
    return found


# On a ticket


class SimilarOut(BaseModel):
    source: str = Field(description="index (Cevanos's similar-ticket index), fallback (same "
                        "AI intent and a shared entity, last 30 days, no AI) or none")  # fmt: skip
    tickets: list[dict[str, Any]] = Field(
        description="ticket_id, number, subject, status, resolved_at, score (index only, "
        "0.7 or more); only tickets that still exist and that you may see"
    )


@router.get("/tickets/{ticket_id}/similar", response_model=SimilarOut, responses=_ERRORS)
async def get_similar(
    ticket_id: UUID, request: Request, sm: SessionmakerDep, caller: CallerDep
) -> SimilarOut:
    """C26. The index is used only when an Admin turned `similar_index` on."""
    found = await similar_tickets.similar(sm, _cevanos(request), caller, ticket_id)
    return SimilarOut(**found)


class AgentSuggestionsOut(BaseModel):
    enabled: bool = Field(description="False: the setting `agent_suggestions` is off, AI "
                          "Triage is off, or Cevanos is not connected")  # fmt: skip
    recommended: list[dict[str, Any]] = Field(
        description="Up to 3, best first: member_id, name, score (0-1), reasons. Never "
        "someone deactivated, a light agent, on leave or outside the ticket's team"
    )


@router.get(
    "/tickets/{ticket_id}/agent-suggestions",
    response_model=AgentSuggestionsOut,
    responses=_ERRORS,
)
async def get_agent_suggestions(
    ticket_id: UUID, request: Request, sm: SessionmakerDep, caller: CallerDep
) -> AgentSuggestionsOut:
    """C27 (the right to assign others). Worked out by CeDesk; no AI ranks people and
    nothing about agents is sent to Cevanos. Suggest-only."""
    found = await agent_recommend.suggestions(sm, _cevanos(request), caller, ticket_id)
    return AgentSuggestionsOut(**found)


class MacroSuggestionsOut(BaseModel):
    macros: list[dict[str, Any]] = Field(
        description="Up to 3: macro_id, name, source (history: what people ran for this "
        "intent in 90 days | ai | both), uses, confidence"
    )


@router.get(
    "/tickets/{ticket_id}/macro-suggestions",
    response_model=MacroSuggestionsOut,
    responses=_ERRORS,
)
async def get_macro_suggestions(
    ticket_id: UUID, sm: SessionmakerDep, caller: CallerDep
) -> MacroSuggestionsOut:
    """C30. Running one is the usual POST /tickets/{id}/macros/{macro_id}."""
    return MacroSuggestionsOut(
        macros=await ai_triage_assist.macro_suggestions(sm, caller, ticket_id)
    )


# Suggested rules (C32)


@router.get("/rules/suggestions", responses=_ERRORS)
async def get_rule_suggestions(sm: SessionmakerDep, caller: CallerDep) -> list[dict[str, Any]]:
    """Mined weekly from what people set after AI Triage (no AI). Each has `rule`, ready
    for POST /rules/replay to see what it would have done."""
    return await rule_suggestions.suggestions(sm, caller)


class AcceptIn(BaseModel):
    enabled: bool = Field(False, description="Turn the new rule on now (off by default)")


@router.post(
    "/rules/suggestions/{suggestion_id}/accept",
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS | {409: {"description": "Already accepted or dismissed"}},
)
async def accept_rule_suggestion(
    suggestion_id: UUID, sm: SessionmakerDep, caller: CallerDep, body: AcceptIn | None = None
) -> dict[str, Any]:
    """Creates the rule (audited). Returns {rule_id, name, enabled}."""
    return await rule_suggestions.accept(
        sm, caller, suggestion_id, enabled=body.enabled if body else False
    )


@router.post(
    "/rules/suggestions/{suggestion_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ERRORS | {409: {"description": "Already accepted or dismissed"}},
)
async def dismiss_rule_suggestion(
    suggestion_id: UUID, sm: SessionmakerDep, caller: CallerDep
) -> Response:
    """Never offered again."""
    await rule_suggestions.dismiss(sm, caller, suggestion_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Backfill (C33)


class BackfillIn(BaseModel):
    start: str = Field(description="ISO date-time with a time zone: tickets created from")
    end: str = Field(description="ISO date-time with a time zone: up to (not included)")
    include_imported: bool = False
    confirm: bool = Field(False, description="POST /ai/triage/backfill only: true, after "
                          "the estimate")  # fmt: skip


@router.post("/ai/triage/backfill/estimate", responses=_ERRORS)
async def estimate_backfill(
    body: BackfillIn, request: Request, sm: SessionmakerDep, caller: CallerDep
) -> dict[str, Any]:
    """Nothing is queued: {tickets, engine (cevanos | own_key), credits (Cevanos; an
    estimate, null without live runs yet), per_ticket, tokens and tokens_per_ticket (own
    key; null until the key has made calls), days (own key: days its daily limit needs),
    basis_runs, hours, is_estimate, too_many}."""
    return await triage_backfill.estimate(
        sm, _cevanos(request), caller, body.model_dump(), own_keys(request)
    )


@router.post(
    "/ai/triage/backfill",
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS | {409: {"description": "One is running, or AI Triage is off"}},
)
async def start_backfill(
    body: BackfillIn, request: Request, sm: SessionmakerDep, caller: CallerDep
) -> dict[str, Any]:
    """Observe-only runs for old tickets, a fifth of the AI capacity an hour at most and
    only when no live triage waits. Audited."""
    return await triage_backfill.start(
        sm, _cevanos(request), caller, body.model_dump(), own_keys(request)
    )


@router.get("/ai/triage/backfill", responses=_ERRORS)
async def list_backfills(sm: SessionmakerDep, caller: CallerDep) -> list[dict[str, Any]]:
    """The last 20, newest first, with how far each got (queued, runs, stored)."""
    return await triage_backfill.backfills(sm, caller)


@router.delete(
    "/ai/triage/backfill/{backfill_id}",
    responses=_ERRORS | {409: {"description": "Not running"}},
)
async def stop_backfill(
    backfill_id: UUID, sm: SessionmakerDep, caller: CallerDep
) -> dict[str, Any]:
    """Stops it; what is still queued is cancelled. It can be resumed."""
    return await triage_backfill.stop(sm, caller, backfill_id)


@router.post(
    "/ai/triage/backfill/{backfill_id}/resume",
    responses=_ERRORS | {409: {"description": "Not stopped, or another one runs"}},
)
async def resume_backfill(
    backfill_id: UUID, request: Request, sm: SessionmakerDep, caller: CallerDep
) -> dict[str, Any]:
    return await triage_backfill.resume(
        sm, _cevanos(request), caller, backfill_id, own_keys(request)
    )
