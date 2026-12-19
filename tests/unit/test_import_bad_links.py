"""A link that isn't a web address never crashes an import (`urlsplit` raises `ValueError`),
and for uploaded exports the Admin decides whether to continue past it."""

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from cedesk.helpdesk.domain.import_files import (
    BAD_LINKS,
    FileProblem,
    bad_links_result,
    link_sample,
)
from cedesk.helpdesk.service.imports import (
    gorgias,
    gorgias_export,
    helpscout,
    http,
    intercom_export,
    zendesk_export,
    zoho,
)
from cedesk.helpdesk.service.imports.file_source import OpenedSet, Validation
from tests.unit.test_import_intercom_export import (
    fx,
    members,
    zipped,
)
from tests.unit.test_import_intercom_export import opened as intercom_opened
from tests.unit.test_import_zendesk_export import (
    USER,
    fixture_files,
    nd,
    ticket,
)
from tests.unit.test_import_zendesk_export import opened as zendesk_opened

BAD = "https://[bad-url"


@pytest.fixture(autouse=True)
def _indexes_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zendesk_export, "index_dir", lambda: tmp_path / "zendesk")
    monkeypatch.setattr(intercom_export, "index_dir", lambda: tmp_path / "intercom")


@pytest.fixture
def forced(monkeypatch: pytest.MonkeyPatch) -> None:
    """`urlsplit` refusing every link, whatever this Python version would do."""

    def refuse(url: str) -> Any:
        raise ValueError("Invalid IPv6 URL")

    monkeypatch.setattr(http, "urlsplit", refuse)


# The helper


def test_a_text_that_is_not_an_address_is_none_not_an_error() -> None:
    assert http.safe_urlsplit(BAD) is None
    found = http.safe_urlsplit("https://acme.zendesk.com/a/b")
    assert found is not None and found.hostname == "acme.zendesk.com"


def test_the_helper_never_depends_on_the_python_version(forced: None) -> None:
    assert http.safe_urlsplit("https://acme.zendesk.com/a") is None
    assert http.bad_link("https://acme.zendesk.com/a") is True
    assert http.bad_link("") is False


def test_no_importer_reads_a_link_without_the_helper() -> None:
    root = Path(http.__file__).parent
    raw = re.compile(r"(?<![\w.])urlsplit\(")
    offenders = [
        p.name
        for p in sorted(root.glob("*.py"))
        if p.name != "http.py" and raw.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


# Every site that read a link


@pytest.mark.parametrize("link", [BAD, "https://[::1", "http://[x"])
def test_every_importer_site_survives_a_bad_link(link: str) -> None:
    assert zendesk_export.host_of({"url": link}) is None
    assert zendesk_export._allowed(link) is False
    assert intercom_export._allowed(link) is False
    assert intercom_export._file_name({"url": link}) == "attachment"
    assert gorgias_export.account_in(link) is None
    assert helpscout._attachment_ids(link) is None
    raw = {"_links": {"web": {"href": link}}, "number": 7}
    assert helpscout._web_url(raw, "42").startswith("https://")


def test_a_gorgias_download_url_that_does_not_parse_is_fetched_as_it_is() -> None:
    connector = gorgias.GorgiasConnector.__new__(gorgias.GorgiasConnector)
    assert connector._download_url(BAD) == BAD


def test_zoho_keeps_the_summary_when_a_full_text_link_is_bad() -> None:
    connector = zoho.ZohoDeskConnector.__new__(zoho.ZohoDeskConnector)
    got = asyncio.run(connector._full_text("1", {"fullContentURL": BAD}))
    assert got is None


def test_a_forced_failure_is_handled_at_every_site(forced: None) -> None:
    link = "https://acme.zendesk.com/attachments/a"
    assert zendesk_export.host_of({"url": link}) is None
    assert zendesk_export._allowed(link) is False
    assert intercom_export._allowed(link) is False
    assert intercom_export._file_name({"url": link}) == "attachment"
    assert gorgias_export.account_in(link) is None
    assert helpscout._attachment_ids(link) is None


# What the Admin is told


def test_nothing_to_say_when_every_link_is_fine() -> None:
    assert bad_links_result(0, [], frozenset()) == ([], [])


def test_the_problem_can_be_continued_past_and_names_where() -> None:
    problems, warnings = bad_links_result(3, ["ticket 7: https://[bad-url"], frozenset())
    assert warnings == []
    (p,) = problems
    assert p.code == BAD_LINKS and p.acceptable is True
    assert "3 attachment link(s)" in p.reason and "ticket 7" in p.reason
    assert p.as_json()["code"] == BAD_LINKS and p.as_json()["acceptable"] is True


def test_once_accepted_it_is_only_a_warning() -> None:
    problems, warnings = bad_links_result(3, ["ticket 7: x"], frozenset({BAD_LINKS}))
    assert problems == []
    assert len(warnings) == 1 and "plain links" in warnings[0]


def test_a_sample_never_shows_the_part_of_a_link_that_holds_a_token() -> None:
    sample = link_sample("ticket 9", "https://[x/signed-TOKEN/file.png?token=SECRET#frag")
    assert sample == "ticket 9: https://[x"
    assert len(link_sample("t", "h" * 500)) < 80
    assert "pass" not in link_sample("t", "https://user:pass@[x/a.png")


def test_a_bad_link_to_a_file_that_is_in_the_export_is_not_a_problem() -> None:
    conv = fx("conversation_503")
    part = conv["conversation_parts"]["conversation_parts"][0]
    part["attachments"].append({"type": "upload", "name": "invoice.pdf", "url": BAD})
    s = intercom_opened({"e.zip": zipped(members(conversations=[conv]))})
    v = intercom_export.validate(s)
    assert not [p for p in v.problems if p.code == BAD_LINKS]


def test_a_plain_problem_has_no_code_in_its_json() -> None:
    assert FileProblem("f", "r").as_json() == {"file": "f", "reason": "r"}


# Uploaded exports


def _zendesk_upload(url: str) -> dict[str, bytes]:
    files = fixture_files()
    rows = [
        ticket(
            1,
            comments=[
                {
                    "id": 10,
                    "author_id": 1,
                    "public": True,
                    "plain_body": "see file",
                    "created_at": "2025-01-01T08:00:00Z",
                    "attachments": [{"file_name": "a.png", "content_url": url}],
                }
            ],
        )
    ]
    files["tickets.ndjson"] = nd(rows)
    files["users.ndjson"] = nd([USER])
    return files


def _zendesk_check(url: str, accepted: frozenset[str] = frozenset()) -> Validation:
    opened = zendesk_opened(_zendesk_upload(url))
    opened.accepted = accepted
    return zendesk_export.validate(opened)


def test_a_zendesk_export_with_a_bad_link_waits_for_the_admin() -> None:
    v = _zendesk_check(BAD)
    codes = [(p.code, p.acceptable) for p in v.problems]
    assert codes == [(BAD_LINKS, True)]
    assert v.report["attachments_bad_link"] == 1
    assert v.report["attachments_not_copyable"] == 0


def test_a_zendesk_export_continues_when_the_admin_accepted() -> None:
    v = _zendesk_check(BAD, frozenset({BAD_LINKS}))
    assert not v.problems
    assert any("aren't valid web addresses" in w for w in v.warnings)
    assert v.counts["tickets"] == 1


def test_a_broken_link_that_is_not_https_is_not_offered_as_kept() -> None:
    v = _zendesk_check("http://[bad-url")
    assert not v.problems
    assert v.report["attachments_bad_link"] == 0


def test_a_zendesk_link_to_another_host_is_still_only_a_warning() -> None:
    v = _zendesk_check("https://files.example.org/a.png")
    assert not v.problems
    assert v.report["attachments_bad_link"] == 0
    assert v.report["attachments_not_copyable"] == 1


def _intercom_check(accepted: frozenset[str] = frozenset()) -> Validation:
    conv = fx("conversation_503")
    part = conv["conversation_parts"]["conversation_parts"][0]
    part["attachments"].append({"type": "upload", "name": "x.png", "url": BAD})
    s = intercom_opened({"e.zip": zipped(members(conversations=[conv], files=False))})
    s.accepted = accepted
    return intercom_export.validate(s)


def test_an_intercom_export_with_a_bad_link_waits_for_the_admin() -> None:
    v = _intercom_check()
    assert [(p.code, p.acceptable) for p in v.problems] == [(BAD_LINKS, True)]
    assert v.report["attachments_bad_link"] == 1


def test_an_intercom_broken_link_that_is_not_https_is_counted_once_as_missing() -> None:
    conv = fx("conversation_503")
    part = conv["conversation_parts"]["conversation_parts"][0]
    part["attachments"].append({"type": "upload", "name": "x.png", "url": "http://[bad"})
    s = intercom_opened({"e.zip": zipped(members(conversations=[conv], files=False))})
    v = intercom_export.validate(s)
    assert not [p for p in v.problems if p.code == BAD_LINKS]
    assert v.report["attachments_bad_link"] == 0


def test_an_intercom_export_continues_when_the_admin_accepted() -> None:
    v = _intercom_check(frozenset({BAD_LINKS}))
    assert not [p for p in v.problems if p.code == BAD_LINKS]
    assert any("aren't valid web addresses" in w for w in v.warnings)


def test_an_opened_set_carries_what_the_admin_accepted() -> None:
    s: OpenedSet = zendesk_opened({"a.ndjson": b"{}"})
    assert s.accepted == frozenset()
    s.accepted = frozenset({BAD_LINKS})
    assert BAD_LINKS in s.accepted
