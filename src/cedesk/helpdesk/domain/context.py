"""A ticket's context card (differentiator plan #2, the smart agent workspace): the four
questions an agent asks on one screen. What happened (the conversation, already on the
ticket), who is the customer, what is still open for them, and what still holds this
ticket. Pure rules: the sentences for what holds the ticket.
"""

from collections.abc import Mapping
from typing import Any

OTHER_TICKETS = 5


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def holds(found: Mapping[Any, Any], *, waiting: bool, duplicates: int) -> list[str]:
    """What still stands between the ticket and resolving it, most pressing first."""
    out: list[str] = []
    if waiting:
        out.append("The customer is waiting for an answer.")
    if found["overdue_tasks"]:
        out.append(_n(int(found["overdue_tasks"]), "task is overdue.", "tasks are overdue."))
    if found["waiting_approvals"]:
        out.append(
            _n(int(found["waiting_approvals"]), "approval is waiting.", "approvals are waiting.")
        )
    if found["ai_proposals"]:
        out.append(
            _n(int(found["ai_proposals"]), "AI proposal is waiting for a decision.",
               "AI proposals are waiting for a decision.")
        )  # fmt: skip
    if found["open_children"]:
        out.append(
            _n(int(found["open_children"]), "child ticket is open.", "child tickets are open.")
        )
    open_tasks = int(found["open_tasks"]) - int(found["overdue_tasks"])
    if open_tasks > 0:
        out.append(_n(open_tasks, "task is open.", "tasks are open."))
    if found["incident_number"] is not None:
        out.append(f"Part of INC-{found['incident_number']}: an update may cover it.")
    if duplicates:
        out.append(
            _n(duplicates, "other ticket looks like the same issue.",
               "other tickets look like the same issue.")
        )  # fmt: skip
    return out
