"""Pure rules for building a safe, accountable case-file archive."""

from datetime import UTC, datetime

import pytest

from cedesk.helpdesk.domain import case_file

NOW = datetime(2026, 12, 2, tzinfo=UTC)
BAD = "<script>alert(1)</script>&"


def message(kind: str, body: str = BAD) -> dict[str, object]:
    return {
        "id": f"{kind}-id",
        "kind": kind,
        "author_name": BAD,
        "body": body,
        "created_at": NOW,
        "attachments": [{"name": BAD}],
    }


def built(mode: case_file.Mode, messages: list[dict[str, object]]) -> dict[str, object]:
    return case_file.build_case(
        mode=mode,
        ticket={"subject": BAD, "contact_name": "Customer", "fields": {"unsafe": BAD}},
        ticket_label="T-17",
        messages=messages,
        sections={},
        exported_by="Admin",
        exported_at=NOW,
    )


def test_html_escapes_every_text_source() -> None:
    html = case_file.build_html(built("internal", [message("agent")]))

    assert "<script" not in html
    assert html.count("&lt;script&gt;alert(1)&lt;/script&gt;&amp;") >= 5


def test_modes_mark_internal_lines_and_remove_them_from_shareable() -> None:
    messages = [
        message("customer", "PUBLIC-MESSAGE"),
        message("note", "PRIVATE-NOTE-CONTENT"),
        message("system", "PRIVATE-SYSTEM-CONTENT"),
    ]

    internal = case_file.build_html(built("internal", messages))
    shareable = case_file.build_html(built("shareable", messages))

    assert "Internal note" in internal and "System line" in internal
    assert "PRIVATE-NOTE-CONTENT" in internal and "PRIVATE-SYSTEM-CONTENT" in internal
    assert "Internal note" not in shareable and "System line" not in shareable
    assert "PRIVATE-NOTE-CONTENT" not in shareable
    assert "PRIVATE-SYSTEM-CONTENT" not in shareable


@pytest.mark.parametrize(
    "unsafe",
    ["../a/b\\c", "a\x00\x1fb", 'a:*?"<>|b', "con", "nul.txt", "...", ""],
)
def test_sanitise_name_is_safe_bounded_and_nonempty(unsafe: str) -> None:
    cleaned = case_file.sanitise_name(unsafe)

    assert cleaned
    assert len(cleaned) <= 180
    assert not any(char in cleaned for char in '/\\:*?"<>|\x00\x1f')
    assert ".." not in cleaned
    assert cleaned.casefold() not in {"con", "nul.txt"}

    long = case_file.sanitise_name("x" * 500 + ".txt")
    assert len(long) <= 180 and long.endswith(".txt")


def test_archive_path_uses_the_attachment_id_to_avoid_collisions() -> None:
    first = case_file.archive_path("12345678-aaaa", "same.txt")
    second = case_file.archive_path("87654321-bbbb", "same.txt")

    assert first == "files/12345678-same.txt"
    assert second == "files/87654321-same.txt"
    assert first != second


def test_caps_answer_past_the_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(case_file, "MAX_MESSAGES", 1)
    with pytest.raises(case_file.CaseFileTooLarge, match="at most 1 messages"):
        case_file.check_messages([{"body": "a"}, {"body": "b"}])

    monkeypatch.setattr(case_file, "MAX_MESSAGE_BYTES", 1)
    with pytest.raises(case_file.CaseFileTooLarge, match="Message text"):
        case_file.check_messages([{"body": "ab"}])

    monkeypatch.setattr(case_file, "MAX_FILES", 1)
    monkeypatch.setattr(case_file, "MAX_FILE_BYTES", 3)
    assert case_file.file_limit_reason(1, 0, 1) == "file limit"
    assert case_file.file_limit_reason(0, 2, 2) == "size limit"
    assert case_file.file_limit_reason(0, 1, 2) is None


def test_manifest_accounts_for_included_and_omitted_files() -> None:
    digest = case_file.sha256(b"real content")
    manifest = case_file.build_manifest(
        mode="internal",
        exported_at=NOW,
        ticket_label="T-17",
        message_ids=["message-1"],
        files=[
            {
                "name": "included.txt",
                "size": 12,
                "mime": "text/plain",
                "message_id": "message-1",
                "included": True,
                "sha256": digest,
            },
            {
                "name": "blocked.txt",
                "size": 3,
                "mime": "text/plain",
                "message_id": "message-1",
                "included": False,
                "reason": "infected",
            },
        ],
        omitted_sections=[],
    )

    assert manifest["files"][0]["sha256"] == digest
    assert manifest["files"][1]["reason"] == "infected"
