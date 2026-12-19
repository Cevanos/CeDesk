"""Import fixes, with RLS on and a fake source:

- a second Freshdesk account is refused, as Help Scout's, HubSpot's and Zoho's are (its ticket
  ids are counted per account, so they would be taken for the first account's tickets);
  also when both were connected before either ran;
- a CSV file whose `ticket_id` is another customer's ticket of an earlier file is left out
  and named, never merged into it; the same customer's (the file again, a split file) still
  updates it, also after the contact's email changed; an id longer than CeDesk holds is
  left out, the rest of the file imported;
- tickets updated by a run again count in what the run accounted for;
- the source's counts are asked again when the first slice couldn't get them; never got,
  the run isn't `complete` and the cutover doesn't say the counts match;
- a page's file notes aren't written again by the next page of another kind;
- a stop (go-live) during a sync look: the look writes nothing after it;
- the companies the plan couldn't make are in the report when the slice ran out of time
  right after the plan.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import companies as company_rules
from cedesk.helpdesk.domain.imports import (
    Article,
    Attachment,
    Counts,
    Message,
    SourceCompany,
    SourceError,
)
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import framework
from tests.db.helpers import Sm, ok
from tests.db.test_import_failures import Flaky, flaky_desk, im, pass_, run_row, worker
from tests.db.test_import_sync_stop import Hooked, credentials, stop, syncing_import
from tests.db.test_imports import (
    CSV,
    HEADER,
    Fake,
    I,
    desk,
    end_runs,
    run_state,
    sql,
    start,
    upload,
    work,
)

pytestmark = pytest.mark.db

__all__ = ["im"]  # the fixture, shared


def losses(run: dict[str, Any]) -> dict[str, int]:
    return {x["key"]: x["count"] for x in run["report"]["losses"]}


# One Freshdesk account per workspace


async def freshdesk(im: AsyncClient, w: dict[str, Any], domain: str) -> Any:
    return await im.post(
        f"{I}/connections", headers=w["admin"],
        json={"source": "freshdesk", "settings": {"domain": domain},
              "credentials": {"api_key": "key-secret-1234"}},
    )  # fmt: skip


async def test_a_second_freshdesk_account_is_refused(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    src = Flaky(tickets=2)
    importers = worker(im, src)
    w = await desk(im, sm)
    acme = ok(await freshdesk(im, w, "acme"), 201)
    other = ok(await freshdesk(im, w, "other"), 201)  # nothing imported yet: allowed
    await start(im, w, acme, kinds=["tickets"])
    await pass_(sm, importers, w["ws"])

    refused = await im.post(
        f"{I}/connections/{other['id']}/run", headers=w["admin"], json={"kinds": ["tickets"]}
    )
    assert refused.status_code == 409
    assert "acme.freshdesk.com" in refused.json()["error"]["message"]
    later = await freshdesk(im, w, "https://other.freshdesk.com")
    assert later.status_code == 409
    again = ok(await freshdesk(im, w, "ACME"), 201)  # the same account again
    await start(im, w, again, kinds=["tickets"])
    assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_ticket")) == 2
    await end_runs(sm, w["ws"])


# CSV: ids taken by another file, ids too long


async def csv_run(im: AsyncClient, sm: Sm, w: dict[str, Any], data: str) -> dict[str, Any]:
    conn = await upload(im, w, data)
    run = ok(await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"], json={}), 202)
    await work(im, sm)
    return await run_state(im, w, run["id"])


async def test_a_csv_id_of_another_customers_ticket_is_left_out_not_merged(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(im, sm)
    await csv_run(im, sm, w, CSV)
    before = await sql(
        sm, w["ws"], "SELECT id, subject, status FROM hd_ticket WHERE source_id = 'T1'"
    )
    messages = len(await sql(sm, w["ws"], "SELECT 1 FROM hd_message"))

    other = "\n".join([
        HEADER,
        "T1,Another file's ticket,zed@example.org,Zed,open,Billing,customer,Not Ann's,"
        "2025-03-01T09:00:00Z,,,",
        "T7,New one,zed@example.org,Zed,open,Billing,customer,Hello,2025-03-01T09:00:00Z,,,",
    ])  # fmt: skip
    run = await csv_run(im, sm, w, other)
    assert run["state"] == "done"
    assert run["counts"]["tickets"]["created"] == 1  # T7
    assert losses(run) == {"ticket_id_taken": 1}
    assert any("ticket_id T1" in line for line in run["report"]["warnings"])
    assert run["outcome"] == "complete_with_exceptions"
    assert await sql(
        sm, w["ws"], "SELECT id, subject, status FROM hd_ticket WHERE source_id = 'T1'"
    ) == before  # fmt: skip
    assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_message")) == messages + 2  # T7's two

    # The same customer's ticket in a later file (a split file) is still added to.
    split = "\n".join([
        HEADER,
        "T1,,ANN@example.org,,,,customer,One more thing,2025-01-11T09:00:00Z,,,",
    ])  # fmt: skip
    run = await csv_run(im, sm, w, split)
    assert run["counts"]["tickets"]["updated"] == 1 and losses(run) == {}
    assert run["report"]["reconciliation"]["tickets"]["accounted_for"] == 1
    await end_runs(sm, w["ws"])


async def test_a_split_csv_still_adds_to_its_ticket_after_the_contacts_email_changed(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    """The requester's address is no longer the contact's (an agent edited it; a merge into
    another contact is the same: it moves the import map too), but the import map still
    leads from the requester to the ticket's contact: the ticket is theirs."""
    sm = app_sessionmaker
    w = await desk(im, sm)
    await csv_run(im, sm, w, CSV)
    await sql(
        sm, w["ws"],
        "UPDATE hd_contact SET email = 'ann.renamed@example.org' WHERE id = "
        "(SELECT contact_id FROM hd_ticket WHERE source_id = 'T1')",
    )  # fmt: skip
    await sql(sm, w["ws"], "DELETE FROM hd_contact_alias WHERE email = 'ann@example.org'")
    split = "\n".join([
        HEADER,
        "T1,,ann@example.org,,,,customer,One more thing,2025-01-11T09:00:00Z,,,",
    ])  # fmt: skip
    run = await csv_run(im, sm, w, split)
    assert run["counts"]["tickets"]["updated"] == 1 and losses(run) == {}, run["report"]
    assert not any("ticket_id T1" in line for line in run["report"]["warnings"])
    await end_runs(sm, w["ws"])


async def test_a_csv_id_too_long_is_left_out_and_the_rest_imported(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(im, sm)
    long_id = "X" * 250
    data = "\n".join([
        HEADER,
        f"{long_id},Long,ann@example.org,Ann,open,Billing,customer,Hi,2025-01-10T09:00:00Z,,,",
        "T9,Short,bob@example.org,Bob,open,Billing,customer,Hi,2025-01-10T09:00:00Z,,,",
    ])  # fmt: skip
    run = await csv_run(im, sm, w, data)
    assert run["state"] == "done", run["last_error"]
    assert run["counts"]["tickets"]["created"] == 1
    assert losses(run) == {"ticket_id_too_long": 1}
    assert any("over 200 characters" in line for line in run["report"]["warnings"])
    ids = [r["source_id"] for r in await sql(sm, w["ws"], "SELECT source_id FROM hd_ticket")]
    assert ids == ["T9"]
    await end_runs(sm, w["ws"])


# The report


async def test_tickets_updated_by_a_run_again_are_accounted_for(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Flaky(tickets=3)
    w, conn, importers = await flaky_desk(im, sm, src)
    await start(im, w, conn, kinds=["tickets"])
    await pass_(sm, importers, w["ws"])
    first = src.tickets[0]
    later = first.created_at + timedelta(days=1)
    src.tickets[0] = replace(
        first, messages=[*first.messages, Message("customer", "Any news?", later, "m0b")]
    )
    r = await im.post(
        f"{I}/connections",
        headers=w["admin"],
        json={
            "source": "zendesk",
            "settings": {"subdomain": "acme"},
            "credentials": {"token": "tok-secret-1234"},
        },
    )  # fmt: skip  (the first one's credentials went when its run ended)
    run_id = await start(im, w, ok(r, 201), kinds=["tickets"])
    await pass_(sm, importers, w["ws"])
    run = await run_state(im, w, run_id)
    assert run["counts"]["tickets"]["updated"] == 1 and run["counts"]["tickets"]["skipped"] == 2
    assert run["report"]["reconciliation"]["tickets"] == {
        "in_source": 3, "accounted_for": 3, "difference": 0,
    }  # fmt: skip
    assert run["outcome"] == "complete"
    await end_runs(sm, w["ws"])


class Uncounted(Flaky):
    """A source whose counts can't be had `down` times (a 503), then can."""

    def __init__(self, down: int, **kw: Any) -> None:
        super().__init__(**kw)
        self.down = down
        self.asked = 0

    async def discover(self) -> Counts:
        self.asked += 1
        if self.down > 0:
            self.down -= 1
            raise SourceError("The source answered 503; will retry.", permanent=False)
        return await super().discover()


async def test_counts_the_first_slice_couldnt_get_are_asked_again(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Uncounted(1, tickets=3)
    w, conn, importers = await flaky_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await pass_(sm, importers, w["ws"])
    run = await run_state(im, w, run_id)
    assert run["report"]["reconciliation"]["tickets"]["in_source"] == 3
    assert run["outcome"] == "complete"
    await end_runs(sm, w["ws"])


async def test_counts_never_got_are_unknown_not_a_match(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Uncounted(99, tickets=3)
    w, conn, importers = await flaky_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await pass_(sm, importers, w["ws"])
    run = await run_state(im, w, run_id)
    assert run["state"] == "done"
    assert run["report"]["reconciliation"]["tickets"]["in_source"] is None
    assert run["outcome"] == "complete_with_exceptions"
    assert src.asked == 2  # the first slice, then once more before it ends (bounded)
    cut = ok(await im.get(f"{I}/runs/{run_id}/cutover", headers=w["admin"]))
    [counts] = [c for c in cut["checks"] if c["key"] == "counts_match"]
    assert counts["status"] == "warning" and "can't tell" in counts["detail"]
    await end_runs(sm, w["ws"])


async def test_file_notes_of_a_ticket_page_are_not_written_again_by_the_next_page(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Flaky()
    at = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)
    gone = Attachment("a.pdf", "https://files.example/gone", 3, "application/pdf")
    src.tickets = [
        Fake.ticket(0, messages=[Message("customer", "Hi", at, "m0", attachments=[gone])])
    ]
    src.articles = [Article("a1", "How to", "Do this.")]
    w, conn, importers = await flaky_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets", "articles"])
    await pass_(sm, importers, w["ws"])
    run = await run_state(im, w, run_id)
    assert run["counts"]["tickets"]["incomplete"] == 1
    assert run["counts"]["articles"] == {"created": 1, "skipped": 0}
    [noted] = await sql(sm, w["ws"], "SELECT kind, external_id FROM hd_import_failure")
    assert (noted["kind"], noted["external_id"]) == ("ticket", "Z0")
    await end_runs(sm, w["ws"])


# Go-live during a sync look


async def test_a_look_writes_nothing_after_the_sync_is_stopped(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Hooked(tickets=3)
    w, _, importers, run_id = await syncing_import(im, sm, src)
    await pass_(sm, importers, w["ws"])
    before = (await run_row(sm, w["ws"], run_id))["counts"]

    async def go_live() -> None:
        ok(await stop(im, w, run_id))

    src.changed = [Fake.ticket(7), replace(Fake.ticket(0), status="open")]
    src.hook = go_live
    await pass_(sm, importers, w["ws"])

    ids = {r["source_id"] for r in await sql(sm, w["ws"], "SELECT source_id FROM hd_ticket")}
    assert "Z7" not in ids
    [z0] = await sql(sm, w["ws"], "SELECT status FROM hd_ticket WHERE source_id = 'Z0'")
    assert z0["status"] == "resolved"  # not changed by the look after go-live
    row = await run_row(sm, w["ws"], run_id)
    assert row["sync_on"] is False and row["lease_until"] is None and row["counts"] == before
    assert (await credentials(sm, w["ws"]))["state"] == "closed"
    await end_runs(sm, w["ws"])


# The plan's losses


class WithCompanies(Flaky):
    async def companies(self) -> list[SourceCompany]:
        return [SourceCompany("c1", "One"), SourceCompany("c2", "Two")]


async def test_companies_over_the_limit_are_kept_when_the_slice_ends_after_the_plan(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: Any
) -> None:
    monkeypatch.setattr(company_rules, "MAX_COMPANIES", 1)
    sm = app_sessionmaker
    src = WithCompanies(tickets=2)
    w, conn, importers = await flaky_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    now = datetime.now(UTC)
    async with workspace_session(sm, w["ws"]) as s:
        claimed = await repo.claim_due(s, now, now + timedelta(seconds=120))
    assert claimed is not None
    await framework._slice(sm, importers, claimed, deadline=0.0)  # out of time after the plan
    row = await run_row(sm, w["ws"], run_id)
    assert row["state"] == "running" and row["counts"]["losses"] == {"company_over_limit": 1}

    await pass_(sm, importers, w["ws"])
    run = await run_state(im, w, run_id)
    assert run["state"] == "done" and losses(run) == {"company_over_limit": 1}
    await end_runs(sm, w["ws"])
