"""AI import mapping (Feature 8): the checks on the AI's suggestions, without a database."""

from cedesk.helpdesk.domain import import_map as rules

OFFERED = rules.Offered(groups=frozenset({"g1"}), tags=frozenset({"vip"}),
                        fields=frozenset({"size"}), teams=frozenset({"t1"}))  # fmt: skip


def test_types_are_guessed_from_values() -> None:
    assert rules.guess_kind(["1", 2, "3.5"]) == "number"
    assert rules.guess_kind(["true", False]) == "boolean"
    assert rules.guess_kind(["2026-11-30T10:00:00Z"]) == "date"
    assert rules.guess_kind(["M", "3"]) == "text"
    assert rules.guess_kind([None, ""]) == "text"


def test_only_what_cedesk_offered_is_kept() -> None:
    found = rules.check({
        "groups": [{"source_id": "g1", "team_id": "t1", "confidence": 0.5},
                   {"source_id": "g1", "team_id": None, "confidence": 0.9},  # repeated
                   {"source_id": "g1", "team_id": "t9", "confidence": 0.9}],
        "tags": [{"source": "vip", "cedesk": "vip-customer", "confidence": True},  # not a number
                 {"source": "vip", "cedesk": "vip-customer", "confidence": 0.8}],
        "fields": [{"source": "size", "cedesk": "source_url", "confidence": 0.9},
                   "nonsense"],
    }, OFFERED)  # fmt: skip
    assert found["groups"] == [{"source_id": "g1", "team_id": "t1", "confidence": 0.5,
                                "reason": None, "check": True}]  # fmt: skip
    assert [t["cedesk"] for t in found["tags"]] == ["vip-customer"]
    assert found["fields"] == []
    assert rules.check({"groups": "all"}, OFFERED) == {"groups": [], "tags": [], "fields": []}
