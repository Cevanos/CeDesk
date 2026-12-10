"""The "ask or tell" box (Feature 6): the intent checks, without a database."""

from uuid import uuid4

from cedesk.helpdesk.domain import ask as rules
from cedesk.helpdesk.domain.ai_log import Kind

TEAM, MEMBER = str(uuid4()), str(uuid4())
NAMES = rules.Names(teams=frozenset({TEAM}), members=frozenset({MEMBER}))


def test_only_the_three_intents_run() -> None:
    assert rules.parse_intent({"type": "export"}, NAMES).type == "refused"
    assert rules.parse_intent({"type": "unclear"}, NAMES).type == "unclear"
    found = rules.parse_intent({"type": "search", "filter": {"assignee": "me"}}, NAMES)
    assert found.filter is not None and found.filter.list_filter() == {"scope": "mine"}
    for raw in (
        {"type": "search", "filter": {"team_id": str(uuid4())}},  # not offered
        {"type": "search", "filter": {"status": "deleted"}},
        {"type": "search", "filter": {"older_than_hours": True}},
        {"type": "search", "filter": "everything"},
        {"type": "change", "filter": {}, "change": {}},
        {"type": "change", "filter": {}, "change": {"status": "open"}},
        {"type": "change", "filter": {}, "change": {"assignee_id": str(uuid4())}},
        {"type": "question", "report": {"metric": "created", "filters": {"secret": 1}}},
    ):
        assert rules.parse_intent(raw, NAMES).type == "unclear", raw


def test_changes_map_to_action_kinds() -> None:
    def change(raw: dict[str, object]) -> rules.Change:
        return rules.parse_change(raw, NAMES)

    assert change({"assignee_id": None}).kind is Kind.assign
    assert change({"team_id": TEAM}).keys == frozenset({"team_id", "assignee_id"})
    assert change({"status": "resolved"}).kind is Kind.close
    assert change({"status": "pending"}).kind is Kind.pending
    tag = change({"add_tag": " Late "})
    assert tag.kind is Kind.tag and tag.ticket_changes() == {"add_tags": ["late"]}


def test_a_phrase_may_only_use_cedesks_numbers() -> None:
    allowed = rules.numbers_in([12, 37.5, None], "How many since 2026-11-23?")
    assert not rules.invented("12 tickets, 37.5 minutes on average since 23 Nov.", allowed)
    assert rules.invented("About 40 tickets.", allowed)
    assert rules.plain_answer("Average first response", "minutes", 37.5, "now") == (
        "Average first response: 37.5 minutes now."
    )
    assert rules.check_text("  two   words ") == "two words"
