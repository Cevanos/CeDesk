"""Placeholders in replies (T14)."""

from cedesk.helpdesk.domain.placeholders import EMPTY, render


def fill(body: str, fields: dict[str, object] | None = None, customer: str = "Ana Silva") -> str:
    return render(body, customer_name=customer, agent_name="Neha", fields=fields or {})


def test_known_placeholders_are_filled() -> None:
    body = (
        "Hi {{customer.first_name}} ({{ customer.name }}), "
        "order {{fields.order_id}}. {{agent.name}}"
    )
    assert fill(body, {"order_id": "A-77"}) == "Hi Ana (Ana Silva), order A-77. Neha"


def test_empty_values_show_a_dash() -> None:
    assert fill("{{fields.order_id}}") == EMPTY
    assert fill("{{fields.order_id}}", {"order_id": ""}) == EMPTY
    assert fill("{{customer.first_name}}", customer=" ") == EMPTY


def test_numbers_read_naturally() -> None:
    assert fill("{{fields.amount}}", {"amount": 20.0}) == "20"
    assert fill("{{fields.amount}}", {"amount": 19.5}) == "19.5"


def test_unknown_placeholders_stay_visible() -> None:
    assert fill("{{customer.phone}} {{oops}}") == "{{customer.phone}} {{oops}}"


def test_ticket_link_is_filled_where_there_is_a_ticket() -> None:
    link = "https://portal.test/acme/tickets/1"
    body = "Answer here: {{ticket.link}}"
    got = render(body, customer_name="Ana", agent_name="Neha", fields={}, ticket_link=link)
    assert got == f"Answer here: {link}"
    # no portal address or slug: a dash, never the raw placeholder in a customer's email
    assert render(body, customer_name="Ana", agent_name="Neha", fields={}, ticket_link="") == (
        f"Answer here: {EMPTY}"
    )
    # no ticket at all (a campaign): stays as written
    assert fill(body) == body


def test_ticket_link_is_a_known_placeholder() -> None:
    from cedesk.helpdesk.domain.scheduled_replies import RuleError, check_placeholders
    from cedesk.helpdesk.service.ticket_links import wants_link

    check_placeholders("Reply at {{ ticket.link }}")  # accepted
    try:
        check_placeholders("{{ticket.url}}")
    except RuleError:
        pass
    else:
        raise AssertionError("an unknown placeholder must be refused")
    assert wants_link("go: {{ ticket.link }}")
    assert not wants_link("Hi {{customer.name}}, see ticket.link")
