"""Rules for splitting a ticket (whitespace item 18): which selections are refused."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from cedesk.helpdesk.domain.split import (
    SUBJECT_MAX,
    Picked,
    SplitError,
    check_selection,
    default_subject,
)

NOW = datetime(2026, 12, 2, tzinfo=UTC)


def pick(kind: str, id_: UUID | None = None) -> Picked:
    return Picked(id_ or uuid4(), kind, NOW)


def test_a_valid_selection_passes() -> None:
    check_selection([pick("customer"), pick("agent"), pick("note"), pick("ai")], 1, set())


@pytest.mark.parametrize(
    ("picked", "remaining", "text"),
    [
        ([], 1, "Pick the messages"),
        ([pick("customer"), pick("system")], 1, "System lines"),
        ([pick("agent")], 1, "at least one message from the customer"),
        ([pick("customer")], 0, "must keep at least one"),
    ],
)
def test_refused_selections(picked: list[Picked], remaining: int, text: str) -> None:
    with pytest.raises(SplitError, match=text):
        check_selection(picked, remaining, set())


def test_a_merge_copy_is_refused() -> None:
    copied = pick("customer")
    with pytest.raises(SplitError, match="merge"):
        check_selection([copied], 1, {copied.id})


def test_the_default_subject_is_bounded() -> None:
    assert default_subject("T-5", "Broken") == "Split from T-5: Broken"
    assert len(default_subject("T-5", "x" * 500)) == SUBJECT_MAX
