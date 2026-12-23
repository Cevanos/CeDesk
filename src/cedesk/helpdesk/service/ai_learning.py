"""Learning from edits (AI-native plan Feature 12).

1. Off by default; an Admin (`manage_ai`) turns it on, audited. Turning it on needs a
   Cevanos connection (locked without one); nothing is stored while it is off.
2. Stored only when an agent edited an AI draft before sending (outcome `edited`): the
   draft and what was sent, card numbers removed (`after_edit`, in the send's transaction).
3. A draft request carries at most 12 of this workspace's examples with the ticket's topic
   and language (`for_draft`); nothing when learning is off.
4. Kept 180 days; Admins list and delete them; erasing a customer deletes theirs.
5. Cevanos uses them only for that call (decision D11, until the data statement says more).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import paging
from cedesk.helpdesk.domain.ai_features import AiState
from cedesk.helpdesk.domain.ai_triage_signals import outbound, secrets_in
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_learning as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai_admin, ai_gate, audit
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import CevanosNotConnected, Invalid, NotFound

EXAMPLES_MAX = 12
TEXT_MAX = 8000
KEEP = timedelta(days=180)
CURSOR_KIND = "edit_example"


async def for_draft(
    s: AsyncSession, topic: str | None, language: str | None
) -> list[dict[str, str]]:
    """The examples a draft request carries (rule 3); none while learning is off."""
    if not await repo.enabled(s):
        return []
    rows = await repo.pick(s, topic, language, EXAMPLES_MAX)
    return [
        {"before": outbound(str(r["before"])), "after": outbound(str(r["after"]))} for r in rows
    ]


async def after_edit(
    s: AsyncSession,
    workspace_id: UUID,
    *,
    draft_id: UUID,
    ticket_id: UUID,
    before: str,
    after: str,
    by: UUID | None,
) -> bool:
    """Rule 2, in the send's transaction: whether it was stored."""
    if not await repo.enabled(s) or not await ai_repo.has_connection(s):
        return False
    rows = await ticket_repo.messages(s, ticket_id, limit=ai_text.MESSAGES_MAX)
    detail = await ticket_repo.ticket_detail(s, ticket_id)
    subject = str(detail["subject"] or "") if detail is not None else ""
    secrets = secrets_in([subject, *(str(m["body"] or "") for m in rows)])
    first = outbound(before, secrets).strip()[:TEXT_MAX]
    last = outbound(after, secrets).strip()[:TEXT_MAX]
    if not first or not last:
        return False
    await repo.add_example(s, workspace_id, draft_id=draft_id, ticket_id=ticket_id,
                           before=first, after=last, by=by)  # fmt: skip
    return True


@dataclass(frozen=True)
class Page:
    examples: Sequence[RowMapping]
    next_cursor: str | None


async def examples(sm: Sessionmaker, caller: Caller, *, cursor: str | None, limit: int) -> Page:
    ai_admin.can_manage(caller)
    try:
        before = paging.decode_time(cursor, CURSOR_KIND) if cursor else None
    except paging.CursorError as exc:
        raise Invalid(str(exc)) from exc
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.examples(s, before=before, limit=limit + 1)
    page, next_cursor = paging.time_page(rows, limit, CURSOR_KIND)
    return Page(page, next_cursor)


async def delete_example(sm: Sessionmaker, caller: Caller, example_id: UUID) -> None:
    ai_admin.can_manage(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        if not await repo.delete_example(s, example_id):
            raise NotFound("No such example.")
        await audit.record(s, caller, Area.ai, "learning_example_deleted", "AI learning example",
                           target_id=example_id)  # fmt: skip


async def set_learning(sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, on: bool) -> bool:
    """Rule 1. Turning it off always works; on needs a connection."""
    ai_admin.can_manage(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        if on:
            state = await ai_gate.state(s, cevanos, caller.workspace_id)
            if state in (AiState.not_connected, AiState.key_unreadable):
                raise CevanosNotConnected(ai_text.NOT_CONNECTED)
        was = await repo.enabled(s)
        if was != on:
            await repo.set_enabled(s, caller.workspace_id, on, caller.member_id)
            detail: dict[str, Any] = {"changes": {"learning_enabled": {"from": was, "to": on}}}
            await audit.record(s, caller, Area.ai, "learning_on" if on else "learning_off",
                               "AI learning from edits", detail=detail)  # fmt: skip
    return on


async def enabled(sm: Sessionmaker, workspace_id: UUID) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        return await repo.enabled(s)


async def prune_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    before = (now or datetime.now(UTC)) - KEEP
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for ws in ids:
        async with workspace_session(sm, ws) as s:
            gone += await repo.prune(s, before)
    return gone
