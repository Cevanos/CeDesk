"""The AI lock (AI-native plan, section 1): every AI feature is listed in every state; a
built one is available only with a working Cevanos connection and to roles that may use it;
a planned one is `not_built` whatever the connection. Also a guard: no AI code reaches
Cevanos except through the gate (service/ai_gate.py)."""

import re
from pathlib import Path
from uuid import uuid4

from cedesk.helpdesk.domain import ai_features as rules
from cedesk.helpdesk.domain.ai_features import AiState, Feature, FeatureState
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Role

SRC = Path(__file__).resolve().parents[2] / "src" / "cedesk"
EXISTING = {
    "summary",
    "improve",
    "translate",
    "draft",
    "orders",
    "contact",
    "ai_report",
    "autonomy",
    "drafts_ahead",
    "briefing",
    "nl_rules",
    "simulation",
    "ask",
    "import_mapping",
    "weekly_summary",
    "cross_language",
    "help_gaps",
    "learning",
    "handover_insights",
    "triage",
}  # AI-native features are added as they are built


def caller(role: Role = Role.admin, *, key: bool = False) -> Caller:
    return Caller(workspace_id=uuid4(), member_id=uuid4(), role=role, session_id=uuid4(),
                  api_key_id=uuid4() if key else None)  # fmt: skip


def states(state: AiState, who: Caller) -> dict[str, FeatureState]:
    return {f.value: v.state for f, v in rules.views(state, who).items()}


def test_every_feature_is_listed_in_every_state() -> None:
    for state in AiState:
        assert set(rules.views(state, caller())) == set(Feature)


def test_connected_admin_gets_every_built_feature_and_no_planned_one() -> None:
    found = states(AiState.ok, caller())
    assert {k for k, v in found.items() if v is FeatureState.available} == EXISTING
    assert {k for k, v in found.items() if v is FeatureState.not_built} == set(found) - EXISTING


def test_planned_features_are_not_built_whatever_the_connection() -> None:
    for state in AiState:
        for feature in Feature:
            if feature not in rules.BUILT:
                assert rules.view(feature, state, caller()) == rules.View(
                    FeatureState.not_built, rules.NOT_BUILT
                )


def test_without_a_working_connection_built_features_are_locked() -> None:
    no = rules.view(Feature.summary, AiState.not_connected, caller())
    assert no == rules.View(FeatureState.locked, rules.LOCKED)
    assert no.reason is not None and no.reason.startswith("Available with Cevanos")
    bad_key = rules.view(Feature.summary, AiState.key_unreadable, caller())
    assert bad_key == rules.View(FeatureState.locked, rules.KEY_UNREADABLE)
    spends = (AiState.credits_exhausted, AiState.daily_cap)  # reads spend no credits
    for state in AiState:
        if state is not AiState.ok:
            for feature in rules.BUILT:
                found = rules.view(feature, state, caller()).state
                if state in spends and feature in rules.READS:
                    assert found is FeatureState.available
                else:
                    assert found is not FeatureState.available


def test_paused_and_off_say_why() -> None:
    assert rules.view(Feature.summary, AiState.off, caller()) == rules.View(
        FeatureState.off, rules.OFF
    )
    for state, reason in (
        (AiState.down, rules.DOWN),
        (AiState.credits_exhausted, rules.CREDITS),
        (AiState.daily_cap, rules.DAILY_CAP),
    ):
        assert rules.view(Feature.draft, state, caller()) == rules.View(FeatureState.paused, reason)
    # Down stops reads too: nobody waits on a Cevanos that isn't there.
    assert rules.view(Feature.orders, AiState.down, caller()).state is FeatureState.paused
    assert rules.view(Feature.orders, AiState.off, caller()).state is FeatureState.off


def test_the_lock_comes_before_the_role() -> None:
    # A light agent without Cevanos sees "Available with Cevanos", not "your role can't".
    found = rules.view(Feature.draft, AiState.not_connected, caller(Role.light_agent))
    assert found.state is FeatureState.locked


def test_roles_see_what_their_rights_allow() -> None:
    light = states(AiState.ok, caller(Role.light_agent))
    assert light["summary"] is FeatureState.available
    assert light["draft"] is FeatureState.no_access  # needs `reply`
    agent = states(AiState.ok, caller(Role.agent))
    assert agent["draft"] is FeatureState.available
    assert agent["ai_report"] is FeatureState.no_access  # needs `reports`
    found = rules.view(Feature.ai_report, AiState.ok, caller(Role.agent))
    assert found.reason == rules.NO_ACCESS


def test_api_keys_only_for_cevanos_reads() -> None:
    assert rules.FOR_API_KEYS == {Feature.ai_report, Feature.orders, Feature.contact}
    found = states(AiState.ok, caller(key=True))
    available = {k for k, v in found.items() if v is FeatureState.available}
    assert available == {"ai_report", "orders", "contact"}
    assert rules.view(Feature.summary, AiState.ok, caller(key=True)) == rules.View(
        FeatureState.no_access, rules.NOT_FOR_KEYS
    )


def test_feature_keys_are_unique_and_stable() -> None:
    values = [f.value for f in Feature]
    assert len(values) == len(set(values))
    # The existing buttons keep their keys (the frontend reads them from GET /me).
    assert {f.value for f in rules.BUILT} == EXISTING


def test_only_the_gate_opens_the_cevanos_link() -> None:
    """`open_link` gives the workspace's Cevanos client: only the gate may call it, so a
    feature can't skip the lock. (The handover webhook, AI6, uses the link it opened for
    the handover: that is Cevanos calling us; see service/ai_gate.py.)"""
    callers = []
    for path in sorted((SRC / "helpdesk").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"\bopen_link\(", text.replace("def open_link(", "")):
            callers.append(path.relative_to(SRC).as_posix())
    assert callers == ["helpdesk/service/ai_gate.py"]


def test_ai_services_use_the_gate() -> None:
    for name in ("ai.py", "apps.py"):
        text = (SRC / "helpdesk" / "service" / name).read_text(encoding="utf-8")
        assert "ai_gate.require(" in text, name
