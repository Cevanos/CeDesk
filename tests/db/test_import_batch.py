"""Small import fixes that need the database: what a run or a sync leaves in CeDesk."""

from datetime import UTC, datetime
from typing import Any

from httpx import AsyncClient

from cedesk.helpdesk.domain.imports import Csat, Link, Message, SourceError
from tests.db.helpers import Sm, ok
from tests.db.test_import_sync import Source, stop_all
from tests.db.test_import_sync import im as im  # the fixture
from tests.db.test_imports import (
    Fake,
    I,
    end_runs,
    fake_desk,
    importers,
    run_state,
    sql,
    start,
    work,
)

AT = datetime(2025, 2, 1, 8, 0, tzinfo=UTC)


async def again(im: AsyncClient, sm: Sm, w: dict[str, Any]) -> str:
    """The same source imported once more (the first run closed its connection)."""
    conn = ok(await im.post(f"{I}/connections", headers=w["admin"], json={
        "source": "zendesk", "settings": {"subdomain": "acme"},
        "credentials": {"token": "tok-secret-1234"}}), 201)  # fmt: skip
    run_id = await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    return run_id


async def test_card_numbers_leave_the_full_message_file_too(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    long = "4111 1111 1111 1111 " + "word " * 20_000
    src = Fake()
    src.tickets = [Fake.ticket(0, messages=[Message("customer", long, AT, "m0")])]
    w, conn = await fake_desk(im, sm, src)
    await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    [file] = await sql(sm, w["ws"], "SELECT object_key FROM hd_attachment")
    saved = await importers(im).store.get(file["object_key"])
    assert saved is not None and b"4111" not in saved and b"[card number removed]" in saved
    await end_runs(sm, w["ws"])


async def test_a_team_deleted_during_an_import_does_not_stop_it(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Fake(tickets=12)
    src.fail[("tickets", 5)] = SourceError("The source is down.", permanent=False)
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"], team_map={"g1": w["team"]})
    await work(im, sm)
    await sql(sm, w["ws"], "UPDATE hd_ticket SET team_id = NULL")
    await sql(sm, w["ws"], "DELETE FROM hd_team WHERE id = :t", t=w["team"])
    await sql(sm, w["ws"], "UPDATE hd_import_run SET next_run_at = now()")
    await work(im, sm)
    done = await run_state(im, w, run_id)
    assert done["state"] == "done" and done["counts"]["tickets"]["created"] == 12, done
    await end_runs(sm, w["ws"])


async def test_stopping_sync_on_a_failed_run_deletes_the_key(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Source(tickets=1)
    src.fail[("tickets", 0)] = SourceError("The token was refused.", permanent=True)
    w, conn = await fake_desk(im, sm, src)
    run_id = await start(im, w, conn, kinds=["tickets"], sync=True)
    await work(im, sm)
    # A second run on the same connection keeps the key from being deleted.
    second = await start(im, w, conn, kinds=["tickets"])
    ok(await im.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"]))
    [row] = await sql(sm, w["ws"], "SELECT state FROM hd_import_connection")
    assert row["state"] == "connected"
    await sql(sm, w["ws"], "DELETE FROM hd_import_run WHERE id = :r", r=second)
    await sql(sm, w["ws"], "UPDATE hd_import_run SET sync_on = true WHERE id = :r", r=run_id)

    ok(await im.post(f"{I}/runs/{run_id}/sync-stop", headers=w["admin"]))
    [row] = await sql(sm, w["ws"], "SELECT state, credentials_sealed FROM hd_import_connection")
    assert row["state"] == "closed" and row["credentials_sealed"] is None
    await stop_all(sm, w["ws"])


async def test_importing_again_adds_missing_links_and_updates_a_changed_rating(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Fake()
    # One page each: the first ticket's link points at one that isn't here yet.
    src.page_size = 1
    linked = {"links": [Link("related", "Z1")], "csat": Csat(2, "slow")}
    src.tickets = [Fake.ticket(0, **linked), Fake.ticket(1)]
    w, conn = await fake_desk(im, sm, src)
    await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_link") == []

    src.tickets[0] = Fake.ticket(0, **{**linked, "csat": Csat(5, "sorted")})
    await again(im, sm, w)
    assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_link")) == 1
    [rating] = await sql(sm, w["ws"], "SELECT score, comment FROM hd_csat")
    assert (rating["score"], rating["comment"]) == (5, "sorted")

    # A rating the customer gave in CeDesk is never overwritten.
    await sql(sm, w["ws"], "UPDATE hd_csat SET source = 'portal', score = 1")
    await again(im, sm, w)
    [rating] = await sql(sm, w["ws"], "SELECT score FROM hd_csat")
    assert rating["score"] == 1
    await end_runs(sm, w["ws"])


async def test_a_link_removed_here_stays_removed(im: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    src = Fake()
    src.page_size = 1
    links = [[Link("related", "Z1")], [Link("related", "Z0")]]
    src.tickets = [Fake.ticket(i, links=links[i]) for i in (0, 1)]
    w, conn = await fake_desk(im, sm, src)
    await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_link")) == 1
    await sql(sm, w["ws"], "DELETE FROM hd_link")
    await again(im, sm, w)
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_link") == []
    await end_runs(sm, w["ws"])


async def test_an_erased_rating_comment_is_not_brought_back(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Fake()
    src.tickets = [Fake.ticket(0, csat=Csat(2, "card 4111 1111 1111 1111"))]
    w, conn = await fake_desk(im, sm, src)
    await start(im, w, conn, kinds=["tickets"])
    await work(im, sm)
    [rating] = await sql(sm, w["ws"], "SELECT comment FROM hd_csat")
    assert "4111" not in rating["comment"]

    await sql(sm, w["ws"], "UPDATE hd_contact SET erased_at = now()")
    await sql(sm, w["ws"], "UPDATE hd_csat SET comment = NULL")
    await again(im, sm, w)
    [rating] = await sql(sm, w["ws"], "SELECT comment FROM hd_csat")
    assert rating["comment"] is None
    await end_runs(sm, w["ws"])


async def test_a_group_mapped_to_no_team_leaves_the_team(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    src = Fake()
    src.tickets = [Fake.ticket(0)]
    w, conn = await fake_desk(im, sm, src)
    team_map = {"g1": w["team"], "g2": None}
    await start(im, w, conn, kinds=["tickets"], team_map=team_map)
    await work(im, sm)

    src.tickets = [Fake.ticket(0, group_id="g2")]
    conn = ok(await im.post(f"{I}/connections", headers=w["admin"], json={
        "source": "zendesk", "settings": {"subdomain": "acme"},
        "credentials": {"token": "tok-secret-1234"}}), 201)  # fmt: skip
    await start(im, w, conn, kinds=["tickets"], team_map=team_map)
    await work(im, sm)
    [row] = await sql(sm, w["ws"], "SELECT team_id FROM hd_ticket")
    assert str(row["team_id"]) == str(w["team"])
    await end_runs(sm, w["ws"])
