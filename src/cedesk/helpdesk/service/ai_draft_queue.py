"""Queues a reply draft after a customer writes (AI-native plan Feature 2), inside the
transaction that saved their message: one row, no Cevanos call (the help desk never waits
for AI, R2). Nothing is queued without a Cevanos connection, while AI is off, or when reply
autonomy is Off. A message within the minute joins the waiting job (one per ticket); the
job drafts for the newest customer message when it runs. The ticket's ready draft is
stale from now on. The cross-language duplicate checks (Feature 13) are queued here too.

Kept apart from service/ai_drafts.py, which runs the job: ticket and message services
import this, and must not import the AI services.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import ai_drafts as rules
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.service import ai_duplicate_queue

JOB_KIND = "draft_ticket"


def dedupe_key(ticket_id: UUID) -> str:
    return f"draft:{ticket_id}"


async def after_customer_message(
    s: AsyncSession, workspace_id: UUID, ticket_id: UUID, *, now: datetime | None = None
) -> UUID | None:
    """The queued job's id (None: nothing queued, or one already waits)."""
    await repo.stale_drafts(s, ticket_id)
    if not await repo.has_connection(s):
        return None
    settings = await repo.settings(s)
    if settings is not None and settings["off"]:
        return None
    # Feature 13: the same customer's open ticket in another language is checked too.
    await ai_duplicate_queue.after_customer_message(s, workspace_id, ticket_id)
    row = await repo.autonomy_row(s, "reply")
    if row is not None and row["level"] == "off":
        return None
    at = (now or datetime.now(UTC)) + timedelta(seconds=rules.WAIT)
    return await repo.enqueue(
        s, workspace_id, feature=Feature.drafts_ahead.value, kind=JOB_KIND,
        target_id=ticket_id, dedupe_key=dedupe_key(ticket_id), run_after=at,
    )  # fmt: skip
