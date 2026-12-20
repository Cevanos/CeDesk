"""A `from`/`to` without a time zone is read as UTC, so comparing it with now never fails."""

from datetime import UTC, datetime, timedelta, timezone

from cedesk.helpdesk.domain.reports import in_utc


def test_a_bare_date_is_read_as_utc_midnight() -> None:
    found = in_utc(datetime(2026, 11, 10))
    assert found == datetime(2026, 11, 10, tzinfo=UTC)
    assert found is not None and found < datetime.now(UTC)


def test_a_time_with_a_zone_is_kept() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    at = datetime(2026, 11, 10, 9, 0, tzinfo=ist)
    assert in_utc(at) is at


def test_none_stays_none() -> None:
    assert in_utc(None) is None
