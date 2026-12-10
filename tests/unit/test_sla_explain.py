"""'Why this SLA?' (whitespace task 5): the clock spelled out, with paused time and
holidays, from the same rules as the SLA pill."""

from datetime import UTC, date, datetime, time, timedelta

from cedesk.helpdesk.domain.sla import (
    Calendar,
    SlaState,
    SlaTicket,
    Target,
    explain,
)

TARGETS = {"medium": Target(60, 600)}
# Mon-Fri 09:00-17:00 UTC.
WEEKDAYS = Calendar("UTC", days=frozenset({1, 2, 3, 4, 5}), start=time(9), end=time(17))


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)  # 2 Nov 2026 is a Monday


def why(ticket: SlaTicket, calendar: Calendar, now: datetime):  # type: ignore[no-untyped-def]
    return explain(ticket, policies=(), targets=TARGETS, calendar=calendar, now=now)


def test_met_in_business_hours() -> None:
    t = SlaTicket("medium", "web", at(2, 10), first_reply_at=at(2, 10, 40))
    policy, first, _ = why(t, WEEKDAYS, at(2, 12))
    assert policy is None
    assert first.state is SlaState.met
    assert (first.used_minutes, first.paused_minutes) == (40, 0)
    assert first.due_at == at(2, 11)


def test_breached_across_a_weekend_counts_the_pause() -> None:
    # Friday 16:30; the reply comes Monday 09:45. 30 min Friday + 45 min Monday.
    t = SlaTicket("medium", "web", at(6, 16, 30), first_reply_at=at(9, 9, 45))
    _, first, _ = why(t, WEEKDAYS, at(9, 12))
    assert first.state is SlaState.breached
    assert first.due_at == at(9, 9, 30)
    assert first.used_minutes == 75
    wall = (at(9, 9, 45) - at(6, 16, 30)).total_seconds() / 60
    assert first.paused_minutes == wall - 75


def test_a_holiday_in_the_window_is_listed_and_paused() -> None:
    cal = Calendar(
        "UTC", days=WEEKDAYS.days, start=time(9), end=time(17),
        holidays=frozenset({date(2026, 11, 3), date(2026, 11, 7)}),  # Tue, and a Saturday
    )  # fmt: skip
    t = SlaTicket("medium", "web", at(2, 16, 30), first_reply_at=at(4, 9, 30))
    _, first, _ = why(t, cal, at(4, 12))
    assert first.holidays == (date(2026, 11, 3),)  # the Saturday isn't a working day anyway
    assert first.used_minutes == 60  # 30 on Monday, 30 on Wednesday
    assert first.state is SlaState.met


def test_always_open_never_pauses() -> None:
    cal = Calendar("UTC", always_open=True, holidays=frozenset({date(2026, 11, 7)}))
    t = SlaTicket("medium", "web", at(6, 23), first_reply_at=at(7, 0, 30))
    _, first, _ = why(t, cal, at(7, 1))
    assert (first.used_minutes, first.paused_minutes, first.holidays) == (90, 0, ())
    assert first.state is SlaState.breached


def test_no_reply_and_a_running_clock() -> None:
    t = SlaTicket("medium", "web", at(2, 10), resolved_at=at(2, 10, 20))
    _, first, resolve = why(t, WEEKDAYS, at(2, 12))
    assert first.state is SlaState.no_reply and first.stopped_at == at(2, 10, 20)
    assert resolve.state is SlaState.met
    running = SlaTicket("medium", "web", at(2, 10))
    _, first, resolve = why(running, WEEKDAYS, at(2, 10) + timedelta(minutes=20))
    assert first.state is SlaState.on_track and first.stopped_at is None
    assert first.used_minutes == 20
