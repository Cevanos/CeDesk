"""Duplicates and merge across languages (AI-native plan Feature 13). Rules in
domain/duplicates.py; the checks are queued by service/ai_duplicate_queue.py.

- `duplicate_check` job: one pair's stored text → Cevanos `duplicates/compare` → the
  checked answer is stored (what was sent is dropped, its hash kept). A dismissed pair, a
  merged or resolved ticket, or an erased customer: no call.
- `translate_merged` job (queued after a merge across languages): the copied customer
  messages, at most 20, into the team's language. The originals are never changed;
  agent replies and notes are translated only on request.
- `translate_message` (`POST /messages/{id}/translate`): one message, stored beside it.
- After a merge (service/ai_duplicate_queue.py `after_merge`, in the merge's transaction):
  the reply language, and the translation job queued.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos, CevanosApi
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import ai_triage as triage_rules
from cedesk.helpdesk.domain import duplicates as rules
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.ai_triage_signals import outbound, secrets_in
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.triage import language as detect
from cedesk.helpdesk.repo import ai_cross_language as repo
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import ai_triage_signals as signal_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import ai, ai_admin, ai_gate, ai_jobs, scope
from cedesk.helpdesk.service.ai_duplicate_queue import JOB_KIND as CHECK_KIND
from cedesk.helpdesk.service.ai_duplicate_queue import TRANSLATE_KIND
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Invalid, NotFound, Unavailable
from cedesk.helpdesk.service.members import require

TRANSLATE_MAX = 20  # copied customer messages translated by themselves (decision D19)
PART = ai_text.TEXT_MAX  # a longer message is translated in parts, stored whole
STORED_MAX = 20_000
NO_LONGER = "No check: the pair isn't open any more, was dismissed, or a customer was erased."


# The duplicate check -----------------------------------------------------------------------


async def handle_check(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    assert job.target_id is not None
    now = datetime.now(UTC)
    async with workspace_session(sm, job.workspace_id) as s:
        row = await repo.check_by_id(s, job.target_id)
        if row is None or row["state"] != "waiting":
            return None
        texts = await repo.customer_texts(s, [row["ticket_a"], row["ticket_b"]])
        still = len(texts) == 2 and all(
            t["status"] != "resolved" and t["merged_into_id"] is None
            and t["contact_erased_at"] is None for t in texts.values()
        ) and not await repo.dismissed(s, row["ticket_a"], row["ticket_b"])  # fmt: skip
        if not still:
            await repo.fail_check(s, row["id"], NO_LONGER, now)
            return None
    body = dict(row["body"])
    raw = await job.api.compare_duplicates(body, key=job.key)
    try:
        data = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(data, dict):
            raise guardrails.BadAnswer("Cevanos sent an answer CeDesk can't read.")
        check = rules.check_answer(data)
    except (guardrails.BadAnswer, ValueError) as exc:
        async with workspace_session(sm, job.workspace_id) as s:
            await repo.fail_check(s, row["id"], str(exc), datetime.now(UTC))
        raise
    async with workspace_session(sm, job.workspace_id) as s:
        await repo.save_check(s, row["id"], check, action_id=job.action_id, now=datetime.now(UTC))
    return raw


# Translation -------------------------------------------------------------------------------


def _parts(text: str) -> list[str]:
    """At most `PART` characters each, cut at a paragraph or a space where it can."""
    text = text[:STORED_MAX]
    parts: list[str] = []
    while len(text) > PART:
        cut = text.rfind("\n", 0, PART)
        if cut < PART // 2:
            cut = text.rfind(" ", 0, PART)
        if cut < PART // 2:
            cut = PART
        parts.append(text[:cut])
        text = text[cut:]
    if text.strip():
        parts.append(text)
    return parts


async def _secrets(s: AsyncSession, ticket_id: UUID) -> list[tuple[str, str]]:
    rows = await ticket_repo.messages(s, ticket_id, limit=ai_text.MESSAGES_MAX)
    detail = await ticket_repo.ticket_detail(s, ticket_id)
    subject = str(detail["subject"] or "") if detail is not None else ""
    return secrets_in([subject, *(str(m["body"] or "") for m in rows)])


async def _translate(
    api: CevanosApi, text: str, to: str, key: str, secrets: Sequence[tuple[str, str]]
) -> tuple[str, str | None]:
    """The whole text, in parts when long; each part its own Idempotency-Key."""
    out: list[str] = []
    source: str | None = None
    for i, part in enumerate(_parts(outbound(text, secrets))):
        raw = await api.translate(text=part, to=to, key=f"{key}:{i}" if i else key)
        found, src = ai_text.translation(raw)
        out.append(found)
        source = source or src
    return "".join(out).strip()[:STORED_MAX], source


async def handle_translate(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """The worker's `translate_merged` job: the target is the `hd_merge` row."""
    assert job.target_id is not None
    async with workspace_session(sm, job.workspace_id) as s:
        merge = await repo.merge_by_id(s, job.target_id)
        if merge is None or merge["undone_at"] is not None:
            return None
        to = await repo.team_language(s)
        rows = await repo.untranslated_customer_copies(
            s, list(merge["copied_message_ids"]), to, TRANSLATE_MAX
        )
        secrets = secrets_in(str(row["body"] or "") for row in rows)
    raw: Any = None
    for i, row in enumerate(rows):
        body = str(row["body"] or "").strip()
        if not body or not rules.other_language(detect(body), to):
            continue  # already in the team's language
        text, source = await _translate(job.api, body, to, f"{job.key}:m{i}", secrets)
        if ai_text.unchanged(body, text):
            continue
        async with workspace_session(sm, job.workspace_id) as s:
            await repo.save_translation(s, job.workspace_id, row["id"], language=to, text_=text,
                                        source=source, action_id=job.action_id)  # fmt: skip
        raw = {"data": {}}
    return raw


@dataclass(frozen=True)
class Translated:
    language: str
    text: str
    source: str | None
    stored: bool  # False: already in that language, nothing stored


async def translate_message(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, message_id: UUID, to: str | None
) -> Translated:
    """One message (any kind) into `to` (default: the team's language), stored."""
    require(caller, Action.reply)
    async with workspace_session(sm, caller.workspace_id) as s:
        msg = await repo.message(s, message_id)
        if msg is None or msg["kind"] == "system":
            raise NotFound("Message not found.")
        await scope.check(s, caller, msg["ticket_id"], edit=False)
        try:
            to = ai_text.check_language(to) if to else await repo.team_language(s)
        except ai_text.BadAsk as exc:
            raise Invalid(str(exc)) from None
        stored = await repo.translation(s, message_id, to)
        if stored is not None:
            return Translated(to, str(stored["text"]), stored["source_language"], True)
        link = await ai_gate.require(s, cevanos, caller, Feature.cross_language)
        secrets = await _secrets(s, msg["ticket_id"])
    body = str(msg["body"] or "").strip()
    if not body:
        raise Invalid("This message has no text to translate.")

    keys: list[str] = []

    async def send(key: str) -> Any:
        keys.append(key)
        text, source = await _translate(link.api, body, to, key, secrets)
        return {"data": {"text": text, "from": source}}

    text, source = await ai.run(
        sm, caller, Feature.cross_language, send, ai_text.translation, ai_text.AI_ASSIST,
        ticket_id=msg["ticket_id"],
    )  # fmt: skip
    try:
        note = ai_text.untranslated(body, text, source, to)
    except ai_text.BadAnswer as exc:
        raise Unavailable(str(exc)) from None
    if note is not None:
        return Translated(to, body, source, False)
    async with workspace_session(sm, caller.workspace_id) as s:
        action_id = UUID(keys[0].removeprefix("ai:")) if keys else None
        await repo.save_translation(s, caller.workspace_id, message_id, language=to, text_=text,
                                    source=source, action_id=action_id)  # fmt: skip
        if source:
            await repo.fill_unknown_language(s, msg["ticket_id"], source.split("-")[0].lower())
    return Translated(to, text, source, True)


TRIAGED_KIND = "translate_triaged"  # AI Triage C23: the target is the customer's message


def agent_languages(skills: Sequence[str], language_skills: Mapping[str, str]) -> list[str]:
    """The languages an agent reads, from their skills and the workspace's map."""
    by_skill = {skill.lower(): code for code, skill in language_skills.items()}
    return list(dict.fromkeys(by_skill[s.lower()] for s in skills if s.lower() in by_skill))


async def handle_translated_for_agent(sm: Sessionmaker, job: ai_jobs.Job) -> Any:
    """AI Triage's automatic translation (C23, off unless an Admin turns it on): the
    customer's message into the assignee's language (from their skills), else the
    team's. Nothing when they already read it, or it is already stored."""
    assert job.target_id is not None
    async with workspace_session(sm, job.workspace_id) as s:
        msg = await repo.message(s, job.target_id)
        if msg is None or msg["kind"] != "customer":
            return None
        cfg = triage_rules.parse_settings(await triage_repo.settings(s))
        if not cfg.auto_translate:
            return None  # turned off since it was queued
        ticket = await triage_repo.ticket(s, msg["ticket_id"])
        if ticket is None or ticket["merged_into_id"] is not None:
            return None
        reads = (
            agent_languages(
                await signal_repo.member_skills(s, ticket["assignee_id"]), cfg.language_skills
            )
            if ticket["assignee_id"] is not None
            else []
        )
        to = reads[0] if reads else await repo.team_language(s)
        source = (ticket["language"] or "").split("-")[0].lower()
        if source and (source in reads or source == to.split("-")[0].lower()):
            return None
        if await repo.translation(s, job.target_id, to) is not None:
            return None
        secrets = await _secrets(s, msg["ticket_id"])
    body = str(msg["body"] or "").strip()
    # The language AI Triage found (queued only at TRANSLATE_AT); CeDesk's own check knows
    # only English and Hindi, so it decides only when the ticket has no language.
    if not body or not rules.other_language(source or detect(body), to):
        return None
    text, found = await _translate(job.api, body, to, job.key, secrets)
    if ai_text.unchanged(body, text):
        return None
    async with workspace_session(sm, job.workspace_id) as s:
        await repo.save_translation(s, job.workspace_id, job.target_id, language=to, text_=text,
                                    source=found, action_id=job.action_id)  # fmt: skip
    return {"data": {}}


HANDLERS: dict[str, ai_jobs.Handler] = {
    CHECK_KIND: handle_check,
    TRANSLATE_KIND: handle_translate,
    TRIAGED_KIND: handle_translated_for_agent,
}


# The team's language -----------------------------------------------------------------------


async def team_language(sm: Sessionmaker, caller: Caller) -> str:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await repo.team_language(s)


async def save_team_language(sm: Sessionmaker, caller: Caller, language: str) -> str:
    ai_admin.can_manage(caller)
    try:
        language = ai_text.check_language(language)
    except ai_text.BadAsk as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.save_team_language(s, caller.workspace_id, language, caller.member_id)
    return language
