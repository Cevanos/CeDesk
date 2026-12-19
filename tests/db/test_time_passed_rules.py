"""Time-passed rules through the real API and worker with RLS on: what the timer counts
from (our reply, the customer's message, creation) and what moves it; the worker runs a
rule once per moment, on or after its time, never for moments before the rule was on;
automatic reminders don't restart their own timer; rule_ran chains a second reminder;
the run log links the email and shows its delivery; limits only hold a run for now;
races run it once; another workspace sees none of it; test mode says why not."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.db import workspace_session
from cedesk.helpdesk.service import timers
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, desk, sql
from tests.db.test_automation_rules import R, detail, new_ticket, reply, rule, runs

pytestmark = pytest.mark.db

OPEN = [{"kind": "status_in", "statuses": ["open", "pending"]}]
REMIND = [{"kind": "send_email", "body": "Any news, {{customer.first_name}}?"}]


def after(minutes: int, since: str = "our_reply", unit: str = "minutes") -> dict[str, Any]:
    return {"since": since, "minutes": minutes, "unit": unit}


async def answer(
    client: AsyncClient, w: dict[str, Any], ticket_id: str, body: str = "On it"
) -> Any:
    return ok(await client.post(f"{T}/{ticket_id}/messages", headers=w["h"],
                                json={"kind": "reply", "body": body}), 201)  # fmt: skip


async def note(client: AsyncClient, w: dict[str, Any], ticket_id: str) -> None:
    ok(await client.post(f"{T}/{ticket_id}/messages", headers=w["h"],
                         json={"kind": "note", "body": "internal"}), 201)  # fmt: skip


async def anchors(sm: Sm, w: dict[str, Any], ticket_id: str) -> tuple[Any, Any]:
    [row] = await sql(sm, w["ws"], "SELECT awaiting_customer_since, unanswered_since "
                      "FROM hd_ticket WHERE id = :t", t=ticket_id)  # fmt: skip
    return row[0], row[1]


async def tick(sm: Sm, w: dict[str, Any], minutes: float) -> int:
    """One worker pass for the workspace, `minutes` from now."""
    now = datetime.now(UTC) + timedelta(minutes=minutes)
    return await timers.run_workspace(sm, w["ws"], now, timers.Progress())


async def ours(client: AsyncClient, w: dict[str, Any], ticket_id: str) -> list[str]:
    got = await detail(client, w, ticket_id)
    return [m["body"] for m in got["messages"] if m["kind"] == "agent"]


async def reminder(client: AsyncClient, w: dict[str, Any], minutes: int = 3, **extra: Any) -> Any:
    return await rule(client, w, "time_passed", extra.pop("conditions", OPEN),
                      extra.pop("actions", REMIND), timer=after(minutes), **extra)  # fmt: skip


# What the timer counts from


async def test_the_moments_follow_who_wrote_last(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    t = (await new_ticket(client, w))["id"]
    waiting, unanswered = await anchors(sm, w, t)
    assert waiting is None and unanswered is not None  # the customer's first message
    mine = await answer(client, w, t)
    waiting, unanswered = await anchors(sm, w, t)
    assert waiting == datetime.fromisoformat(mine["created_at"]) and unanswered is None
    await note(client, w, t)  # notes and system lines move nothing
    assert await anchors(sm, w, t) == (waiting, None)
    await reply(sm, w, t, "Still broken")
    waiting2, unanswered2 = await anchors(sm, w, t)
    assert waiting2 is None and unanswered2 is not None
    await reply(sm, w, t, "Hello?")  # the first unanswered message stays the moment
    assert await anchors(sm, w, t) == (None, unanswered2)
    # An AI reply counts as ours; an automatic message doesn't.
    await sql(sm, w["ws"], "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, "
              "automatic) VALUES (:w, :t, 'agent', 'reminder', true)", w=w["ws"], t=t)  # fmt: skip
    assert await anchors(sm, w, t) == (None, unanswered2)
    [[ai_id]] = await sql(sm, w["ws"], "INSERT INTO hd_message (workspace_id, ticket_id, kind, "
                          "body) VALUES (:w, :t, 'ai', 'AI answer') RETURNING id",
                          w=w["ws"], t=t)  # fmt: skip
    waiting3, unanswered3 = await anchors(sm, w, t)
    assert waiting3 is not None and unanswered3 is None
    # Deleting it brings the earlier moment back.
    await sql(sm, w["ws"], "DELETE FROM hd_message WHERE id = :m", m=ai_id)
    assert await anchors(sm, w, t) == (None, unanswered2)


# The worker


async def test_a_reminder_runs_once_on_or_after_its_time(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    made = await reminder(client, w, name="Nudge")
    assert made["timer"] == after(3) and made["active_since"] is not None
    t = (await new_ticket(client, w, channel="email"))["id"]
    await answer(client, w, t)
    assert await tick(sm, w, 2) == 0  # not due yet
    assert await tick(sm, w, 3.1) == 1
    assert await ours(client, w, t) == ["On it", "Any news, Ana?"]
    assert any(b.startswith("Rule applied: Nudge (3 minutes after our last reply) → Email")
               for b in [m["body"] for m in (await detail(client, w, t))["messages"]
                         if m["kind"] == "system"])  # fmt: skip
    # Once for this moment, however many passes; the reminder doesn't restart the timer.
    for minutes in (4, 10, 60):
        assert await tick(sm, w, minutes) == 0
    [run] = await runs(client, w, f"?ticket_id={t}")
    assert (run["trigger"], run["state"], run["rule_id"]) == ("time_passed", "done", made["id"])
    assert run["anchor_at"] is not None
    # Our next reply is a new moment: it runs again.
    await answer(client, w, t, "Any update from you?")
    assert await tick(sm, w, 4) == 1
    assert len(await runs(client, w, f"?ticket_id={t}")) == 2


async def test_a_customer_reply_or_a_change_stops_it(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    await reminder(client, w)
    answered = (await new_ticket(client, w, "A"))["id"]
    resolved = (await new_ticket(client, w, "B"))["id"]
    closed_status = (await new_ticket(client, w, "C"))["id"]
    for t in (answered, resolved, closed_status):
        await answer(client, w, t)
    await reply(sm, w, answered, "Thanks!")
    ok(await client.patch(f"{T}/{resolved}", headers=w["h"], json={"status": "resolved"}))
    assert await tick(sm, w, 5) == 1  # only C
    assert await runs(client, w, f"?ticket_id={answered}") == []
    assert await runs(client, w, f"?ticket_id={resolved}") == []


async def test_only_moments_after_the_rule_was_switched_on(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    t = (await new_ticket(client, w))["id"]
    await answer(client, w, t)  # before the rule existed: no backfill
    made = await reminder(client, w)
    assert await tick(sm, w, 10) == 0
    # Switched off and on again: active_since moves on; changing only its name doesn't.
    off = ok(await client.patch(f"{R}/{made['id']}", headers=w["h"], json={"enabled": False}))
    assert off["active_since"] == made["active_since"]
    on = ok(await client.patch(f"{R}/{made['id']}", headers=w["h"], json={"enabled": True}))
    assert on["active_since"] > made["active_since"]
    renamed = ok(await client.patch(f"{R}/{made['id']}", headers=w["h"], json={"name": "Other"}))
    assert renamed["active_since"] == on["active_since"]
    changed = ok(await client.patch(f"{R}/{made['id']}", headers=w["h"],
                                    json={"timer": after(5)}))  # fmt: skip
    assert changed["active_since"] > on["active_since"] and changed["timer"] == after(5)
    await answer(client, w, t, "Again")
    assert await tick(sm, w, 4) == 0 and await tick(sm, w, 6) == 1


async def test_rule_ran_chains_a_second_reminder(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    first = await reminder(client, w, 3, name="First")
    await reminder(
        client, w, 10, name="Second",
        conditions=[*OPEN, {"kind": "rule_ran", "rule_id": first["id"]}],
        actions=[{"kind": "send_email", "body": "Last call"}, {"kind": "add_tag", "tag": "nudged"}],
    )  # fmt: skip
    # The first must run before the second; a ticket where it never ran gets neither.
    t = (await new_ticket(client, w))["id"]
    await answer(client, w, t)
    assert await tick(sm, w, 4) == 1
    assert await tick(sm, w, 11) == 1
    assert await ours(client, w, t) == ["On it", "Any news, Ana?", "Last call"]
    assert "nudged" in (await detail(client, w, t))["tags"]
    # rule_ran naming a rule from another moment, or a plain rule, is refused.
    other = await rule(client, w, "time_passed", OPEN, REMIND, timer=after(3, "created"))
    for named in (other["id"], (await rule(client, w, "created", OPEN, REMIND))["id"]):
        await rule(client, w, "time_passed", [{"kind": "rule_ran", "rule_id": named}], REMIND,
                   timer=after(3), status=422)  # fmt: skip
    await rule(client, w, "customer_replied", [{"kind": "rule_ran", "rule_id": first["id"]}],
               REMIND, status=422)  # fmt: skip


async def test_last_reply_by_and_other_moments(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    await rule(client, w, "time_passed", [{"kind": "last_reply_by", "by": ["ai"]}],
               [{"kind": "add_tag", "tag": "ai-followup"}], timer=after(3))  # fmt: skip
    await rule(client, w, "time_passed", OPEN, [{"kind": "add_tag", "tag": "unanswered"}],
               timer=after(30, "customer_message"))  # fmt: skip
    human = (await new_ticket(client, w, "Human"))["id"]
    await answer(client, w, human)
    ai = (await new_ticket(client, w, "AI"))["id"]
    await sql(sm, w["ws"], "INSERT INTO hd_message (workspace_id, ticket_id, kind, body) "
              "VALUES (:w, :t, 'ai', 'AI answer')", w=w["ws"], t=ai)  # fmt: skip
    waiting = (await new_ticket(client, w, "Waiting"))["id"]
    await tick(sm, w, 31)
    assert "ai-followup" in (await detail(client, w, ai))["tags"]
    assert (await detail(client, w, human))["tags"] == []
    assert "unanswered" in (await detail(client, w, waiting))["tags"]


# Email, limits, races, tenants


async def test_the_run_log_shows_the_email_and_a_failure_never_reruns(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    address = {"address": f"support@{w['slug']}.test", "name": "Support"}
    ok(await client.post("/api/v1/email-addresses", headers=w["h"], json=address), 201)
    await reminder(client, w)
    t = (await new_ticket(client, w, channel="email"))["id"]
    await answer(client, w, t)
    assert await tick(sm, w, 4) == 1
    [run] = await runs(client, w, f"?ticket_id={t}")
    [email] = run["emails"]
    assert email["status"] == "pending" and email["attempts"] == 0
    await sql(sm, w["ws"], "UPDATE hd_email_out SET status = 'bounced', bounced_at = now(), "
              "bounce_status = '5.1.1', bounce_reason = 'No such user' WHERE message_id = :m",
              m=email["message_id"])  # fmt: skip
    [run] = await runs(client, w, f"?ticket_id={t}")
    assert (run["emails"][0]["status"], run["emails"][0]["bounce_status"]) == ("bounced", "5.1.1")
    assert await tick(sm, w, 10) == 0  # the rule never runs again for that moment


async def test_limits_hold_it_for_now_and_it_runs_later(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    made = await reminder(client, w, max_runs_per_hour=1)
    a, b = (await new_ticket(client, w, "A"))["id"], (await new_ticket(client, w, "B"))["id"]
    for t in (a, b):
        await answer(client, w, t)
    assert await tick(sm, w, 4) == 1
    assert await tick(sm, w, 5) == 0  # still held: logged once, not every pass
    held = [r for r in await runs(client, w) if r["state"] == "blocked"]
    assert len(held) == 1 and held[0]["result"].endswith("Tried again later.")
    ok(await client.patch(f"{R}/{made['id']}", headers=w["h"], json={"max_runs_per_hour": 10}))
    assert await tick(sm, w, 6) == 1
    assert sorted(r["state"] for r in await runs(client, w)) == ["blocked", "done", "done"]


async def test_two_workers_at_once_run_it_once(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    await reminder(client, w)
    t = (await new_ticket(client, w))["id"]
    await answer(client, w, t)
    now = datetime.now(UTC) + timedelta(minutes=4)
    done = await asyncio.gather(*(timers.run_workspace(sm, w["ws"], now, timers.Progress())
                                  for _ in range(4)))  # fmt: skip
    assert sum(done) == 1
    assert await ours(client, w, t) == ["On it", "Any news, Ana?"]
    # And claiming the same moment twice keeps one.
    [[rule_id, anchor_at]] = await sql(sm, w["ws"], "SELECT rule_id, anchor_at FROM "
                                       "hd_automation_run WHERE ticket_id = :t", t=t)  # fmt: skip
    async with workspace_session(sm, w["ws"]) as s:
        outcome = await timers.run_one(s, w["ws"], rule_id, UUID(t), anchor_at, now=now)
    assert outcome in (timers.Outcome.duplicate, timers.Outcome.no_match)
    assert len(await runs(client, w, f"?ticket_id={t}")) == 1


async def test_a_reply_under_the_lock_wins(client: AsyncClient, app_sessionmaker: Sm) -> None:
    """The candidate was seen, then the customer wrote: the moment moved, nothing runs."""
    sm = app_sessionmaker
    w = await desk(client, sm)
    made = await reminder(client, w)
    t = (await new_ticket(client, w))["id"]
    await answer(client, w, t)
    seen, _ = await anchors(sm, w, t)
    await reply(sm, w, t, "Never mind")
    async with workspace_session(sm, w["ws"]) as s:
        outcome = await timers.run_one(s, w["ws"], UUID(made["id"]), UUID(t), seen,
                                       now=datetime.now(UTC) + timedelta(minutes=5))  # fmt: skip
    assert outcome is timers.Outcome.moved
    # Switched off between the scan and the run: nothing.
    await answer(client, w, t)
    seen, _ = await anchors(sm, w, t)
    ok(await client.patch(f"{R}/{made['id']}", headers=w["h"], json={"enabled": False}))
    async with workspace_session(sm, w["ws"]) as s:
        outcome = await timers.run_one(s, w["ws"], UUID(made["id"]), UUID(t), seen,
                                       now=datetime.now(UTC) + timedelta(minutes=5))  # fmt: skip
    assert outcome is timers.Outcome.gone
    assert await runs(client, w, f"?ticket_id={t}") == []


async def test_another_workspace_sees_none_of_it(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w, them = await desk(client, sm), await desk(client, sm)
    await reminder(client, w)
    t = (await new_ticket(client, them))["id"]
    await answer(client, them, t)
    assert await tick(sm, w, 5) == 0 and await tick(sm, them, 5) == 0
    assert await runs(client, them) == [] and await ours(client, them, t) == ["On it"]
    assert ok(await client.get(R, headers=them["h"])) == []


# The API and test mode


async def test_the_api_checks_the_timer(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    await rule(client, w, "time_passed", OPEN, REMIND, status=422)  # no timer
    await rule(client, w, "created", OPEN, REMIND, timer=after(3), status=422)
    for bad in (after(0), after(90, unit="hours"), {"since": "status", "minutes": 3}):
        await rule(client, w, "time_passed", OPEN, REMIND, timer=bad, status=422)
    made = await rule(client, w, "time_passed", OPEN, REMIND, timer=after(1440, unit="days"))
    assert made["timer"] == after(1440, unit="days")
    # Moving it to another event drops the timer; time_passed again needs one.
    moved = ok(await client.patch(f"{R}/{made['id']}", headers=w["h"],
                                  json={"event": "customer_replied"}))  # fmt: skip
    assert moved["timer"] is None
    r = await client.patch(f"{R}/{made['id']}", headers=w["h"], json={"event": "time_passed"})
    assert r.status_code == 422
    flow = {"name": "F", "graph": {"nodes": [{"id": "s", "type": "trigger",
                                              "event": "time_passed"}], "edges": []}}  # fmt: skip
    assert (await client.post("/api/v1/flows", headers=w["h"], json=flow)).status_code == 422


async def test_test_mode_says_why_not(client: AsyncClient, app_sessionmaker: Sm) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    made = await reminder(client, w)
    t = (await new_ticket(client, w))["id"]

    async def why() -> dict[str, Any]:
        got = ok(await client.post(f"{R}/{made['id']}/test", headers=w["h"],
                                   json={"ticket_id": t}))  # fmt: skip
        timer: dict[str, Any] = got["timer"]
        return timer

    assert (await why())["state"] == "no_moment"
    await answer(client, w, t)
    got = await why()
    assert got["state"] == "not_due" and got["timer"] == "3 minutes after our last reply"
    await reply(sm, w, t, "Me again")
    assert (await why())["reason"] == "The customer wrote after our last reply."
    await answer(client, w, t)
    await tick(sm, w, 4)
    assert (await why())["state"] == "ran"
    # An unsaved draft is checked too, and nothing is written.
    draft = {"name": "D", "event": "time_passed", "conditions": OPEN, "actions": REMIND,
             "timer": after(3)}  # fmt: skip
    got = ok(await client.post(f"{R}/test", headers=w["h"], json={"ticket_id": t, "rule": draft}))
    assert got["timer"]["state"] in ("not_due", "due")


async def test_a_reminder_is_emailed_in_the_notice_layout_and_an_agent_reply_in_the_reply_layout(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    address = {"address": f"support@{w['slug']}.test", "name": "Support"}
    ok(await client.post("/api/v1/email-addresses", headers=w["h"], json=address), 201)
    await reminder(client, w)
    t = (await new_ticket(client, w, channel="email"))["id"]
    await answer(client, w, t)
    assert await tick(sm, w, 4) == 1
    rows = await sql(sm, w["ws"], "SELECT body_text, body_html FROM hd_email_out "
                     "WHERE ticket_id = :t ORDER BY created_at", t=t)  # fmt: skip
    [(_, by_agent), (text, notice)] = rows
    assert text.startswith("Any news,") and "<table" not in text
    assert "Any news," in notice and "Status" in notice and "Ticket" in notice
    assert "On it" in by_agent and "Status" not in by_agent
