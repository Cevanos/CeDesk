"""Gorgias Support custom exports end to end (Gorgias plan §24), with RLS on: uploaded through
the API, checked, imported by the worker through the shared writer, next to the API importer
(`test_import_gorgias.py`'s mock Gorgias) and the standard exports on one workspace.

The custom-export files are SYNTHETIC (`fixtures/imports/gorgias/export/SYNTHETIC-CUSTOM/`,
see its README): Gorgias publishes no custom-export layout.
"""

from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework
from cedesk.helpdesk.service.imports import gorgias_parse as parse
from tests.db.helpers import Sm, ok
from tests.db.test_import_failures import run_row
from tests.db.test_import_file_source import OnePagePerPass
from tests.db.test_import_gorgias import persisted
from tests.db.test_import_gorgias_export import (
    ON,
    _index_in_tmp,  # noqa: F401 (an autouse fixture)
    both,
    by_api,
    by_file,
    failures,
    importers_of,
    make_client,
    of,
    ready,
    report,
    start,
    uploaded,
    workspace,
)
from tests.db.test_imports import end_runs, sql
from tests.unit.test_import_gorgias_custom import CUSTOM, csv_of, custom_zip

pytestmark = pytest.mark.db


@pytest.fixture
async def gx(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    async with make_client(app_sessionmaker, ON) as c:
        yield c


def ids(got: dict[str, Any], tid: str) -> list[str]:
    return [m["channel_message_id"] for m in of(got, tid) if m["kind"] != "system"]


async def notes(sm: Sm, ws: UUID) -> list[str]:
    rows = await sql(sm, ws, "SELECT body FROM hd_contact_note ORDER BY body")
    return [str(r["body"]) for r in rows]


async def articles(sm: Sm, ws: UUID) -> list[dict[str, Any]]:
    rows = await sql(sm, ws, "SELECT source_id, title, status, published_at, meta_title, "
                     "meta_description, canonical_url FROM hd_article "
                     "WHERE source = 'gorgias' ORDER BY source_id")  # fmt: skip
    return [dict(r) for r in rows]


async def a_custom_import(gx: AsyncClient, sm: Sm, w: dict[str, Any],
                          prefix: str = "custom/") -> Any:  # fmt: skip
    return await by_file(gx, sm, w, custom_zip(prefix))


async def test_a_custom_export_brings_messages_notes_files_customers_and_drafts(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    members_before = await sql(sm, w["ws"], "SELECT count(*) AS n FROM member")
    row = await a_custom_import(gx, sm, w)
    got = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in got["tickets"]] == ["100", "500", "501"]
    # Real ids, in time order; the untyped messages (54, 55) were never written.
    assert ids(got, "500") == ["53", "50", "51", "52", "56"]
    kinds = {m["channel_message_id"]: m["kind"] for m in of(got, "500")}
    assert (kinds["53"], kinds["51"], kinds["56"]) == ("customer", "agent", "note")
    assert ids(got, "100") == ["1", "3", "5"]
    assert all(str(i).startswith(parse.SYNTHETIC_PREFIX) for i in ids(got, "501"))
    # The agent list names the old agent; no member is made for them.
    by = {m["channel_message_id"]: (m["author_name"], m["by_member"]) for m in of(got, "500")}
    assert by["51"] == ("Old Agent (Gorgias, not in CeDesk)", False)
    assert {m["channel_message_id"]: m["by_member"] for m in of(got, "100")}["5"] is True
    members_after = await sql(sm, w["ws"], "SELECT count(*) AS n FROM member")
    assert members_after == members_before
    # Files: the two in the ZIP are copied; the link is a link line, never fetched.
    assert [(f["source_id"], f["name"]) for f in got["files"]] == [
        ("100", "label.pdf"), ("500", "photo.png")]  # fmt: skip
    assert any("receipt.pdf" in m["body"] and "link" in m["body"].lower()
               for m in of(got, "500"))  # fmt: skip
    assert gx.outbound == []  # type: ignore[attr-defined]
    # Ticket 500's first line says where it came from, never "full history".
    first = next(m["body"] for m in of(got, "500") if m["kind"] == "system")
    assert "from a Gorgias Support export" in first and "full history" not in first
    assert sorted((c["source_id"], c["score"]) for c in got["csat"]) == [("100", 4), ("500", 5)]
    assert await notes(sm, w["ws"]) == ["Gorgias customer notes:\nCalled twice about returns",
                                        "Gorgias customer notes:\nPrefers email"]  # fmt: skip
    vip = {c["external_id"]: c["attributes"] for c in got["contacts"]}
    assert vip["1"] == {"vip_level": "gold"}  # the field list made it a select field
    assert [a["source_id"] for a in await articles(sm, w["ws"])] == ["900"]
    assert [r["shortcut"] for r in got["replies"]] == ["refund-policy", "return-label"]
    losses = row["counts"]["losses"]
    assert losses["message_direction_unknown"] == 1
    assert losses["message_visibility_unknown"] == 1
    assert losses["message_time_missing"] == 1 and losses["attachment_missing"] == 1
    assert "who wrote them" in (await failures(sm, w["ws"], row["id"]))["500"]
    assert (await report(gx, w, row["id"]))["outcome"] == "complete_with_exceptions"
    await end_runs(sm, w["ws"])


async def test_help_center_articles_are_never_published(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await a_custom_import(gx, sm, w)
    [a] = await articles(sm, w["ws"])
    assert a["status"] == "draft" and a["published_at"] is None  # published in Gorgias
    assert (a["meta_title"], a["meta_description"]) == ("Returns policy",
                                                        "How to return an order")  # fmt: skip
    assert a["canonical_url"] is None  # the Gorgias address is not this page's
    await end_runs(sm, w["ws"])


async def test_the_same_custom_export_renamed_and_rezipped_adds_nothing(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await a_custom_import(gx, sm, w)
    before = await persisted(sm, w["ws"])
    first_notes, first_articles = await notes(sm, w["ws"]), await articles(sm, w["ws"])
    row = await a_custom_import(gx, sm, w, "renamed-folder/")
    assert row["counts"]["tickets"]["created"] == 0
    assert await persisted(sm, w["ws"]) == before
    assert await notes(sm, w["ws"]) == first_notes
    assert await articles(sm, w["ws"]) == first_articles
    await end_runs(sm, w["ws"])


async def test_standard_csv_then_custom_export_fills_the_conversation(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_file(gx, sm, w, both())
    before = {t["source_id"]: t for t in (await persisted(sm, w["ws"]))["tickets"]}
    await a_custom_import(gx, sm, w)
    got = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in got["tickets"]].count("100") == 1  # reused, not copied
    assert ids(got, "100") == ["1", "3", "5"]
    t = {x["source_id"]: x for x in got["tickets"]}["100"]
    assert (t["status"], t["subject"], t["tags"]) == (before["100"]["status"],
                                                      before["100"]["subject"],
                                                      before["100"]["tags"])  # fmt: skip
    added = [m["body"] for m in of(got, "100") if m["kind"] == "system"
             and m["body"].startswith("Added from")]  # fmt: skip
    assert len(added) == 1 and "3 messages" in added[0]
    await end_runs(sm, w["ws"])


async def test_custom_export_then_api_meet_on_real_message_ids(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await a_custom_import(gx, sm, w)
    await by_api(gx, sm, w)
    got = await persisted(sm, w["ws"])
    found = ids(got, "100")
    assert len(found) == len(set(found))  # nothing twice
    assert set(found) == {"1", "2", "3", "5"}  # the API filled what the export lacked
    assert [r["shortcut"] for r in got["replies"]].count("refund-policy") == 1
    assert [t["source_id"] for t in got["tickets"]].count("100") == 1
    await end_runs(sm, w["ws"])


async def test_api_then_custom_export_adds_only_what_is_missing(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)
    before = await persisted(sm, w["ws"])
    await a_custom_import(gx, sm, w)
    got = await persisted(sm, w["ws"])
    assert ids(got, "100") == ["1", "2", "3", "5"]  # only 5 is new
    assert [c["source_id"] for c in got["csat"]].count("100") == 1  # the API's rating stays
    t_before = {t["source_id"]: t for t in before["tickets"]}["100"]
    t_after = {t["source_id"]: t for t in got["tickets"]}["100"]
    assert (t_after["status"], t_after["subject"]) == (t_before["status"], t_before["subject"])
    assert [r["shortcut"] for r in got["replies"]].count("refund-policy") == 1
    emails = [c["email"] for c in got["contacts"]]
    assert emails.count("ann@example.com") >= 1
    people = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_contact "
                       "WHERE email = 'ann@example.com'")  # fmt: skip
    assert people[0]["n"] == 1  # one customer whichever mode brought her
    # The API brought customer 1 without notes; the export's note is added to her, once.
    await a_custom_import(gx, sm, w, "again/")
    assert (await notes(sm, w["ws"])).count("Gorgias customer notes:\nPrefers email") == 1
    await end_runs(sm, w["ws"])


async def test_api_then_a_custom_export_without_message_ids_is_left_as_it_is(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)
    before = await persisted(sm, w["ws"])
    files = {"m.csv": csv_of(
        ["Ticket ID", "Ticket URL", "Message body text", "Message created time", "Sender type",
         "Public"],
        ["100", "https://acme.gorgias.com/app/ticket/100", "Where is it?",
         "2025-03-01T10:00:00+00:00", "customer", "true"])}  # fmt: skip
    row = await by_file(gx, sm, w, files)
    got = await persisted(sm, w["ws"])
    assert of(got, "100") == of(before, "100")  # no synthetic message mixed with real ids
    assert row["counts"]["losses"]["cross_mode_conflict"] == 1
    assert (await failures(sm, w["ws"], row["id"]))["100"] == parse.CROSS_MODE_CONFLICT
    await end_runs(sm, w["ws"])


async def test_the_account_guard_holds_for_custom_exports(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await by_api(gx, sm, w)  # acme
    other = (CUSTOM / "tickets.csv").read_bytes().replace(b"acme.gorgias.com", b"other.gorgias.com")
    _, done = await uploaded(gx, w, {"tickets.csv": other})
    assert done.status_code == 422 and "one Gorgias account per CeDesk" in done.text
    customers = {"customers.csv": (CUSTOM / "customers.csv").read_bytes()}
    _, unknown = await uploaded(gx, w, customers)
    assert unknown.status_code == 422 and "can't tell which Gorgias account" in unknown.text
    _, given = await uploaded(gx, w, customers, "acme")
    assert given.status_code == 200, given.text
    await end_runs(sm, w["ws"])


async def test_stopped_after_every_page_a_custom_import_resumes_with_no_duplicates(
    gx: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    monkeypatch.setattr(rules, "PAGE_MAX", 1)
    done = await ready(gx, w, custom_zip())
    run_id = ok(await start(gx, w, done["connection"]["id"]), 202)["id"]
    clock = OnePagePerPass()
    monkeypatch.setattr(framework, "time", clock)
    real: Callable[..., Any] = repo.save_progress

    async def save_then_stop(*args: Any, **kw: Any) -> None:
        await real(*args, **kw)
        clock.saved = True

    monkeypatch.setattr(repo, "save_progress", save_then_stop)
    for _ in range(120):
        clock.saved = False
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await framework.run_due(sm, importers_of(gx), budget=20)
        row = await run_row(sm, w["ws"], run_id)
        if row["state"] == "done":
            break
    assert row["state"] == "done", row["last_error"]
    got = await persisted(sm, w["ws"])
    assert [t["source_id"] for t in got["tickets"]] == ["100", "500", "501"]
    assert ids(got, "500") == ["53", "50", "51", "52", "56"]
    assert len([m for m in got["messages"] if m["kind"] == "system"
                and "Imported from" in m["body"]]) == 3  # fmt: skip
    assert len(await notes(sm, w["ws"])) == 2
    await end_runs(sm, w["ws"])
