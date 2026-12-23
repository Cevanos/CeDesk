"""The AI action log and Undo (AI-native plan Feature A). Never locked: these work with
Cevanos disconnected, switched off or down."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.domain.ai_drafts import band
from cedesk.helpdesk.service import ai_autonomy, ai_drafts, ai_log

router = APIRouter(tags=["ai"])

_NEVER_LOCKED = "Never locked: works without Cevanos, and while AI is off or paused."
KINDS = (
    "reply, note, tag, priority, type, fields, route, assign, pending, close, merge, refund, "
    "or an AI call (summary, draft...)."
)
STATES = (
    "requested, blocked, suggested, awaiting_approval, approved, rejected, expired, "
    "executing, done, failed, undone or discarded."
)
CHANGED = (
    "`changed_since` (someone changed it since: `details` shows the value now) or `not_reversible`"
)


class AiActionOut(BaseModel):
    id: UUID
    feature: str
    kind: str = Field(description=KINDS)
    state: str = Field(description=STATES)
    ticket_id: UUID | None
    ticket_number: int | None = Field(description="None when the ticket is archived or gone.")
    member_id: UUID | None = Field(description="Who asked (None: the AI by itself).")
    member_name: str | None
    autonomy: str | None
    reason: str | None
    confidence: Decimal | None
    sources: list[Any]
    proposed: dict[str, Any] | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    reversible: bool = Field(description="False: a sent reply, a merge or a refund.")
    decided_by: UUID | None
    decided_by_name: str | None
    decided_at: datetime | None
    verified_at: datetime | None = Field(description="CeDesk read the ticket back and saw it.")
    undone_by: UUID | None
    undone_by_name: str | None
    undone_at: datetime | None
    credits: Decimal | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class AiActionPageOut(BaseModel):
    actions: list[AiActionOut]
    next_cursor: str | None = Field(description="Send as `cursor` for older actions.")


@router.get(
    "/ai/actions",
    response_model=AiActionPageOut,
    summary="What the AI did or suggested, newest first",
    description="With `ticket_id`: that ticket's, for anyone who may see the ticket. Without: "
    "the workspace's, for `reports` or `manage_ai`. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't see the AI history"}},
)
async def list_actions(
    caller: CallerDep,
    sm: SessionmakerDep,
    ticket_id: UUID | None = None,
    feature: Annotated[str | None, Query(max_length=40)] = None,
    state: Annotated[str | None, Query(max_length=40)] = None,
    start: Annotated[datetime | None, Query(alias="from")] = None,
    end: Annotated[datetime | None, Query(alias="to")] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AiActionPageOut:
    found = await ai_log.page(
        sm, caller, ticket_id=ticket_id, feature=feature, state=state, start=start, end=end,
        cursor=cursor, limit=limit,
    )  # fmt: skip
    return AiActionPageOut(
        actions=[AiActionOut.model_validate(dict(r)) for r in found.entries],
        next_cursor=found.next_cursor,
    )


@router.get(
    "/ai/actions/export.csv",
    response_class=Response,
    summary="The AI history as a CSV file",
    description="At most 10,000 actions, newest first. Needs `reports` or `manage_ai`. "
    + _NEVER_LOCKED,
    responses={200: {"content": {"text/csv": {}}}, 403: {"description": "Not allowed"}},
)
async def export_actions(
    caller: CallerDep,
    sm: SessionmakerDep,
    start: Annotated[datetime | None, Query(alias="from")] = None,
    end: Annotated[datetime | None, Query(alias="to")] = None,
) -> Response:
    body = await ai_log.export_csv(sm, caller, start=start, end=end)
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="cedesk-ai-actions.csv"'},
    )


@router.get(
    "/ai/actions/{action_id}",
    response_model=AiActionOut,
    summary="One AI action",
    description=_NEVER_LOCKED,
    responses={404: {"description": "No such action, or its ticket is hidden from you"}},
)
async def get_action(action_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> AiActionOut:
    return AiActionOut.model_validate(dict(await ai_log.entry(sm, caller, action_id)))


@router.post(
    "/ai/actions/{action_id}/undo",
    response_model=AiActionOut,
    summary="Undo an AI action",
    description="Puts back the values the AI changed, as you (your rights apply) and without "
    "Cevanos. An AI note is marked withdrawn. Sent replies, merges and refunds can't be "
    "undone. Audited. " + _NEVER_LOCKED,
    responses={
        409: {"description": CHANGED},
        410: {"description": "`window_passed`: older than the undo window (7 days)"},
    },
)
async def undo_action(action_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> AiActionOut:
    return AiActionOut.model_validate(dict(await ai_log.undo(sm, caller, action_id)))


# Suggestions and proposals (Feature 4): a person decides


class ApproveIn(BaseModel):
    text: str | None = Field(
        default=None, max_length=16_000,
        description="A reply or note as you want it sent; leave out to send it as the AI "
        "wrote it (then it carries the AI label).",
    )  # fmt: skip


class RejectIn(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


@router.post(
    "/ai/actions/{action_id}/approve",
    response_model=AiActionOut,
    summary="Carry out an AI suggestion or proposal, as you",
    description="For `suggested` and `awaiting_approval` actions. Runs with your rights; the "
    "autonomy level is read again first (Off since: 409). " + _NEVER_LOCKED,
    responses={409: {"description": "Decided already, expired, or switched Off since"}},
)
async def approve_action(
    action_id: UUID, body: ApproveIn, caller: CallerDep, sm: SessionmakerDep
) -> AiActionOut:
    found = await ai_autonomy.approve(sm, caller, action_id, text=body.text)
    return AiActionOut.model_validate(dict(found))


@router.post(
    "/ai/actions/{action_id}/reject",
    response_model=AiActionOut,
    summary="Turn down an AI suggestion or proposal",
    description="Counts in the track record and `GET /ai/outcomes`. " + _NEVER_LOCKED,
    responses={409: {"description": "Decided already, or expired"}},
)
async def reject_action(
    action_id: UUID, body: RejectIn, caller: CallerDep, sm: SessionmakerDep
) -> AiActionOut:
    found = await ai_autonomy.reject(sm, caller, action_id, reason=body.reason)
    return AiActionOut.model_validate(dict(found))


# The autonomy page


class TrackRecordOut(BaseModel):
    proposed: int = Field(description="In the last 90 days.")
    unchanged_pct: float | None
    edited_pct: float | None
    rejected_pct: float | None
    expired_pct: float | None
    undone_pct: float | None


class AutonomyKindOut(BaseModel):
    kind: str
    level: str = Field(description="off, suggest, ask_first or automatic, as saved.")
    effective_level: str = Field(description="What applies now: off without Cevanos or while "
                                 "AI is switched off.")  # fmt: skip
    max_level: str = Field(description="refund and merge: ask_first.")
    limits: dict[str, Any]
    locked: bool = Field(description="No Cevanos connection: only lowering works.")
    updated_at: datetime | None
    etag: str = Field(description="Send as If-Match with PUT.")
    track_record: TrackRecordOut


class AutonomyOut(BaseModel):
    kinds: list[AutonomyKindOut]


class AutonomyIn(BaseModel):
    level: str = Field(description="off, suggest, ask_first or automatic.")
    limits: dict[str, Any] = Field(
        default_factory=dict,
        description="min_confidence (0-1, default 0.8), max_amount + currency, never_vip, "
        "never_negative, never_first_contact, max_reopens, teams (ids), hours ([from, to] UTC), "
        "never_escalated, only_ai_resolvable (replies: Automatic only on tickets AI Triage "
        "found AI can resolve; it only ever lowers a level).",
    )


def _kind_out(view: ai_autonomy.KindView) -> AutonomyKindOut:
    return AutonomyKindOut.model_validate(view.__dict__)


@router.get(
    "/ai/autonomy",
    response_model=AutonomyOut,
    summary="How far the AI may go, per kind of action",
    description="Needs `reports` or `manage_ai`. " + _NEVER_LOCKED,
    responses={403: {"description": "The role can't see AI settings"}},
)
async def get_autonomy(request: Request, caller: CallerDep, sm: SessionmakerDep) -> AutonomyOut:
    views = await ai_autonomy.kinds(sm, request.app.state.cevanos, caller)
    return AutonomyOut(kinds=[_kind_out(v) for v in views])


@router.put(
    "/ai/autonomy/{kind}",
    response_model=AutonomyKindOut,
    summary="Set one kind's level and limits",
    description="Raising, or changing limits, needs `manage_ai` and a Cevanos connection (409 "
    "`cevanos_not_connected`); lowering needs `manage_ai` or Supervisor and always works. "
    "Audited (`autonomy_changed`).",
    responses={
        403: {"description": "Not allowed for your role"},
        409: {"description": "Changed since (If-Match), or no Cevanos connection"},
        422: {"description": "Above the kind's highest level, or a bad limit"},
    },
)
async def put_autonomy(
    kind: str,
    body: AutonomyIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    if_match: Annotated[str | None, Header()] = None,
) -> AutonomyKindOut:
    view = await ai_autonomy.set_level(
        sm, request.app.state.cevanos, caller, kind, level=body.level, limits=body.limits,
        if_match=if_match,
    )  # fmt: skip
    return _kind_out(view)


class OutcomeOut(BaseModel):
    group: str
    proposed: int
    used: int = Field(description="Sent or carried out as the AI wrote it.")
    edited: int
    rejected: int
    expired: int
    undone: int
    open: int = Field(description="Not decided yet.")


class OutcomesOut(BaseModel):
    group_by: str
    groups: list[OutcomeOut]


@router.get(
    "/ai/outcomes",
    response_model=OutcomesOut,
    summary="What became of the AI's drafts and proposals",
    description="Default: the last 30 days. Needs `reports` or `manage_ai`. " + _NEVER_LOCKED,
)
async def get_outcomes(
    caller: CallerDep,
    sm: SessionmakerDep,
    start: Annotated[datetime | None, Query(alias="from")] = None,
    end: Annotated[datetime | None, Query(alias="to")] = None,
    group_by: Annotated[str, Query(pattern="^(kind|team)$")] = "kind",
) -> OutcomesOut:
    rows = await ai_autonomy.outcomes(sm, caller, start=start, end=end, group_by=group_by)
    return OutcomesOut(group_by=group_by, groups=[OutcomeOut(**r) for r in rows])


# Replies drafted in advance (Feature 2)


class AiDraftOut(BaseModel):
    id: UUID
    body: str
    confidence: Decimal
    confidence_band: str = Field(description="high (0.8 and up), medium (0.6 to 0.8), low.")
    sources: list[str] = Field(description="Ids of CeDesk articles it used.")
    state: str
    for_message_id: UUID | None
    ai_action_id: UUID | None
    examples_used: int
    created_at: datetime


class AiDraftOfTicketOut(BaseModel):
    draft: AiDraftOut | None
    state: str = Field(
        description="ready, none (no draft yet), or why none can come: locked (no Cevanos), "
        "off, paused, no_access, not_built."
    )


class RefreshOut(BaseModel):
    job_id: UUID | None = Field(description="None: a draft is already on its way.")


class RejectDraftIn(BaseModel):
    reason: str = Field(description="wrong_facts, tone, not_needed or other.")
    note: str | None = Field(default=None, max_length=300)


def _draft_out(row: Any) -> AiDraftOut:
    extra = {"confidence_band": band(float(row["confidence"])),
             "sources": [str(x) for x in row["sources"]]}  # fmt: skip
    return AiDraftOut.model_validate(dict(row) | extra)


@router.get(
    "/tickets/{ticket_id}/ai-draft",
    response_model=AiDraftOfTicketOut,
    tags=["tickets"],
    summary="The reply the AI drafted for this ticket",
    description="Written about a minute after the customer's message, for tickets that wait "
    "on you. Reading it never needs Cevanos.",
)
async def get_ai_draft(
    ticket_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> AiDraftOfTicketOut:
    found = await ai_drafts.current(sm, request.app.state.cevanos, caller, ticket_id)
    draft = _draft_out(found.draft) if found.draft is not None else None
    return AiDraftOfTicketOut(draft=draft, state=found.state)


@router.post(
    "/tickets/{ticket_id}/ai-draft/refresh",
    response_model=RefreshOut,
    status_code=202,
    tags=["tickets"],
    summary="Write a new AI draft now",
    description="Needs `reply`. The AI gate applies (409 locked or off, 503 paused, 402, 429).",
)
async def refresh_ai_draft(
    ticket_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> RefreshOut:
    job = await ai_drafts.refresh(sm, request.app.state.cevanos, caller, ticket_id)
    return RefreshOut(job_id=job)


@router.post(
    "/tickets/{ticket_id}/ai-draft/{draft_id}/reject",
    response_model=AiDraftOut,
    tags=["tickets"],
    summary="Turn down the AI draft, saying why",
    description="Counts in `GET /ai/outcomes`. " + _NEVER_LOCKED,
    responses={409: {"description": "Used, rejected or replaced already"}},
)
async def reject_ai_draft(
    ticket_id: UUID, draft_id: UUID, body: RejectDraftIn, caller: CallerDep, sm: SessionmakerDep
) -> AiDraftOut:
    row = await ai_drafts.reject(sm, caller, ticket_id, draft_id, reason=body.reason,
                                 note=body.note)  # fmt: skip
    return _draft_out(row)
