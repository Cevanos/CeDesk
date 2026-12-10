"""Today briefing ranking (AI-native plan Feature 1). Pure."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from cedesk.helpdesk.domain import briefing as b
from cedesk.helpdesk.domain.briefing import Item, Rank

NOW = datetime(2026, 11, 29, 9, tzinfo=UTC)


def item(rank: int, minutes: int = 0, kind: str = "x") -> Item:
    return Item(kind, uuid4(), None, "t", "why", rank, NOW - timedelta(minutes=minutes))


def test_money_first_then_sla_then_drafts_and_oldest_first() -> None:
    items = [item(Rank.draft), item(Rank.proposal), item(Rank.sla_close),
             item(Rank.approval), item(Rank.sla_breached, 5), item(Rank.sla_breached, 50),
             item(Rank.draft_low), item(Rank.ai_failed), item(Rank.incident)]  # fmt: skip
    found = b.ranked(items)
    assert [i.rank for i in found] == [1, 2, 2, 3, 4, 5, 6, 7, 8]
    assert found[1].at < found[2].at


def test_at_most_fifty_each_once_and_paged() -> None:
    one = item(Rank.draft)
    found = b.ranked([one, one, *[item(Rank.sla_breached, n) for n in range(60)]])
    assert len(found) == b.MAX_ITEMS and one not in found
    first, cursor = b.page(found, None)
    assert len(first) == b.PAGE and cursor == str(b.PAGE)
    last, end = b.page(found, "40")
    assert len(last) == 10 and end is None
    assert b.page(found, "nope")[0] == first


def test_sla_close_is_under_a_quarter_left() -> None:
    created = NOW - timedelta(hours=8)
    assert b.sla_close(NOW + timedelta(hours=2), created, NOW)  # 2 of 10 hours left
    assert not b.sla_close(NOW + timedelta(hours=4), created, NOW)
    assert not b.sla_close(NOW - timedelta(minutes=1), created, NOW)  # breached, not close


def test_only_counts_go_to_cevanos() -> None:
    assert b.facts({"handled": 3, "subject": "secret"}) == {
        "handled": 3, "solved_alone": 0, "handed_over": 0, "drafts_ready": 0,
        "auto_actions": 0, "undone": 0}  # fmt: skip
