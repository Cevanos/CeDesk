"""Record checks and sign-off for an import (PDF 04), with RLS on and a fake source.

- every imported ticket is checked against what the source said, in the page's
  transaction; only tickets with a problem get a row;
- a recheck labels a difference that wasn't there at import "changed in CeDesk since import";
- a sync look that writes the ticket again replaces its check (the old problem goes);
- sign-off: 409 with open exceptions, works with accept and a note, once (two Admins at
  once: one wins), audited, and is the cutover checklist's 8th check; Admins only.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.imports import Csat, Message
from cedesk.helpdesk.service.imports import framework
from tests.db.helpers import Sm, ok
from tests.db.test_import_sync import Source, stop_all
from tests.db.test_imports import Fake, I, end_runs, fake_desk, im, sql, start, work

pytestmark = pytest.mark.db

__all__ = ["im"]  # the fixture, shared

AT = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)
LATER = AT + timedelta(hours=2)


def with_lost_reply(i: int, **over: Any) -> Any:
    """A ticket with two messages; the second is the one `drop_lost` makes go missing."""
    messages = [
        Message("customer", f"Hello {i}", AT, f"m{i}"),
        Message("agent", "lost", LATER, f"m{i}b", author_name="Old Agent"),
    ]
    return Fake.ticket(i, messages=messages, **over)


def drop_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bug stand-in: the importer drops the message whose text is "lost"."""
    real = framework._add_message

    async def dropping(*args: Any) -> Any:
        message, removed = args[5], args[7]
        if message.body == "lost":
            return removed
        return await real(*args)

    monkeypatch.setattr(framework, "_add_message", dropping)


async def checks(im: AsyncClient, w: dict[str, Any], run_id: str, **params: Any) -> Any:
    return ok(await im.get(f"{I}/runs/{run_id}/checks", headers=w["admin"], params=params))


async def test_a_clean_import_has_no_problem_and_a_dropped_message_has_one(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    src = Fake(tickets=1)
    src.tickets[0] = Fake.ticket(0, tags=["vip"], csat=Csat(5), fields={"plan": "gold"})
    src.tickets.append(with_lost_reply(1))
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    found = ok(await im.get(f"{I}/runs/{run_id}", headers=w["admin"]))
    assert found["state"] == "done" and found["open_checks"] == 0
    assert (await checks(im, w, run_id))["checks"] == []
    # What the source said is kept for each ticket, for a recheck.
    seen = await sql(sm, w["ws"], "SELECT seen -> 'check' AS c FROM hd_import_seen")
    assert len(seen) == 2 and all(r["c"]["run"] == run_id and not r["c"]["problems"] for r in seen)
    await end_runs(sm, w["ws"])

    # The same tickets in a workspace whose importer drops a message.
    drop_lost(monkeypatch)
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    page = await checks(im, w, run_id, state="open")
    assert [c["external_id"] for c in page["checks"]] == ["Z1"]
    item = page["checks"][0]
    assert item["state"] == "open" and item["ticket_subject"] == "Subject 1"
    assert item["problems"] == [
        {"kind": "messages", "expected": 2, "saved": 1, "changed_since_import": False,
         "note": None},
    ]  # fmt: skip
    assert ok(await im.get(f"{I}/runs/{run_id}", headers=w["admin"]))["open_checks"] == 1
    assert (await checks(im, w, run_id, state="accepted"))["checks"] == []
    await end_runs(sm, w["ws"])


async def test_a_recheck_names_what_changed_in_cedesk_since_import(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    drop_lost(monkeypatch)
    src = Fake(tickets=1)
    src.tickets.append(with_lost_reply(1))
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)

    # An agent changes Z0's priority and takes a tag off.
    await sql(
        sm, w["ws"],
        "UPDATE hd_ticket SET priority = 'urgent', tags = '{}' WHERE source_id = 'Z0'",
    )  # fmt: skip
    r = ok(await im.post(f"{I}/runs/{run_id}/checks/recheck", headers=w["admin"]))
    assert r == {
        "run_id": run_id, "checked": 2, "with_problems": 2, "open": 1,
        "changed_since_import": 1,
    }  # fmt: skip
    # Z0 only changed in CeDesk since import: listed, but not an open exception.
    run = ok(await im.get(f"{I}/runs/{run_id}", headers=w["admin"]))
    assert run["open_checks"] == 1
    by_ticket = {c["external_id"]: c for c in (await checks(im, w, run_id))["checks"]}
    z0 = {p["kind"]: p for p in by_ticket["Z0"]["problems"]}
    assert set(z0) == {"tags", "priority"}
    assert z0["priority"]["expected"] == "medium" and z0["priority"]["saved"] == "urgent"
    assert z0["priority"]["changed_since_import"] is True
    assert z0["priority"]["note"] == "changed in CeDesk since import"
    # Z1's problem was there at import: not a change since.
    assert by_ticket["Z1"]["problems"][0]["changed_since_import"] is False

    # Put back, Z0 is fine again and leaves the list.
    await sql(
        sm, w["ws"],
        "UPDATE hd_ticket SET priority = 'medium', tags = '{imported-zendesk}' "
        "WHERE source_id = 'Z0'",
    )  # fmt: skip
    r = ok(await im.post(f"{I}/runs/{run_id}/checks/recheck", headers=w["admin"]))
    assert r["with_problems"] == 1 and r["changed_since_import"] == 0
    assert [c["external_id"] for c in (await checks(im, w, run_id))["checks"]] == ["Z1"]
    await end_runs(sm, w["ws"])


async def test_a_sync_look_that_writes_the_ticket_again_clears_its_old_problem(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    drop_lost(monkeypatch)
    src = Source()
    src.tickets = [with_lost_reply(0)]
    w, conn = await fake_desk(im, sm, src)
    started = ok(
        await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                      json={"kinds": ["tickets"], "sync": True}),
        202,
    )  # fmt: skip
    run_id = started["id"]
    await work(im, sm)
    assert len((await checks(im, w, run_id))["checks"]) == 1

    # The bug is fixed; the next look brings the missing message and the problem goes.
    monkeypatch.undo()
    src.changed = [with_lost_reply(0)]
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await work(im, sm)
    assert (await checks(im, w, run_id))["checks"] == []
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_import_check") == []
    texts = await sql(sm, w["ws"], "SELECT body FROM hd_message WHERE kind <> 'system'")
    assert sorted(r["body"] for r in texts) == ["Hello 0", "lost"]
    await stop_all(sm, w["ws"])


async def test_sign_off_needs_accepted_exceptions_with_a_note_and_is_audited(
    im: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = app_sessionmaker
    drop_lost(monkeypatch)
    src = Fake(tickets=1)
    src.tickets.append(with_lost_reply(1))
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    url = f"{I}/runs/{run_id}/sign-off"

    # Agents can't read, recheck or sign off.
    assert (await im.get(f"{I}/runs/{run_id}/checks", headers=w["asha"])).status_code == 403
    r = await im.post(f"{I}/runs/{run_id}/checks/recheck", headers=w["asha"])
    assert r.status_code == 403
    assert (await im.post(url, headers=w["asha"], json={})).status_code == 403

    # An open check blocks it; accepting needs a note.
    assert (await im.post(url, headers=w["admin"], json={})).status_code == 409
    r = await im.post(url, headers=w["admin"], json={"accept_exceptions": True, "note": "  "})
    assert r.status_code == 409
    signed = ok(
        await im.post(url, headers=w["admin"],
                      json={"accept_exceptions": True, "note": "The lost reply was a test."})
    )  # fmt: skip
    assert signed["signed_off_at"] and signed["signed_off_by"]
    assert signed["accepted_exceptions"] == 1 and signed["open_checks"] == 0
    assert signed["sign_off_note"] == "The lost reply was a test."
    assert [c["state"] for c in (await checks(im, w, run_id))["checks"]] == ["accepted"]
    # Once only.
    r = await im.post(url, headers=w["admin"], json={"accept_exceptions": True, "note": "x"})
    assert r.status_code == 409

    events = await sql(sm, w["ws"], "SELECT kind, detail FROM hd_import_event WHERE run_id = :r",
                       r=run_id)  # fmt: skip
    assert {"kind": "signed_off", "detail": {"accepted_exceptions": 1}} in [dict(e) for e in events]
    logged = await sql(sm, w["ws"], "SELECT detail FROM hd_audit WHERE action = 'signed_off'")
    # The note's text stays on the run, never in the audit log.
    assert logged[0]["detail"] == {"accepted_exceptions": 1, "has_note": True}

    # The checklist's 8th check, and the history's run card.
    cut = ok(await im.get(f"{I}/runs/{run_id}/cutover", headers=w["admin"]))
    item = next(c for c in cut["checks"] if c["key"] == "signed_off")
    assert len(cut["checks"]) == 8 and item["status"] == "ok"
    assert "accepting 1 exception" in item["detail"]
    runs = ok(await im.get(f"{I}/history", headers=w["admin"]))["runs"]
    assert runs[0]["signed_off_at"] and runs[0]["signed_off_by"] == signed["signed_off_by"]
    await end_runs(sm, w["ws"])


async def test_two_admins_signing_off_at_once_sign_it_once(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w, conn = await fake_desk(im, sm, Fake(tickets=1))
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    cut = ok(await im.get(f"{I}/runs/{run_id}/cutover", headers=w["admin"]))
    assert next(c for c in cut["checks"] if c["key"] == "signed_off")["status"] == "problem"

    url = f"{I}/runs/{run_id}/sign-off"
    both = await asyncio.gather(
        im.post(url, headers=w["admin"], json={"note": "first"}),
        im.post(url, headers=w["admin"], json={"note": "second"}),
    )
    assert sorted(r.status_code for r in both) == [200, 409]
    events = await sql(sm, w["ws"], "SELECT 1 FROM hd_import_event WHERE kind = 'signed_off'")
    assert len(events) == 1
    assert ok(await im.get(f"{I}/runs/{run_id}", headers=w["admin"]))["accepted_exceptions"] == 0
    await end_runs(sm, w["ws"])
