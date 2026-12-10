"""Sandbox replay (whitespace task 2) through the real API with RLS on: the Sandbox's
rules against the live rules on past tickets.

- where the two sets would end a ticket differently: counts, team counts per side, the
  fields that differ and what each side would write; read-only;
- both sets are copied at start: editing or deleting the Sandbox later changes nothing;
- 404 without a Sandbox, 409 while busy, 1-1000 tickets, Admins only; rule replays keep
  their old shape.
"""

from typing import Any

import pytest
from httpx import AsyncClient

from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import as_, desk, sql
from tests.db.test_automation_rules import R, new_ticket, rule
from tests.db.test_replay import REFUND, REPLAYS, finish, state

pytestmark = pytest.mark.db

S = "/api/v1/sandbox"


def to_team(team_id: str) -> list[dict[str, Any]]:
    return [{"kind": "set_team", "team_id": team_id}]


async def setup(client: AsyncClient, sm: Sm) -> dict[str, Any]:
    """Two refunds and two others (made before any rule, so nothing ran on them); live:
    refunds to Shipping; the Sandbox: refunds to Billing."""
    w = await desk(client, sm)
    w["tickets"] = [await new_ticket(client, w, s)
                    for s in ("Refund 1", "Hello", "Refund 2", "Hi")]  # fmt: skip
    live = await rule(client, w, "created", REFUND, to_team(w["teams"]["Shipping"]),
                      name="Refunds", enabled=True)  # fmt: skip
    w["live_rule_id"] = live["id"]
    ok(await client.post(S, headers=w["h"]), 201)
    item = {"id": live["id"], "name": "Refunds", "enabled": True, "event": "created",
            "conditions": REFUND, "actions": to_team(w["teams"]["Billing"])}  # fmt: skip
    ok(await client.put(f"{S}/rules", headers=w["h"], json={"items": [item]}))
    return w


async def test_a_sandbox_replay_shows_where_the_two_rule_sets_differ(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await setup(client, sm)
    outbox_before = await sql(sm, w["ws"], "SELECT count(*) FROM hd_outbox")

    started = await client.post(f"{S}/replay", headers=w["h"], json={"ticket_limit": 10})
    assert started.status_code == 202, started.text
    body = started.json()
    assert (body["kind"], body["state"], body["name"]) == ("sandbox", "queued", "Sandbox vs live")
    assert body["event"] == "created" and body["target_id"] is None

    await finish(sm, w)
    got = await state(client, w, body["id"])
    assert got["state"] == "done"
    assert (got["checked"], got["matched"], got["would_change"]) == (4, 2, 2)
    assert (got["conflicts"], got["would_wait"], got["conflict_samples"]) == (0, 0, [])
    assert got["summary"] == "Would end differently on 2 of 4 tickets."
    assert got["team_counts"] == {
        "live": {"Shipping": 2, "No team": 2},
        "draft": {"Billing": 2, "No team": 2},
    }
    assert sorted(s["subject"] for s in got["samples"]) == ["Refund 1", "Refund 2"]
    sample = got["samples"][0]
    assert sample["changes"] == [{"field": "team", "before": "Shipping", "after": "Billing"}]
    assert sample["said"] == [
        "Live: Rule applied: Refunds → Team Shipping",
        "Draft: Rule applied: Refunds → Team Billing",
    ]

    # Read-only: tickets as they were, nothing sent, logged or queued.
    for t in w["tickets"]:
        now = ok(await client.get(f"/api/v1/tickets/{t['id']}", headers=w["h"]))
        assert now["team_id"] == t["team_id"] and now["tags"] == t["tags"]
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_email_out") == []
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_automation_run") == []
    assert await sql(sm, w["ws"], "SELECT count(*) FROM hd_outbox") == outbox_before


@pytest.mark.parametrize("kind", ["saved", "draft", "sandbox"])
async def test_replay_excludes_resolved_before_the_limit_unless_requested(
    client: AsyncClient, app_sessionmaker: Sm, kind: str
) -> None:
    w = await setup(client, app_sessionmaker)
    resolved = w["tickets"][2]["id"]
    ok(await client.post(f"/api/v1/tickets/{resolved}/resolve", headers=w["h"]))
    path = {
        "saved": f"{R}/{w['live_rule_id']}/replay",
        "draft": f"{R}/replay",
        "sandbox": f"{S}/replay",
    }[kind]
    body: dict[str, Any] = {"ticket_limit": 3}
    if kind == "draft":
        body["rule"] = {
            "name": "Draft refunds", "event": "created", "conditions": REFUND,
            "actions": to_team(w["teams"]["Billing"]),
        }  # fmt: skip

    for scope, subject in [({}, "Refund 1"), ({"include_resolved": True}, "Refund 2")]:
        started = ok(await client.post(path, headers=w["h"], json=body | scope), 202)
        await finish(app_sessionmaker, w)
        got = await state(client, w, started["id"])
        assert got["include_resolved"] is bool(scope)
        assert (got["checked"], got["matched"], got["would_change"]) == (3, 1, 1)
        assert [sample["subject"] for sample in got["samples"]] == [subject]
        if kind == "sandbox":
            assert got["team_counts"] == {
                "live": {"Shipping": 1, "No team": 2},
                "draft": {"Billing": 1, "No team": 2},
            }


async def test_an_effect_only_difference_counts(client: AsyncClient, app_sessionmaker: Sm) -> None:
    """The Sandbox sends an email the live rules don't: no field differs, but it counts."""
    sm = app_sessionmaker
    w = await setup(client, sm)
    item = {"name": "Refunds", "enabled": True, "event": "created", "conditions": REFUND,
            "actions": [*to_team(w["teams"]["Shipping"]),
                        {"kind": "send_email", "body": "We are on it."}]}  # fmt: skip
    rules_now = ok(await client.get("/api/v1/rules", headers=w["h"]))
    item["id"] = rules_now[0]["id"]
    ok(await client.put(f"{S}/rules", headers=w["h"], json={"items": [item]}))
    body = ok(await client.post(f"{S}/replay", headers=w["h"], json={}), 202)

    await finish(sm, w)
    got = await state(client, w, body["id"])
    assert got["would_change"] == 2 and len(got["samples"]) == 2
    assert got["samples"][0]["changes"] == []
    assert any(x.startswith("Draft: ") and "mail" in x.lower() for x in got["samples"][0]["said"])
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_email_out") == []


async def test_the_rule_sets_are_copied_at_start(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await setup(client, sm)
    body = ok(await client.post(f"{S}/replay", headers=w["h"], json={}), 202)
    # After the start, before the worker: the Sandbox is emptied, then deleted.
    ok(await client.put(f"{S}/rules", headers=w["h"], json={"items": []}))
    assert (await client.delete(S, headers=w["h"])).status_code == 204

    await finish(sm, w)
    got = await state(client, w, body["id"])
    assert got["state"] == "done" and got["would_change"] == 2
    assert got["team_counts"]["draft"] == {"Billing": 2, "No team": 2}


async def test_no_sandbox_busy_limits_and_admins_only(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    none = await client.post(f"{S}/replay", headers=w["h"], json={})
    assert none.status_code == 404 and "no sandbox" in none.text.lower()

    ok(await client.post(S, headers=w["h"]), 201)
    for bad in (0, 1001):
        r = await client.post(f"{S}/replay", headers=w["h"], json={"ticket_limit": bad})
        assert r.status_code == 422
    neha = await as_(client, w, "Neha")
    assert (await client.post(f"{S}/replay", headers=neha, json={})).status_code == 403

    body = ok(await client.post(f"{S}/replay", headers=w["h"], json={}), 202)
    assert (await client.post(f"{S}/replay", headers=w["h"], json={})).status_code == 409
    assert (await client.get(f"{REPLAYS}/{body['id']}", headers=neha)).status_code == 403
    cancelled = ok(await client.post(f"{REPLAYS}/{body['id']}/cancel", headers=w["h"]))
    assert cancelled["state"] == "cancelled" and cancelled["kind"] == "sandbox"
