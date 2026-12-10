"""Pure rules for selecting and validating SLA calendars."""

from datetime import UTC, date, datetime, time

import pytest

from cedesk.helpdesk.domain.sla import (
    Calendar,
    Policy,
    SlaState,
    SlaTicket,
    Target,
    current_due,
    due_at,
    explain,
    first_reply_outcome,
    is_open,
    sla_state,
)
from cedesk.helpdesk.domain.sla_settings import (
    SettingsError,
    check_calendar_name,
    check_policies,
)

TARGETS = {"medium": Target(240, 480)}
DEFAULT = Calendar("UTC", frozenset({1, 2, 3, 4, 5}), time(9), time(17))


def ticket(**changes: object) -> SlaTicket:
    values: dict[str, object] = {
        "priority": "medium",
        "channel": "email",
        "created_at": datetime(2026, 1, 9, 16, tzinfo=UTC),  # Friday
    }
    values.update(changes)
    return SlaTicket(**values)  # type: ignore[arg-type]


def test_named_calendar_is_used_by_every_clock_entry_point() -> None:
    named = Calendar("UTC", always_open=True, name="Follow the sun")
    policy = Policy("Named", calendar="x")
    t = ticket(first_reply_at=datetime(2026, 1, 9, 21, tzinfo=UTC))
    calendars = {"x": named}

    state = sla_state(
        t,
        policies=[policy],
        targets=TARGETS,
        calendar=DEFAULT,
        calendars=calendars,
        now=datetime(2026, 1, 9, 21, tzinfo=UTC),
    )
    assert state.first_reply.due_at == datetime(2026, 1, 9, 20, tzinfo=UTC)
    assert state.first_reply.state is SlaState.breached
    assert current_due(
        ticket(), policies=[policy], targets=TARGETS, calendar=DEFAULT, calendars=calendars
    ) == datetime(2026, 1, 9, 20, tzinfo=UTC)
    assert (
        first_reply_outcome(
            t,
            policies=[policy],
            targets=TARGETS,
            calendar=DEFAULT,
            calendars=calendars,
            now=datetime(2026, 1, 9, 21, tzinfo=UTC),
        )
        is SlaState.breached
    )
    _, first, resolve = explain(
        t,
        policies=[policy],
        targets=TARGETS,
        calendar=DEFAULT,
        calendars=calendars,
        now=datetime(2026, 1, 9, 21, tzinfo=UTC),
    )
    assert first.calendar is named and resolve.calendar is named


def test_no_or_missing_calendar_uses_default_and_empty_mapping_is_unchanged() -> None:
    t = ticket()
    now = datetime(2026, 1, 12, 12, tzinfo=UTC)
    plain = sla_state(t, policies=[Policy("Default")], targets=TARGETS, calendar=DEFAULT, now=now)
    empty = sla_state(
        t, policies=[Policy("Default")], targets=TARGETS, calendar=DEFAULT, calendars={}, now=now
    )
    missing = sla_state(
        t,
        policies=[Policy("Stale", calendar="gone")],
        targets=TARGETS,
        calendar=DEFAULT,
        calendars={},
        now=now,
    )
    assert empty == plain
    assert missing.first_reply == plain.first_reply
    assert (
        current_due(
            t,
            policies=[Policy("Stale", calendar="gone")],
            targets=TARGETS,
            calendar=DEFAULT,
            calendars={},
        )
        == plain.current.due_at
    )

    _, first, resolve = explain(
        t, policies=[Policy("Default")], targets=TARGETS, calendar=DEFAULT, now=now
    )
    assert first.calendar.name is None and resolve.calendar.name is None


def test_always_open_ignores_holidays_and_holidays_are_not_shared() -> None:
    holiday = date(2026, 1, 12)
    always = Calendar("UTC", holidays=frozenset({holiday}), always_open=True)
    closed = Calendar("UTC", holidays=frozenset({holiday}))
    other = Calendar("UTC")
    start = datetime(2026, 1, 12, 10, tzinfo=UTC)

    assert due_at(start, 60, always) == datetime(2026, 1, 12, 11, tzinfo=UTC)
    assert due_at(start, 60, closed) == datetime(2026, 1, 13, 10, tzinfo=UTC)
    assert due_at(start, 60, other) == datetime(2026, 1, 12, 11, tzinfo=UTC)
    assert other.holidays == frozenset()


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (datetime(2026, 3, 6, 20, tzinfo=UTC), datetime(2026, 3, 9, 15, tzinfo=UTC)),
        (datetime(2026, 10, 30, 19, tzinfo=UTC), datetime(2026, 11, 2, 16, tzinfo=UTC)),
    ],
)
def test_dst_week_counts_four_local_business_hours(start: datetime, expected: datetime) -> None:
    calendar = Calendar(
        "America/New_York", frozenset({1, 2, 3, 4, 5}), time(9), time(17), name="New York"
    )
    assert due_at(start, 240, calendar) == expected


def test_paused_and_explanation_follow_the_selected_calendar() -> None:
    open_calendar = Calendar("UTC", always_open=True, name="Always")
    closed_calendar = Calendar("UTC", frozenset({1}), time(9), time(10), name="Closed now")
    now = datetime(2026, 1, 12, 12, tzinfo=UTC)
    assert is_open(now, open_calendar) and not is_open(now, closed_calendar)

    open_state = sla_state(
        ticket(created_at=now),
        policies=[Policy("P", calendar="open")],
        targets=TARGETS,
        calendar=DEFAULT,
        calendars={"open": open_calendar, "closed": closed_calendar},
        now=now,
    )
    closed_state = sla_state(
        ticket(created_at=now),
        policies=[Policy("P", calendar="closed")],
        targets=TARGETS,
        calendar=DEFAULT,
        calendars={"open": open_calendar, "closed": closed_calendar},
        now=now,
    )
    assert open_state.paused is False and closed_state.paused is True
    _, first, resolve = explain(
        ticket(created_at=now),
        policies=[Policy("P", calendar="open")],
        targets=TARGETS,
        calendar=DEFAULT,
        calendars={"open": open_calendar},
        now=now,
    )
    assert first.calendar.name == "Always" and resolve.calendar.name == "Always"


def test_policy_calendar_validation_and_legacy_call() -> None:
    policies = [Policy("Special", vip_only=True, calendar="known"), Policy("Default")]
    check_policies(policies, frozenset({"known"}))
    with pytest.raises(SettingsError, match="calendar doesn't exist"):
        check_policies(policies, frozenset({"other"}))
    check_policies([Policy("Default")])  # old call, with no calendar ids


@pytest.mark.parametrize("name", ["", "   ", "x" * 81, "Default", "dEfAuLt"])
def test_calendar_name_rejects_reserved_or_invalid_values(name: str) -> None:
    with pytest.raises(SettingsError):
        check_calendar_name(name)


def test_calendar_name_is_trimmed() -> None:
    assert check_calendar_name("  Night shift  ") == "Night shift"
