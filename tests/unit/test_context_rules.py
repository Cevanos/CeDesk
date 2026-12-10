"""The ticket context card's sentences (differentiator plan #2), no database."""

from cedesk.helpdesk.domain import context as rules

NONE = {
    "open_tasks": 0, "overdue_tasks": 0, "waiting_approvals": 0, "ai_proposals": 0,
    "open_children": 0, "incident_number": None,
}  # fmt: skip


def test_nothing_holds_a_quiet_ticket() -> None:
    assert rules.holds(NONE, waiting=False, duplicates=0) == []


def test_most_pressing_first_and_plurals() -> None:
    found = NONE | {"open_tasks": 3, "overdue_tasks": 1, "waiting_approvals": 2,
                    "ai_proposals": 1, "open_children": 1, "incident_number": 12}  # fmt: skip
    assert rules.holds(found, waiting=True, duplicates=2) == [
        "The customer is waiting for an answer.",
        "1 task is overdue.",
        "2 approvals are waiting.",
        "1 AI proposal is waiting for a decision.",
        "1 child ticket is open.",
        "2 tasks are open.",
        "Part of INC-12: an update may cover it.",
        "2 other tickets look like the same issue.",
    ]
