"""A ticket's context card (differentiator plan #2): one call for the side panel of the
agent workspace, so the agent doesn't open five other screens. Anyone who reads the ticket
sees it (team scope as always); another team's tickets of the customer are left out for a
team-only role.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import context as rules
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.tickets import Status
from cedesk.helpdesk.repo import context as repo
from cedesk.helpdesk.repo.context import Row
from cedesk.helpdesk.service import issues, scope
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound
from cedesk.helpdesk.service.members import require


@dataclass(frozen=True)
class Context:
    ticket_id: UUID
    waiting_since: datetime | None
    customer: dict[str, Any] | None  # None: erased
    other_open: Sequence[Row]
    holds: Row
    possible_duplicates: int
    needs: list[str]


async def context(sm: Sessionmaker, caller: Caller, ticket_id: UUID) -> Context:
    require(caller, Action.read_ticket)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        t = await repo.ticket(s, ticket_id)
        if t is None:
            raise NotFound("Ticket not found.")
        others = await repo.other_open(
            s, t["contact_id"], ticket_id, rules.OTHER_TICKETS, scope.visible_team(caller)
        )
        held = await repo.holds(s, ticket_id)
    resolved = t["status"] == Status.resolved.value
    duplicates = 0 if resolved else len(
        (await issues.possible_duplicates(sm, caller, ticket_id)).suggestions
    )  # fmt: skip
    waiting = t["waiting_since"] is not None and not resolved
    customer = None
    if t["erased_at"] is None:
        customer = {
            k: t[k]
            for k in ("name", "email", "vip", "organization", "customer_since", "tickets",
                      "csat_average")
        }  # fmt: skip
    return Context(
        ticket_id=ticket_id,
        waiting_since=t["waiting_since"] if waiting else None,
        customer=customer,
        other_open=others,
        holds=held,
        possible_duplicates=duplicates,
        needs=rules.holds(held, waiting=waiting, duplicates=duplicates),
    )
