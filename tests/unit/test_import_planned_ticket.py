"""A ticket's custom values under the field plan (Phase 5): final pre-push review."""

from datetime import UTC, datetime

from cedesk.helpdesk.domain import import_fields as plan_rules
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.imports import Contact, Ticket
from cedesk.helpdesk.service.imports.framework import _planned_ticket

AT = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)


def ticket(fields: dict[str, str]) -> Ticket:
    return Ticket(external_id="Z1", subject="Hi", status="open", created_at=AT,
                  requester=Contact("u1", "u1@example.org", "U"), fields=fields)  # fmt: skip


def test_two_fields_that_clean_to_one_key_both_keep_their_values() -> None:
    plan = {"ticket:order": plan_rules.Decision("store", "order", "text")}
    out = _planned_ticket(ticket({"Order #": "A-1", "Order": "B-2"}), plan)
    assert out.fields["order"] == "A-1"
    assert "B-2" in out.fields.values()
    assert set(rules.clean_fields(out.fields).values()) >= {"A-1", "B-2"}


def test_a_skip_for_one_field_never_drops_the_other() -> None:
    plan = {"ticket:order": plan_rules.Decision("skip", "order", "text")}
    out = _planned_ticket(ticket({"Order #": "A-1", "Order": "B-2"}), plan)
    assert "A-1" not in out.fields.values()
    assert out.fields == {"Order": "B-2"}
