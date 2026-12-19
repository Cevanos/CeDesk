"""An imported ticket has no SLA until its customer writes to CeDesk; then its clocks count
from that message."""

from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.service import customer_replies, sla
from cedesk.helpdesk.service.sla_alerts import alert_workspace
from tests.db.helpers import Sm, ok
from tests.db.test_reports import T, desk, ticket

pytestmark = pytest.mark.db


async def imported(
    client: AsyncClient, sm: Sm, w: dict[str, Any], name: str, *, replied: bool = False
) -> str:
    """A ticket brought from Zendesk, made 90 days ago."""
    t = await ticket(client, w, name, "Billing", "Neha")
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(
            text(
                "UPDATE hd_ticket SET source = 'zendesk', source_id = :name, "
                "created_at = now() - interval '90 days', "
                "first_reply_at = CASE WHEN :replied THEN now() - interval '89 days' END, "
                "sla_due_at = NULL, sla_alerted_due = NULL WHERE id = :id"
            ),
            {"name": name, "replied": replied, "id": UUID(t)},
        )
        await sla.refresh(s, ticket_ids=[UUID(t)])
    return t


async def writes(sm: Sm, w: dict[str, Any], t: str, body: str = "Still broken") -> None:
    await customer_replies.customer_reply(sm, w["ws"], UUID(t), body)


async def pill(client: AsyncClient, w: dict[str, Any], t: str) -> Any:
    return ok(await client.get(f"{T}/{t}", headers=w["h"]))["sla"]


def minutes_away(clock: dict[str, Any]) -> float:
    return (datetime.fromisoformat(clock["due_at"]) - datetime.now(UTC)) / timedelta(minutes=1)


async def test_no_sla_from_the_old_desk_or_from_our_own_changes(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Old")
    assert await pill(client, w, t) is None
    got = await client.get(f"{T}/{t}/sla-explanation", headers=w["h"])
    assert got.status_code == 404
    ok(await client.post(f"{T}/{t}/messages", headers=w["h"],
                         json={"kind": "note", "body": "Looking"}), 201)  # fmt: skip
    ok(await client.patch(f"{T}/{t}", headers=w["h"], json={"priority": "urgent"}))
    ok(await client.post(f"{T}/{t}/messages", headers=w["h"],
                         json={"kind": "reply", "body": "Hello"}), 201)  # fmt: skip
    assert await pill(client, w, t) is None
    assert await alert_workspace(app_sessionmaker, w["ws"]) == 0


async def test_an_unanswered_ticket_starts_its_first_reply_clock_once(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Waiting")
    await writes(app_sessionmaker, w, t)
    first = await pill(client, w, t)
    assert (first["current"], first["state"]) == ("first_reply", "on_track")
    assert 55 < minutes_away(first["first_reply"]) <= 60
    await writes(app_sessionmaker, w, t, "Anyone there?")
    assert (await pill(client, w, t))["first_reply"]["due_at"] == first["first_reply"]["due_at"]


async def test_an_answered_ticket_runs_only_its_resolution_clock(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Answered", replied=True)
    assert await pill(client, w, t) is None
    await writes(app_sessionmaker, w, t)
    got = await pill(client, w, t)
    assert (got["current"], got["state"]) == ("resolve", "on_track")
    assert got["first_reply"]["state"] == "met"
    assert 595 < minutes_away(got["resolve"]) <= 600
    why = ok(await client.get(f"{T}/{t}/sla-explanation", headers=w["h"]))
    assert why["resolve"]["state"] == "on_track"


async def test_a_thank_you_on_a_resolved_ticket_starts_nothing(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Done", replied=True)
    ok(await client.post(f"{T}/{t}/resolve", headers=w["h"]))
    await writes(app_sessionmaker, w, t, "Thanks!")
    assert await pill(client, w, t) is None
    await writes(app_sessionmaker, w, t, "It broke again")
    assert (await pill(client, w, t))["current"] == "resolve"


async def test_a_started_clock_is_alerted_when_it_runs_out(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Late")
    await writes(app_sessionmaker, w, t)
    assert await alert_workspace(app_sessionmaker, w["ws"]) == 0
    async with workspace_session(app_sessionmaker, w["ws"]) as s:  # 90 minutes pass
        await s.execute(
            text(
                "UPDATE hd_ticket SET sla_started_at = now() - interval '90 minutes', "
                "sla_due_at = now() - interval '30 minutes' WHERE id = :id"
            ),
            {"id": UUID(t)},
        )
    assert await alert_workspace(app_sessionmaker, w["ws"]) == 1
    assert (await pill(client, w, t))["state"] == "breached"


async def test_splitting_off_old_history_gives_no_sla_from_the_old_dates(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Two")
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        moved = await s.scalar(
            text(
                "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, author_name, "
                "created_at) VALUES (:ws, :t, 'customer', 'Old question', 'Two', "
                "now() - interval '80 days') RETURNING id"
            ),
            {"ws": w["ws"], "t": UUID(t)},
        )
        await s.execute(
            text(
                "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, author_name) "
                "VALUES (:ws, :t, 'customer', 'Another', 'Two')"
            ),
            {"ws": w["ws"], "t": UUID(t)},
        )
    new = ok(
        await client.post(f"{T}/{t}/split", headers=w["h"], json={"message_ids": [str(moved)]}),
        201,
    )
    got = await pill(client, w, new["ticket_id"])
    assert (got["current"], got["state"]) == ("first_reply", "on_track")


async def add_message(sm: Sm, w: dict[str, Any], t: str, days: int, **email: Any) -> str:
    """A customer message `days` old; with `email`, one CeDesk received itself."""
    async with workspace_session(sm, w["ws"]) as s:
        found = await s.scalar(
            text(
                "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, author_name, "
                "email, created_at) VALUES (:ws, :t, 'customer', 'Hi', 'C', "
                "CASE WHEN :mail THEN CAST('{}' AS jsonb) END, "
                "now() - make_interval(days => :days)) RETURNING id"
            ),
            {"ws": w["ws"], "t": UUID(t), "days": days, "mail": bool(email)},
        )
    return str(found)


async def test_splitting_starts_at_the_first_message_written_since_the_sla_began(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await imported(client, app_sessionmaker, w, "Split")
    old = await add_message(app_sessionmaker, w, t, 80)
    await add_message(app_sessionmaker, w, t, 70)  # stays on the original
    await writes(app_sessionmaker, w, t)
    async with workspace_session(app_sessionmaker, w["ws"]) as s:  # 3 hours pass
        await s.execute(
            text(
                "UPDATE hd_ticket SET sla_started_at = sla_started_at - interval '3 hours' "
                "WHERE id = :id"
            ),
            {"id": UUID(t)},
        )
        await s.execute(
            text(
                "UPDATE hd_message SET created_at = created_at - interval '3 hours' "
                "WHERE ticket_id = :id AND body = 'Still broken'"
            ),
            {"id": UUID(t)},
        )
        new_message = await s.scalar(
            text("SELECT id FROM hd_message WHERE ticket_id = :id AND body = 'Still broken'"),
            {"id": UUID(t)},
        )
    new = ok(
        await client.post(
            f"{T}/{t}/split", headers=w["h"], json={"message_ids": [old, str(new_message)]}
        ),
        201,
    )
    assert (await pill(client, w, new["ticket_id"]))["state"] == "breached"


async def test_merging_a_waiting_ticket_gives_the_imported_one_its_sla(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(client, app_sessionmaker, w, "History")
    new = await ticket(client, w, "Again", "Billing", "Neha")
    due = (await pill(client, w, new))["first_reply"]["due_at"]
    ok(await client.post(f"{T}/{new}/merge", headers=w["h"], json={"into": old}))
    assert (await pill(client, w, old))["first_reply"]["due_at"] == due
    ok(await client.post(f"{T}/{new}/unmerge", headers=w["h"]))
    assert await pill(client, w, old) is None


async def test_the_migration_starts_those_who_already_wrote_to_cedesk(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(__file__).parents[2] / "migrations/versions/0131_imported_ticket_sla_start.py"
    spec = spec_from_file_location("m0131", path)
    assert spec is not None and spec.loader is not None
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    said: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=said.append))
    migration.upgrade()
    [backfill] = [sql for sql in said if "SET sla_started_at" in sql]

    w = await desk(client, app_sessionmaker)
    wrote = await imported(client, app_sessionmaker, w, "Wrote")
    await add_message(app_sessionmaker, w, wrote, 2, email=True)
    silent = await imported(client, app_sessionmaker, w, "Silent")
    await add_message(app_sessionmaker, w, silent, 2)  # as an import writes it
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text(backfill))
        rows = await s.execute(
            text("SELECT id, sla_started_at FROM hd_ticket WHERE source = 'zendesk'")
        )
        started = {str(r[0]): r[1] for r in rows}
    assert started[wrote] is not None and started[silent] is None


async def test_merging_an_answered_ticket_shows_no_missed_first_reply(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(client, app_sessionmaker, w, "History")
    new = await ticket(client, w, "Again", "Billing", "Neha")
    ok(await client.post(f"{T}/{new}/messages", headers=w["h"],
                         json={"kind": "reply", "body": "Hello"}), 201)  # fmt: skip
    ok(await client.post(f"{T}/{new}/merge", headers=w["h"], json={"into": old}))
    got = await pill(client, w, old)
    assert (got["current"], got["first_reply"]["state"]) == ("resolve", "met")


async def test_unmerging_keeps_the_sla_of_a_ticket_still_merged_in(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(client, app_sessionmaker, w, "History")
    first = await ticket(client, w, "First", "Billing", "Neha")
    second = await ticket(client, w, "Second", "Billing", "Neha")
    due = (await pill(client, w, second))["first_reply"]["due_at"]
    for t in (first, second):
        ok(await client.post(f"{T}/{t}/merge", headers=w["h"], json={"into": old}))
    ok(await client.post(f"{T}/{first}/unmerge", headers=w["h"]))
    assert (await pill(client, w, old))["first_reply"]["due_at"] == due
