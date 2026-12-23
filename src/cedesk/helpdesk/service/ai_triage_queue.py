"""Queues AI Triage for a ticket (plan 4.0.1, 5.1-5.2), inside the transaction that saved
the ticket or the customer's message: one row, no Cevanos call. Creating a ticket or
saving a reply never waits for AI (R2).

Nothing is queued when: Cevanos is not connected, AI is switched off, AI Triage is `off`,
the ticket's channel is not one the Admin chose, the ticket was imported or split (those
never reach here: imports and splits don't call it), the trigger is a reply and re-triage
on replies is off, or the ticket already had its daily number of runs. A reply waits
`debounce_seconds` (several messages in a row become one run: the waiting job is reused).

Kept apart from service/ai_triage.py, which runs the job: ticket and message services
import this, and must not import the AI services.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import ai_triage as rules
from cedesk.helpdesk.domain.ai_triage import Mode, Trigger
from cedesk.helpdesk.domain.tickets import Channel
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_provider as own_key_repo
from cedesk.helpdesk.repo import ai_triage as repo


async def queue(
    s: AsyncSession,
    workspace_id: UUID,
    ticket_id: UUID,
    trigger: Trigger,
    *,
    channel: str,
    message_id: UUID | None = None,
    now: datetime | None = None,
) -> UUID | None:
    """The queued job's id (None: nothing queued, or a waiting job will cover it)."""
    now = now or datetime.now(UTC)
    if not await ai_repo.has_connection(s) and not await own_key_repo.exists(s):
        return None  # neither Cevanos nor an own AI key (the job runner checks the rest)
    ai_settings = await ai_repo.settings(s)
    if ai_settings is not None and ai_settings["off"]:
        return None
    cfg = rules.parse_settings(await repo.settings(s))
    if cfg.mode is Mode.off:
        return None
    try:
        if Channel(channel) not in cfg.channels:
            return None
    except ValueError:
        return None
    if trigger is Trigger.reply and not cfg.retriage_on_reply:
        return None
    if trigger is Trigger.reopen and not cfg.retriage_on_reopen:
        return None
    if await repo.runs_since(s, ticket_id, now - timedelta(days=1)) >= (
        cfg.max_runs_per_ticket_day
    ):
        return None
    delay = cfg.debounce_seconds if trigger in (Trigger.reply, Trigger.reopen) else 0
    job = await repo.enqueue(
        s, workspace_id, ticket_id, trigger=trigger.value, input_message_id=message_id,
        requested_by=None, run_after=now + timedelta(seconds=delay),
    )  # fmt: skip
    if job is not None or await repo.job_waiting(s, ticket_id):
        await repo.set_state(s, ticket_id, "pending")
    return job
