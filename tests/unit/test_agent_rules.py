"""The AI agent interface (differentiator plan #8): proposals, the contract header and
what an ai_agent key may reach, without a database."""

import pytest

from cedesk.helpdesk.domain import agent as rules
from cedesk.helpdesk.domain.api_keys import AGENT_ONLY, KeyAccess, capped, refusal
from cedesk.helpdesk.domain.permissions import Action


def test_the_contract_header() -> None:
    rules.check_contract(None)
    rules.check_contract("1")
    rules.check_contract(" 1 ")
    with pytest.raises(rules.AgentError, match="contract 1"):
        rules.check_contract("2")


def test_proposals_are_checked() -> None:
    assert rules.proposal(rules.ProposalKind.reply, {"text": " Hi "}).body == {"text": "Hi"}
    with pytest.raises(rules.AgentError, match="Write the note"):
        rules.proposal(rules.ProposalKind.note, {"text": "  "})
    wanted = {"priority": "high", "tags": [" vip "]}
    change = rules.proposal(rules.ProposalKind.field_change, wanted)
    assert change.body == {"priority": "high", "tags": ["vip"]}
    assert rules.changes(change.body) == {"priority": "high", "add_tags": ["vip"]}
    for bad in ({"status": "resolved"}, {"priority": "now"}, {}, {"tags": "x"}):
        with pytest.raises(rules.AgentError):
            rules.proposal(rules.ProposalKind.field_change, bad)


def test_only_a_reply_is_edited_before_it_is_sent() -> None:
    assert rules.decided_state("reply", True) is rules.State.edited_and_sent
    assert rules.decided_state("note", False) is rules.State.approved
    with pytest.raises(rules.AgentError):
        rules.decided_state("note", True)


def test_team_scope() -> None:
    assert rules.in_scope((), "any")
    assert rules.in_scope(("a", "b"), "a")
    assert not rules.in_scope(("a",), "b")


@pytest.mark.parametrize(
    ("method", "path", "reason"),
    [
        ("GET", "/api/v1/agent/tickets", None),
        ("POST", "/api/v1/agent/tickets/x/proposals", None),
        ("GET", "/api/v1/me", None),
        ("POST", "/api/v1/me/password", AGENT_ONLY),
        ("GET", "/api/v1/tickets", AGENT_ONLY),
        ("POST", "/api/v1/tickets/x/messages", AGENT_ONLY),
        ("GET", "/api/v1/members", AGENT_ONLY),
        ("POST", "/api/v1/proposals/x/approve", AGENT_ONLY),
    ],
)
def test_an_agent_key_reaches_the_agent_routes_only(
    method: str, path: str, reason: str | None
) -> None:
    assert refusal(KeyAccess.ai_agent, method, path) == reason


def test_other_keys_never_reach_the_agent_routes() -> None:
    for level in (KeyAccess.read, KeyAccess.read_write, KeyAccess.admin):
        assert refusal(level, "GET", "/api/v1/agent/tickets") is not None


def test_an_agent_key_never_replies_changes_or_approves() -> None:
    found = capped(KeyAccess.ai_agent, frozenset(Action))
    for action in (Action.reply, Action.change_fields, Action.approve, Action.settings,
                   Action.export_contacts, Action.manage_access):  # fmt: skip
        assert action not in found
