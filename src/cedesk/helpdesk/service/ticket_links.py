"""The customer's link to a ticket, for the {{ticket.link}} placeholder: the ticket's page
in the customer portal, where they read it and answer (signing in with an emailed code
the first time). The same link the portal's "new reply" email carries."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import portal as portal_rules
from cedesk.helpdesk.domain.placeholders import PLACEHOLDER, TICKET_LINK, render
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.settings import get_settings


def wants_link(body: str) -> bool:
    return any(m.group(1) == TICKET_LINK for m in PLACEHOLDER.finditer(body))


async def portal_link(s: AsyncSession, ticket_id: object) -> str:
    """ "" when it can't be made: no portal or app address, or no workspace slug."""
    settings = get_settings()
    base = settings.portal_url or settings.app_url
    workspace = await auth_repo.workspace_row(s)
    if not base or workspace is None or not workspace["slug"]:
        return ""
    return portal_rules.ticket_link(base, str(workspace["slug"]), ticket_id)


async def fill(s: AsyncSession, body: str, detail: Mapping[Any, Any], agent_name: str) -> str:
    """A reply's placeholders filled for this ticket's customer, {{ticket.link}} included
    (looked up only when the text uses it)."""
    link = await portal_link(s, detail["id"]) if wants_link(body) else None
    return render(
        body,
        customer_name=str(detail["contact_name"]),
        agent_name=agent_name,
        fields=detail["fields"],
        ticket_link=link,
    )
