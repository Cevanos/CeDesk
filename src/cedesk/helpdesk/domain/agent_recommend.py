"""Who could take this ticket (AI Triage C27). Pure, deterministic, suggest-only.

No AI ranks people (plan R5): AI Triage gives the ticket's intent and the skills it
needs; this module counts, from CeDesk's own data, who resolved tickets of that intent
lately, who has the skills, how their customers rated them and how busy they are now.
Nothing about agents is ever sent to Cevanos. A person picks; nothing is assigned here.

Never suggested: a deactivated member, a light agent, a role scoped to another team, an
agent on leave now, and anyone not (or no longer) in the ticket's team.

Score (0..1) = 0.40 history + 0.25 skills + 0.20 CSAT + 0.15 room, halved while the agent
is not available (offline, on a break, transfers only): they can still be picked, after
those who are.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from uuid import UUID

SHOWN = 3
HISTORY_DAYS = 90
W_HISTORY, W_SKILLS, W_CSAT, W_ROOM = 0.40, 0.25, 0.20, 0.15
AWAY_FACTOR = 0.5
STATUS_WORDS = {"on_break": "on a break", "transfers_only": "taking transfers only",
                "offline": "offline"}  # fmt: skip


@dataclass(frozen=True)
class Candidate:
    member_id: UUID
    name: str
    is_active: bool = True
    takes_tickets: bool = True
    fits_team: bool = True
    on_leave: bool = False
    status: str = "available"
    skills: frozenset[str] = frozenset()
    open_now: int = 0
    max_open: int = 0  # 0: no limit known (room counts as half)
    same_intent_resolved: int = 0  # in HISTORY_DAYS
    csat_avg: float | None = None  # 1..5, in HISTORY_DAYS
    csat_count: int = 0


@dataclass(frozen=True)
class Recommendation:
    member_id: UUID
    name: str
    score: float
    reasons: tuple[str, ...] = field(default_factory=tuple)


def why_not(c: Candidate) -> str | None:
    if not c.is_active:
        return "deactivated"
    if not c.takes_tickets:
        return "a light agent"
    if not c.fits_team:
        return "works on another team's tickets"
    if c.on_leave:
        return "on leave"
    return None


def recommend(
    candidates: Iterable[Candidate], *, intent: str | None,
    required_skills: Sequence[str] = (), shown: int = SHOWN,
) -> list[Recommendation]:  # fmt: skip
    """The best `shown` eligible candidates, best first (ties: fewer open tickets, then
    name). Empty when nobody is eligible."""
    eligible = [c for c in candidates if why_not(c) is None]
    most = max((c.same_intent_resolved for c in eligible), default=0)
    needed = frozenset(s.casefold() for s in required_skills)
    out: list[Recommendation] = []
    for c in eligible:
        reasons: list[str] = []
        history = c.same_intent_resolved / most if most else 0.0
        if c.same_intent_resolved and intent:
            reasons.append(f"resolved {c.same_intent_resolved} {intent} tickets in "
                           f"{HISTORY_DAYS} days")  # fmt: skip
        have = needed & frozenset(s.casefold() for s in c.skills)
        skills = len(have) / len(needed) if needed else 0.0
        if have:
            reasons.append("has the skill " + ", ".join(sorted(have)))
        elif needed:
            reasons.append("lacks the skill " + ", ".join(sorted(needed)))
        csat = (c.csat_avg - 1) / 4 if c.csat_avg is not None and c.csat_count else 0.5
        if c.csat_avg is not None and c.csat_count:
            reasons.append(f"CSAT {c.csat_avg:.1f} from {c.csat_count} ratings")
        room = max(0.0, 1 - c.open_now / c.max_open) if c.max_open > 0 else 0.5
        reasons.append(f"{c.open_now} open tickets")
        score = W_HISTORY * history + W_SKILLS * skills + W_CSAT * csat + W_ROOM * room
        if c.status != "available":
            score *= AWAY_FACTOR
            reasons.insert(0, STATUS_WORDS.get(c.status, c.status) + " now")
        out.append(Recommendation(c.member_id, c.name, round(score, 3), tuple(reasons)))
    by_open = {c.member_id: c.open_now for c in eligible}
    away = {c.member_id: c.status != "available" for c in eligible}
    out.sort(key=lambda r: (away[r.member_id], -r.score, by_open[r.member_id], r.name))
    return out[:shown]
