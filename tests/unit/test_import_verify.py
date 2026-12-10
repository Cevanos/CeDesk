"""Record checks for an import (PDF 04): what the source gave against what CeDesk saved."""

from datetime import UTC, datetime
from typing import Any

from cedesk.helpdesk.domain import import_verify as v
from cedesk.helpdesk.domain.imports import (
    BODY_MAX,
    TAG_MAX,
    Attachment,
    Contact,
    Csat,
    Message,
    Ticket,
    all_tags,
    clean_tags,
    link_line,
    more_tags,
)

AT = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)
FILE = Attachment("a.pdf", "https://files.example/a")


def ticket(**over: Any) -> Ticket:
    base: dict[str, Any] = {
        "external_id": "Z1", "subject": "Hi", "status": "solved", "created_at": AT,
        "requester": Contact("u1", "u1@example.org", "U"),
    }  # fmt: skip
    return Ticket(**{**base, **over})


KEPT = [
    Message("customer", "Hello", AT, "m1", attachments=[FILE, FILE]),
    Message("agent", "x" * (BODY_MAX + 1), AT, "m2"),  # kept whole as a .txt file
]
FIELDS = {"plan": "gold", "source_url": "https://old.example/1"}


def want(t: Ticket | None = None, tags: list[str] | None = None) -> dict[str, Any]:
    return v.expected(
        t or ticket(csat=Csat(5)), KEPT, status="resolved", priority="normal",
        tags=tags or ["imported-zendesk", "vip"], fields=FIELDS,
    )  # fmt: skip


def have(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "messages": 2, "attachments": 2, "links": 1, "status": "resolved",
        "priority": "normal", "tags": ["imported-zendesk", "vip"], "fields": FIELDS,
        "csat": True,
    }  # fmt: skip
    return v.saved(**{**base, **over})


def test_expected_counts_kept_messages_files_and_long_bodies() -> None:
    found = want()
    assert found["messages"] == 2
    assert found["attachments"] == 3  # two files and the long body's .txt
    assert found["fields"] == ["plan", "source_url"]
    assert found["csat"] is True
    assert (
        v.expected(ticket(), [], status="open", priority="low", tags=[], fields={})["csat"] is False
    )


def test_a_faithful_import_has_no_problem() -> None:
    assert v.compare(want(), have()) == []


def test_each_problem_is_found() -> None:
    cases = {
        "messages": have(messages=1),
        "attachments": have(attachments=1, links=1),
        "tags": have(tags=["imported-zendesk"]),
        "status": have(status="open"),
        "priority": have(priority="high"),
        "fields": have(fields={"plan": "gold"}),
        "csat": have(csat=False),
    }
    for kind, saved in cases.items():
        assert v.compare(want(), saved) == [kind], kind
    assert set(v.PROBLEMS) == set(cases)


def test_system_lines_and_cedesk_additions_are_not_problems() -> None:
    # A file kept as a link counts as an attachment; the importer's other system lines are
    # never counted as messages (the read leaves them out), and more is fine: replies, files
    # and tags added in CeDesk later.
    assert v.compare(want(), have(attachments=0, links=3)) == []
    assert (
        v.compare(want(), have(messages=5, attachments=4, tags=["imported-zendesk", "vip", "x"]))
        == []
    )
    assert link_line("a.pdf", None, "https://x", "gone").startswith(v.LINK_PREFIX)


def test_tags_past_twenty_count_with_more_tags() -> None:
    source = [f"t{i}" for i in range(25)]
    tags = all_tags(source, "zendesk")
    assert len(tags) == 26
    kept, extra = clean_tags(source, "zendesk"), more_tags(source, "zendesk")
    assert len(kept) == TAG_MAX and extra is not None
    with_field = {**want(tags=tags), "fields": sorted({*FIELDS, "more_tags"})}
    assert v.compare(with_field, have(tags=kept, fields={**FIELDS, "more_tags": extra})) == []
    # Without the field, the tags past 20 are missing.
    assert v.compare(with_field, have(tags=kept)) == ["tags", "fields"]


def test_skipped_kinds_are_not_checked_and_changes_since_import_are_named() -> None:
    saved = have(status="open", messages=1)
    assert v.compare(want(), saved, skip={"status"}) == ["messages"]
    assert v.changed_since_import(["messages", "status"], ["messages"]) == ["status"]
