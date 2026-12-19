"""One Intercom workspace per CeDesk workspace (Intercom plan I-2): the rules that need no
database. The guard itself (with its lock) is in `tests/db/test_import_intercom_export.py`."""

import asyncio

import httpx

from cedesk.helpdesk.service.imports import intercom_account as acc
from cedesk.helpdesk.service.imports.intercom_account import account_of, bound, clash, clean
from tests.unit.test_import_intercom import Mock, connector


def test_ids_are_cleaned_and_anything_else_is_no_id() -> None:
    assert clean(" ABC123 ") == "abc123" and clean("a_b-1") == "a_b-1"
    assert clean("") is None and clean(None) is None and clean("a b") is None
    assert clean("x" * 65) is None and clean("../etc") is None


def test_the_account_of_an_api_connection_and_of_an_export() -> None:
    assert account_of({acc.ACCOUNT_KEY: "abc123", "region": "us"}) == "abc123"
    assert account_of({"region": "us"}) is None  # made before Phase I-2: not bound yet
    export = {"mode": "export", "format": acc.EXPORT_FORMAT,
              "validation": {"report": {"account": "abc123"}}}  # fmt: skip
    assert account_of(export) == "abc123"
    assert account_of({**export, "format": "zendesk-export-v1"}) is None


def test_a_different_id_clashes_a_renamed_or_same_one_never() -> None:
    assert clash("abc123", ["abc123", None]) is None  # same id (renamed or not), legacy
    assert clash("abc123", []) is None
    assert clash(None, ["zzz"]) is None  # unknown yet: the worker binds it, then checks
    why = clash("abc123", ["zzz999", "abc123"])
    assert why is not None and "zzz999" in why and "abc123" in why


def test_binding_never_replaces_an_account_or_touches_an_export() -> None:
    assert bound({"region": "us"}, "ABC123") == {"region": "us", acc.ACCOUNT_KEY: "abc123"}
    assert bound({acc.ACCOUNT_KEY: "abc123"}, "zzz") is None
    assert bound({"mode": "export"}, "abc123") is None
    assert bound({}, None) is None


def test_the_connector_reads_the_stable_id_not_only_the_name() -> None:
    info = asyncio.run(connector(Mock()).check())
    assert (info.name, info.account_id) == ("Acme Inc", "abc123")


def test_an_answer_without_an_id_code_is_no_id() -> None:
    reply = httpx.Response(200, json={"type": "admin", "app": {"name": "Acme Inc"}})
    info = asyncio.run(connector(Mock(override=reply)).check())
    assert info.account_id is None and info.name == "Acme Inc"
