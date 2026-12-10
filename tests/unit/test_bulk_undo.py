"""Undo a bulk edit (whitespace task 4): what each ticket keeps, and the edits that put it
back."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain.bulk import (
    SNOOZE_PASSED,
    BulkAction,
    Item,
    Skip,
    Step,
    snapshot,
    undo_steps,
)

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NEHA, RAVI, BILLING, SHIPPING = uuid4(), uuid4(), uuid4(), uuid4()


def state(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "status": "open", "priority": "medium", "team_id": BILLING, "assignee_id": NEHA,
        "tags": [], "snoozed_until": None,
    }  # fmt: skip
    return base | kw


def test_nothing_changed_keeps_nothing() -> None:
    assert snapshot(BulkAction.set_priority, state(), state()) is None
    assert snapshot(BulkAction.add_tags, state(tags=["vip"]), state(tags=["vip"])) is None


def test_priority_round_trip_expects_the_new_value() -> None:
    item = snapshot(BulkAction.set_priority, state(), state(priority="high"))
    assert item == Item({"priority": "medium"}, {"priority": "high"})
    assert undo_steps(BulkAction.set_priority, item, NOW) == [
        Step({"priority": "medium"}, {"priority": "high"})
    ]


def test_team_undo_puts_the_assignee_back_too() -> None:
    after = state(team_id=SHIPPING, assignee_id=RAVI)
    item = snapshot(BulkAction.set_team, state(), after)
    assert item is not None
    assert item.after == {"team_id": str(SHIPPING), "assignee_id": str(RAVI)}
    [step] = undo_steps(BulkAction.set_team, item, NOW)
    assert step.changes == {"team_id": BILLING, "assignee_id": NEHA}
    assert step.expect == item.after


def test_tags_only_the_ones_this_edit_added() -> None:
    item = snapshot(BulkAction.add_tags, state(tags=["vip"]), state(tags=["vip", "late"]))
    assert item == Item(changed_tags=["late"])
    assert undo_steps(BulkAction.add_tags, item, NOW) == [Step({"remove_tags": ["late"]}, {})]
    item = snapshot(BulkAction.remove_tags, state(tags=["vip", "late"]), state(tags=["vip"]))
    assert undo_steps(BulkAction.remove_tags, item or Item(), NOW) == [
        Step({"add_tags": ["late"]}, {})
    ]


def test_status_undo_and_snoozes() -> None:
    later = NOW + timedelta(hours=3)
    # A plain status change goes back.
    item = snapshot(BulkAction.set_status, state(), state(status="resolved"))
    assert undo_steps(BulkAction.set_status, item or Item(), NOW) == [
        Step({"status": "open"}, {"status": "resolved", "snoozed_until": None})
    ]
    # A snoozed ticket that was resolved: reopened, then snoozed again.
    snoozed = state(status="pending", snoozed_until=later)
    item = snapshot(BulkAction.set_status, snoozed, state(status="resolved"))
    steps = undo_steps(BulkAction.set_status, item or Item(), NOW)
    assert [s.changes for s in steps] == [{"status": "open"}, {"snooze_until": later}]
    # Its snooze time has passed since: reopened only.
    steps = undo_steps(BulkAction.set_status, item or Item(), later + timedelta(minutes=1))
    assert [s.changes for s in steps] == [{"status": "open"}]
    # Opened by the bulk edit and the snooze time passed: nothing to put back.
    item = snapshot(BulkAction.set_status, snoozed, state(status="open"))
    with pytest.raises(Skip, match=SNOOZE_PASSED):
        undo_steps(BulkAction.set_status, item or Item(), later + timedelta(minutes=1))


def test_snooze_undo_keeps_a_waiting_ticket_waiting() -> None:
    until = NOW + timedelta(days=1)
    item = snapshot(BulkAction.snooze, state(), state(status="pending", snoozed_until=until))
    assert [s.changes for s in undo_steps(BulkAction.snooze, item or Item(), NOW)] == [
        {"snooze_until": None}
    ]
    item = snapshot(
        BulkAction.snooze, state(status="pending"), state(status="pending", snoozed_until=until)
    )
    steps = undo_steps(BulkAction.snooze, item or Item(), NOW)
    assert [s.changes for s in steps] == [{"snooze_until": None}, {"status": "pending"}]
    assert steps[1].expect == {"status": "open"}


def test_unsnooze_undo_needs_the_time_still_ahead() -> None:
    until = NOW + timedelta(hours=2)
    item = snapshot(
        BulkAction.unsnooze, state(status="pending", snoozed_until=until), state(status="open")
    )
    assert undo_steps(BulkAction.unsnooze, item or Item(), NOW) == [
        Step({"snooze_until": until}, {"status": "open", "snoozed_until": None})
    ]
    with pytest.raises(Skip):
        undo_steps(BulkAction.unsnooze, item or Item(), until)
