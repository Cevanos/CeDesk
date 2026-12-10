from datetime import UTC, datetime, timedelta

from cedesk.helpdesk.domain.resolved_chats import default_message, ends_now, worth_asking

NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def test_the_default_message_promises_only_the_time_there_is() -> None:
    assert default_message(1).endswith("within 24 hours.")
    assert default_message(7).endswith("within 7 days.")
    assert default_message(None).endswith("just reply here.")
    assert "new message" in default_message(0)


def test_when_a_resolved_chat_ends() -> None:
    assert not ends_now(None, NOW - timedelta(days=400), NOW)
    assert not ends_now(1, NOW - timedelta(hours=23), NOW)
    assert ends_now(1, NOW - timedelta(hours=24), NOW)
    assert not ends_now(0, NOW - timedelta(seconds=30), NOW)  # the resolve message leaves first
    assert ends_now(0, NOW - timedelta(minutes=2), NOW)


def test_only_short_statements_are_asked_about() -> None:
    assert worth_asking("it works now")
    assert not worth_asking("ok, but can you cancel order 12?")
    assert not worth_asking("is it fixed\uff1f")
    assert not worth_asking("x" * 501)
