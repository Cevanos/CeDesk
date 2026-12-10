"""'Why this SLA?' (whitespace task 5) with RLS on: outcomes recorded when they happen (the
breach worker and the stop sweep), not rewritten by later settings changes; managers only."""

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service import sla_alerts, sla_outcomes
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, as_, desk, sql, ticket

pytestmark = pytest.mark.db


async def why(client: AsyncClient, h: dict[str, str], t: str) -> Any:
    return await client.get(f"{T}/{t}/sla-explanation", headers=h)


async def reply(client: AsyncClient, w: dict[str, Any], t: str) -> None:
    body = {"kind": "reply", "body": "On it."}
    ok(await client.post(f"{T}/{t}/messages", headers=w["h"], json=body), 201)


async def back(sm: Sm, w: dict[str, Any], t: str, minutes: int) -> None:
    """Moves the ticket's start `minutes` into the past."""
    await sql(sm, w["ws"],
              "UPDATE hd_ticket SET created_at = now() - make_interval(mins => :m) "
              "WHERE id = :id", m=minutes, id=UUID(t))  # fmt: skip


async def test_met_is_kept_when_the_targets_change_later(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Met", "Billing", "Neha")
    await back(app_sessionmaker, w, t, 30)
    await reply(client, w, t)
    assert await sla_outcomes.record_workspace(app_sessionmaker, w["ws"]) >= 1
    assert await sla_outcomes.record_workspace(app_sessionmaker, w["ws"]) == 0  # once
    first = ok(await why(client, w["h"], t))["first_reply"]
    assert (first["state"], first["source"], first["target_minutes"]) == ("met", "recorded", 60)
    assert first["reply"]["kind"] == "agent" and first["reply"]["author"] == "Admin"
    assert first["owner"]["assignee_name"] == "Neha"
    assert first["owner"]["team_name"] == "Billing"
    assert first["calendar"]["always_open"] is True
    # An Admin tightens the target afterwards: the pill reads it live, the record doesn't.
    ok(await client.put("/api/v1/sla/targets", headers=w["h"], json={"targets": [
        {"priority": "medium", "first_reply_minutes": 10, "resolve_minutes": 600}]}))  # fmt: skip
    pill = ok(await client.get(f"{T}/{t}", headers=w["h"]))["sla"]["first_reply"]
    assert pill["state"] == "breached"
    first = ok(await why(client, w["h"], t))["first_reply"]
    assert (first["state"], first["target_minutes"]) == ("met", 60)


async def test_breach_keeps_the_owner_at_the_deadline(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Late", "Billing", "Neha")
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_ticket SET created_at = now() - interval '2 hours', "
              "sla_due_at = now() - interval '1 hour' WHERE id = :id", id=UUID(t))  # fmt: skip
    assert await sla_alerts.alert_workspace(app_sessionmaker, w["ws"]) == 1
    first = ok(await why(client, w["h"], t))["first_reply"]
    assert (first["state"], first["source"], first["stopped_at"]) == ("breached", "recorded", None)
    assert first["owner"]["assignee_name"] == "Neha"
    # Handed on and answered later: still breached, still Neha's at the deadline.
    ok(await client.patch(f"{T}/{t}", headers=w["h"], json={"assignee_id": None}))
    await reply(client, w, t)
    await sla_outcomes.record_workspace(app_sessionmaker, w["ws"])
    first = ok(await why(client, w["h"], t))["first_reply"]
    assert first["state"] == "breached" and first["stopped_at"] is not None
    assert first["owner"]["assignee_name"] == "Neha"
    assert first["reply"]["author"] == "Admin"


async def test_no_reply_and_a_second_resolve(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Quiet", "Billing", "Neha")
    ok(await client.post(f"{T}/{t}/resolve", headers=w["h"]))
    await sla_outcomes.record_workspace(app_sessionmaker, w["ws"])
    got = ok(await why(client, w["h"], t))
    assert got["first_reply"]["state"] == "no_reply" and got["first_reply"]["reply"] is None
    stopped = got["resolve"]["stopped_at"]
    assert (got["resolve"]["state"], got["resolve"]["source"]) == ("met", "recorded")
    # Reopened, resolved again: the resolve record follows the latest stop.
    ok(await client.patch(f"{T}/{t}", headers=w["h"], json={"status": "open"}))
    running = ok(await why(client, w["h"], t))["resolve"]  # open again: shown live
    assert (running["source"], running["stopped_at"]) == ("live", None)
    ok(await client.post(f"{T}/{t}/resolve", headers=w["h"]))
    await sla_outcomes.record_workspace(app_sessionmaker, w["ws"])
    again = ok(await why(client, w["h"], t))["resolve"]
    assert again["source"] == "recorded" and again["stopped_at"] != stopped


async def test_old_imported_and_merged_are_left_live(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await ticket(client, w, "Old", "Billing", "Neha")
    imported = await ticket(client, w, "Imported", "Billing", "Neha")
    for t in (old, imported):
        await reply(client, w, t)
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_ticket SET updated_at = now() - interval '7 hours' WHERE id = :id",
              id=UUID(old))  # fmt: skip
    zendesk = "UPDATE hd_ticket SET source = 'zendesk' WHERE id = :id"
    await sql(app_sessionmaker, w["ws"], zendesk, id=UUID(imported))
    assert await sla_outcomes.record_workspace(app_sessionmaker, w["ws"]) == 0
    first = ok(await why(client, w["h"], old))["first_reply"]
    assert (first["state"], first["source"]) == ("met", "live")


async def test_managers_only(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    them = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Who", "Billing", "Neha")
    assert (await why(client, await as_(client, w, "Neha"), t)).status_code == 403
    assert (await why(client, await as_(client, w, "Meena"), t)).status_code == 403
    assert (await why(client, await as_(client, w, "Sam"), t)).status_code == 200
    assert (await why(client, them["h"], t)).status_code == 404


async def test_an_old_stop_is_never_recorded_with_todays_settings(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Old", "Billing", "Neha")
    await reply(client, w, t)
    # Answered 7 hours ago; someone tags it now (updated_at is recent).
    await sql(app_sessionmaker, w["ws"],
              "UPDATE hd_ticket SET created_at = now() - interval '8 hours', "
              "first_reply_at = now() - interval '7 hours', updated_at = now() "
              "WHERE id = :id", id=UUID(t))  # fmt: skip
    assert await sla_outcomes.record_workspace(app_sessionmaker, w["ws"]) == 0
    assert ok(await why(client, w["h"], t))["first_reply"]["source"] == "live"
    # Resolved now: only the resolve clock is recorded; the old first reply stays live.
    ok(await client.post(f"{T}/{t}/resolve", headers=w["h"]))
    assert await sla_outcomes.record_workspace(app_sessionmaker, w["ws"]) == 1
    got = ok(await why(client, w["h"], t))
    assert (got["resolve"]["source"], got["first_reply"]["source"]) == ("recorded", "live")
