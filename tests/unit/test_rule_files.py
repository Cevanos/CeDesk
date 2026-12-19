"""Zendesk rules files (Phase 7): parsing limits."""

import pytest

from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.imports import rule_files


def test_a_deeply_nested_file_is_refused_not_a_server_error() -> None:
    """Final pre-push review: RecursionError escaped as a 500."""
    with pytest.raises(Invalid, match="not JSON"):
        rule_files.parse(b"[" * 200_000)


def test_skipped_entries_and_sla_policies_are_noted() -> None:
    body = b'{"triggers": [{"id": 1, "title": "A"}, 7, "x"], "sla_policies": [{"id": 3}]}'
    found = rule_files.parse(body)
    assert len(found.triggers) == 1
    assert found.sla_note is not None
    assert "2 entries" in found.sla_note and "SLA policies" in found.sla_note
