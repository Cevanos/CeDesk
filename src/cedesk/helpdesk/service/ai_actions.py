"""Every AI call, recorded (AI-native plan 3.2, G0). Rules in domain/ai_runtime.py.

`call` wraps one Cevanos AI call made for a person: it writes an `hd_ai_action` row
(feature, who, which ticket: never the text), sends `Idempotency-Key: ai:{action id}` so a
retried call is not charged twice, then records how it went: the action's end (credits,
Cevanos's request id, a short error line), the day's usage (`hd_ai_usage`, which the daily
cap counts) and Cevanos's health (`service/ai_state.py`).

Reads of Cevanos's stores and numbers (`ai_features.READS`) are recorded too, but don't
count toward the daily cap: they spend no AI credits.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import CevanosError
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_runtime as rules
from cedesk.helpdesk.domain.ai_features import READS, Feature
from cedesk.helpdesk.domain.ai_runtime import Meta
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.service import ai_state
from cedesk.helpdesk.service.auth import Sessionmaker


def idempotency_key(action_id: UUID) -> str:
    return f"ai:{action_id}"


async def start(
    s: AsyncSession,
    workspace_id: UUID,
    feature: Feature,
    *,
    kind: str,
    member_id: UUID | None,
    ticket_id: UUID | None = None,
) -> UUID:
    return await repo.start_action(
        s, workspace_id, feature=feature.value, kind=kind, member_id=member_id, ticket_id=ticket_id
    )


async def record(
    s: AsyncSession,
    workspace_id: UUID,
    feature: Feature,
    now: datetime,
    *,
    meta: Meta | None = None,
    error: CevanosError | None = None,
) -> None:
    """One call made: the day's usage and Cevanos's health (not the action's end)."""
    if feature not in READS:
        await repo.add_usage(
            s,
            workspace_id,
            rules.today(now),
            feature.value,
            failed=error is not None,
            credits=meta.credits_used if meta else None,
        )
    await ai_state.after_call(s, workspace_id, now, error=error, meta=meta)


async def finish(
    s: AsyncSession,
    action_id: UUID,
    now: datetime,
    *,
    meta: Meta | None = None,
    error: str | None = None,
) -> None:
    await repo.finish_action(
        s,
        action_id,
        state="failed" if error is not None else "done",
        now=now,
        credits=meta.credits_used if meta else None,
        request_id=meta.request_id if meta else None,
        error=rules.short(error) if error is not None else None,
    )


async def call(
    sm: Sessionmaker,
    workspace_id: UUID,
    feature: Feature,
    send: Callable[[str], Awaitable[Any]],
    *,
    member_id: UUID | None,
    ticket_id: UUID | None = None,
    kind: str | None = None,
) -> Any:
    """`send(idempotency_key)` once, recorded; Cevanos's answer, or its CevanosError.
    A plain AI call is logged with its feature as the kind (summary, draft, ...)."""
    async with workspace_session(sm, workspace_id) as s:
        action_id = await start(
            s, workspace_id, feature, kind=kind or feature.value, member_id=member_id,
            ticket_id=ticket_id,
        )  # fmt: skip
    try:
        raw = await send(idempotency_key(action_id))
    except CevanosError as exc:
        now = datetime.now(UTC)
        async with workspace_session(sm, workspace_id) as s:
            await record(s, workspace_id, feature, now, error=exc)
            await finish(s, action_id, now, error=str(exc))
        raise
    except Exception:  # broken: the row still ends
        async with workspace_session(sm, workspace_id) as s:
            await finish(s, action_id, datetime.now(UTC), error="The call did not finish.")
        raise
    meta = rules.meta_of(raw)
    now = datetime.now(UTC)
    async with workspace_session(sm, workspace_id) as s:
        await record(s, workspace_id, feature, now, meta=meta)
        await finish(s, action_id, now, meta=meta)
    return raw
