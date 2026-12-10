"""Rules for planned leave (whitespace item 23). No I/O here."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from uuid import UUID
from zoneinfo import ZoneInfo

MAX_DAYS = 365  # one leave is at most a year
SHORT_LEAVE_DAYS = 3  # up to this long the default hands over only what needs attention
BATCH = 50  # tickets handed over per worker pass, so a big queue cannot stall the loop
PREVIEW_TICKETS = 5  # the most urgent tickets the preview lists
INHERITED_SHARE = 0.25  # handed over with less than this share of the target left: "late"

KEEP_AFTER = timedelta(days=365)  # a leave and its moves are kept this long after it ended
HANDOVER_NOTE = "leave cover"  # in the ticket line: "Assigned to X by Y (leave cover)"


class LeaveError(ValueError):
    """A request the rules refuse; the message is shown to the person."""


class CoverMode(StrEnum):
    agent = "agent"  # one named cover agent
    team = "team"  # routed one by one across the leaver's team, by skill and capacity
    none = "none"  # only the status changes; the tickets stay where they are


class LeaveScope(StrEnum):
    due = "due"  # tickets that need attention before the leave ends
    all = "all"  # every unresolved ticket


class Status(StrEnum):
    scheduled = "scheduled"
    activating = "activating"  # the hand-over is going on, a batch per worker pass
    active = "active"
    ended = "ended"  # also ended early
    cancelled = "cancelled"  # before it started


RUNNING = (Status.activating.value, Status.active.value)


@dataclass(frozen=True)
class Window:
    starts_at: datetime
    ends_at: datetime
    days: int


def zone(name: str | None) -> ZoneInfo:
    """The workspace's time zone; UTC when it has none or the name is unknown."""
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def window(from_date: date, to_date: date, tz: ZoneInfo, now: datetime) -> Window:
    """Whole days in the workspace's time zone, the last day included. A leave starting
    today starts now; a day in the past is refused."""
    if now.tzinfo is None:
        raise ValueError("`now` must be timezone-aware.")
    today = now.astimezone(tz).date()
    if from_date < today:
        raise LeaveError("A leave can't start in the past.")
    if to_date < from_date:
        raise LeaveError("The last day is before the first day.")
    days = (to_date - from_date).days + 1
    if days > MAX_DAYS:
        raise LeaveError(f"A leave can be at most {MAX_DAYS} days.")
    starts = now if from_date == today else _midnight(from_date, tz)
    ends = _midnight(to_date + timedelta(days=1), tz)
    return Window(starts.astimezone(UTC), ends.astimezone(UTC), days)


def _midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


def default_scope(days: int) -> LeaveScope:
    """A short leave hands over what needs attention; a long one hands over everything,
    so nothing waits weeks with someone who is away."""
    return LeaveScope.due if days <= SHORT_LEAVE_DAYS else LeaveScope.all


def check_cover(mode: CoverMode, cover_member_id: UUID | None) -> None:
    if mode is CoverMode.agent and cover_member_id is None:
        raise LeaveError("Choose the agent who covers.")
    if mode is not CoverMode.agent and cover_member_id is not None:
        raise LeaveError("A cover agent only goes with the mode `agent`.")


def inherited_late(minutes_left: float, target_minutes: float) -> bool:
    """Handed over with less than a quarter of the SLA target left to the deadline."""
    return target_minutes > 0 and minutes_left < target_minutes * INHERITED_SHARE
