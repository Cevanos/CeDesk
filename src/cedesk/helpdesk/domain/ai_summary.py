"""Weekly report summary (AI-native plan Feature 7). Pure.

1. CeDesk works out the numbers (the team and metrics reports, the AI action counts) and
   sends only numbers, team names and topics: never a customer's or an agent's name.
2. One per workspace per week (Monday to Sunday in the workspace's time zone), made on
   the chosen day and hour (default Monday 07:00).
3. One suggestion, and it must point at a number of the summary; a text or suggestion
   with a number CeDesk didn't work out is not shown.
5. Regenerate at most once an hour. 6. Too little data: no Cevanos call.
"""

from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from cedesk.helpdesk.domain.ask import invented, numbers_in

DAY_DEFAULT = 1  # Monday (ISO)
HOUR_DEFAULT = 7
MIN_TICKETS = 5  # created in the week, else "Not enough data yet"
REGENERATE_SECONDS = 3600
RETRY_SECONDS = 3600  # Cevanos down or a bad answer: asked again every hour ...
GIVE_UP_HOURS = 24  # ... for 24 hours
TEXT_MAX = 2000
SUGGESTION_MAX = 500
TEAMS_MAX = 20
TOPICS_MAX = 5
NOT_ENOUGH = "Not enough data yet. The summary starts after a week with at least 5 tickets."


class BadSetting(Exception):
    pass


def check_setting(day: int, hour: int) -> None:
    if not 1 <= day <= 7:
        raise BadSetting("day is 1 (Monday) to 7 (Sunday).")
    if not 0 <= hour <= 23:
        raise BadSetting("hour is 0 to 23.")


def week_of(day: date) -> date:
    """The Monday of `day`'s week."""
    return day - timedelta(days=day.weekday())


def last_week(now: datetime, timezone: str) -> date:
    """The Monday of the last full week, in the workspace's time zone."""
    return week_of(now.astimezone(ZoneInfo(timezone)).date()) - timedelta(days=7)


def bounds(start: date, timezone: str) -> tuple[datetime, datetime]:
    """The week as UTC instants: Monday 00:00 to the next Monday 00:00, local time."""
    zone = ZoneInfo(timezone)
    first = datetime.combine(start, time(0), zone)
    return first.astimezone(UTC), datetime.combine(start + timedelta(days=7), time(0), zone)


def due_at(start: date, timezone: str, day: int, hour: int) -> datetime:
    """When the summary of the week starting `start` is made: the chosen weekday and hour
    of the following week."""
    when = start + timedelta(days=7 + day - 1)
    return datetime.combine(when, time(hour), ZoneInfo(timezone)).astimezone(UTC)


def change_percent(now: float | int | None, before: float | int | None) -> float | None:
    if now is None or not before:
        return None
    return round((now - before) * 100 / before, 1)


def _values(found: Any) -> Iterator[float | int]:
    if isinstance(found, bool):
        return
    if isinstance(found, int | float):
        yield found
    elif isinstance(found, Mapping):
        for value in found.values():
            yield from _values(value)
    elif isinstance(found, list):
        for value in found:
            yield from _values(value)


def allowed_numbers(numbers: Mapping[str, Any]) -> set[str]:
    period = numbers.get("period", {})
    dates = " ".join(str(period.get(k, "")).replace("-", " ") for k in ("from", "to"))
    allowed = numbers_in(_values(numbers), dates)
    return allowed | {"1", "7"}  # "one agent", "7 days"


def checked(
    text: str, suggestion: str | None, numbers: Mapping[str, Any]
) -> tuple[str, str | None]:
    """The text and suggestion CeDesk shows. Raises ValueError when the text can't be."""
    allowed = allowed_numbers(numbers)
    text = text.strip()[:TEXT_MAX]
    if not text:
        raise ValueError("The summary is empty.")
    if invented(text, allowed):
        raise ValueError("The summary has a number CeDesk did not work out.")
    if suggestion is not None:
        suggestion = suggestion.strip()[:SUGGESTION_MAX] or None
    if suggestion is not None:
        meaningful = allowed - {"1", "7"}
        points = numbers_in([], suggestion) & meaningful
        if invented(suggestion, allowed) or not points:
            suggestion = None  # rule 3: it must point at a number of the summary
    return text, suggestion
