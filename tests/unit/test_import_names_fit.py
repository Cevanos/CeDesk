"""A source's tags and field names made fit CeDesk's rules: nothing is merged into another
name or dropped unseen, and a name has one key whatever ticket it is on."""

import re

import pytest

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain import tickets

FIELD_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def counted(fn: object) -> dict[str, int]:
    losses = rules.Losses()
    with rules.collecting(losses):
        fn()  # type: ignore[operator]
    return losses.take()


def test_every_tag_the_import_makes_is_one_cedesk_accepts() -> None:
    for raw in ["日本語", "café", "Straße", "vip 日本", "🔥", "c++", "x" * 60, "Ünïcödé-Tag"]:
        tag = rules.tag_of(raw)
        assert tickets.TAG.match(tag), (raw, tag)
        assert tickets.clean_tags([tag]) == [tag]


def test_accents_come_off_and_case_and_spaces_are_not_a_change() -> None:
    assert rules.tag_of("Café") == "cafe"
    assert rules.tag_of("Straße") == "strasse"
    assert rules.tag_of("VIP Customer") == "vip-customer"
    assert counted(lambda: rules.all_tags(["VIP Customer", "vip"], "zendesk", count=True)) == {}


def test_a_tag_in_another_script_is_kept_under_a_stable_code_not_dropped() -> None:
    tag = rules.tag_of("日本語")
    assert re.fullmatch(r"tag-[0-9a-f]{8}", tag)
    assert rules.tag_of(" 日本語 ") == tag  # the same source tag, the same CeDesk tag
    assert rules.tag_of("中文") != tag
    # Latin letters next to another script don't merge into the plain Latin tag.
    mixed = rules.tag_of("vip 日本")
    assert mixed.startswith("vip-") and mixed != "vip"
    assert rules.tag_of("🔥") != "" and rules.tag_of("c++") != rules.tag_of("c")


def test_long_tags_sharing_their_first_40_characters_stay_apart() -> None:
    a, b = "x" * 40 + "-billing", "x" * 40 + "-shipping"
    assert rules.tag_of(a) != rules.tag_of(b)
    assert len(rules.tag_of(a)) == 40 and rules.tag_of(a) == rules.tag_of(a)
    assert rules.tag_of("y" * 40) == "y" * 40  # 40 or fewer: as before
    assert len(rules.all_tags([a, b], "zendesk")) == 3


def test_a_changed_or_dropped_tag_is_counted() -> None:
    got = counted(
        lambda: rules.all_tags(["café", "日本語", "x" * 60, "!!!", "ok"], "csv", count=True)
    )
    assert got == {"tag_renamed": 3, "tag_dropped": 1}
    assert rules.tag_of("!!!") == ""
    # Only when asked: clean_tags and verify run more than once a ticket.
    assert counted(lambda: rules.clean_tags(["café"], "csv")) == {}
    assert counted(lambda: rules.more_tags(["café"], "csv")) == {"tag_renamed": 1}
    for key in ("tag_renamed", "tag_dropped"):
        assert key in rules.LOSS_KEYS


def test_an_admins_tag_map_names_the_fitted_tag() -> None:
    options = rules.options({"tag_map": {"日本語": "japan", "Café": None}})
    assert rules.all_tags(["日本語", "café"], "zendesk", options.tag_map) == [
        "imported-zendesk", "japan"]  # fmt: skip


def test_a_long_field_name_has_one_key_alone_or_next_to_its_40_character_twin() -> None:
    long = "Customer preferred delivery window for orders (local time)"
    twin = long[:40]
    key = rules.field_key(long)
    assert FIELD_KEY.match(key) and len(key) == 40
    alone = rules.clean_fields({long: "am"})
    together = rules.clean_fields({twin: "x", long: "am"})
    reversed_ = rules.clean_fields({long: "am", twin: "x"})
    assert alone[key] == together[key] == reversed_[key] == "am"
    assert together[rules.field_key(twin)] == reversed_[rules.field_key(twin)] == "x"


def test_two_long_field_names_never_share_a_key() -> None:
    names = [f"{'Shipping address line for the customer'} {i} extra words" for i in range(200)]
    keys = {rules.field_key(n) for n in names}
    assert len(keys) == len(names)
    assert all(FIELD_KEY.match(k) for k in keys)


def test_a_field_name_of_40_or_fewer_keeps_its_key() -> None:
    assert rules.field_key("Order ID") == "order_id"
    assert rules.field_key("a" * 40) == "a" * 40
    assert rules.field_key("9lives") == "f_9lives"
    assert rules.field_key("9" * 39) == rules.field_key("9" * 39)
    assert FIELD_KEY.match(rules.field_key("9" * 39))


# A run keeps the naming rules it started with


def test_the_old_rules_give_the_names_a_run_started_before_the_change_used() -> None:
    old = rules.NAMES_OLD
    assert rules.tag_of("Café", old) == "caf"
    assert rules.tag_of("x" * 60, old) == "x" * 40
    assert rules.field_key("a" * 50, old) == "a" * 40
    assert rules.field_key("123 order", old) == "f_123_order"
    assert counted(lambda: rules.all_tags(["Café", "日本"], "zendesk", count=True, names=old)) == {}
    assert rules.clean_fields({"b" * 50: "v"}, old) == {"b" * 40: "v"}


def test_a_saved_run_without_a_version_keeps_the_old_rules_and_a_new_one_gets_the_new() -> None:
    raw = {"tag_map": {"Café": None}, "field_map": {"c" * 50: None}}
    saved = rules.options(raw, saved=True)
    assert saved.names == rules.NAMES_OLD
    assert saved.tag_map == {"caf": None} and saved.field_map == {"c" * 40: None}
    fresh = rules.options(raw)
    assert fresh.names == rules.NAMES_NOW and fresh.tag_map == {"cafe": None}
    assert fresh.as_json()["names"] == rules.NAMES_NOW
    assert rules.options(fresh.as_json(), saved=True).names == rules.NAMES_NOW
    assert rules.options({**raw, "names": 1}).names == rules.NAMES_NOW  # never chosen by hand


def test_an_unknown_saved_version_is_refused() -> None:
    with pytest.raises(rules.BadOptions):
        rules.options({"names": 9}, saved=True)


def test_a_field_an_earlier_import_made_keeps_its_old_key() -> None:
    from cedesk.helpdesk.domain import import_fields as plan

    name = "Customer preferred delivery window for orders"  # over 40
    old, new = rules.field_key(name, rules.NAMES_OLD), rules.field_key(name)
    assert old != new
    field = rules.SourceField("contact", "f1", name, name, "text")
    have = {"contact": {old: plan.Existing("text")}}
    assert plan.check([field], have)[0].source_key == old
    assert plan.check([field], {})[0].source_key == new
