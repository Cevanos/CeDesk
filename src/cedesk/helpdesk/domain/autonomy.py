"""How far the AI may go on its own, per kind of action (AI-native plan Feature 4). Pure.

Levels, lowest first:
- `off`: Cevanos isn't asked.
- `suggest`: shown to the agent, nothing queued (the default for every kind, D3).
- `ask_first`: a proposal waits for a person; it runs as that person when approved.
- `automatic`: runs by itself, logged and undoable.

`refund` and `merge` go no higher than `ask_first`; money is never moved by CeDesk (R8).

Limits per kind (`limits`): `min_confidence` (0.8 by default for Automatic), `max_amount`
+ `currency`, `never_vip`, `never_negative`, `never_first_contact`, `max_reopens`, `teams`
(Automatic only on these teams' tickets), `hours` (Automatic only between these UTC hours),
`only_ai_resolvable` (AI Triage C29, replies only: Automatic only when the latest triage
found the ticket one AI can resolve; it can only lower a level, never raise one).
The workspace's guardrails (G4) apply too. A failed limit lowers Automatic one step, to
Ask first: a person decides (rule 4). `decide` is the only place the level is chosen, and
it is called again at the moment of execution (rule 7).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from enum import IntEnum
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain import guardrails as g
from cedesk.helpdesk.domain.ai_log import Kind


class Level(IntEnum):
    off = 0
    suggest = 1
    ask_first = 2
    automatic = 3

    @classmethod
    def of(cls, name: str) -> "Level":
        try:
            return cls[name]
        except KeyError:
            raise BadAutonomy(f"`level`: one of {', '.join(n.name for n in cls)}.") from None


DEFAULT = Level.suggest
MAX_LEVEL: dict[Kind, Level] = {k: Level.automatic for k in Kind} | {
    Kind.refund: Level.ask_first,
    Kind.merge: Level.ask_first,
}
MIN_CONFIDENCE = 0.8
LIMIT_KEYS = frozenset(
    {"min_confidence", "max_amount", "currency", "never_vip", "never_negative",
     "never_first_contact", "max_reopens", "teams", "hours", "never_escalated",
     "only_ai_resolvable"}
)  # fmt: skip


class BadAutonomy(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    min_confidence: float = MIN_CONFIDENCE
    max_amount: Decimal | None = None
    currency: str | None = None
    never_vip: bool | None = None  # None: the workspace's guardrail decides
    never_negative: bool | None = None
    never_first_contact: bool | None = None
    max_reopens: int | None = None
    teams: tuple[UUID, ...] = ()  # empty: every team
    hours: tuple[int, int] | None = None  # [from, to) in UTC; to < from wraps midnight
    # AI Triage C15: never act alone on an escalated ticket. None: on for replies, off for
    # the rest (a reply is what a legal threat or a churn risk must not get from AI alone).
    never_escalated: bool | None = None
    # AI Triage C29: replies go out alone only on tickets the latest triage found eligible.
    only_ai_resolvable: bool | None = None


def parse_limits(raw: Mapping[str, Any] | None) -> Limits:
    if not raw:
        return Limits()
    unknown = set(raw) - LIMIT_KEYS
    if unknown:
        raise BadAutonomy(f"Unknown limit: {', '.join(sorted(unknown))}.")
    found: dict[str, Any] = {}
    if raw.get("min_confidence") is not None:
        value = raw["min_confidence"]
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
            raise BadAutonomy("`min_confidence`: 0 to 1.")
        found["min_confidence"] = float(value)
    for name in ("never_vip", "never_negative", "never_first_contact", "never_escalated",
                 "only_ai_resolvable"):  # fmt: skip
        if raw.get(name) is not None:
            if not isinstance(raw[name], bool):
                raise BadAutonomy(f"`{name}`: true or false.")
            found[name] = raw[name]
    if raw.get("max_reopens") is not None:
        value = raw["max_reopens"]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise BadAutonomy("`max_reopens`: 0 to 100.")
        found["max_reopens"] = value
    money = {k: raw[k] for k in ("max_amount", "currency") if raw.get(k) is not None}
    if money:
        try:
            rails = g.parse(money)
        except g.BadGuardrails as exc:
            raise BadAutonomy(str(exc)) from None
        found["max_amount"], found["currency"] = rails.max_amount, rails.currency
    teams = raw.get("teams") or []
    if not isinstance(teams, list) or len(teams) > 100:
        raise BadAutonomy("`teams`: a list of team ids.")
    try:
        found["teams"] = tuple(sorted({UUID(str(t)) for t in teams}, key=str))
    except ValueError:
        raise BadAutonomy("`teams`: a list of team ids.") from None
    hours = raw.get("hours")
    if hours is not None:
        if (
            not isinstance(hours, list) or len(hours) != 2
            or any(isinstance(h, bool) or not isinstance(h, int) or not 0 <= h <= 23 for h in hours)
            or hours[0] == hours[1]
        ):  # fmt: skip
            raise BadAutonomy("`hours`: [from, to], whole UTC hours 0 to 23, not equal.")
        found["hours"] = (hours[0], hours[1])
    return Limits(**found)


def dump_limits(limits: Limits) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if limits.min_confidence != MIN_CONFIDENCE:
        out["min_confidence"] = limits.min_confidence
    if limits.max_amount is not None:
        out["max_amount"], out["currency"] = str(limits.max_amount), limits.currency
    for name in ("never_vip", "never_negative", "never_first_contact", "max_reopens",
                 "never_escalated", "only_ai_resolvable"):  # fmt: skip
        if getattr(limits, name) is not None:
            out[name] = getattr(limits, name)
    if limits.teams:
        out["teams"] = [str(t) for t in limits.teams]
    if limits.hours is not None:
        out["hours"] = list(limits.hours)
    return out


def check_level(kind: Kind, level: Level) -> None:
    if level > MAX_LEVEL[kind]:
        raise BadAutonomy(
            f"{kind.value} goes no higher than {MAX_LEVEL[kind].name}: money and merges "
            "always need a person."
        )


@dataclass(frozen=True)
class Facts:
    """The ticket, as `decide` needs it."""

    vip: bool = False
    sentiment: str | None = None
    first_contact: bool = False
    reopen_count: int = 0
    team_id: UUID | None = None
    hour: int = 12  # now, UTC
    escalated: bool = False  # AI Triage C15
    ai_resolvable: bool = False  # AI Triage C29: the latest applied run found it eligible


@dataclass(frozen=True)
class Proposal:
    confidence: float = 0.0
    amount: Decimal | None = None
    currency: str | None = None


@dataclass(frozen=True)
class Decision:
    level: Level
    stored: Level
    reasons: list[str] = field(default_factory=list)  # why it was lowered


def _in_hours(hour: int, hours: tuple[int, int]) -> bool:
    start, end = hours
    return start <= hour < end if start < end else hour >= start or hour < end


def decide(
    kind: Kind,
    stored: Level,
    limits: Limits,
    rails: g.Guardrails,
    facts: Facts,
    proposal: Proposal,
) -> Decision:
    """The level this one action gets: never above the stored level or the kind's cap."""
    level = min(stored, MAX_LEVEL[kind])
    if level < Level.automatic:
        return Decision(level, stored)
    merged = g.Guardrails(
        never_vip=rails.never_vip if limits.never_vip is None else limits.never_vip,
        never_negative=(
            rails.never_negative if limits.never_negative is None else limits.never_negative
        ),
        never_first_contact=(
            rails.never_first_contact
            if limits.never_first_contact is None
            else limits.never_first_contact
        ),
        max_reopens=rails.max_reopens if limits.max_reopens is None else limits.max_reopens,
    )
    reasons = g.alone(
        g.TicketFacts(facts.vip, facts.sentiment, facts.first_contact, facts.reopen_count),
        merged,
    )
    if proposal.confidence < limits.min_confidence:
        reasons.append("low_confidence")
    if proposal.amount is not None:
        cap = limits if limits.max_amount is not None else rails
        within = g.Guardrails(max_amount=cap.max_amount, currency=cap.currency)
        if not g.check_amount(proposal.amount, proposal.currency or "", within):
            reasons.append("amount")
    if limits.teams and facts.team_id not in limits.teams:
        reasons.append("team")
    if limits.hours is not None and not _in_hours(facts.hour, limits.hours):
        reasons.append("hours")
    never_escalated = (
        kind is Kind.reply if limits.never_escalated is None else limits.never_escalated
    )
    if facts.escalated and never_escalated:
        reasons.append("escalated")
    if kind is Kind.reply and limits.only_ai_resolvable and not facts.ai_resolvable:
        reasons.append("not_ai_resolvable")
    if reasons:
        return Decision(Level.ask_first, stored, reasons)
    return Decision(Level.automatic, stored)


# Draft outcomes (G6)

USED_MAX_CHANGE = 0.02  # at most 2 % changed: sent as the AI wrote it


def outcome(draft: str, sent: str) -> str:
    """`used` (sent unchanged, or nearly) or `edited`."""
    a, b = " ".join(draft.split()), " ".join(sent.split())
    if a == b:
        return "used"
    changed = 1 - SequenceMatcher(None, a, b, autojunk=False).ratio()
    return "used" if changed <= USED_MAX_CHANGE else "edited"
