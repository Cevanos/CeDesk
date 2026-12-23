"""Triage old tickets (AI Triage C33). Pure, no database.

An Admin picks a range of creation dates and sees an *estimate* first: how many tickets
and the credits they would cost (tickets x the average of this workspace's last
ESTIMATE_BASIS live runs; no estimate without live runs). They confirm (audited); the
worker then queues the tickets oldest first, at most PER_HOUR an hour (a fifth of what
the AI job runner can do) and never while live triage work waits. Stop at any time;
resume from where it stopped.

On the business's own AI key (own-key plan) the estimate is in calls and tokens instead
of credits (the average tokens per call of the key's last USAGE_DAYS days), with how many
days the key's daily limit needs: a backfill uses at most OWN_KEY_SHARE of that limit a
day, so new tickets are always triaged.

Observe-only: each run is stored (trigger `backfill`), shown in reports, and changes
nothing on the ticket: no fields, no rules, no notifications. Left out: merged tickets,
tickets whose customer was erased, tickets AI Triage already ran on, and imported
tickets unless the Admin ticks them.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

ESTIMATE_BASIS = 1000
RANGE_DAYS_MAX = 365
TICKETS_MAX = 50_000
PER_HOUR = 360  # 20 % of 5 jobs a workspace every 10 s (the AI job runner's pace)
PER_PASS = 20
OWN_KEY_SHARE = 0.8  # of the own key's daily limit a backfill may use; the rest: new tickets


class BackfillError(ValueError):
    pass


@dataclass(frozen=True)
class Range:
    start: datetime
    end: datetime
    include_imported: bool = False


def check(body: Any, now: datetime) -> Range:
    if not isinstance(body, dict):
        raise BackfillError("Send {start, end, include_imported}.")
    try:
        start = datetime.fromisoformat(str(body.get("start")))
        end = datetime.fromisoformat(str(body.get("end")))
    except ValueError:
        raise BackfillError("`start` and `end` are ISO dates such as 2026-01-01.") from None
    if start.tzinfo is None or end.tzinfo is None:
        raise BackfillError("`start` and `end` need a time zone (e.g. 2026-01-01T00:00:00Z).")
    if not start < end:
        raise BackfillError("`start` is before `end`.")
    if end > now + timedelta(minutes=5):
        raise BackfillError("`end` can't be in the future.")
    if end - start > timedelta(days=RANGE_DAYS_MAX):
        raise BackfillError(f"At most {RANGE_DAYS_MAX} days at a time.")
    imported = body.get("include_imported", False)
    if not isinstance(imported, bool):
        raise BackfillError("`include_imported` is true or false.")
    return Range(start, end, imported)


@dataclass(frozen=True)
class Estimate:
    tickets: int
    credits: Decimal | None  # None: no live runs yet to estimate from
    per_ticket: Decimal | None
    basis: int  # how many live runs the average came from
    hours: float  # at PER_HOUR, if nothing else waits
    engine: str = "cevanos"  # cevanos | own_key
    tokens: int | None = None  # own key: None until the key has made calls
    tokens_per_ticket: int | None = None
    days: int | None = None  # own key: days the daily limit needs (OWN_KEY_SHARE of it)

    def view(self) -> dict[str, Any]:
        return {
            "tickets": self.tickets,
            "engine": self.engine,
            "credits": float(self.credits) if self.credits is not None else None,
            "per_ticket": float(self.per_ticket) if self.per_ticket is not None else None,
            "tokens": self.tokens,
            "tokens_per_ticket": self.tokens_per_ticket,
            "days": self.days,
            "basis_runs": self.basis,
            "hours": self.hours,
            "is_estimate": True,
            "too_many": self.tickets > TICKETS_MAX,
        }


def estimate(tickets: int, average: Decimal | None, basis: int) -> Estimate:
    per = round(Decimal(average), 4) if average is not None and basis else None
    credits = round(per * tickets, 2) if per is not None else None
    return Estimate(tickets, credits, per, basis, round(tickets / PER_HOUR, 1))


def own_key_daily(daily_limit: int) -> int:
    """How many backfill calls a day the own key's limit leaves (at least 1)."""
    return max(1, math.floor(daily_limit * OWN_KEY_SHARE))


def own_key_estimate(tickets: int, tokens: int, calls: int, daily_limit: int) -> Estimate:
    """On the own key: `tokens` over `calls` (successful) is the average per ticket."""
    per = round(tokens / calls) if calls > 0 and tokens > 0 else None
    return Estimate(
        tickets, None, None, calls, round(tickets / PER_HOUR, 1), engine="own_key",
        tokens=per * tickets if per is not None else None, tokens_per_ticket=per,
        days=math.ceil(tickets / own_key_daily(daily_limit)) if tickets else 0,
    )  # fmt: skip


def own_key_room(calls_today: int, waiting: int, daily_limit: int) -> int:
    """How many more a backfill may queue today on the own key: its share of the daily
    limit less today's calls and the backfill jobs not run yet."""
    return max(0, own_key_daily(daily_limit) - calls_today - waiting)


def room(queued_last_hour: int) -> int:
    """How many tickets this pass may queue."""
    return max(0, min(PER_PASS, PER_HOUR - queued_last_hour))
