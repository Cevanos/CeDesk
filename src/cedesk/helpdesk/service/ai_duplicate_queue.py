"""Queues the cross-language duplicate checks (AI-native plan Feature 13). No Cevanos call
here: one `hd_ai_duplicate_check` row and one `duplicate_check` job per pair the keywords
can't judge (domain/duplicates.py rule 1), inside the caller's transaction.

- `pairs`: for the possible-duplicates panel: each candidate that needs the AI, with its
  stored answer for what would be sent now, queued when there is none (and the workspace
  has a working connection with AI on).
- `after_merge`: inside the merge's transaction: the target's language becomes the
  language of the customer's newest message (rule 8), and, when the two tickets were in
  different languages, the `translate_merged` job is queued.
- `after_customer_message`: a new ticket or a customer reply, when the customer has another
  open ticket in another language: the same, for that ticket.

Kept apart from service/ai_cross_language.py, which runs the jobs: ticket and message
services import this, and must not import the AI services.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import duplicates as rules
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.ai_triage_signals import outbound, secrets_in
from cedesk.helpdesk.domain.triage import language as detect
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import ai_cross_language as repo
from cedesk.helpdesk.repo import issues as issues_repo

JOB_KIND = "duplicate_check"
TRANSLATE_KIND = "translate_merged"


@dataclass(frozen=True)
class Pair:
    other_id: UUID
    check: rules.Check | None  # the stored answer for what would be sent now
    pending: bool  # queued or running


def _body(first: RowMapping, second: RowMapping) -> dict[str, object]:
    def one(row: RowMapping) -> dict[str, object]:
        texts = [str(row["first_text"] or "")]
        if row["last_id"] is not None and row["last_id"] != row["first_id"]:
            texts.append(str(row["last_text"] or ""))
        secrets = secrets_in([str(row["subject"]), *texts])
        side = rules.side(outbound(str(row["subject"]), secrets),
                          [outbound(t, secrets) for t in texts], row["language"])  # fmt: skip
        return side

    return {"a": one(first), "b": one(second)}


async def _may_queue(s: AsyncSession) -> bool:
    """A connection and AI on. Down, out of credits or capped: the job waits or is
    skipped by the runner, as every AI job."""
    if not await ai_repo.has_connection(s):
        return False
    settings = await ai_repo.settings(s)
    return not (settings is not None and settings["off"])


async def pairs(
    s: AsyncSession,
    workspace_id: UUID,
    ticket: rules.Facts,
    candidates: Sequence[tuple[rules.Facts, rules.Match]],
    *,
    again: bool = False,
) -> list[Pair]:
    """`candidates` newest first, with their keyword match. `again`: ask the stored ones
    again too ("ask again now")."""
    wanted = [(f, m) for f, m in candidates if rules.needs_ai_check(ticket, f, m)]
    wanted = wanted[: rules.AI_CANDIDATES_MAX]
    if not wanted:
        return []
    texts = await repo.customer_texts(s, [ticket.id, *(f.id for f, _ in wanted)])
    me = texts.get(ticket.id)
    if me is None or me["contact_erased_at"] is not None:
        return []
    keys: dict[UUID, tuple[UUID, UUID, str, Mapping[str, object]]] = {}
    for other, _ in wanted:
        row = texts.get(other.id)
        if row is None:
            continue
        a, b = rules.pair(ticket.id, other.id)
        body = _body(me, row) if a == ticket.id else _body(row, me)
        keys[other.id] = (a, b, rules.input_hash(body), body)
    stored = await repo.checks(s, [(a, b, h) for a, b, h, _ in keys.values()])
    may = None
    found: list[Pair] = []
    for other_id, (a, b, h, sent) in keys.items():
        found_row = stored.get((a, b))
        if found_row is not None and not again:
            if found_row["state"] == "done":
                check = _check(found_row)
                found.append(Pair(other_id, check, pending=False))
            else:
                found.append(Pair(other_id, None, pending=found_row["state"] == "waiting"))
            continue
        if may is None:
            may = await _may_queue(s)
        if not may:
            found.append(Pair(other_id, None, pending=False))
            continue
        check_id = await repo.add_check(s, workspace_id, a, b, h, sent, again=again)
        if check_id is not None:
            await ai_repo.enqueue(
                s, workspace_id, feature=Feature.cross_language.value, kind=JOB_KIND,
                target_id=check_id, dedupe_key=f"{JOB_KIND}:{check_id}",
                run_after=datetime.now(UTC),
            )  # fmt: skip
        found.append(Pair(other_id, None, pending=check_id is not None or found_row is not None))
    return found


def _check(row: RowMapping) -> rules.Check:
    return rules.Check(bool(row["same_problem"]), float(row["confidence"]), row["reason"],
                       _langs(row["languages"]))  # fmt: skip


def _langs(raw: object) -> tuple[str | None, str | None]:
    items = list(raw) if isinstance(raw, list | tuple) else []
    items += [None, None]
    return (items[0], items[1])


async def after_customer_message(s: AsyncSession, workspace_id: UUID, ticket_id: UUID) -> int:
    """How many checks were queued for this ticket (rule 6)."""
    if not await _may_queue(s):
        return 0
    days = await issues_repo.window_days(s)
    if not await repo.other_language_tickets(s, ticket_id, days):
        return 0
    row = await issues_repo.facts(s, ticket_id)
    if row is None:
        return 0
    found = await issues_repo.candidates(
        s, row, days=days, limit=rules.CANDIDATES_MAX, visible_team=None
    )
    ticket = facts(row)
    scored = [(facts(r), rules.score(ticket, facts(r))) for r in found]
    queued = await pairs(s, workspace_id, ticket, scored)
    return sum(1 for p in queued if p.pending)


def facts(row: RowMapping) -> rules.Facts:
    return rules.Facts(
        id=row["id"],
        subject=str(row["subject"]),
        topic=row["topic"],
        channel=str(row["channel"]),
        orders=rules.order_numbers([row["subject"], row["first_text"]], row["fields"]),
        language=row["language"],
        intent=row.get("ai_intent"),
    )


async def after_merge(
    s: AsyncSession,
    workspace_id: UUID,
    *,
    merge_id: UUID,
    target_id: UUID,
    languages: tuple[str | None, str | None],
) -> str | None:
    """The line for the target ("Customer wrote in Hindi and English; replies in Hindi
    (newest)"), or None when the tickets were in one language. No AI call here."""
    if not rules.other_language(*languages):
        return None
    texts = await repo.customer_texts(s, [target_id])
    row = texts.get(target_id)
    newest = detect(str(row["last_text"] or "")) if row is not None else None
    if newest is not None:
        await repo.set_ticket_language(s, target_id, newest)
    if await _may_queue(s):
        await ai_repo.enqueue(
            s, workspace_id, feature=Feature.cross_language.value, kind=TRANSLATE_KIND,
            target_id=merge_id, dedupe_key=f"{TRANSLATE_KIND}:{merge_id}",
            run_after=datetime.now(UTC),
        )  # fmt: skip
    if newest is None:
        return None
    return rules.merge_line([c for c in languages if c], newest)
