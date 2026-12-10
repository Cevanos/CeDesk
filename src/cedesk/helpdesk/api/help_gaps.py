"""Help-center gaps (AI-native plan Feature 9). The search misses and vote reasons work
without Cevanos; the gaps and suggested edits are locked without it. Needs `settings`, as
managing articles."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.articles import ArticleOut
from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.service import help_gaps

router = APIRouter(tags=["help center"])


class MissOut(BaseModel):
    query: str = Field(description="The words, lower case.")
    count: int
    visitors: int = Field(description="Different visitors (searches without an id count as one).")
    last_at: datetime
    locales: list[str]


class MissesOut(BaseModel):
    items: list[MissOut] = Field(description="Most asked first, at most 200.")


@router.get(
    "/help-center/search-misses",
    response_model=MissesOut,
    summary="Help-center searches that found nothing (no AI)",
    description="Default: the last 30 days. Kept 90 days; never an IP address.",
)
async def search_misses(
    caller: CallerDep,
    sm: SessionmakerDep,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
) -> MissesOut:
    found = await help_gaps.search_misses(sm, caller, from_, to)
    return MissesOut(items=[MissOut.model_validate(m.__dict__) for m in found])


class ExampleOut(BaseModel):
    id: UUID
    label: str
    subject: str


class GapOut(BaseModel):
    id: UUID
    title: str
    question_count: int = Field(description="Example tickets plus searches; at least 3.")
    example_ticket_ids: list[UUID]
    examples: list[ExampleOut] = Field(description="The example tickets you may open.")
    example_searches: list[str]
    draft_title: str | None
    draft_body: str | None
    article_id: UUID | None = Field(description="The draft article made from it, if any.")
    state: Literal["open", "drafted", "dismissed"]
    confidence: float | None
    created_at: datetime


class GapsOut(BaseModel):
    ai_state: str = Field(
        description="available, locked (no Cevanos), off, paused, no_access. Locked or off: "
        "`items` is empty; search misses and vote reasons still work."
    )
    reason: str | None
    items: list[GapOut]


@router.get(
    "/help-center/gaps",
    response_model=GapsOut,
    summary="Questions customers ask with no article (AI), each with a draft",
    description="Made once a night with Cevanos. Nothing is published by the AI.",
)
async def gaps(
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    state: Literal["open", "drafted", "dismissed"] | None = None,
) -> GapsOut:
    found = await help_gaps.gaps(sm, request.app.state.cevanos, caller, state)
    return GapsOut(
        ai_state=found.ai_state,
        reason=found.reason,
        items=[
            GapOut.model_validate({**dict(g.row), "examples": [e.__dict__ for e in g.examples]})
            for g in found.items
        ],
    )


@router.post(
    "/help-center/gaps/{gap_id}/draft-article",
    status_code=status.HTTP_201_CREATED,
    response_model=ArticleOut,
    summary="Make a draft article from a gap (never published)",
    description="Through the normal article service, as `draft`: a person edits and "
    "publishes it. 409 when the gap was already drafted or dismissed; locked without Cevanos.",
)
async def draft_article(
    gap_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> ArticleOut:
    row = await help_gaps.draft_article(sm, request.app.state.cevanos, caller, gap_id)
    return ArticleOut.model_validate(dict(row))


@router.post(
    "/help-center/gaps/{gap_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Not a gap: never suggested again",
)
async def dismiss(gap_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await help_gaps.dismiss(sm, caller, gap_id)


class EditOut(BaseModel):
    article_id: UUID
    title: str
    body: str = Field(description="The suggested article; the article itself is unchanged.")
    reason: str | None = Field(description="What it changes and why, in a sentence.")
    not_helpful: int = Field(description='"Not helpful" votes in 30 days when it was made.')
    created_at: datetime


@router.get(
    "/articles/{article_id}/ai-edit-suggestion",
    response_model=EditOut,
    summary='A suggested edit for an article with many "not helpful" votes (AI)',
    description="Shown next to the article, never applied. 404 when there is none; locked "
    "without Cevanos.",
)
async def edit_suggestion(
    article_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> EditOut:
    row = await help_gaps.edit_suggestion(sm, request.app.state.cevanos, caller, article_id)
    return EditOut.model_validate(dict(row))


class ReasonOut(BaseModel):
    reason: str
    locale: str | None
    voted_at: datetime


class ReasonsOut(BaseModel):
    items: list[ReasonOut] = Field(description="Newest first, at most 100.")


@router.get(
    "/articles/{article_id}/vote-reasons",
    response_model=ReasonsOut,
    summary='Why visitors said "not helpful" (no AI)',
)
async def vote_reasons(article_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> ReasonsOut:
    rows = await help_gaps.vote_reasons(sm, caller, article_id)
    return ReasonsOut(items=[ReasonOut.model_validate(dict(r)) for r in rows])
