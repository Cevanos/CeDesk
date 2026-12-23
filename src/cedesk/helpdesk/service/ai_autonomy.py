"""How far the AI may go on its own (AI-native plan Feature 4), its proposals, and what
became of them (G6). Rules in domain/autonomy.py.

- `kinds` / `set_level`: the autonomy page. Raising a level needs `manage_ai` and a working
  Cevanos connection; lowering needs `manage_ai` or Supervisor and always works (rule 6).
  Audited (`autonomy_changed`).
- `level_now`: the stored level of a kind, for a feature deciding whether to ask Cevanos
  at all (Off: it doesn't).
- `propose`: what an AI feature calls with Cevanos's answer: checked by the guardrails,
  then `decide` picks the level: Suggest (shown, nothing queued), Ask first (waits for a
  person) or Automatic (carried out now by the AI, with only that action's rights, R7).
  Every one is logged (Feature A), blocked ones too.
- `approve` / `reject`: a person decides on a suggestion or proposal. Approve runs as that
  person; the level is read again first (rule 7). A reply or note may be edited before it
  goes: then it is the person's (no AI label) and its outcome is `edited`.
- `outcomes`: drafts and proposals used, edited, rejected, expired, undone.
- `expire_everywhere`: suggestions and proposals nobody acted on within 24 hours.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_log as log_rules
from cedesk.helpdesk.domain import autonomy as rules
from cedesk.helpdesk.domain import guardrails as rails_rules
from cedesk.helpdesk.domain.ai_features import AiState
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import AI_MEMBER, Caller
from cedesk.helpdesk.domain.permissions import Access, Action, Role
from cedesk.helpdesk.domain.reports import in_utc
from cedesk.helpdesk.repo import ai as repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import help_domain as help_domain_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import (
    ai_admin,
    ai_gate,
    audit,
    automation,
    messages,
    scope,
    ticket_tools,
    tickets,
)
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import (
    CevanosNotConnected,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    ServiceError,
)
from cedesk.helpdesk.service.members import require

TRACK_DAYS = 90
EXPIRE_AFTER = timedelta(hours=24)
NOT_FOUND = "AI suggestion not found."
CANT_RAISE = "Only an Admin (or a role with the AI right) can let the AI do more."
CANT_LOWER = "Your role can't change AI autonomy."
LOCKED = "Connect Cevanos first: without it, AI autonomy stays Off."
NOW_OFF = "AI autonomy for this kind of action was switched Off since: it can't run."
CHANGED = "Someone changed this setting since you loaded it: load it again."
NOT_WAITING = "This AI suggestion was decided already, or it expired."
TEXT_KINDS = frozenset({Kind.reply, Kind.note})
AI_SENDER = "AI assistant"


def _kind(name: str) -> Kind:
    try:
        return Kind(name)
    except ValueError:
        raise NotFound("No such kind of AI action.") from None


def _etag(updated_at: datetime | None) -> str:
    return f'"{updated_at.isoformat()}"' if updated_at else '"default"'


@dataclass(frozen=True)
class KindView:
    kind: str
    level: str  # stored
    effective_level: str  # what applies now: off without Cevanos or while AI is off
    max_level: str
    limits: dict[str, Any]
    locked: bool
    updated_at: datetime | None
    etag: str
    track_record: dict[str, Any]


def _track(row: Mapping[Any, Any] | None) -> dict[str, Any]:
    if row is None or not row["proposed"]:
        return {"proposed": 0, "unchanged_pct": None, "edited_pct": None,
                "rejected_pct": None, "expired_pct": None, "undone_pct": None}  # fmt: skip
    n = int(row["proposed"])

    def pct(key: str) -> float:
        return round(100 * int(row[key]) / n, 1)

    return {"proposed": n, "unchanged_pct": pct("used"), "edited_pct": pct("edited"),
            "rejected_pct": pct("rejected"), "expired_pct": pct("expired"),
            "undone_pct": pct("undone")}  # fmt: skip


async def _views(s: AsyncSession, cevanos: Cevanos | None, workspace_id: UUID) -> list[KindView]:
    state = await ai_gate.state(s, cevanos, workspace_id)
    locked = state in (AiState.not_connected, AiState.key_unreadable)
    stopped = locked or state is AiState.off
    rows = {r["kind"]: r for r in await repo.autonomy_rows(s)}
    since = datetime.now(UTC) - timedelta(days=TRACK_DAYS)
    tracks = {r["kind"]: r for r in await repo.track_record(s, since)}
    out = []
    for kind in Kind:
        row = rows.get(kind.value)
        level = rules.Level[row["level"]] if row else rules.DEFAULT
        limits = rules.parse_limits(row["limits"] if row else None)
        out.append(
            KindView(
                kind.value,
                level.name,
                "off" if stopped else level.name,
                rules.MAX_LEVEL[kind].name,
                rules.dump_limits(limits),
                locked,
                row["updated_at"] if row else None,
                _etag(row["updated_at"] if row else None),
                _track(tracks.get(kind.value)),
            )
        )
    return out


async def kinds(sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller) -> list[KindView]:
    ai_admin.can_read(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        return await _views(s, cevanos, caller.workspace_id)


async def set_level(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    caller: Caller,
    kind_name: str,
    *,
    level: str,
    limits: Mapping[str, Any] | None,
    if_match: str | None = None,
) -> KindView:
    kind = _kind(kind_name)
    if caller.api_key_id is not None:
        raise Forbidden(CANT_RAISE)
    try:
        new_level = rules.Level.of(level)
        rules.check_level(kind, new_level)
        new_limits = rules.parse_limits(limits)
    except rules.BadAutonomy as exc:
        raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.autonomy_row(s, kind.value, lock=True)
        if if_match is not None and if_match != _etag(row["updated_at"] if row else None):
            raise Conflict(CHANGED)
        old_level = rules.Level[row["level"]] if row else rules.DEFAULT
        old_limits = rules.parse_limits(row["limits"] if row else None)
        lowering = new_level < old_level and new_limits == old_limits
        same = new_level == old_level and new_limits == old_limits
        if not same:
            if lowering:
                if not (caller.can(Action.manage_ai) or caller.can(Action.approve)):
                    raise Forbidden(CANT_LOWER)
            else:
                if not caller.can(Action.manage_ai):
                    raise Forbidden(CANT_RAISE)
                if new_level > old_level:
                    state = await ai_gate.state(s, cevanos, caller.workspace_id)
                    if state in (AiState.not_connected, AiState.key_unreadable):
                        raise CevanosNotConnected(LOCKED)
            stored = rules.dump_limits(new_limits)
            await repo.save_autonomy(
                s, caller.workspace_id, kind.value, new_level.name, stored, caller.member_id
            )
            await audit.record(
                s, caller, Area.ai, "autonomy_changed", f"AI autonomy: {kind.value}",
                detail={"kind": kind.value,
                        "from": {"level": old_level.name, "limits": rules.dump_limits(old_limits)},
                        "to": {"level": new_level.name, "limits": stored}},
            )  # fmt: skip
        views = await _views(s, cevanos, caller.workspace_id)
    return next(v for v in views if v.kind == kind.value)


async def _stored(s: AsyncSession, kind: Kind) -> tuple[rules.Level, rules.Limits]:
    row = await repo.autonomy_row(s, kind.value)
    if row is None:
        return rules.DEFAULT, rules.Limits()
    return rules.Level[row["level"]], rules.parse_limits(row["limits"])


async def level_now(sm: Sessionmaker, workspace_id: UUID, kind: Kind) -> rules.Level:
    async with workspace_session(sm, workspace_id) as s:
        return (await _stored(s, kind))[0]


# Proposals


@dataclass(frozen=True)
class Proposed:
    action_id: UUID | None  # None: Off, nothing logged
    level: str
    state: str
    reasons: list[str] = field(default_factory=list)


def ai_caller(workspace_id: UUID, kind: Kind, action_id: UUID) -> Caller:
    """The AI acting by itself: only the rights this one kind of action needs (R7)."""
    needs = {Action.read_ticket}
    if kind is Kind.assign or kind is Kind.route:
        needs |= {Action.assign_others, Action.assign_self}
    if kind is not Kind.assign:
        needs |= {Action.change_fields}
    if kind is Kind.reply:
        needs |= {Action.reply}
    if kind is Kind.note:
        needs |= {Action.private_note}
    access = Access(Role.custom, frozenset(needs), role_name="Cevanos AI")
    return Caller(workspace_id, AI_MEMBER, Role.custom, AI_MEMBER, access=access,
                  ai_action_id=action_id)  # fmt: skip


async def _facts(s: AsyncSession, ticket_id: UUID, now: datetime) -> rules.Facts:
    row = await repo.ticket_facts(s, ticket_id)
    if row is None:
        raise NotFound("Ticket not found.")
    return rules.Facts(
        vip=bool(row["vip"]), sentiment=row["sentiment"],
        first_contact=bool(row["first_contact"]), reopen_count=int(row["reopen_count"]),
        team_id=row["team_id"], hour=now.hour, escalated=bool(row["escalated"]),
        ai_resolvable=bool(row["ai_resolvable"]),
    )  # fmt: skip


async def own_hosts(s: AsyncSession) -> list[str]:
    """The workspace's own help center host, when it has one (links there are fine)."""
    found = await help_domain_repo.get(s)
    return [str(found["domain"])] if found and found["status"] == "verified" else []


async def propose(
    sm: Sessionmaker,
    workspace_id: UUID,
    *,
    feature: str,
    kind: Kind,
    ticket_id: UUID,
    proposed: Mapping[str, Any],
    confidence: float,
    reason: str | None = None,
    sources: list[str] | None = None,
    amount: Decimal | None = None,
    currency: str | None = None,
    member_id: UUID | None = None,
    now: datetime | None = None,
    cap: str | None = None,
) -> Proposed:
    """`proposed`: `{"text": ...}` for a reply or note, `{"changes": {...}}` for a ticket
    change (as PATCH /tickets takes it), `{"into_id": ...}` for a merge, `{"amount",
    "currency"}` for a refund. `cap` (a level name): the highest level this one proposal
    may get, whatever the kind's level (AI Triage: its mode, its confidence, a person's
    value nearby); the stricter wins, never the other way."""
    now = now or datetime.now(UTC)
    body = dict(proposed)
    async with workspace_session(sm, workspace_id) as s:
        stored, limits = await _stored(s, kind)
        if stored is rules.Level.off:
            return Proposed(None, "off", "off")
        rails = rails_rules.parse(await repo.guardrails(s))
        facts = await _facts(s, ticket_id, now)
        problems: list[str] = []
        if kind in TEXT_KINDS:
            checked = rails_rules.check_reply(
                str(body.get("text") or ""), rails, own_hosts=await own_hosts(s)
            )
            body["text"] = checked.text
            problems = checked.problems
        elif kind not in {Kind.merge, Kind.refund} and not isinstance(body.get("changes"), dict):
            problems = ["no_changes"]
        if problems:
            action = await repo.log_action(
                s, workspace_id, feature=feature, kind=kind.value, state="blocked", now=now,
                ticket_id=ticket_id, member_id=member_id, autonomy=stored.name, reason=reason,
                confidence=confidence, sources=sources, proposed=body,
                error="Blocked by the AI safety checks: " + ", ".join(problems),
            )  # fmt: skip
            return Proposed(action, stored.name, "blocked", problems)
        decision = rules.decide(
            kind, stored, limits, rails, facts,
            rules.Proposal(confidence=confidence, amount=amount, currency=currency),
        )  # fmt: skip
        if cap is not None and decision.level > rules.Level[cap]:
            decision = rules.Decision(
                rules.Level[cap], decision.stored, [*decision.reasons, "capped"]
            )
        state = {
            rules.Level.suggest: "suggested",
            rules.Level.ask_first: "awaiting_approval",
            rules.Level.automatic: "executing",
        }[decision.level]
        action = await repo.log_action(
            s, workspace_id, feature=feature, kind=kind.value, state=state, now=now,
            ticket_id=ticket_id, member_id=member_id, autonomy=decision.level.name,
            reason=reason, confidence=confidence, sources=sources, proposed=body,
            target={"lowered": decision.reasons} if decision.reasons else None,
            reversible=log_rules.reversible(kind.value),
        )  # fmt: skip
    if decision.level is not rules.Level.automatic:
        return Proposed(action, decision.level.name, state, decision.reasons)
    caller = ai_caller(workspace_id, kind, action)
    try:
        await _carry_out(sm, caller, kind, ticket_id, action, body, text=None)
    except ServiceError as exc:
        async with workspace_session(sm, workspace_id) as s:
            await repo.finish_proposal(s, action, state="failed", now=datetime.now(UTC),
                                       error=exc.message)  # fmt: skip
        return Proposed(action, "automatic", "failed")
    return Proposed(action, "automatic", "done")


async def _carry_out(
    sm: Sessionmaker,
    caller: Caller,
    kind: Kind,
    ticket_id: UUID,
    action_id: UUID,
    body: Mapping[str, Any],
    *,
    text: str | None,
) -> None:
    """Does it, as `caller` (the approving person, or the AI), then logs `done` with the
    values before and after, verified by reading the ticket back (R6)."""
    now = datetime.now(UTC)
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    outcome: str | None = None
    if kind in log_rules.TICKET_KINDS:
        changes = dict(body["changes"])
        keys = log_rules.KEYS[kind]
        field_keys = frozenset(dict(changes.get("fields") or {}))
        async with workspace_session(sm, caller.workspace_id) as s:
            row = await ticket_repo.ticket_detail(s, ticket_id)
            if row is None:
                raise NotFound("Ticket not found.")
            before = log_rules.snapshot(row, keys, field_keys)
        await tickets.change_ticket(sm, caller, ticket_id, _typed(changes))
        async with workspace_session(sm, caller.workspace_id) as s:
            row = await ticket_repo.ticket_detail(s, ticket_id)
            assert row is not None
            after = log_rules.snapshot(row, keys, field_keys)
        outcome = "used"
    elif kind in TEXT_KINDS:
        written = str(body["text"])
        sent = written if text is None else text.strip()
        outcome = rules.outcome(written, sent)
        await _post(sm, caller, kind, ticket_id, action_id, sent, ai_wrote=outcome == "used")
    elif kind is Kind.merge:
        await ticket_tools.merge(sm, caller, ticket_id, UUID(str(body["into_id"])))
        outcome = "used"
    else:  # a refund: CeDesk never moves money (R8); the person issues it in the store
        outcome = "used"
    async with workspace_session(sm, caller.workspace_id) as s:
        verified = True
        if before is not None and after is not None:
            row = await ticket_repo.ticket_detail(s, ticket_id)
            try:
                log_rules.undo_changes(before, after, row or {})
            except log_rules.ChangedSince:
                verified = False
        await repo.finish_proposal(
            s, action_id, state="done", now=now, before=before, after=after,
            reversible=log_rules.reversible(kind.value), verified=verified,
        )  # fmt: skip
        if outcome is not None:
            await repo.set_outcome(s, action_id, outcome, now)


async def _post(
    sm: Sessionmaker,
    caller: Caller,
    kind: Kind,
    ticket_id: UUID,
    action_id: UUID,
    text: str,
    *,
    ai_wrote: bool,
) -> None:
    async with workspace_session(sm, caller.workspace_id) as s:
        _, label_text = await repo.undo_settings(s)
    label = log_rules.label(label_text) if ai_wrote else None
    if caller.ai_action_id is None:  # a person sends it
        await messages.post_message(
            sm, caller, ticket_id,
            kind=messages.MessageKind.reply if kind is Kind.reply else messages.MessageKind.note,
            body=text, ai=messages.AiSent(action_id, label),
        )  # fmt: skip
        return
    async with workspace_session(sm, caller.workspace_id) as s:  # the AI by itself
        await ticket_repo.lock_ticket(s, ticket_id)
        detail = await ticket_repo.ticket_detail(s, ticket_id)
        if detail is None:
            raise NotFound("Ticket not found.")
        if kind is Kind.note:
            message_id = await ticket_repo.insert_message(
                s, workspace_id=caller.workspace_id, ticket_id=ticket_id, kind="note",
                body=text, author_member_id=None, author_name=AI_SENDER,
            )  # fmt: skip
        else:
            message_id = await automation.post_workspace_reply(
                s, caller.workspace_id, detail, text, AI_SENDER, automatic=False, ai_label=label
            )
        await repo.link_message(s, message_id, action_id, sent_by_ai=True)


_IDS = ("type_id", "team_id", "assignee_id")


def _typed(changes: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(changes)
    for key in _IDS:
        if key in out and out[key] is not None:
            out[key] = UUID(str(out[key]))
    return out


async def approve(
    sm: Sessionmaker, caller: Caller, action_id: UUID, *, text: str | None = None
) -> RowMapping:
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.log_entry(s, action_id, lock=True)
        if row is None or row["ticket_id"] is None:
            raise NotFound(NOT_FOUND)
        require(caller, Action.read_ticket)
        await scope.check(s, caller, row["ticket_id"], edit=True)
        if row["state"] not in ("suggested", "awaiting_approval"):
            raise Conflict(NOT_WAITING)
        kind = _kind(row["kind"])
        if text is not None and kind not in TEXT_KINDS:
            raise Invalid("Only a reply or a note can be edited before it goes.")
        stored, _ = await _stored(s, kind)
        if stored is rules.Level.off:  # rule 7: read again at the moment it runs
            raise Conflict(NOW_OFF)
        await repo.claim_proposal(s, action_id, caller.member_id, now)
        # A reply from a draft (Feature 2) goes from here now: the draft can't be sent again.
        await repo.close_draft_of(s, action_id, state="used", member_id=caller.member_id,
                                  now=now)  # fmt: skip
    try:
        await _carry_out(sm, caller, kind, row["ticket_id"], action_id, row["proposed"] or {},
                         text=text)  # fmt: skip
    except ServiceError as exc:
        async with workspace_session(sm, caller.workspace_id) as s:
            await repo.finish_proposal(s, action_id, state="failed", now=datetime.now(UTC),
                                       error=exc.message)  # fmt: skip
        raise
    async with workspace_session(sm, caller.workspace_id) as s:
        found = await repo.log_entry(s, action_id)
    assert found is not None
    return found


async def reject_in(
    s: AsyncSession, caller: Caller, action_id: UUID, *, reason: str | None, now: datetime
) -> None:
    """Inside the caller's transaction, the action row locked already (`log_entry(lock)`)."""
    done = await repo.finish_proposal(
        s, action_id, state="rejected", now=now, decided_by=caller.member_id,
        from_states=("suggested", "awaiting_approval"),
    )  # fmt: skip
    if not done:
        raise Conflict(NOT_WAITING)
    await repo.set_outcome(s, action_id, "rejected", now, reason)
    await repo.close_draft_of(s, action_id, state="rejected", member_id=caller.member_id,
                              now=now, reason="other", note=reason)  # fmt: skip


async def reject(
    sm: Sessionmaker, caller: Caller, action_id: UUID, *, reason: str | None
) -> RowMapping:
    now = datetime.now(UTC)
    reason = (reason or "").strip()[:300] or None
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.log_entry(s, action_id, lock=True)
        if row is None or row["ticket_id"] is None:
            raise NotFound(NOT_FOUND)
        require(caller, Action.read_ticket)
        await scope.check(s, caller, row["ticket_id"], edit=False)
        await reject_in(s, caller, action_id, reason=reason, now=now)
        found = await repo.log_entry(s, action_id)
    assert found is not None
    return found


async def outcomes(
    sm: Sessionmaker, caller: Caller, *, start: datetime | None, end: datetime | None,
    group_by: str,
) -> list[dict[str, Any]]:  # fmt: skip
    ai_admin.can_read(caller)
    if group_by not in ("kind", "team"):
        raise Invalid("`group_by`: kind or team.")
    end = in_utc(end) or datetime.now(UTC)
    start = in_utc(start) or end - timedelta(days=30)
    if start >= end:
        raise Invalid("`from` must be before `to`.")
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.outcomes(s, start, end, group_by)
    return [{"group": r["grp"], **{k: int(r[k]) for k in
             ("proposed", "used", "edited", "rejected", "expired", "undone", "open")}}
            for r in rows]  # fmt: skip


async def expire_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for ws in ids:
        async with workspace_session(sm, ws) as s:
            gone += await repo.expire_waiting(s, now - EXPIRE_AFTER, now)
            gone += await repo.expire_drafts(s, now - EXPIRE_AFTER)  # Feature 2
    return gone
