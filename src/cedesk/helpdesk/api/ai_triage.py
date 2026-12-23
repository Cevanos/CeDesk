"""AI Triage (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md, Phases 1 and 2): settings, intents,
a ticket's triage card, feedback and manual re-triage; Phase 2: escalation, spam, redaction,
accuracy and the bulk Undo. Rules in domain/ai_triage.py.

Without a Cevanos connection the settings and intents still read and save (they are the
workspace's own configuration); turning AI Triage on, and re-triage, need a working
connection. Predictions are customer data: they are shown to whoever may see the ticket
(Observe: Admins only, unless the Admin shows them to agents)."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import RowMapping

from cedesk.cevanos_client import Cevanos
from cedesk.helpdesk.api.ai_provider import own_keys
from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.service import ai_triage
from cedesk.helpdesk.service import ai_triage_signals as signals

router = APIRouter(tags=["ai triage"])


def _cevanos(request: Request) -> Cevanos | None:
    found: Cevanos | None = getattr(request.app.state, "cevanos", None)
    return found


_ERRORS: dict[int | str, dict[str, Any]] = {
    403: {"description": "The role can't do this"},
    404: {"description": "No such ticket, or another team's"},
}


# Settings


class TriageSettingsOut(BaseModel):
    settings: dict[str, Any] = Field(
        description="mode (off|observe|suggest|automatic), capabilities, thresholds, "
        "channels, send_history, store_summary, retention_days, debounce_seconds, "
        "max_runs_per_ticket_day, retriage_on_reply, rules_in_suggest, "
        "observe_visible_to_agents; Phase 2: retriage_on_reopen, escalation_notify, "
        "escalation_keywords {reason: [words]}, language_skills {code: skill}, "
        "auto_translate, learn_from_corrections; Phase 3: similar_index (off: ticket "
        "summaries go to Cevanos's similar-ticket index only when on), agent_suggestions (off)"
    )
    automatic_allowed: bool = Field(
        description="Whether this server lets a workspace choose Automatic (off until the "
        "AI Triage release checks are met)"
    )
    ai_state: str = Field(
        description="not_connected, key_unreadable, off, ok, ... (of Cevanos, or of the own AI "
        "key when `engine` is own_key; daily_cap there means the key's daily limit)"
    )
    engine: Literal["cevanos", "own_key"] = Field(
        description="What runs AI Triage: Cevanos when connected, else the workspace's own AI "
        "key when one is saved (Settings, AI, Triage, AI provider)."
    )
    updated_at: datetime | None


def _settings_out(view: ai_triage.SettingsView) -> TriageSettingsOut:
    return TriageSettingsOut(settings=view.settings, automatic_allowed=view.automatic_allowed,
                             ai_state=view.state, engine=view.engine,
                             updated_at=view.updated_at)  # fmt: skip


@router.get("/ai/triage/settings", response_model=TriageSettingsOut, responses=_ERRORS)
async def get_settings(
    request: Request, sm: SessionmakerDep, caller: CallerDep
) -> TriageSettingsOut:
    """Needs the AI right (`manage_ai`)."""
    return _settings_out(
        await ai_triage.get_settings_view(sm, _cevanos(request), caller, own_keys(request))
    )


@router.put(
    "/ai/triage/settings",
    response_model=TriageSettingsOut,
    responses=_ERRORS
    | {
        409: {"description": "Turning it on needs a working Cevanos connection"},
        422: {"description": "A value out of range, or Automatic on a server without it"},
    },
)
async def put_settings(
    body: dict[str, Any], request: Request, sm: SessionmakerDep, caller: CallerDep
) -> TriageSettingsOut:
    """Only the keys given change. Audited."""
    view = await ai_triage.save_settings(sm, _cevanos(request), caller, body, own_keys(request))
    return _settings_out(view)


@router.get("/ai/triage/stats", responses=_ERRORS)
async def get_stats(
    sm: SessionmakerDep, caller: CallerDep, days: Annotated[int, Query(ge=1, le=90)] = 7
) -> dict[str, Any]:
    """Measured numbers: runs by status, Cevanos latency p50/p95, credits, and the time
    from a ticket's creation to its first stored triage. `null` when there is no data."""
    found = await ai_triage.stats(sm, caller, days)
    return {k: (float(v) if v is not None and not isinstance(v, int) else v)
            for k, v in found.items()}  # fmt: skip


# Intents


class IntentOut(BaseModel):
    id: UUID
    key: str
    label: str
    description: str
    category: str | None
    team_id: UUID | None
    active: bool
    position: int
    required_info: list[str] = Field(default=[], description="C17: items the intent needs")
    created_at: datetime
    updated_at: datetime


class IntentsOut(BaseModel):
    items: list[IntentOut]


class IntentIn(Body):
    key: str = Field(pattern=r"^[a-z0-9_]{2,40}$")
    label: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=300)
    category: str | None = Field(default=None, max_length=80)
    active: bool = True
    position: int = Field(default=0, ge=0, le=10_000)
    required_info: list[str] = Field(default=[], max_length=10)


class IntentPatch(Body):
    key: str | None = Field(default=None, pattern=r"^[a-z0-9_]{2,40}$")
    label: str | None = Field(default=None, min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    category: str | None = Field(default=None, max_length=80)
    active: bool | None = None
    position: int | None = Field(default=None, ge=0, le=10_000)
    required_info: list[str] | None = Field(default=None, max_length=10)


def _intent(row: RowMapping) -> IntentOut:
    return IntentOut.model_validate(dict(row))


@router.get("/triage/intents", response_model=IntentsOut, responses=_ERRORS)
async def list_intents(sm: SessionmakerDep, caller: CallerDep) -> IntentsOut:
    return IntentsOut(items=[_intent(r) for r in await ai_triage.intents(sm, caller)])


_TAKEN: dict[int | str, dict[str, Any]] = {
    409: {"description": "Key taken, or 100 intents already"}
}


@router.post(
    "/triage/intents",
    response_model=IntentOut,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS | _TAKEN,
)
async def create_intent(body: IntentIn, sm: SessionmakerDep, caller: CallerDep) -> IntentOut:
    return _intent(await ai_triage.create_intent(sm, caller, body.model_dump()))


@router.patch("/triage/intents/{intent_id}", response_model=IntentOut, responses=_ERRORS)
async def change_intent(
    intent_id: UUID, body: IntentPatch, sm: SessionmakerDep, caller: CallerDep
) -> IntentOut:
    values = body.model_dump(exclude_unset=True)
    return _intent(await ai_triage.change_intent(sm, caller, intent_id, values))


@router.delete("/triage/intents/{intent_id}", responses=_ERRORS)
async def delete_intent(intent_id: UUID, sm: SessionmakerDep, caller: CallerDep) -> dict[str, Any]:
    """A used intent is made inactive instead (`deleted: false`)."""
    return {"deleted": await ai_triage.delete_intent(sm, caller, intent_id)}


# A ticket's triage


def _jsonable(row: RowMapping | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out: dict[str, Any] = {}
    for k, v in dict(row).items():
        if isinstance(v, UUID):
            out[k] = str(v)
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        elif hasattr(v, "as_tuple"):  # Decimal
            out[k] = float(v)
        else:
            out[k] = v
    return out


class TicketTriageOut(BaseModel):
    state: str = Field(description="none | pending | done | failed | held")
    mode: str = Field(description="off | observe | suggest | automatic (as it applies now)")
    visible: bool = Field(description="False: Observe, and this person may not see it")
    feature: str = Field(description="The AI gate for this person: available, locked, ...")
    latest: dict[str, Any] | None
    runs: list[dict[str, Any]]
    proposals: list[dict[str, Any]]
    feedback: list[dict[str, Any]]
    set_by: dict[str, Any]
    assist: dict[str, Any] = Field(
        default_factory=dict,
        description="Phase 3, checked when read: next_action (shown at its threshold; its "
        "macro must still exist), macros [{macro_id, name, source: history|ai|both, uses, "
        "confidence}], articles [{article_id, title, slug, confidence}] (published only), "
        "ai_resolvable {value, blockers, confidence, eligible}",
    )


@router.get("/tickets/{ticket_id}/triage", response_model=TicketTriageOut, responses=_ERRORS)
async def get_ticket_triage(
    ticket_id: UUID, request: Request, sm: SessionmakerDep, caller: CallerDep
) -> TicketTriageOut:
    found = await ai_triage.ticket_triage(
        sm, _cevanos(request), caller, ticket_id, own_keys(request)
    )
    return TicketTriageOut(
        state=found.state, mode=found.mode, visible=found.visible, feature=found.feature,
        latest=_jsonable(found.latest),
        runs=[r for r in (_jsonable(x) for x in found.runs) if r is not None],
        proposals=[r for r in (_jsonable(x) for x in found.proposals) if r is not None],
        feedback=[r for r in (_jsonable(x) for x in found.feedback) if r is not None],
        set_by=dict(found.set_by),
        assist=dict(found.assist),
    )  # fmt: skip


class RetriageOut(BaseModel):
    job_id: UUID | None


@router.post(
    "/tickets/{ticket_id}/triage",
    response_model=RetriageOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ERRORS
    | {
        409: {"description": "Not connected, AI off, AI Triage off, or a run already waits"},
        429: {"description": "One manual re-triage a minute per ticket"},
    },
)
async def retriage(
    ticket_id: UUID, request: Request, response: Response, sm: SessionmakerDep, caller: CallerDep
) -> RetriageOut:
    """Queues a new run now; the card updates when it lands (live update)."""
    return RetriageOut(
        job_id=await ai_triage.retriage(sm, _cevanos(request), caller, ticket_id, own_keys(request))
    )


class FeedbackIn(Body):
    field: str = Field(description=", ".join(ai_triage.FEEDBACK_FIELDS))
    verdict: str = Field(description="accept | reject | correct")
    value: Any = Field(default=None, description="The right value, for `correct`")
    note: str | None = Field(default=None, max_length=300)
    action_id: UUID | None = Field(
        default=None, description="The AI proposal (action log) this decides, when there is one"
    )


@router.post("/tickets/{ticket_id}/triage/feedback", responses=_ERRORS)
async def triage_feedback(
    ticket_id: UUID, body: FeedbackIn, sm: SessionmakerDep, caller: CallerDep
) -> dict[str, Any]:
    """Accept, reject or correct one prediction. Changing the ticket needs the same rights
    as editing it; the value is then the person's, and AI won't change it again."""
    return await ai_triage.feedback(
        sm, caller, ticket_id, field_name=body.field, verdict=body.verdict, value=body.value,
        note=body.note, action_id=body.action_id,
    )  # fmt: skip


# Phase 2


_ESCALATION_ERRORS: dict[int | str, dict[str, Any]] = _ERRORS | {
    409: {"description": "Not escalated"}
}


@router.post(
    "/tickets/{ticket_id}/escalation/clear",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ESCALATION_ERRORS,
)
async def clear_escalation(ticket_id: UUID, sm: SessionmakerDep, caller: CallerDep) -> None:
    """A Supervisor, an Admin, or someone who may assign others. AI does not raise the
    cleared reasons again on this ticket. Works without Cevanos (it is a person's act)."""
    await signals.clear_escalation(sm, caller, ticket_id)


_SPAM_ERRORS: dict[int | str, dict[str, Any]] = _ERRORS | {
    409: {"description": "Already marked, or not marked"}
}


@router.post(
    "/tickets/{ticket_id}/spam", status_code=status.HTTP_204_NO_CONTENT, responses=_SPAM_ERRORS
)
async def mark_spam(ticket_id: UUID, sm: SessionmakerDep, caller: CallerDep) -> None:
    """Resolved silently (no CSAT, no email, no rules), hidden from the usual lists, never
    deleted. "Not spam" puts it back exactly."""
    await signals.mark_spam(sm, caller, ticket_id)


@router.delete(
    "/tickets/{ticket_id}/spam", status_code=status.HTTP_204_NO_CONTENT, responses=_SPAM_ERRORS
)
async def not_spam(ticket_id: UUID, sm: SessionmakerDep, caller: CallerDep) -> None:
    """Status, team and assignee as before; AI never suggests spam for it again."""
    await signals.not_spam(sm, caller, ticket_id)


class RedactIn(Body):
    kind: str = Field(description="password | government_id | bank_account | health | other")
    text: str | None = Field(
        default=None,
        max_length=500,
        description="The exact words to remove. Without it, CeDesk's own matches of `kind`.",
    )


@router.post(
    "/messages/{message_id}/redact",
    responses=_ERRORS | {409: {"description": "Nothing of that kind found"}},
)
async def redact_message(
    message_id: UUID, body: RedactIn, sm: SessionmakerDep, caller: CallerDep
) -> dict[str, Any]:
    """C24: on request only, never automatic. The removed value is not logged anywhere."""
    places = await signals.redact_message(sm, caller, message_id, kind=body.kind, exact=body.text)
    return {"replaced": places}


@router.get("/ai/triage/accuracy", responses=_ERRORS)
async def get_accuracy(
    sm: SessionmakerDep, caller: CallerDep, days: Annotated[int, Query(ge=1, le=180)] = 30
) -> dict[str, Any]:
    """C25: per field, AI values people accepted, rejected, corrected or changed soon after."""
    return await signals.accuracy(sm, caller, days)


class UndoBulkIn(Body):
    since: datetime
    until: datetime
    kinds: list[str] = Field(default=[], description="Action kinds; empty: all")
    team_id: UUID | None = None
    confirm: bool = Field(default=False, description="False: only the preview")


@router.post(
    "/ai/triage/undo-bulk",
    responses=_ERRORS | {422: {"description": "A window longer than 7 days"}},
)
async def undo_bulk(body: UndoBulkIn, sm: SessionmakerDep, caller: CallerDep) -> dict[str, Any]:
    """BE-21: preview first, then `confirm: true`. Each item uses the action log's own
    Undo; an item a person changed since is skipped with the reason."""
    found = await signals.undo_bulk(
        sm, caller, since=body.since, until=body.until, kinds=body.kinds,
        team_id=body.team_id, confirm=body.confirm,
    )  # fmt: skip
    return {"found": found.found, "undone": found.undone, "skipped": found.skipped,
            "confirmed": found.confirmed}  # fmt: skip
