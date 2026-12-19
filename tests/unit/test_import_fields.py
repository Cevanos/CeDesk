"""Import plan Phase 5: the field compatibility checker, the Admin's decisions and value
conversion (`domain/import_fields.py`). Every row of the plan's kind table is here."""

from datetime import date, datetime

import pytest

from cedesk.helpdesk.domain import import_fields as f
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_fields import Decision, Existing, Rejected
from cedesk.helpdesk.domain.imports import SourceField


def sf(entity: str, kind: str, key: str = "k", n: int = 0, **kw: object) -> SourceField:
    choices = tuple((f"v{i}", f"Option {i}") for i in range(n))
    return SourceField(entity, "1", key, "Label", kind, choices, **kw)  # type: ignore[arg-type]


def one(defs: list[SourceField], have: dict[str, dict[str, Existing]] | None = None) -> f.Outcome:
    (found,) = f.check(defs, have or {})
    return found


# (generic kind, source type, contact/company outcome, ticket outcome)
TABLE = [
    ("text", "text", ("exact", "text"), ("exact", "text")),
    ("text", "custom_paragraph", ("exact", "text"), ("exact", "text")),
    ("text", "custom_url", ("exact", "text"), ("exact", "text")),
    ("number", "integer", ("exact", "number"), ("exact", "number")),
    ("number", "custom_decimal", ("exact", "number"), ("exact", "number")),
    ("checkbox", "checkbox", ("exact", "checkbox"), ("needs_choice", None)),
    ("date", "custom_date", ("exact", "date"), ("needs_choice", None)),
    ("dropdown", "tagger", ("exact", "select"), ("exact", "select")),
    ("multiselect", "multiselect", ("needs_choice", None), ("needs_choice", None)),
    ("other", "regexp", ("unsupported", None), ("unsupported", None)),
    ("other", "lookup", ("unsupported", None), ("unsupported", None)),
    ("other", "nested_field", ("unsupported", None), ("unsupported", None)),
]


@pytest.mark.parametrize(("generic", "kind", "person", "ticket"), TABLE)
@pytest.mark.parametrize("entity", ["contact", "company", "ticket"])
def test_every_row_of_the_kind_table(
    entity: str, generic: str, kind: str, person: tuple[str, str | None],
    ticket: tuple[str, str | None],
) -> None:  # fmt: skip
    assert f.generic_kind(kind) == generic
    found = one([sf(entity, kind, n=3 if generic in ("dropdown", "multiselect") else 0)])
    want = ticket if entity == "ticket" else person
    assert (found.status, found.target_kind) == want


def test_the_choices_each_outcome_allows() -> None:
    assert one([sf("ticket", "checkbox")]).allowed == ("select", "text", "skip")
    assert one([sf("ticket", "date")]).allowed == ("text", "skip")
    assert one([sf("ticket", "multiselect", n=2)]).allowed == ("text", "tags", "skip")
    assert one([sf("contact", "multiselect", n=2)]).allowed == ("text", "skip")  # no tags
    assert one([sf("contact", "regexp")]).allowed == ("text", "skip")
    assert one([sf("contact", "text")]).allowed == ("keep", "skip")


def test_a_dropdown_over_50_options_needs_a_choice() -> None:
    assert one([sf("contact", "dropdown", n=50)]).status == "exact"
    big = one([sf("contact", "dropdown", n=51)])
    assert (big.status, big.allowed) == ("needs_choice", ("text", "skip"))


def test_builtin_fields_are_listed_not_planned() -> None:
    found = f.check([sf("ticket", "status"), sf("ticket", "text", key="x", default=True)], {})
    assert [o.status for o in found] == ["builtin", "builtin"]
    assert f.decide(found, {}) == {}


def test_an_existing_field_of_the_same_kind_is_reused() -> None:
    found = one([sf("contact", "text", key="tier")], {"contact": {"tier": Existing("text")}})
    assert (found.status, found.target_key, found.reuse) == ("exact", "tier", True)
    d = f.decide([found], {})["contact:tier"]
    assert d.create is False


def test_an_existing_field_of_another_kind_is_never_changed_a_new_key_is_proposed() -> None:
    have = {"contact": {"tier": Existing("number")}}
    found = one([sf("contact", "text", key="tier")], have)
    assert found.target_key == "tier_src" and not found.reuse and "another kind" in found.note
    both = {"contact": {"tier": Existing("number"), "tier_src": Existing("date")}}
    blocked = one([sf("contact", "text", key="tier")], both)
    assert (blocked.status, blocked.allowed) == ("unsupported", ("skip",))


def test_an_existing_select_missing_options_is_not_changed_values_are_rejected() -> None:
    have = {"contact": {"k": Existing("select", ("Option 0",))}}
    found = one([sf("contact", "dropdown", n=2)], have)
    assert found.reuse and "lacks 1" in found.note


def test_workspace_limits_are_checked() -> None:
    have = {"contact": {f"c{i}": Existing("text") for i in range(49)}}
    defs = [sf("contact", "text", key="one"), sf("contact", "text", key="two"),
            sf("contact", "text", key="c0")]  # fmt: skip
    found = f.check(defs, have)
    assert [o.status for o in found] == ["exact", "over_limit", "exact"]  # c0 is reused
    assert found[1].allowed == ("skip",)
    with pytest.raises(f.PlanError, match="two"):
        f.decide(found, {})
    assert f.decide(found, {"contact:two": "skip"})["contact:two"].action == "skip"
    assert f.LIMITS == {"contact": 50, "company": 50}


def test_decide_refuses_open_or_wrong_choices_and_defaults_exact_to_keep() -> None:
    found = f.check([sf("ticket", "checkbox", key="opted"), sf("ticket", "text", key="order")], {})
    with pytest.raises(f.PlanError, match=r"opted"):
        f.decide(found, {})
    with pytest.raises(f.PlanError, match="Not allowed"):
        f.decide(found, {"ticket:opted": "keep"})
    got = f.decide(found, {"ticket:opted": "select"})
    assert got["ticket:order"].action == "store" and got["ticket:order"].kind == "text"
    assert got["ticket:opted"].yes_no and got["ticket:opted"].options == ("Yes", "No")
    assert not got["ticket:opted"].create  # tickets keep values on the ticket (no type)


def test_keys_are_the_import_keys_so_old_runs_keep_matching() -> None:
    found = one([SourceField("ticket", "503", "Order ID", "Order ID", "text")])
    assert found.source_key == rules.field_key("Order ID") == "order_id"


def test_convert_each_kind() -> None:
    assert f.convert(Decision("store", "t", "text"), ["a", "b"]) == "a, b"
    assert f.convert(Decision("store", "t", "text"), True) == "true"
    assert f.convert(Decision("store", "n", "number"), "12") == 12
    assert f.convert(Decision("store", "n", "number"), "1.5") == 1.5
    assert f.convert(Decision("store", "c", "checkbox"), "yes") is True
    assert f.convert(Decision("store", "d", "date"), "2024-03-01T10:00:00Z") == "2024-03-01"
    assert f.convert(Decision("store", "d", "date"), datetime(2024, 1, 2)) == "2024-01-02"
    assert f.convert(Decision("store", "d", "date"), date(2024, 1, 3)) == "2024-01-03"
    assert f.convert(Decision("store", "s", "select", ("Gold",)), "Gold") == "Gold"
    yes_no = Decision("store", "s", "select", ("Yes", "No"), yes_no=True)
    assert f.convert(yes_no, False) == "No"


@pytest.mark.parametrize(
    ("decision", "value"),
    [
        (Decision("store", "n", "number"), "many"),
        (Decision("store", "n", "number"), True),
        (Decision("store", "c", "checkbox"), "maybe"),
        (Decision("store", "d", "date"), "soon"),
        (Decision("store", "s", "select", ("Gold",)), "Silver"),
        (Decision("store", "t", "text"), "x" * 2001),
    ],
)
def test_values_the_field_cant_hold_are_rejected_never_silently_converted(
    decision: Decision, value: object
) -> None:
    with pytest.raises(Rejected) as exc:
        f.convert(decision, value)
    assert str(value)[:20] not in str(exc.value) or isinstance(value, bool)  # no value in it


def test_ticket_text_keeps_the_imports_own_cut() -> None:
    (o,) = f.check([sf("ticket", "text", key="notes")], {})
    d = f.decide([o], {})["ticket:notes"]
    assert f.convert(d, "x" * 5000) == "x" * 5000  # cut later as before (`field_cut`)


def test_tags_from_a_multi_select() -> None:
    assert f.tags_of(["Mobile app", "Web app", "Mobile app"]) == ["mobile_app", "web_app"]
    assert f.tags_of("a, b") == ["a", "b"]


def test_definitions_are_inferred_from_values() -> None:
    found = {d.key: d.kind for d in f.infer("contact", [
        {"vip": True, "seats": 3, "note": "hi", "mixed": 1},
        {"vip": False, "seats": 4.5, "note": None, "mixed": "x"},
    ])}  # fmt: skip
    assert found == {"vip": "checkbox", "seats": "number", "note": "text", "mixed": "text"}


def test_the_plan_option_is_validated() -> None:
    chosen = rules.options({"field_plan": {"ticket:opted": "select", "contact:tier": "skip"}})
    assert chosen.field_plan == {"ticket:opted": "select", "contact:tier": "skip"}
    assert chosen.as_json()["field_plan"]["ticket:opted"] == "select"
    for bad in ({"user:x": "keep"}, {"ticket:Bad Key": "keep"}, {"ticket:x": "maybe"}, ["x"]):
        with pytest.raises(rules.BadOptions):
            rules.options({"field_plan": bad})
