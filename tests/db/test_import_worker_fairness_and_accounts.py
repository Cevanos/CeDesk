"""The import worker's fairness, rate limits, account guards and merged tickets, with RLS on.

- a workspace with a long import doesn't starve another's queued import or due sync look;
- a source that keeps answering 429 fails the run after 24 hours of it (resumable), and a
  page read ends the streak; a sync look that gave up on one starts the next streak afresh;
- a connection can't start while another connection to the same account imports or syncs;
- new credentials are checked against the connection's account, never passed on an empty or
  generic name;
- a sync never writes into a ticket merged away in CeDesk: new messages go to the survivor;
- a message read with its id after being kept without one (a description kept when the
  comments 404ed) is not added twice; each such message is taken once, and a note an agent
  wrote here never.
"""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.imports import AccountInfo, Csat, Message, Page, RateLimited
from cedesk.helpdesk.repo import ticket_tools as tools_repo
from cedesk.helpdesk.service.imports import framework
from tests.db.helpers import Sm, ok
from tests.db.test_import_resume import resume
from tests.db.test_import_sync import Source, im
from tests.db.test_imports import SETTINGS, Fake, I, desk, end_runs, fake_desk, sql, start, work

pytestmark = pytest.mark.db

__all__ = ["im"]  # the fixture, shared


class Slow(Source):
    """A `Source` whose every page takes a while (a long import)."""

    def __init__(self, delay: float, **kw: Any) -> None:
        super().__init__(**kw)
        self.delay = delay

    async def page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        await asyncio.sleep(self.delay)
        return await super().page(kind, cursor)


class Limited(Fake):
    """A `Fake` that answers 429 to every page while `limited`."""

    limited = True

    async def page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        if self.limited:
            raise RateLimited(1)
        return await super().page(kind, cursor)


def by_subdomain(im: AsyncClient, sources: dict[str, Fake]) -> framework.Importers:
    """Importers whose connector is picked by the connection's `subdomain`."""
    app = im.desk_app  # type: ignore[attr-defined]

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> Fake:
        return sources[str(settings["subdomain"])]

    found = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    app.state.importers = found
    return found


async def connect(im: AsyncClient, w: dict[str, Any], subdomain: str) -> dict[str, Any]:
    r = await im.post(f"{I}/connections", headers=w["admin"], json={
        "source": "zendesk", "settings": {"subdomain": subdomain},
        "credentials": {"token": "tok-secret-1234"}})  # fmt: skip
    return ok(r, 201)  # type: ignore[no-any-return]


async def one_run(sm: Sm, ws: UUID) -> Mapping[str, Any]:
    return (await sql(sm, ws, "SELECT * FROM hd_import_run"))[0]


# Bug 16: one workspace's import doesn't starve the others


async def test_a_long_import_leaves_time_for_another_workspaces_import_and_sync(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    slow = Slow(0.3, tickets=200, page_size=1)
    quick = Source(tickets=1)
    importers = by_subdomain(im, {"slowa": slow, "quickb": quick})
    a, b = await desk(im, sm), await desk(im, sm)
    a_run = await start(im, a, await connect(im, a, "slowa"), kinds=["tickets"])
    b_run = ok(await im.post(f"{I}/connections/{(await connect(im, b, 'quickb'))['id']}/run",
                             headers=b["admin"], json={"kinds": ["tickets"], "sync": True}),
               202)["id"]  # fmt: skip

    # A's import alone could fill the whole pass; B's import still gets its turn.
    await framework.run_due(sm, importers, budget=12)
    b_row = (await sql(sm, b["ws"], "SELECT * FROM hd_import_run WHERE id = :i", i=b_run))[0]
    assert b_row["state"] == "done" and b_row["sync_on"]
    a_row = (await sql(sm, a["ws"], "SELECT * FROM hd_import_run WHERE id = :i", i=a_run))[0]
    assert a_row["state"] == "running" and a_row["counts"]["tickets"]["created"] > 0

    # B's sync look is due while A still has a long import queued: it gets its turn too.
    quick.changed = [Fake.ticket(7)]
    await sql(sm, b["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await sql(sm, a["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await framework.run_due(sm, importers, budget=12)
    assert len(quick.asked) == 1
    assert len(await sql(sm, b["ws"], "SELECT 1 FROM hd_ticket WHERE source_id = 'Z7'")) == 1
    a_after = (await sql(sm, a["ws"], "SELECT * FROM hd_import_run WHERE id = :i", i=a_run))[0]
    assert a_after["counts"]["tickets"]["created"] > a_row["counts"]["tickets"]["created"]
    await end_runs(sm, a["ws"])
    await end_runs(sm, b["ws"])


# Bug 17: a source that keeps answering 429


async def test_a_run_rate_limited_for_24_hours_fails_and_can_be_resumed(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Limited(tickets=3)
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert row["state"] == "running" and "rate limiting" in row["last_error"]
    began = row["cursor"]["rate_limited_since"]

    # Another 429 an hour later: the streak goes on from when it began.
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert row["state"] == "running" and row["cursor"]["rate_limited_since"] == began

    # Refused for over 24 hours: the run fails, saying why.
    long_ago = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    await sql(
        sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now(), cursor = jsonb_set("
        "cursor, '{rate_limited_since}', to_jsonb(CAST(:at AS text)))", at=long_ago,
    )  # fmt: skip
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert row["state"] == "failed"
    assert row["last_error"] == framework.RATE_LIMITED_TOO_LONG

    # Resumed: the streak starts over, and the run finishes once the source answers.
    ok(await resume(im, w, run_id), 202)
    assert "rate_limited_since" not in (await one_run(sm, w["ws"]))["cursor"]
    src.limited = False
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert row["state"] == "done" and row["counts"]["tickets"]["created"] == 3
    await end_runs(sm, w["ws"])


async def test_a_page_read_ends_the_rate_limit_streak(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Limited(tickets=10, page_size=5)
    w, conn = await fake_desk(im, sm, src)
    await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    assert "rate_limited_since" in (await one_run(sm, w["ws"]))["cursor"]
    src.limited = False
    src.fail[("tickets", 5)] = RateLimited(1)  # the first page is read, then a 429
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert row["state"] == "running" and row["cursor"]["page"] == {"offset": 5}
    began = datetime.fromisoformat(row["cursor"]["rate_limited_since"])
    assert datetime.now(UTC) - began < timedelta(minutes=1)  # a new streak, from this 429
    await end_runs(sm, w["ws"])


class LimitedSync(Source):
    """A `Source` whose sync look answers 429 while `limited`."""

    limited = False

    async def changed_tickets(self, since: datetime, cursor: Mapping[str, Any] | None) -> Page[Any]:
        if self.limited:
            raise RateLimited(1)
        return await super().changed_tickets(since, cursor)


async def test_a_sync_that_gave_up_on_a_rate_limit_waits_out_the_next_one(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = LimitedSync(tickets=1)
    w, conn = await fake_desk(im, sm, src)
    ok(await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                     json={"kinds": ["tickets"], "sync": True}), 202)  # fmt: skip
    await work(im, sm)
    assert (await one_run(sm, w["ws"]))["state"] == "done"

    # Refused for over 24 hours: the sync look gives up, to try again later, streak cleared.
    src.limited = True
    long_ago = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    await sql(
        sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now(), cursor = jsonb_set("
        "coalesce(cursor, '{}'::jsonb), '{rate_limited_since}', to_jsonb(CAST(:at AS text)))",
        at=long_ago,
    )  # fmt: skip
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert row["state"] == "done" and row["last_error"] == framework.RATE_LIMITED_TOO_LONG
    assert "rate_limited_since" not in (row["cursor"] or {})

    # The next look's first 429 is waited out, not taken as 24 hours more of the old streak.
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await work(im, sm)
    row = await one_run(sm, w["ws"])
    assert "rate limiting" in row["last_error"]
    began = datetime.fromisoformat(row["cursor"]["rate_limited_since"])
    assert datetime.now(UTC) - began < timedelta(minutes=1)
    await end_runs(sm, w["ws"])


# Bug 19: two connections to one account never run at once


async def test_a_second_connection_to_the_same_account_waits_for_the_first(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w, first = await fake_desk(im, sm, Fake(tickets=1))
    second = await connect(im, w, "acme")
    await start(im, w, first, kinds=["tickets"])

    r = await im.post(f"{I}/connections/{second['id']}/run", headers=w["admin"], json={})
    assert r.status_code == 409
    said = r.json()["error"]["message"]
    assert "Another connection to this Zendesk account" in said and "acme.zendesk.com" in said

    # Still refused while the first one syncs; allowed once it is idle.
    await sql(sm, w["ws"], "UPDATE hd_import_run SET state = 'done', sync_on = true, "
              "lease_until = NULL, next_run_at = now() + interval '1 hour'")  # fmt: skip
    r = await im.post(f"{I}/connections/{second['id']}/run", headers=w["admin"], json={})
    assert r.status_code == 409
    await sql(sm, w["ws"], "UPDATE hd_import_run SET sync_on = false")
    ok(await im.post(f"{I}/connections/{second['id']}/run", headers=w["admin"], json={}), 202)
    await end_runs(sm, w["ws"])


async def test_resuming_waits_for_another_connection_to_the_same_account(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w, first = await fake_desk(im, sm, Fake(tickets=1))
    second = await connect(im, w, "acme")
    failed = await start(im, w, first, kinds=["tickets"])
    await sql(sm, w["ws"], "UPDATE hd_import_run SET state = 'failed'")
    await start(im, w, second, kinds=["tickets"])
    r = await resume(im, w, failed)
    assert r.status_code == 409 and "Another connection" in r.json()["error"]["message"]
    await end_runs(sm, w["ws"])


# Bug 9: new credentials and the connection's account


def conn_row(source: str, label: str, **settings: Any) -> dict[str, Any]:
    return {"source": source, "label": label, "settings": settings}


def refused(row: dict[str, Any], name: str, account_id: str | None = None) -> str | None:
    return framework._credentials_refused(row, AccountInfo(name, account_id=account_id))  # type: ignore[arg-type]


def test_a_stable_id_decides_and_an_unknown_one_is_refused() -> None:
    kept = conn_row("intercom", "Acme", source_account="abc1")
    assert refused(kept, "Acme renamed", "abc1") is None  # a rename is the same account
    assert "another account" in (refused(kept, "Globex", "xyz9") or "")
    assert "can't tell" in (refused(kept, "Acme", None) or "")  # never by the name then


def test_without_a_stored_id_the_name_decides_never_an_empty_or_generic_one() -> None:
    old = conn_row("intercom", "Acme")
    assert refused(old, "Acme", "abc1") is None  # bound to abc1 afterwards
    assert "another account" in (refused(old, "Globex", "xyz9") or "")
    assert "can't tell" in (refused(conn_row("intercom", ""), "Acme", "abc1") or "")
    assert "can't tell" in (refused(conn_row("intercom", "Intercom"), "Intercom") or "")
    assert "can't tell" in (refused(conn_row("hubspot", "HubSpot account"), "HubSpot account")
                            or "")  # fmt: skip


def test_help_scout_users_are_never_taken_for_accounts() -> None:
    kept = conn_row("helpscout", "Help Scout (ann@acme.example)", source_account="42")
    assert refused(kept, "Help Scout (bob@acme.example)", "42") is None  # same account
    assert "another account" in (refused(kept, "Help Scout (ann@acme.example)", "43") or "")
    old = conn_row("helpscout", "Help Scout (ann@acme.example)")
    assert refused(old, "Help Scout (bob@acme.example)", "42") is None  # its id is bound
    assert "can't tell" in (refused(old, "Help Scout (ann@acme.example)", None) or "")


def test_a_host_bound_source_is_its_address() -> None:
    zendesk = conn_row("zendesk", "", subdomain="acme")  # no name kept: the address decides
    assert refused(zendesk, "acme.zendesk.com") is None
    assert "another account" in (refused(zendesk, "globex.zendesk.com") or "")
    gorgias = conn_row("gorgias", "acme.gorgias.com", domain="acme")
    assert "globex.gorgias.com" in (refused(gorgias, "globex.gorgias.com") or "")


# Bug 8: a sync never writes into a ticket merged away in CeDesk


async def test_a_sync_adds_a_merged_tickets_new_messages_to_the_survivor(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Source(tickets=2)
    w, conn = await fake_desk(im, sm, src)
    ok(await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                     json={"kinds": ["tickets"], "sync": True}), 202)  # fmt: skip
    await work(im, sm)
    ids = {r["source_id"]: r["id"] for r in await sql(sm, w["ws"], "SELECT id, source_id "
                                                         "FROM hd_ticket")}  # fmt: skip
    x, y = ids["Z0"], ids["Z1"]
    await sql(sm, w["ws"], "UPDATE hd_ticket SET status = 'open', resolved_at = NULL, "
              "tags = '{}' WHERE id = :y", y=y)  # fmt: skip
    async with workspace_session(sm, w["ws"]) as s:  # an agent merges Z0 into Z1
        await tools_repo.copy_messages(s, x, y)
        await tools_repo.mark_merged(s, x, y)

    # In the source Z0 got a new message, a rating, another status and a tag.
    z0 = Fake.ticket(
        0, status="open", tags=["vip"], csat=Csat(5, "great"),
        messages=[
            Message("customer", "Hello 0", datetime(2025, 2, 1, 8, 0, tzinfo=UTC), "m0"),
            Message("customer", "Any news?", datetime(2025, 2, 3, 8, 0, tzinfo=UTC), "m0b"),
        ],
    )  # fmt: skip
    src.changed = [z0]
    for _ in range(2):  # a second look adds nothing again
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await work(im, sm)

    def body(rows: list[Mapping[str, Any]]) -> list[str]:
        return sorted(r["body"] for r in rows)

    on_y = await sql(sm, w["ws"], "SELECT body, channel_message_id FROM hd_message "
                     "WHERE ticket_id = :y AND kind = 'customer'", y=y)  # fmt: skip
    assert body(on_y) == ["Any news?", "Hello 0", "Hello 1"]
    assert [r["channel_message_id"] for r in on_y if r["body"] == "Any news?"] == ["m0b"]
    on_x = await sql(sm, w["ws"], "SELECT body FROM hd_message WHERE ticket_id = :x "
                     "AND kind = 'customer'", x=x)  # fmt: skip
    assert body(on_x) == ["Hello 0"]
    [xt] = await sql(sm, w["ws"], "SELECT status, merged_into_id FROM hd_ticket WHERE id = :x", x=x)
    assert xt["status"] == "resolved" and xt["merged_into_id"] == y
    [yt] = await sql(sm, w["ws"], "SELECT status, tags FROM hd_ticket WHERE id = :y", y=y)
    assert yt["status"] == "open" and "vip" not in yt["tags"]  # the source's changes stay out
    [csat] = await sql(sm, w["ws"], "SELECT ticket_id, score FROM hd_csat")
    assert csat["ticket_id"] == y and csat["score"] == 5
    await end_runs(sm, w["ws"])


# Bug 48: a message kept without its id is not added again when read with it


def test_a_message_with_an_id_matches_one_kept_without_an_id() -> None:
    at = datetime(2025, 2, 1, 8, 0, 0, 400_000, tzinfo=UTC)
    second = int(at.timestamp())
    known = ({"c9"}, {("customer", second)}, {("customer", second): 1})

    def split(*messages: Message) -> tuple[list[str], list[str]]:
        fresh, adopted = framework._fresh(list(messages), known)
        return [m.external_id or "" for m in fresh], [m.external_id or "" for m in adopted]

    assert split(Message("customer", "Hi", at, "c1")) == ([], ["c1"])
    assert split(Message("agent", "Hi", at, "c2")) == (["c2"], [])  # another kind
    later = at + timedelta(seconds=1)
    assert split(Message("customer", "Hi", later, "c3")) == (["c3"], [])
    with_id = ({"c1"}, {("customer", second)}, {})
    assert framework._fresh([Message("customer", "Hi", at, "c4")], with_id)[0]  # it had an id


def test_a_message_kept_without_an_id_is_taken_by_one_source_message_only() -> None:
    """Two source messages in the same second: one takes the place of the message kept
    without an id, the other is new, never skipped."""
    at = datetime(2025, 2, 1, 8, 0, 0, 400_000, tzinfo=UTC)
    second = int(at.timestamp())
    known = (set[str](), {("customer", second)}, {("customer", second): 1})
    fresh, adopted = framework._fresh(
        [Message("customer", "Hi", at, "c1"), Message("customer", "And", at, "c2")], known
    )
    assert [m.external_id for m in adopted] == ["c1"]
    assert [m.external_id for m in fresh] == ["c2"]


async def test_a_description_kept_after_a_404_is_not_added_again_by_its_comment(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    at = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)
    src = Source()
    src.tickets = [Fake.ticket(0, messages=[Message("customer", "My order is late", at)])]
    w, conn = await fake_desk(im, sm, src)
    ok(await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                     json={"kinds": ["tickets"], "sync": True}), 202)  # fmt: skip
    await work(im, sm)

    src.changed = [Fake.ticket(0, messages=[
        Message("customer", "My order is late", at, "c1"),
        Message("agent", "Sending a new one", at + timedelta(hours=1), "c2"),
    ])]  # fmt: skip
    for _ in range(2):
        await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
        await work(im, sm)
    rows = await sql(sm, w["ws"], "SELECT kind, channel_message_id FROM hd_message "
                     "WHERE kind <> 'system' ORDER BY created_at")  # fmt: skip
    assert [(r["kind"], r["channel_message_id"]) for r in rows] == [
        ("customer", "c1"), ("agent", "c2")]  # fmt: skip
    await end_runs(sm, w["ws"])


async def test_a_note_an_agent_wrote_here_is_never_taken_for_a_source_message(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    at = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)
    src = Source()
    src.tickets = [Fake.ticket(0, messages=[Message("customer", "Hello", at, "c1")])]
    w, conn = await fake_desk(im, sm, src)
    ok(await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                     json={"kinds": ["tickets"], "sync": True}), 202)  # fmt: skip
    await work(im, sm)
    noted = at + timedelta(hours=1)
    await sql(
        sm, w["ws"],
        "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, author_member_id, "
        "created_at) SELECT workspace_id, id, 'note', 'Checking with the warehouse', :a, :at "
        "FROM hd_ticket", a=w["asha_id"], at=noted,
    )  # fmt: skip

    # The source has a note of its own in that same second.
    src.changed = [Fake.ticket(0, messages=[
        Message("customer", "Hello", at, "c1"),
        Message("note", "Refund approved", noted, "n1"),
    ])]  # fmt: skip
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await work(im, sm)
    rows = await sql(sm, w["ws"], "SELECT body, channel_message_id FROM hd_message "
                     "WHERE kind = 'note' ORDER BY body")  # fmt: skip
    assert [(r["body"], r["channel_message_id"]) for r in rows] == [
        ("Checking with the warehouse", None), ("Refund approved", "n1"),
    ]  # fmt: skip
    await end_runs(sm, w["ws"])
