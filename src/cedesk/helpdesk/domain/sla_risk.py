"""SLA breach risk (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C20). Pure; no AI call.

A worker pass every few minutes asks, for each open ticket whose SLA clock runs: will it
probably be answered in time? The estimate (`eta`) is the team's median time to meet this
clock over the last 30 days (from `hd_sla_outcome`), stretched by the work in front of it
(open tickets of the team due earlier, shared by the agents free now) and by the AI's
complexity (C19, only when AI Triage gave one). Compared with the time left:

- `high`: the estimate is at or past the deadline;
- `medium`: it uses 70 % or more of the time left, or there is no history yet;
- `low`: comfortably in time.

A paused clock (the ticket waits on the customer) or a breached one is not scored: the
breach alert already covers it. The estimate is a planning aid shown with its factors, not
a promise.
"""

from dataclasses import dataclass
from enum import StrEnum

MEDIUM_AT = 0.7
NO_HISTORY_MINUTES = 240.0  # used only to show an estimate when the team has no history
MIN_HISTORY = 5  # outcomes needed before the median counts
QUEUE_WEIGHT = 0.25  # each ticket ahead, per free agent, costs a quarter of the median
COMPLEXITY_FACTOR = {"simple": 0.7, "standard": 1.0, "complex": 1.5}
EVERY_SECONDS = 300
TICKETS_PER_PASS = 2_000


class Risk(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"


@dataclass(frozen=True)
class Inputs:
    time_left_minutes: float  # until the running clock's deadline
    median_minutes: float | None  # the team's median for this clock, 30 days
    history: int  # how many outcomes the median comes from
    queue_ahead: int  # the team's open tickets due earlier
    agents_free: int  # the team's agents available now
    complexity: str | None = None


@dataclass(frozen=True)
class Estimate:
    risk: Risk
    eta_minutes: int
    time_left_minutes: int
    factors: tuple[str, ...]


def estimate(i: Inputs) -> Estimate | None:
    """None: nothing to score (the deadline passed: the breach alert handles it)."""
    if i.time_left_minutes <= 0:
        return None
    factors: list[str] = []
    known = i.median_minutes is not None and i.history >= MIN_HISTORY
    base = float(i.median_minutes) if known and i.median_minutes is not None else NO_HISTORY_MINUTES
    if not known:
        factors.append("no history yet")
    mult = COMPLEXITY_FACTOR.get(i.complexity or "", 1.0)
    if i.complexity in ("simple", "complex"):
        factors.append(f"{i.complexity} (AI)")
    agents = max(i.agents_free, 1)
    wait = base * QUEUE_WEIGHT * i.queue_ahead / agents
    if i.queue_ahead:
        factors.append(f"queue {i.queue_ahead}")
    if i.agents_free == 0:
        factors.append("nobody available now")
    eta = base * mult + wait
    if eta >= i.time_left_minutes:
        risk = Risk.high
    elif not known or eta >= MEDIUM_AT * i.time_left_minutes:
        risk = Risk.medium
    else:
        risk = Risk.low
    return Estimate(risk, round(eta), round(i.time_left_minutes), tuple(factors))
