"""Cevanos AI features (md section 16). Rules in domain/ai.py.

Every call here needs the workspace's Cevanos connection: without one it is a 409
`cevanos_not_connected`, whatever the edition. The answer is shown to the agent and never
stored (only that a call was made: `hd_ai_action`, `hd_ai_usage`). Card numbers are taken out
of every text first. A Cevanos that is down or slow is a 503 (try again); a key without
the needed scope is a 409 `cevanos_scope_missing` that says which scope.

- Every feature gets its Cevanos client from the AI gate (service/ai_gate.py), the one
  place that refuses a workspace without a working connection, with AI switched off, or
  while Cevanos is down, out of credits or past today's cap.
- Every call is recorded (service/ai_actions.py: who, which ticket, how it went, never
  the text), counted for the daily cap, and sent with `Idempotency-Key: ai:{action id}`.
- `features`: every AI feature's state, for `GET /me` (`ai`, `ai_state`, `ai_features`).
- `summary` (AI1), `improve` (AI2), `translate` (AI3), `draft` (AI4): for people signed
  in, not API keys (they spend the Cevanos workspace's AI credits). A summary or draft
  needs the right to read the ticket (team scope as always); a draft also needs `reply`.
- `numbers` (AI7): the AI card in Reports, with the `reports` right.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos, CevanosError
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as rules
from cedesk.helpdesk.domain import ai_features
from cedesk.helpdesk.domain import reports as report_rules
from cedesk.helpdesk.domain.ai_features import AiState, Feature
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import cevanos as cevanos_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai_actions, ai_gate, scope
from cedesk.helpdesk.service.ai_provider import OwnKeys
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.cevanos import Link
from cedesk.helpdesk.service.errors import (
    AiCreditsExhausted,
    CevanosRefused,
    CevanosScopeMissing,
    Forbidden,
    Invalid,
    NotFound,
    ServiceError,
    Unavailable,
)
from cedesk.helpdesk.service.members import require

NOT_FOR_KEYS = ai_features.NOT_FOR_KEYS
TICKET_NOT_FOUND = "Ticket not found."


async def features(
    sm: Sessionmaker, caller: Caller, cevanos: Cevanos | None = None,
    own_keys: OwnKeys | None = None,
) -> tuple[AiState, dict[Feature, ai_features.View]]:  # fmt: skip
    """The workspace's AI state and each AI feature's for this person (`GET /me`): the
    screens show a locked feature with "Available with Cevanos" instead of hiding it.
    Without Cevanos, AI Triage follows the workspace's own AI key, when one is saved."""
    async with workspace_session(sm, caller.workspace_id) as s:
        return await ai_gate.views(s, cevanos, caller, own_keys)


def failed(exc: CevanosError, needs: str) -> ServiceError:
    """A Cevanos refusal as the agent should see it."""
    if exc.status == 402 or "credits_exhausted" in str(exc):
        return AiCreditsExhausted(ai_features.CREDITS)
    if not exc.permanent:
        return Unavailable(f"Cevanos can't answer now ({exc}). Try again in a minute.")
    if exc.status == 403:
        return CevanosScopeMissing(
            f"The Cevanos key lacks the {needs} scope. An Admin adds it to the key in "
            "Cevanos, then tries again."
        )
    if exc.status == 401:
        return CevanosRefused("Cevanos refused the key. An Admin checks it in Settings, Cevanos.")
    return CevanosRefused(f"Cevanos refused this: {exc}")


async def ask[T](call: Callable[[], Awaitable[Any]], read: Callable[[Any], T], needs: str) -> T:
    """One Cevanos call and its answer read, or the error the agent should see."""
    try:
        raw = await call()
    except CevanosError as exc:
        raise failed(exc, needs) from None
    try:
        return read(raw)
    except rules.BadAnswer as exc:
        raise Unavailable(f"{exc} Try again in a minute.") from None


async def run[T](
    sm: Sessionmaker,
    caller: Caller,
    feature: Feature,
    send: Callable[[str], Awaitable[Any]],
    read: Callable[[Any], T],
    needs: str,
    *,
    ticket_id: UUID | None = None,
) -> T:
    """As `ask`, recorded (service/ai_actions.py); `send` gets the Idempotency-Key."""

    async def call() -> Any:
        return await ai_actions.call(
            sm, caller.workspace_id, feature, send, member_id=caller.member_id,
            ticket_id=ticket_id,
        )  # fmt: skip

    return await ask(call, read, needs)


def _person(caller: Caller) -> None:
    if caller.api_key_id is not None:
        raise Forbidden(NOT_FOR_KEYS)


async def _link(sm: Sessionmaker, cevanos: Cevanos, caller: Caller, feature: Feature) -> Link:
    async with workspace_session(sm, caller.workspace_id) as s:
        return await ai_gate.require(s, cevanos, caller, feature)


def _checked[T](check: Callable[[], T]) -> T:
    try:
        return check()
    except rules.BadAsk as exc:
        raise Invalid(str(exc)) from None


async def _ticket_seen(s: AsyncSession, caller: Caller, ticket_id: UUID) -> Any:
    """The ticket, when this person may see it."""
    detail = await ticket_repo.ticket_detail(s, ticket_id)
    if detail is None:
        raise NotFound(TICKET_NOT_FOUND)
    await scope.check(s, caller, ticket_id, edit=False)
    return detail


async def _ticket_text(
    s: AsyncSession, caller: Caller, ticket_id: UUID, *, notes: bool
) -> tuple[str, Any]:
    detail = await _ticket_seen(s, caller, ticket_id)
    rows = await ticket_repo.messages(s, ticket_id, limit=rules.MESSAGES_MAX)
    lines = [
        rules.Line(kind=str(m["kind"]), author=m["author_name"], body=str(m["body"] or ""))
        for m in reversed(rows)
    ]
    # In a thread: up to 60 long messages are read for card numbers and passwords.
    text = await asyncio.to_thread(
        rules.conversation, lines, notes=notes, subject=str(detail["subject"] or "")
    )
    if not text:
        raise Invalid("This ticket has no messages to work from yet.")
    return text, detail


async def summary(sm: Sessionmaker, cevanos: Cevanos, caller: Caller, ticket_id: UUID) -> str:
    """AI1: the conversation (internal notes too: it is for agents), summarised."""
    require(caller, Action.read_ticket)
    _person(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        await _ticket_seen(s, caller, ticket_id)
        link = await ai_gate.require(s, cevanos, caller, Feature.summary)  # before any work
        text, _ = await _ticket_text(s, caller, ticket_id, notes=True)
    return await run(
        sm, caller, Feature.summary, lambda key: link.api.summarize(text=text, key=key),
        rules.summary, rules.AI_ASSIST, ticket_id=ticket_id,
    )  # fmt: skip


@dataclass(frozen=True)
class Improved:
    text: str
    note: str | None = None  # for the agent, when Cevanos changed nothing


async def improve(
    sm: Sessionmaker, cevanos: Cevanos, caller: Caller, *, text: str, tone: str | None
) -> Improved:
    """AI2: the agent's text, rewritten in a tone, for the agent to edit and send; with a
    note when Cevanos sent it back unchanged."""
    require(caller, Action.read_ticket)
    _person(caller)
    text = rules.clean(_checked(lambda: rules.check_text(text)))
    tone = _checked(lambda: rules.check_tone(tone))
    link = await _link(sm, cevanos, caller, Feature.improve)
    found = await run(
        sm, caller, Feature.improve, lambda key: link.api.rewrite(text=text, tone=tone, key=key),
        rules.text, rules.AI_ASSIST,
    )  # fmt: skip
    return Improved(found, rules.NO_CHANGES if rules.unchanged(text, found) else None)


@dataclass(frozen=True)
class Translation:
    text: str
    source: str | None  # the language Cevanos found, e.g. hi
    note: str | None = None  # for the agent: already in that language, or nothing to do


async def translate(
    sm: Sessionmaker, cevanos: Cevanos, caller: Caller, *, text: str, to: str
) -> Translation:
    """AI3: a customer's message or a reply, in another language."""
    require(caller, Action.read_ticket)
    _person(caller)
    text = rules.clean(_checked(lambda: rules.check_text(text)))
    to = _checked(lambda: rules.check_language(to))
    link = await _link(sm, cevanos, caller, Feature.translation)
    found, source = await run(
        sm, caller, Feature.translation, lambda key: link.api.translate(text=text, to=to, key=key),
        rules.translation, rules.AI_ASSIST,
    )  # fmt: skip
    try:
        note = rules.untranslated(text, found, source, to)
    except rules.BadAnswer as exc:  # another language, sent back untranslated
        raise Unavailable(str(exc)) from None
    return Translation(found, source, note)


async def draft(
    sm: Sessionmaker, cevanos: Cevanos, caller: Caller, ticket_id: UUID,
    agent_id: UUID | None = None,
) -> str:  # fmt: skip
    """AI4: a suggested reply, for the reply box. Never sent by itself (D10). Written
    without internal notes (the reply is for the customer), by the chat's AI agent when
    the ticket came from a Cevanos chat (its knowledge), else by `agent_id` (the console's
    agent), else by the workspace's only published agent, which Cevanos picks."""
    require(caller, Action.reply)
    _person(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        await _ticket_seen(s, caller, ticket_id)
        link = await ai_gate.require(s, cevanos, caller, Feature.draft)  # before any work
        text, _ = await _ticket_text(s, caller, ticket_id, notes=False)
        chat = await cevanos_repo.chat_by_ticket(s, ticket_id)
    # The chat's own agent wins: it answered this customer, with its knowledge.
    chosen = chat["agent_id"] if chat and chat["agent_id"] else agent_id
    drafter = str(chosen) if chosen else None

    async def send(key: str) -> Any:
        return await link.api.draft(text=text, agent_id=drafter, key=key)

    return await run(
        sm, caller, Feature.draft, send, rules.text, rules.AI_ASSIST, ticket_id=ticket_id
    )


@dataclass(frozen=True)
class AiReport:
    start: datetime
    end: datetime
    numbers: rules.AiNumbers


async def numbers(
    sm: Sessionmaker,
    cevanos: Cevanos,
    caller: Caller,
    *,
    start: datetime | None,
    end: datetime | None,
) -> AiReport:
    """AI7: the AI card in Reports, for a period (as the other reports: by default the
    last 30 days). Cevanos's numbers for the whole workspace (they name no customer)."""
    require(caller, Action.reports)
    try:
        start, end = report_rules.period(start, end, datetime.now(UTC))
    except report_rules.BadPeriod as exc:
        raise Invalid(str(exc)) from exc
    link = await _link(sm, cevanos, caller, Feature.ai_report)
    found = await run(
        sm, caller, Feature.ai_report,
        lambda _key: link.api.analytics(start=start.isoformat(), end=end.isoformat()),
        rules.analytics, rules.ANALYTICS_READ,
    )  # fmt: skip
    return AiReport(start, end, found)
