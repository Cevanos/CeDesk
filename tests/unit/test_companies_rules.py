"""Company names (pure)."""

import pytest

from cedesk.helpdesk.domain import companies as rules


def test_clean_name_trims_and_limits() -> None:
    assert rules.clean_name("  Acme   Ltd ") == "Acme Ltd"
    assert rules.clean_name("x" * rules.NAME_MAX) == "x" * rules.NAME_MAX
    for bad in ("", "   ", "x" * (rules.NAME_MAX + 1)):
        with pytest.raises(rules.CompanyError):
            rules.clean_name(bad)


def test_limits_are_the_planned_ones() -> None:
    assert (rules.MAX_COMPANIES, rules.MAX_MEMBERS_PER_CALL) == (10_000, 100)


def test_tidy_collapses_spaces_and_cuts_to_the_limit() -> None:
    assert rules.tidy("  Acme \t Ltd ") == "Acme Ltd"
    assert rules.tidy("\u00a0") == ""
    assert len(rules.tidy("x" * (rules.NAME_MAX + 5))) == rules.NAME_MAX
