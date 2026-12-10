"""How AI work runs (AI-native plan 3.2, 3.4, 3.7). Pure: no database, no clock of its own.

- **Health.** CeDesk keeps, per workspace, whether Cevanos answers. 3 failed calls (down,
  slow, 5xx) within 5 minutes make it `down`: AI stops being offered and nobody waits on a
  Cevanos that isn't there. The worker probes `/v1/me` every minute; one good answer makes
  it `ok` again. A 402 makes it `credits_exhausted`, probed every 15 minutes.
- **Jobs.** Background AI work is claimed a few at a time (5 per workspace, 20 per pass),
  held for 5 minutes, retried at most 3 times (after 1, 5 and 15 minutes), and kept 30
  days after it ends.
- **Credits.** Cevanos may add `meta` to an answer (`credits_used`, `credits_remaining`,
  `request_id`); CeDesk reads it when it is there and never needs it.
- **Daily cap.** At most `daily_cap` AI calls per workspace per day (UTC), counted in
  `hd_ai_usage` (calls, until Cevanos reports credits: decision D4); `feature_caps` may
  cap one feature lower (`{"draft": 50}`).
- **Low credits.** Admins get one bell notice when the balance Cevanos reports falls under
  10 % of the highest balance seen since the last notice.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

FAILURES_TO_DOWN = 3
FAILURE_WINDOW = timedelta(minutes=5)
PROBE_EVERY = timedelta(minutes=1)
CREDITS_PROBE_EVERY = timedelta(minutes=15)

RETRY_AFTER = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
MAX_ATTEMPTS = 4  # the first try and 3 retries
CLAIM_FOR = timedelta(minutes=5)
JOBS_PER_WORKSPACE = 5
JOBS_PER_PASS = 20
KEEP_JOBS = timedelta(days=30)

DEFAULT_DAILY_CAP = 200  # decision D14, until pricing is set
CAP_MAX = 1_000_000
LOW_CREDITS_SHARE = Decimal("0.10")
USAGE_DAYS_MAX = 366
ERROR_MAX = 300


class Health(StrEnum):
    ok = "ok"
    down = "down"
    credits_exhausted = "credits_exhausted"


@dataclass(frozen=True)
class HealthRow:
    """`hd_ai_state` as read (a workspace with no row is `ok`)."""

    health: Health = Health.ok
    failures: int = 0
    first_failure_at: datetime | None = None
    next_probe_at: datetime | None = None
    reason: str | None = None


OK = HealthRow()


def short(text: str) -> str:
    """An error line as stored (never customer text: the client's own messages)."""
    text = " ".join(text.split())
    return text if len(text) <= ERROR_MAX else text[: ERROR_MAX - 1] + "…"


def after_failure(row: HealthRow, now: datetime, reason: str) -> HealthRow:
    """A call that failed for a reason that may pass (down, slow, 5xx, 429)."""
    if row.health is not Health.ok:
        return row
    fresh = row.first_failure_at is None or now - row.first_failure_at > FAILURE_WINDOW
    failures = 1 if fresh else row.failures + 1
    first = now if fresh else row.first_failure_at
    if failures >= FAILURES_TO_DOWN:
        return HealthRow(Health.down, failures, first, now + PROBE_EVERY, short(reason))
    return HealthRow(Health.ok, failures, first, None, None)


def after_credits_exhausted(now: datetime, reason: str) -> HealthRow:
    return HealthRow(Health.credits_exhausted, 0, None, now + CREDITS_PROBE_EVERY, short(reason))


def after_success() -> HealthRow:
    return OK


def after_failed_probe(row: HealthRow, now: datetime, reason: str) -> HealthRow:
    wait = CREDITS_PROBE_EVERY if row.health is Health.credits_exhausted else PROBE_EVERY
    return HealthRow(row.health, row.failures, row.first_failure_at, now + wait, short(reason))


def retry_at(attempts: int, now: datetime) -> datetime | None:
    """When a job that failed its `attempts`-th try runs again; None: no more tries."""
    if attempts >= MAX_ATTEMPTS:
        return None
    return now + RETRY_AFTER[min(attempts, len(RETRY_AFTER)) - 1]


@dataclass(frozen=True)
class Meta:
    credits_used: Decimal | None = None
    credits_remaining: Decimal | None = None
    request_id: str | None = None


def _amount(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        found = Decimal(str(value))
    except InvalidOperation:
        return None
    return found if found.is_finite() and Decimal(0) <= found < Decimal(10) ** 12 else None


def meta_of(raw: Any) -> Meta:
    """Cevanos's `meta` on an answer (plan C2), when it sent one; anything odd is left out."""
    meta = raw.get("meta") if isinstance(raw, dict) else None
    if not isinstance(meta, dict):
        return Meta()
    request_id = meta.get("request_id")
    return Meta(
        _amount(meta.get("credits_used")),
        _amount(meta.get("credits_remaining")),
        request_id[:100] if isinstance(request_id, str) and request_id else None,
    )


def credits_of_me(raw: Any) -> Decimal | None:
    """`GET /v1/me` `data.credits_remaining` (plan C1), when Cevanos sends it."""
    data = raw.get("data") if isinstance(raw, dict) else None
    return _amount(data.get("credits_remaining")) if isinstance(data, dict) else None


def today(now: datetime) -> date:
    """The usage day: UTC, so every server counts the same."""
    return now.date()


def resets_in(now: datetime) -> int:
    """Seconds until the daily cap resets (midnight UTC)."""
    tomorrow = datetime.combine(now.date() + timedelta(days=1), time(), tzinfo=now.tzinfo)
    return max(1, int((tomorrow - now).total_seconds()))


def over_cap(calls_today: int, daily_cap: int) -> bool:
    return calls_today >= daily_cap


class BadCaps(ValueError):
    pass


def check_caps(
    daily_cap: int, feature_caps: Mapping[str, Any], features: Iterable[str]
) -> dict[str, int]:
    """The caps as stored; raises BadCaps with what is wrong."""
    if not 0 <= daily_cap <= CAP_MAX:
        raise BadCaps(f"The daily cap must be between 0 and {CAP_MAX}.")
    known = set(features)
    found: dict[str, int] = {}
    for key, value in feature_caps.items():
        if key not in known:
            raise BadCaps(f"No AI feature is called {key!r}.")
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= CAP_MAX:
            raise BadCaps(f"The cap for {key} must be a whole number between 0 and {CAP_MAX}.")
        found[key] = value
    return found


def feature_capped(calls_today: int, feature: str, feature_caps: Mapping[str, Any]) -> bool:
    cap = feature_caps.get(feature)
    return isinstance(cap, int) and not isinstance(cap, bool) and calls_today >= cap


@dataclass(frozen=True)
class LowCredits:
    """What to store after Cevanos reported a balance, and whether to tell the Admins."""

    high: Decimal
    notify: bool
    notified: bool  # a notice stays "sent" (no other) until the balance is back over the line


def after_balance(remaining: Decimal, high: Decimal | None, notified_before: bool) -> LowCredits:
    """`high`: the highest balance since the last notice (None: never seen one)."""
    top = remaining if high is None or remaining > high else high
    low = top > 0 and remaining < top * LOW_CREDITS_SHARE
    if not low:
        return LowCredits(top, notify=False, notified=False)
    return LowCredits(top, notify=not notified_before, notified=True)


def usage_period(start: date | None, end: date | None, today_: date) -> tuple[date, date]:
    """`from`/`to` days for the usage page: default the last 30 days; at most a year."""
    end = end or today_
    start = start or end - timedelta(days=29)
    if start > end:
        raise BadCaps("`from` must be on or before `to`.")
    if (end - start).days >= USAGE_DAYS_MAX:
        raise BadCaps(f"At most {USAGE_DAYS_MAX} days at a time.")
    return start, end
