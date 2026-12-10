"""Learning from edits (AI-native plan Feature 12): the stored examples, for Admins
(`manage_ai`). The switch is `learning_enabled` on `PUT /ai/settings`."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.messages import Cursor, Limit
from cedesk.helpdesk.domain.paging import DEFAULT_LIMIT
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.service import ai_learning

router = APIRouter(tags=["ai"])


class ExampleOut(BaseModel):
    id: UUID
    ticket_id: UUID
    ticket_label: str
    topic: str | None
    language: str | None
    before: str = Field(description="The AI draft (card numbers removed).")
    after: str = Field(description="What the agent sent instead.")
    created_by: UUID | None
    created_by_name: str | None
    created_at: datetime


class ExamplesOut(BaseModel):
    examples: list[ExampleOut]
    next_cursor: str | None


@router.get(
    "/ai/learning/examples",
    response_model=ExamplesOut,
    summary="The team's edits of AI drafts that new drafts learn from",
    description="Needs `manage_ai`. Newest first; kept 180 days. At most 12 with the same "
    "topic and language go with a draft request, only to this workspace's Cevanos.",
)
async def examples(
    caller: CallerDep, sm: SessionmakerDep, cursor: Cursor = None, limit: Limit = DEFAULT_LIMIT
) -> ExamplesOut:
    page = await ai_learning.examples(sm, caller, cursor=cursor, limit=limit)
    return ExamplesOut(
        examples=[ExampleOut.model_validate({**dict(r), "ticket_label": label(r["ticket_number"])})
                  for r in page.examples],
        next_cursor=page.next_cursor,
    )  # fmt: skip


@router.delete(
    "/ai/learning/examples/{example_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete one example (it is never sent again)",
    description="Needs `manage_ai`. Audited.",
)
async def delete_example(example_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await ai_learning.delete_example(sm, caller, example_id)
