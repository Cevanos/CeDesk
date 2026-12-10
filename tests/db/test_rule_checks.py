"""Rule checks (whitespace task 3) through the real API with RLS on: "why didn't this rule
run?" per ticket.

- every enabled rule gets an entry per event: ran, no_change, blocked (with the reason) or
  no_match (with the failed conditions, explained against the state at that point);
- a row is written even when nothing ran, and none when no rule was enabled;
- deleted and renamed rules; Admins only; another workspace sees nothing; pruned.
"""

from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service.automation import prune_everywhere
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import as_, desk, sql
from tests.db.test_automation_rules import OPEN, TAG, R, new_ticket, rule

pytestmark = pytest.mark.db

VIP = [{"kind": "contact_vip", "value": True}]


async def checks(client: AsyncClient, w: dict[str, Any], ticket_id: str) -> list[Any]:
    found: list[Any] = ok(await client.get(f"/api/v1/tickets/{ticket_id}/rule-checks",
                                           headers=w["h"]))  # fmt: skip
    return found


def outcomes(check: dict[str, Any]) -> list[tuple[str, str]]:
    return [(e["name"], e["outcome"]) for e in check["entries"]]


async def test_each_enabled_rule_gets_its_outcome(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    await rule(client, w, "created", OPEN, TAG, name="Tag open")
    await rule(client, w, "created", VIP, [{"kind": "add_tag", "tag": "vip"}], name="VIPs")
    await rule(client, w, "created", OPEN, [{"kind": "set_priority", "priority": "medium"}],
               name="Medium")  # fmt: skip
    await rule(client, w, "created", OPEN, [{"kind": "add_tag", "tag": "off"}], name="Off",
               enabled=False)  # fmt: skip
    t = await new_ticket(client, w)

    found = await checks(client, w, t["id"])
    assert len(found) == 1 and found[0]["event"] == "created"
    assert outcomes(found[0]) == [("Tag open", "ran"), ("VIPs", "no_match"),
                                  ("Medium", "no_change")]  # fmt: skip
    vip = found[0]["entries"][1]
    assert vip["order"] == 2 and vip["current_name"] == "VIPs"
    assert vip["failed"] == [{"condition": "contact_vip", "why": "the customer is not VIP"}]
    assert all(e["failed"] == [] for e in found[0]["entries"] if e["outcome"] != "no_match")


async def test_the_why_uses_the_state_earlier_rules_left(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    await rule(client, w, "created", OPEN, [{"kind": "set_status", "status": "pending"}],
               name="Park")  # fmt: skip
    await rule(client, w, "created", OPEN, TAG, name="Tag open")
    t = await new_ticket(client, w)
    entry = (await checks(client, w, t["id"]))[0]["entries"][1]
    assert entry["outcome"] == "no_match"
    assert entry["failed"] == [{"condition": "status_in", "why": "the ticket is pending"}]


async def test_a_row_when_nothing_ran_and_none_without_rules(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    bare = await new_ticket(client, w, "No rules yet")
    assert await checks(client, w, bare["id"]) == []

    await rule(client, w, "created", VIP, TAG, name="VIPs")
    t = await new_ticket(client, w, "Nobody matches")
    assert t["tags"] == []  # nothing ran: the early-return path
    assert outcomes((await checks(client, w, t["id"]))[0]) == [("VIPs", "no_match")]


async def test_blocked_deleted_and_renamed_rules(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    once = await rule(client, w, "created", OPEN, TAG, name="Once", max_runs_per_hour=1)
    gone = await rule(client, w, "created", VIP, TAG, name="Old VIPs")
    await new_ticket(client, w)
    second = await new_ticket(client, w)

    entry = (await checks(client, w, second["id"]))[0]["entries"][0]
    assert (entry["outcome"], entry["reason"]) == ("blocked", "Hourly limit reached (1 runs).")

    ok(await client.patch(f"{R}/{once['id']}", headers=w["h"], json={"name": "Twice"}))
    assert (await client.delete(f"{R}/{gone['id']}", headers=w["h"])).status_code == 204
    renamed, deleted = (await checks(client, w, second["id"]))[0]["entries"]
    assert (renamed["name"], renamed["current_name"]) == ("Once", "Twice")
    assert (deleted["name"], deleted["current_name"]) == ("Old VIPs", None)


async def test_admins_only_isolated_and_pruned(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    await rule(client, w, "created", OPEN, TAG, name="Tag open")
    t = await new_ticket(client, w)
    url = f"/api/v1/tickets/{t['id']}/rule-checks"

    neha = await as_(client, w, "Neha")
    assert (await client.get(url, headers=neha)).status_code == 403
    other = await desk(client, sm)
    assert (await client.get(url, headers=other["h"])).status_code == 404
    unknown = "/api/v1/tickets/00000000-0000-0000-0000-000000000001/rule-checks"
    assert (await client.get(unknown, headers=w["h"])).status_code == 404

    kept = await new_ticket(client, w)
    # The older of the two checks (the first ticket's) is made 31 days old.
    await sql(sm, w["ws"], "UPDATE hd_rule_check SET checked_at = now() - interval '31 days' "
              "WHERE checked_at < (SELECT max(checked_at) FROM hd_rule_check) "
              "RETURNING id")  # fmt: skip
    assert await prune_everywhere(sm) >= 1
    assert await checks(client, w, t["id"]) == []
    assert len(await checks(client, w, kept["id"])) == 1
