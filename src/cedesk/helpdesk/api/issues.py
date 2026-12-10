"""One customer, one issue (differentiator plan #1): possible duplicates, "not a
duplicate", and the issue view over linked tickets. Undoing a merge is in
api/ticket_tools.py, next to the merge."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.domain.paging import DEFAULT_LIMIT, MAX_LIMIT
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import issues
from cedesk.helpdesk.service.issues import Issue

router = APIRouter(tags=["issues"])


class DuplicateOut(BaseModel):
    id: UUID
    label: str
    subject: str
    status: str
    channel: str
    created_at: datetime
    assignee_name: str | None
    team_name: str | None
    score: int = Field(
        description="3 or more. Same order +3, same problem (AI, across languages) +3, "
        "same topic +2, similar subject +2, another channel +1."
    )
    reasons: list[str] = Field(description='Why it is suggested, e.g. "same order #8392".')
    by_ai: bool = Field(default=False, description="Cevanos said it is the same problem.")
    confidence: float | None = Field(default=None, description="Cevanos's, 0.75-1, when by_ai.")
    languages: list[str | None] | None = Field(
        default=None, description="The two tickets' languages, as Cevanos found them."
    )


class DuplicatesOut(BaseModel):
    window_days: int = Field(description="How far back the customer's tickets were read.")
    suggestions: list[DuplicateOut] = Field(description="At most 5, best first.")
    ai_state: str = Field(
        default="locked",
        description='The cross-language check for you: available, locked ("Also check '
        'other languages (AI)" with a lock), off, paused, no_access.',
    )
    ai_reason: str | None = None
    ai_pending: bool = Field(
        default=False, description='"Checking other languages…": a check is queued or running.'
    )


def _out(found: issues.Duplicates) -> DuplicatesOut:
    keys = ("id", "subject", "status", "channel", "created_at", "assignee_name", "team_name")
    return DuplicatesOut(
        window_days=found.window_days,
        suggestions=[
            DuplicateOut(
                label=label(s.ticket["number"]), score=s.score, reasons=list(s.reasons),
                by_ai=s.by_ai, confidence=s.confidence,
                languages=list(s.languages) if s.languages else None,
                **{k: s.ticket[k] for k in keys},
            )
            for s in found.suggestions
        ],
        ai_state=found.ai_state, ai_reason=found.ai_reason, ai_pending=found.ai_pending,
    )  # fmt: skip


@router.get(
    "/tickets/{ticket_id}/possible-duplicates",
    response_model=DuplicatesOut,
    summary="The same customer's other open tickets that look like the same issue",
    description="Never merged by itself: link or merge them, or dismiss one that isn't. "
    "Only tickets you may see are suggested. With Cevanos, a ticket in another language is "
    "checked in the background (`ai_pending`); the answer is stored, so opening the ticket "
    "again spends nothing.",
)
async def possible_duplicates(
    ticket_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> DuplicatesOut:
    cevanos = request.app.state.cevanos
    return _out(await issues.possible_duplicates(sm, caller, ticket_id, cevanos=cevanos))


@router.post(
    "/tickets/{ticket_id}/possible-duplicates/ai-check",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DuplicatesOut,
    summary="Check the customer's tickets in other languages again now (AI)",
    description="Needs `reply` (it spends credits). Locked without Cevanos (409 "
    "`cevanos_not_connected`); the AI gate applies. Nothing is merged: the answers come back "
    "on the possible duplicates.",
)
async def ai_check(
    ticket_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> DuplicatesOut:
    return _out(await issues.check_again(sm, request.app.state.cevanos, caller, ticket_id))


@router.post(
    "/tickets/{ticket_id}/possible-duplicates/{other_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Not a duplicate: never suggest these two together again",
)
async def dismiss(ticket_id: UUID, other_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await issues.dismiss(sm, caller, ticket_id, other_id)


# --- The issue view ---


class IssueTicketOut(BaseModel):
    id: UUID
    label: str
    subject: str
    status: str
    channel: str
    assignee_id: UUID | None
    assignee_name: str | None
    relation: str = Field(description="this, linked, child or merged (merged into this one).")
    created_at: datetime


class IssueMessageOut(BaseModel):
    id: UUID
    ticket_id: UUID
    ticket_label: str
    channel: str = Field(description="The channel of the ticket it was written on.")
    kind: str
    body: str
    author_member_id: UUID | None
    author_name: str | None
    created_at: datetime


class IssueOwnerOut(BaseModel):
    id: UUID | None
    name: str | None


class IssueOut(BaseModel):
    ticket_id: UUID
    status: str = Field(description="open while any ticket is open; pending when the only "
                        "unresolved ones wait on the customer; else resolved.")  # fmt: skip
    owner: IssueOwnerOut = Field(description="The assignee of the oldest open ticket.")
    tickets: list[IssueTicketOut] = Field(description="Oldest first.")
    messages: list[IssueMessageOut] = Field(
        description="All the tickets' messages (no system lines), newest first."
    )
    next_cursor: str | None


def _issue(found: Issue) -> IssueOut:
    def ticket(r: Any) -> IssueTicketOut:
        return IssueTicketOut(
            label=label(r["number"]),
            **{
                k: r[k]
                for k in (
                    "id",
                    "subject",
                    "status",
                    "channel",
                    "assignee_id",
                    "assignee_name",
                    "relation",
                    "created_at",
                )
            },
        )

    def message(m: Any) -> IssueMessageOut:
        return IssueMessageOut(
            ticket_label=label(m["ticket_number"]),
            **{
                k: m[k]
                for k in (
                    "id",
                    "ticket_id",
                    "channel",
                    "kind",
                    "body",
                    "author_member_id",
                    "author_name",
                    "created_at",
                )
            },
        )

    return IssueOut(
        ticket_id=found.ticket_id,
        status=found.status,
        owner=IssueOwnerOut(id=found.owner_id, name=found.owner_name),
        tickets=[ticket(r) for r in found.tickets],
        messages=[message(m) for m in found.messages],
        next_cursor=found.next_cursor,
    )


@router.get(
    "/tickets/{ticket_id}/issue",
    response_model=IssueOut,
    summary="One issue: this ticket with its linked, child and merged-in tickets",
    description="One owner, one status, and one timeline of every ticket's messages. "
    "Only tickets you may see are included.",
)
async def get_issue(
    ticket_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> IssueOut:
    return _issue(await issues.issue(sm, caller, ticket_id, limit=limit, cursor=cursor))


class IssueOwnerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignee_id: UUID | None = Field(description="null: unassign every open ticket.")


@router.put(
    "/tickets/{ticket_id}/issue/owner",
    response_model=IssueOut,
    summary="Give every open ticket of the issue to one agent",
    description="Each ticket is assigned the normal way (notifications, events). If you "
    "can't change one of them, none changes.",
)
async def set_owner(
    ticket_id: UUID, body: IssueOwnerIn, caller: CallerDep, sm: SessionmakerDep
) -> IssueOut:
    return _issue(await issues.set_owner(sm, caller, ticket_id, body.assignee_id))
