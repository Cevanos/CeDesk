"""Import rules without a database: the one-account guard covers Freshdesk; a run's report
counts updated records and never calls unknown counts a match; two source fields for one
CeDesk key are counted, and suggestions never propose that; the groups line of the
pre-migration report doesn't promise teams the run won't set."""

from datetime import UTC, datetime
from typing import Any

from cedesk.helpdesk.domain import import_map, import_readiness
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.service.imports import api_accounts, framework


def test_a_freshdesk_connection_is_known_by_its_domain() -> None:
    assert api_accounts.guarded("freshdesk")
    assert api_accounts.account_of({"domain": "ACME"}, "freshdesk") == "acme.freshdesk.com"
    assert api_accounts.account_of({"domain": "https://acme.freshdesk.com/a"}, "freshdesk") == (
        "acme.freshdesk.com"
    )
    assert api_accounts.account_of({"domain": "bad host!"}, "freshdesk") is None
    assert api_accounts.bound("freshdesk", {"domain": "acme"}, "1") is None  # never bound by id
    why = api_accounts.clash("freshdesk", "other.freshdesk.com", ["acme.freshdesk.com"])
    assert why is not None and "acme.freshdesk.com" in why and "Freshdesk" in why
    assert api_accounts.clash("freshdesk", "acme.freshdesk.com", ["acme.freshdesk.com"]) is None


def row(counts: dict[str, Any], state: str = "done") -> dict[str, Any]:
    return {"counts": counts, "options": {"kinds": ["tickets"]}, "state": state}


def test_updated_tickets_are_accounted_for() -> None:
    counts = {
        "discovered": {"tickets": 5},
        "tickets": {"created": 2, "updated": 1, "skipped": 1, "failed": 1, "incomplete": 1},
    }
    found = framework.run_report(row(counts))["reconciliation"]["tickets"]
    assert found == {"in_source": 5, "accounted_for": 5, "difference": 0}


def test_counts_never_obtained_are_not_complete() -> None:
    unknown = row({"discovered": None, "tickets": {"created": 3}})
    assert framework.counts_unknown(unknown)
    assert framework._outcome(unknown, framework.run_report(unknown)) == (
        "complete_with_exceptions"
    )
    old = row({"tickets": {"created": 3}})  # from before the counts were asked
    assert not framework.counts_unknown(old)
    assert framework._outcome(old, framework.run_report(old)) == "complete"
    assert framework._baseline_missing({"discovered": None, "discover_tries": 1})
    assert not framework._baseline_missing(
        {"discovered": None, "discover_tries": framework.BASELINE_TRIES}
    )
    assert not framework._baseline_missing({"discovered": {"tickets": 1}, "discover_tries": 1})


def facts(**over: Any) -> import_readiness.CutoverFacts:
    base: dict[str, Any] = {
        "source": "zendesk", "state": "done", "sync_on": False, "last_sync_at": None,
        "open_failures": 0, "missing": 0, "unknown_agent_messages": 0,
        "open_without_team": 0, "verified_addresses": 1,
    }  # fmt: skip
    return import_readiness.CutoverFacts(**{**base, **over})


def test_the_cutover_never_says_unknown_counts_match() -> None:
    now = datetime.now(UTC)
    [unknown] = [
        c
        for c in import_readiness.cutover_checks(facts(counts_unknown=True), now)
        if c.key == "counts_match"
    ]
    assert unknown.status == "warning" and "can't tell" in unknown.detail
    [known] = [c for c in import_readiness.cutover_checks(facts(), now) if c.key == "counts_match"]
    assert known.status == "ok"


def test_two_fields_for_one_key_count_what_is_dropped() -> None:
    losses = rules.Losses()
    with rules.collecting(losses):
        out = rules.map_fields(
            {"order": "1", "order_no": "2", "ref": "1", "plan": "gold"},
            {"order_no": "order", "ref": "order"},
        )
    assert out == {"order": "1", "plan": "gold"}
    assert losses.take() == {"field_collision": 1}  # order_no's 2; ref's 1 is the same


def test_suggestions_never_put_two_fields_on_one_key() -> None:
    offered = import_map.Offered(
        groups=frozenset(), tags=frozenset(),
        fields=frozenset({"order_no", "ref", "order", "plan"}), teams=frozenset(),
    )  # fmt: skip
    answer = {"fields": [
        {"source": "order_no", "cedesk": "order_number", "confidence": 0.9},
        {"source": "ref", "cedesk": "order_number", "confidence": 0.9},  # taken
        {"source": "plan", "cedesk": "order", "confidence": 0.9},  # another field's own key
        {"source": "order", "cedesk": None, "confidence": 0.9},
    ]}  # fmt: skip
    found = import_map.check(answer, offered)["fields"]
    assert [(x["source"], x["cedesk"]) for x in found] == [
        ("order_no", "order_number"),
        ("order", None),
    ]


def test_matched_groups_are_not_promised_a_team_the_run_wont_set() -> None:
    report = import_readiness.pre_migration_report("zendesk", {}, 2, [], [])
    [groups] = [i for i in report.items if i.key == "groups"]
    assert "Pick that team for each when you start the import" in groups.note
