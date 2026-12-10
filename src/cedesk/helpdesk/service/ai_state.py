"""Cevanos's health per workspace, as CeDesk sees it (AI-native plan 3.7, G5). Rules in
domain/ai_runtime.py.

Every AI call reports how it went: a failure that may pass (down, slow, 5xx, 429) counts
toward `down`; a 402 makes it `credits_exhausted`; a success clears the count (and `down`;
`credits_exhausted` only when Cevanos reports credits left). While not
`ok`, the gate pauses AI for the workspace and the worker probes `/v1/me` (`probe_due`):
one good answer brings it back. Nothing here ever holds up a ticket.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos, CevanosError
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_runtime as rules
from cedesk.helpdesk.domain.ai_runtime import Health, Meta
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.service import ai_gate
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import ServiceError

logger = logging.getLogger("cedesk.ai")

LOW_CREDITS = (
    "Cevanos AI credits are running low: {left} left. Add credits in Cevanos, or AI pauses "
    "when they run out."
)


PAUSED_DOWN = (
    "AI is paused: Cevanos isn't answering. CeDesk checks again every minute and turns AI "
    "back on by itself. Tickets and replies work as usual."
)
PAUSED_CREDITS = (
    "AI is paused: the Cevanos AI credits are used up. Add credits in Cevanos; CeDesk "
    "checks every 15 minutes and turns AI back on by itself."
)


async def _paused(s: AsyncSession, workspace_id: UUID, text: str) -> None:
    """Tell the AI managers that AI paused (once per pause: only on the change)."""
    managers = await repo.ai_managers(s)
    await repo.notify_members(s, workspace_id, managers, "ai_paused", text)


async def credits_seen(s: AsyncSession, workspace_id: UUID, left: Decimal, now: datetime) -> None:
    """Cevanos reported a balance: store it, and tell the AI managers once when it falls
    under 10 % of the highest balance seen (domain/ai_runtime.after_balance)."""
    await repo.save_credits(s, workspace_id, left, now)
    row = await repo.credits(s)
    high = row["credits_high"] if row is not None else None
    sent = row["low_credits_at"] if row is not None else None
    found = rules.after_balance(left, high, sent is not None)
    notified_at = (now if found.notify else sent) if found.notified else None
    await repo.save_low_credits(s, high=found.high, notified_at=notified_at)
    if found.notify:
        managers = await repo.ai_managers(s)
        text = LOW_CREDITS.format(left=f"{left.normalize():f}")
        await repo.notify_members(s, workspace_id, managers, "ai_low_credits", text)


def credits_exhausted(exc: CevanosError) -> bool:
    return exc.status == 402 or "credits_exhausted" in str(exc)


async def after_call(
    s: AsyncSession,
    workspace_id: UUID,
    now: datetime,
    *,
    error: CevanosError | None = None,
    meta: Meta | None = None,
) -> None:
    """Records how one AI call went (in the caller's transaction)."""
    before = await repo.health(s)
    current = before or rules.OK
    if error is None:
        left = meta.credits_remaining if meta is not None else None
        if left is not None:
            await credits_seen(s, workspace_id, left, now)
        if before is None:
            return
        # A success says Cevanos answers; only credits it reports say it has credits again
        # (a read, which spends none, still works while they are used up).
        back = before.health is Health.down or (before.health is Health.ok and before.failures)
        if before.health is Health.credits_exhausted:
            back = left is not None and left > 0
        if back:
            await repo.save_health(s, workspace_id, rules.after_success(), now)
        return
    if credits_exhausted(error):
        await repo.save_health(s, workspace_id, rules.after_credits_exhausted(now, str(error)), now)
        if current.health is not Health.credits_exhausted:
            await _paused(s, workspace_id, PAUSED_CREDITS)
        return
    if error.permanent:  # a refused key or body: not a sign Cevanos is down
        return
    after = rules.after_failure(current, now, str(error))
    if after != current:
        await repo.save_health(s, workspace_id, after, now)
        if after.health is Health.down and current.health is not Health.down:
            logger.warning("Cevanos marked down for a workspace", extra={"event": "ai_health"})
            await _paused(s, workspace_id, PAUSED_DOWN)


async def _probe(sm: Sessionmaker, cevanos: Cevanos, workspace_id: UUID, now: datetime) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        if not await repo.probe_due(s, now):
            return False
        row = await repo.health(s) or rules.OK
        try:
            link = await ai_gate.link_for_work(s, cevanos, workspace_id)
        except ServiceError:  # disconnected meanwhile: nothing to pause any more
            await repo.save_health(s, workspace_id, rules.after_success(), now)
            return True
    try:
        raw = await link.api.me()
        problem: str | None = None
    except CevanosError as exc:
        problem = str(exc)
    left: Decimal | None = rules.credits_of_me(raw) if problem is None else None
    async with workspace_session(sm, workspace_id) as s:
        if left is not None:
            await credits_seen(s, workspace_id, left, now)
        still_out = row.health is Health.credits_exhausted and left is not None and left <= 0
        if problem is None and not still_out:
            await repo.save_health(s, workspace_id, rules.after_success(), now)
            logger.info("Cevanos answers again for a workspace", extra={"event": "ai_health"})
        else:
            reason = problem or "Cevanos still reports no credits left."
            await repo.save_health(s, workspace_id, rules.after_failed_probe(row, now, reason), now)
    return True


async def probe_due(sm: Sessionmaker, cevanos: Cevanos, now: datetime | None = None) -> int:
    """The worker, every minute: probes each workspace whose Cevanos is paused and due."""
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    probed = 0
    for ws in ids:
        try:
            probed += int(await _probe(sm, cevanos, ws, now))
        except Exception:
            logger.exception("Probing Cevanos failed", extra={"event": "ai_health"})
    return probed
