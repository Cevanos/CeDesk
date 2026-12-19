"""Placeholders in replies (and later macros): {{customer.first_name}}, {{customer.name}},
{{agent.name}}, {{fields.<key>}} and {{ticket.link}} (the customer's page for the ticket in
the portal, where they can read and answer it). An empty value becomes "—"; unknown
placeholders stay as written, so a typo is visible instead of silently vanishing.
{{ticket.link}} also stays as written where there is no ticket (a campaign)."""

import re
from collections.abc import Mapping

EMPTY = "—"
TICKET_LINK = "ticket.link"
KNOWN = frozenset({"customer.name", "customer.first_name", "agent.name", TICKET_LINK})
PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+(?:\.[a-z0-9_]+)?)\s*\}\}")


def _text(value: object) -> str:
    if value is None or value == "":
        return EMPTY
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def is_known(key: str) -> bool:
    return key in KNOWN or key.startswith("fields.")


def render(
    body: str,
    *,
    customer_name: str,
    agent_name: str,
    fields: Mapping[str, object],
    ticket_link: str | None = None,
) -> str:
    """`ticket_link`: None where there is no ticket (the placeholder stays as written);
    "" when the link can't be made (no portal address or workspace slug): "—"."""

    def value(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "customer.name":
            return _text(customer_name.strip())
        if key == "customer.first_name":
            parts = customer_name.split()
            return _text(parts[0] if parts else "")
        if key == "agent.name":
            return _text(agent_name.strip())
        if key == TICKET_LINK and ticket_link is not None:
            return _text(ticket_link)
        if key.startswith("fields."):
            return _text(fields.get(key.removeprefix("fields.")))
        return match.group(0)

    return PLACEHOLDER.sub(value, body)
