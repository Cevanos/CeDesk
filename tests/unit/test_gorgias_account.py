"""One Gorgias account per CeDesk workspace (Gorgias plan, Phase G-2): the pure rules."""

from cedesk.helpdesk.domain.import_files import FileProblem
from cedesk.helpdesk.service.imports import gorgias_account as g
from cedesk.helpdesk.service.imports.file_source import Validation


def test_clean_takes_the_account_name_from_anything_the_admin_or_a_file_gives() -> None:
    for raw in ("acme", " ACME ", "acme.gorgias.com", "https://acme.gorgias.com/app/ticket/9"):
        assert g.clean(raw) == "acme", raw
    for raw in (None, "", "   ", "acme.zendesk.com/x y", "a b", "-x-"):
        assert g.clean(raw) is None, raw


def test_an_api_connection_s_account_is_its_domain_even_when_closed_or_old() -> None:
    # Every Gorgias API connection has `domain` (required at connect): never unknown.
    assert g.account_of({"domain": "Acme.gorgias.com"}) == "acme"
    assert g.account_of({"domain": "acme", "source_account": "other"}) == "acme"


def test_an_export_s_account_is_the_one_its_validation_settled() -> None:
    settings = {"mode": "export", "format": g.EXPORT_FORMAT,
                "validation": {"report": {"account": "acme"}}}  # fmt: skip
    assert g.account_of(settings) == "acme"
    assert g.account_of({**settings, "format": "zendesk-export-v1"}) is None
    assert g.account_of({"mode": "export", "format": g.EXPORT_FORMAT}) is None


def test_clash_allows_the_same_account_and_a_first_import() -> None:
    assert g.clash("acme", []) is None
    assert g.clash("acme", ["acme", "acme"]) is None


def test_clash_refuses_another_account_and_says_a_rename_is_checked_by_hand() -> None:
    why = g.clash("beta", ["acme"])
    assert why is not None and "acme" in why and "beta" in why and "renamed" in why


def test_clash_refuses_everything_while_two_accounts_are_already_mixed() -> None:
    why = g.clash("acme", ["acme", "beta"])  # even the account already there
    assert why is not None and "administrator" in why and "acme, beta" in why


def test_clash_never_binds_an_earlier_unidentified_import_to_a_new_account() -> None:
    assert g.clash("acme", [None]) == g.UNKNOWN_EARLIER
    assert g.clash(None, ["acme"]) == g.UNKNOWN_EARLIER


def test_answered_differs_catches_a_renamed_account_at_connect() -> None:
    assert g.answered_differs({"domain": "acme"}, "acme.gorgias.com") is None
    why = g.answered_differs({"domain": "acme"}, "acme-new.gorgias.com")
    assert why is not None and "acme-new" in why


def test_settle_account_prefers_the_records_and_refuses_a_mismatch_or_nothing() -> None:
    found = Validation(report={"account_found": "acme"})
    assert g.settle_account(found, {}).report["account"] == "acme"
    assert g.settle_account(found, {}).report["account_from"] == "records"
    both = g.settle_account(found, {g.DECLARED_KEY: "acme"})
    assert not both.problems
    differs = g.settle_account(found, {g.DECLARED_KEY: "beta"})
    assert differs.problems and "beta" in differs.problems[0].reason
    declared = g.settle_account(Validation(), {g.DECLARED_KEY: "acme"})
    assert declared.report["account"] == "acme" and declared.report["account_from"] == "declared"
    neither = g.settle_account(Validation(), {})
    assert neither.problems[0].reason == g.UNKNOWN_EXPORT
    already = Validation(problems=[FileProblem("x", "bad")])
    assert g.settle_account(already, {}) is already
