"""Weekly report summary (Feature 7): weeks, due times and the number checks."""

from datetime import UTC, date, datetime

import pytest

from cedesk.helpdesk.domain import ai_summary as rules

NUMBERS = {"period": {"from": "2026-11-23", "to": "2026-11-29"},
           "tickets": {"created": 42, "created_change_percent": 18.0},
           "first_reply_minutes": 37.5, "teams": [{"name": "Billing", "created": 30}]}  # fmt: skip


def test_last_week_and_when_it_is_due() -> None:
    now = datetime(2026, 11, 30, 3, 0, tzinfo=UTC)  # Monday 08:30 in Kolkata
    assert rules.last_week(now, "Asia/Kolkata") == date(2026, 11, 23)
    assert rules.last_week(now, "America/New_York") == date(2026, 11, 16)  # still Sunday
    due = rules.due_at(date(2026, 11, 23), "Asia/Kolkata", 1, 7)
    assert due == datetime(2026, 11, 30, 1, 30, tzinfo=UTC)
    a, b = rules.bounds(date(2026, 11, 23), "UTC")
    assert (b - a).days == 7 and a.weekday() == 0
    with pytest.raises(rules.BadSetting):
        rules.check_setting(8, 7)


def test_only_cedesks_numbers_are_shown() -> None:
    text, tip = rules.checked("Tickets up 18% to 42; first reply 37.5 minutes.",
                              "Add one agent to Billing, which had 30.", NUMBERS)  # fmt: skip
    assert text.startswith("Tickets up 18%") and tip and "30" in tip
    with pytest.raises(ValueError, match="number"):
        rules.checked("Tickets up 25%.", None, NUMBERS)
    _, none = rules.checked("Tickets rose to 42.", "Hire 3 agents.", NUMBERS)
    assert none is None  # a number CeDesk didn't work out
    _, vague = rules.checked("Tickets rose to 42.", "Add one more agent.", NUMBERS)
    assert vague is None  # points at no number of the summary
    assert rules.change_percent(42, 0) is None and rules.change_percent(12, 10) == 20.0
