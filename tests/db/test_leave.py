"""Planned leave: the preview, who may plan one, a real hand-over batch (agent, scope and
team), ending early, the status guards, a customer's reply while the owner is away, and
the handover in the SLA explanation."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.exc import DBAPIError, IntegrityError

from cedesk.db import workspace_session
from cedesk.helpdesk.repo import leave as leave_repo
from cedesk.helpdesk.service import customer_replies
from cedesk.helpdesk.service import leave as leave_service
from cedesk.helpdesk.service.errors import Conflict
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, as_, bell, desk, lines, sql, ticket

pytestmark = pytest.mark.db

A = "/api/v1/agents"


def day(n: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=n)).isoformat()


def path(member: str, leave_id: str | None = None) -> str:
    return f"{A}/{member}/leave" + (f"/{leave_id}" if leave_id else "")


async def plan(
    client: AsyncClient,
    headers: dict[str, str],
    member: str,
    *,
    days: int = 2,
    start: int = 0,
    mode: str = "agent",
    cover: str | None = None,
    scope: str | None = None,
) -> Any:
    body: dict[str, Any] = {
        "from_date": day(start),
        "to_date": day(start + days - 1),
        "cover_mode": mode,
    }
    if cover:
        body["cover_member_id"] = cover
    if scope:
        body["scope"] = scope
    return await client.post(path(member), headers=headers, json=body)


async def run(sm: Sm) -> None:
    """Two passes: the first starts the leave and hands tickets over, the second finishes."""
    await leave_service.run_everywhere(sm)
    await leave_service.run_everywhere(sm)


async def owner(sm: Sm, w: dict[str, Any], ticket_id: str) -> str | None:
    [row] = await sql(sm, w["ws"], "SELECT assignee_id FROM hd_ticket WHERE id = :t", t=ticket_id)
    return str(row[0]) if row[0] is not None else None


async def set_due(sm: Sm, w: dict[str, Any], ticket_id: str, delta: timedelta) -> None:
    await sql(
        sm,
        w["ws"],
        "UPDATE hd_ticket SET sla_due_at = now() + :d WHERE id = :t",
        d=delta,
        t=ticket_id,
    )


async def agent(client: AsyncClient, w: dict[str, Any], member: str) -> Any:
    rows = ok(await client.get(A, headers=w["h"]))
    return next(r for r in rows if r["id"] == member)


async def support_team(client: AsyncClient, w: dict[str, Any]) -> None:
    body = {
        "name": "Support",
        "auto_assign": True,  # routing only picks in a team that assigns automatically
        "member_ids": [w["ids"]["Neha"], w["ids"]["Ravi"]],
    }
    w["teams"]["Support"] = ok(await client.post("/api/v1/teams", headers=w["h"], json=body), 201)[
        "id"
    ]


async def test_the_preview_counts_what_needs_attention_and_shows_the_cover_load(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    soon = await ticket(client, w, "Soon", "Billing", "Neha")
    late = await ticket(client, w, "Late", "Billing", "Neha")
    keep = await ticket(client, w, "Keep", "Billing", "Neha")
    await set_due(app_sessionmaker, w, late, timedelta(hours=-1))
    await set_due(app_sessionmaker, w, keep, timedelta(days=10))
    await set_due(app_sessionmaker, w, soon, timedelta(hours=1))

    p = ok(
        await client.get(
            f"{A}/{neha}/leave-preview?from_date={day(0)}&to_date={day(1)}", headers=w["h"]
        )
    )
    assert (p["total"], p["open_count"], p["pending_count"]) == (3, 3, 0)
    assert (p["overdue"], p["due_in_window"], p["needs_attention"]) == (1, 1, 2)
    assert p["scope"] == "due" and p["to_move"] == 2 and p["days"] == 2
    assert [t["id"] for t in p["tickets"]] == [late, soon]  # the overdue one first
    names = {c["name"]: c for c in p["candidates"]}
    assert "Ravi" in names and "Neha" not in names and "Meena" not in names
    assert names["Ravi"]["after"] == names["Ravi"]["open"] + 2 and names["Ravi"]["capacity"] > 0
    assert p["free_slots"] > 0

    everything = ok(
        await client.get(
            f"{A}/{neha}/leave-preview?from_date={day(0)}&to_date={day(1)}&scope=all",
            headers=w["h"],
        )
    )
    assert everything["to_move"] == 3
    long = ok(
        await client.get(
            f"{A}/{neha}/leave-preview?from_date={day(0)}&to_date={day(5)}", headers=w["h"]
        )
    )
    assert long["scope"] == "all"  # a long leave hands over everything by default
    assert ravi in {c["member_id"] for c in long["candidates"]}


async def test_who_may_plan_a_leave_and_what_is_refused(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi, meena = (w["ids"][n] for n in ("Neha", "Ravi", "Meena"))
    h_neha = await as_(client, w, "Neha")
    h_ravi = await as_(client, w, "Ravi")
    h_sam = await as_(client, w, "Sam")

    assert (await plan(client, h_ravi, neha, start=3)).status_code == 403  # an agent, for another
    assert (await plan(client, h_sam, neha, mode="none", start=3)).status_code == 201  # supervisor
    assert (await plan(client, h_neha, neha, mode="none", start=4)).status_code == 409  # overlap
    assert (await plan(client, h_neha, neha, start=10)).status_code == 422  # agent, no cover
    assert (await plan(client, h_neha, neha, start=10, cover=neha)).status_code == 422  # not self
    assert (
        await plan(client, h_neha, neha, mode="agent", start=10, cover=meena)
    ).status_code == 422  # a light agent takes no tickets
    assert (await plan(client, h_neha, neha, mode="none", start=-1)).status_code == 422  # the past
    assert (await plan(client, h_neha, neha, mode="none", start=20, days=366)).status_code == 422
    assert (await plan(client, h_neha, meena, mode="none", start=20)).status_code == 403
    made = ok(await plan(client, h_neha, neha, mode="agent", start=30, cover=ravi), 201)
    assert made["status"] == "scheduled" and made["scope"] == "due"
    # Ravi is the named cover then, so cannot go on leave on those days himself.
    assert (await plan(client, h_ravi, ravi, mode="none", start=30)).status_code == 409
    listed = ok(await client.get(path(neha), headers=h_neha))
    assert [item["status"] for item in listed] == ["scheduled", "scheduled"]


async def test_a_real_batch_hands_tickets_to_the_cover_agent_and_tells_them_once(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    tickets = [await ticket(client, w, n, "Billing", "Neha") for n in ("Alpha", "Beta", "Gamma")]
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)

    await run(app_sessionmaker)

    assert {await owner(app_sessionmaker, w, t) for t in tickets} == {ravi}
    leave = ok(await client.get(path(neha), headers=h_neha))[0]
    assert leave["status"] == "active"
    assert (leave["moved_count"], leave["unassigned_count"], leave["failed_count"]) == (3, 0, 0)
    assert "Assigned to Ravi by Neha (leave cover)" in await lines(client, w, tickets[0])
    handed = [t for t in await bell(client, w, "Ravi", "assigned") if "handed to you" in t]
    assert len(handed) == 1 and "3 tickets were handed to you while Neha is on leave" in handed[0]
    assert not [t for t in await bell(client, w, "Ravi", "assigned") if "assigned you" in t]
    row = await agent(client, w, neha)
    assert row["status"] == "offline"
    assert row["leave"]["status"] == "active" and row["leave"]["cover_name"] == "Ravi"
    await run(app_sessionmaker)  # nothing more happens, nothing is told twice
    assert len([t for t in await bell(client, w, "Ravi", "assigned") if "handed" in t]) == 1


async def test_needs_attention_keeps_the_tickets_due_after_the_leave(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    soon = await ticket(client, w, "Soon", "Billing", "Neha")
    late = await ticket(client, w, "Late", "Billing", "Neha")
    keep = await ticket(client, w, "Keep", "Billing", "Neha")
    await set_due(app_sessionmaker, w, late, timedelta(hours=-1))
    await set_due(app_sessionmaker, w, keep, timedelta(days=10))
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi), 201)  # the default scope: due

    await run(app_sessionmaker)

    assert await owner(app_sessionmaker, w, soon) == ravi
    assert await owner(app_sessionmaker, w, late) == ravi
    assert await owner(app_sessionmaker, w, keep) == neha
    assert ok(await client.get(path(neha), headers=h_neha))[0]["moved_count"] == 2


async def test_team_mode_routes_by_availability_and_reports_those_nobody_could_take(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    await support_team(client, w)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    first = [await ticket(client, w, n, "Support", "Neha") for n in ("One", "Two")]
    ok(await plan(client, h_neha, neha, mode="team", scope="all"), 201)
    await run(app_sessionmaker)
    assert {await owner(app_sessionmaker, w, t) for t in first} == {ravi}
    leave = ok(await client.get(path(neha), headers=h_neha))[0]
    assert (leave["moved_count"], leave["unassigned_count"]) == (2, 0)
    await leave_service.end(
        app_sessionmaker, await _caller(client, w, "Neha"), UUID(neha), UUID(leave["id"])
    )

    ok(await client.patch(f"{A}/{ravi}/routing", headers=w["h"], json={"status": "offline"}))
    second = [await ticket(client, w, n, "Support", "Neha") for n in ("Three", "Four")]
    ok(await plan(client, h_neha, neha, mode="team", scope="all", start=3), 201)
    await leave_service.run_everywhere(
        app_sessionmaker, now=datetime.now(UTC) + timedelta(days=3, minutes=1)
    )
    await leave_service.run_everywhere(
        app_sessionmaker, now=datetime.now(UTC) + timedelta(days=3, minutes=2)
    )
    assert {await owner(app_sessionmaker, w, t) for t in second} == {None}
    row = ok(await client.get(path(neha), headers=h_neha))
    assert row[0]["unassigned_count"] == 2
    assert [t for t in await bell(client, w, "Neha", "assigned") if "nobody was free" in t]


async def _caller(client: AsyncClient, w: dict[str, Any], who: str) -> Any:
    from cedesk.helpdesk.domain.auth import Caller
    from cedesk.helpdesk.domain.permissions import Role

    return Caller(
        workspace_id=w["ws"],
        member_id=UUID(w["ids"][who]),
        role=Role.agent,
        session_id=UUID(int=0),
    )


async def test_ending_early_restores_the_status_and_guards_hold_while_it_runs(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    t = await ticket(client, w, "Handed", "Billing", "Neha")
    made = ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await run(app_sessionmaker)
    assert (
        await client.put("/api/v1/me/status", headers=h_neha, json={"status": "available"})
    ).status_code == 409
    assert (
        await client.patch(f"{A}/{neha}/routing", headers=w["h"], json={"status": "available"})
    ).status_code == 409
    assert (
        await client.patch(f"{A}/{neha}/routing", headers=w["h"], json={"skills": ["hindi"]})
    ).status_code == 200  # only the status is guarded

    ended = ok(await client.delete(path(neha, made["id"]), headers=h_neha))
    assert ended["status"] == "ended"
    assert (await agent(client, w, neha))["status"] == "available"  # back as it was
    assert await owner(app_sessionmaker, w, t) == ravi  # tickets stay with the cover agent
    assert (await client.delete(path(neha, made["id"]), headers=h_neha)).status_code == 409
    assert (
        await client.put("/api/v1/me/status", headers=h_neha, json={"status": "available"})
    ).status_code == 200


async def test_a_leave_that_has_not_started_can_be_cancelled(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha = w["ids"]["Neha"]
    h_neha = await as_(client, w, "Neha")
    made = ok(await plan(client, h_neha, neha, mode="none", start=5), 201)
    gone = ok(await client.delete(path(neha, made["id"]), headers=h_neha))
    assert gone["status"] == "cancelled"
    await leave_service.run_everywhere(app_sessionmaker, now=datetime.now(UTC) + timedelta(days=6))
    assert (await agent(client, w, neha))["status"] == "available"  # it never started


async def test_a_customer_reply_on_a_kept_ticket_goes_to_someone_who_is_here(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    await support_team(client, w)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    kept = await ticket(client, w, "Kept", "Support", "Neha")
    await set_due(app_sessionmaker, w, kept, timedelta(days=10))
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi), 201)  # due: this one stays
    await run(app_sessionmaker)
    assert await owner(app_sessionmaker, w, kept) == neha

    await customer_replies.customer_reply(app_sessionmaker, w["ws"], UUID(kept), "Any news?")

    assert await owner(app_sessionmaker, w, kept) == ravi
    assert any("Neha is on leave" in line for line in await lines(client, w, kept))
    told = [t for t in await bell(client, w, "Ravi", "assigned") if "while Neha is on leave" in t]
    assert told
    assert not await bell(client, w, "Neha", "customer_reply")  # nobody pings the away owner
    # The reroute is recorded like a hand-over: counted, and shown in the SLA explanation.
    assert ok(await client.get(path(neha), headers=h_neha))[0]["moved_count"] == 1
    clock = ok(await client.get(f"{T}/{kept}/sla-explanation", headers=w["h"]))["first_reply"]
    assert clock["handover"]["to_name"] == "Ravi"


async def test_the_sla_explanation_says_a_leave_handed_the_ticket_over_late(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    t = await ticket(client, w, "Nearly", "Billing", "Neha")
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_ticket SET created_at = now() - interval '55 minutes' WHERE id = :t",
        t=t,
    )
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await run(app_sessionmaker)

    clock = ok(await client.get(f"{T}/{t}/sla-explanation", headers=w["h"]))["first_reply"]
    h = clock["handover"]
    assert h["from_name"] == "Neha" and h["to_name"] == "Ravi" and h["reason"] == "leave cover"
    assert 0 <= h["minutes_left"] < 10 and h["inherited_late"] is True
    assert clock["owner"]["assignee_name"] == "Ravi"


async def test_a_ticket_that_cannot_be_moved_is_recorded_as_failed_and_not_retried(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    bad = await ticket(client, w, "Bad", "Billing", "Neha")
    good = await ticket(client, w, "Good", "Billing", "Neha")
    original = leave_service._hand_over
    calls: list[str] = []

    async def flaky(*args: Any) -> Any:
        ticket_row = args[4]
        calls.append(str(ticket_row["id"]))
        if str(ticket_row["id"]) == bad:
            raise RuntimeError("boom")
        return await original(*args)

    monkeypatch.setattr(leave_service, "_hand_over", flaky)
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    for _ in range(3):
        await leave_service.run_everywhere(app_sessionmaker)

    assert await owner(app_sessionmaker, w, bad) == neha
    assert await owner(app_sessionmaker, w, good) == ravi
    assert calls.count(bad) == 1  # recorded as failed: not tried again
    leave = ok(await client.get(path(neha), headers=h_neha))[0]
    assert (leave["status"], leave["moved_count"], leave["failed_count"]) == ("active", 1, 1)
    notes = await bell(client, w, "Neha", "assigned")
    assert [t for t in notes if "could not be handed over" in t and "still with Neha" in t]
    # A ticket that never moved is not shown as handed over.
    clock = ok(await client.get(f"{T}/{bad}/sla-explanation", headers=w["h"]))["first_reply"]
    assert clock["handover"] is None


async def test_a_reassignment_made_during_the_batch_is_never_overwritten(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi, sam = w["ids"]["Neha"], w["ids"]["Ravi"], w["ids"]["Sam"]
    h_neha = await as_(client, w, "Neha")
    taken = await ticket(client, w, "Taken", "Billing", "Neha")
    plain = await ticket(client, w, "Plain", "Billing", "Neha")
    original = leave_service._hand_over

    async def sneaky(*args: Any) -> Any:
        if str(args[4]["id"]) == taken:  # a supervisor takes it after the batch was read
            await sql(
                app_sessionmaker,
                w["ws"],
                "UPDATE hd_ticket SET assignee_id = :m WHERE id = :t",
                m=UUID(sam),
                t=taken,
            )
        return await original(*args)

    monkeypatch.setattr(leave_service, "_hand_over", sneaky)
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await run(app_sessionmaker)

    assert await owner(app_sessionmaker, w, taken) == sam  # not overwritten
    assert await owner(app_sessionmaker, w, plain) == ravi
    leave = ok(await client.get(path(neha), headers=h_neha))[0]
    assert (leave["moved_count"], leave["failed_count"]) == (1, 0)


async def test_a_conflict_that_is_not_a_change_is_recorded_as_failed(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    stuck = await ticket(client, w, "Stuck", "Billing", "Neha")
    original = leave_service.tickets.change_ticket
    attempts: list[str] = []

    async def refuse(sm_: Any, caller: Any, ticket_id: Any, changes: Any, **kw: Any) -> Any:
        if str(ticket_id) == stuck:
            attempts.append(str(ticket_id))
            raise Conflict("for some other reason")
        return await original(sm_, caller, ticket_id, changes, **kw)

    monkeypatch.setattr(leave_service.tickets, "change_ticket", refuse)
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    for _ in range(3):
        await leave_service.run_everywhere(app_sessionmaker)

    assert await owner(app_sessionmaker, w, stuck) == neha
    assert len(attempts) == 1  # one try, then failed for good: it cannot stall the batch
    leave = ok(await client.get(path(neha), headers=h_neha))[0]
    assert (leave["status"], leave["failed_count"]) == ("active", 1)


async def test_ending_during_the_hand_over_still_tells_the_receivers(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    tickets = [await ticket(client, w, n, "Billing", "Neha") for n in ("Aa", "Bb", "Cc")]
    monkeypatch.setattr(leave_service.rules, "BATCH", 1)  # one ticket a pass
    made = ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await leave_service.run_everywhere(app_sessionmaker)
    assert ok(await client.get(path(neha), headers=h_neha))[0]["status"] == "activating"

    ended = ok(await client.delete(path(neha, made["id"]), headers=h_neha))

    assert ended["status"] == "ended" and ended["moved_count"] == 1
    owners = [await owner(app_sessionmaker, w, t) for t in tickets]
    assert owners.count(ravi) == 1 and owners.count(neha) == 2  # the rest stay with Neha
    told = [t for t in await bell(client, w, "Ravi", "assigned") if "handed to you" in t]
    assert told == ["1 ticket was handed to you while Neha is on leave"]
    assert (await agent(client, w, neha))["status"] == "available"


class _Orig(Exception):
    """What a driver error carries: the SQLSTATE."""

    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("database")
        self.sqlstate = sqlstate


@pytest.mark.parametrize(
    ("kind", "state", "recorded"),
    [
        ("integrity", "23505", True),  # a constraint: this ticket's own problem
        ("dbapi", "42501", True),  # a permission or row-security refusal
        ("dbapi", "P0001", True),  # raised by a trigger
        ("dbapi", "40P01", False),  # a deadlock: it passes
        ("dbapi", "08006", False),  # the connection
        ("dbapi", None, False),  # no code: the connection itself
        ("os", None, False),
    ],
)
async def test_only_errors_that_pass_stop_the_batch_the_rest_mark_that_ticket_failed(
    client: AsyncClient,
    app_sessionmaker: Sm,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    state: str | None,
    recorded: bool,
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    bad = await ticket(client, w, "Bad", "Billing", "Neha")
    good = await ticket(client, w, "Good", "Billing", "Neha")
    await set_due(app_sessionmaker, w, bad, timedelta(hours=-1))  # first in the order
    original = leave_service._hand_over
    error: Exception
    if kind == "os":
        error = OSError("connection reset")
    else:
        error = (IntegrityError if kind == "integrity" else DBAPIError)(
            "UPDATE hd_ticket", {}, _Orig(state)
        )

    async def broken(*args: Any) -> Any:
        if str(args[4]["id"]) == bad:
            raise error
        return await original(*args)

    monkeypatch.setattr(leave_service, "_hand_over", broken)
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await run(app_sessionmaker)
    leave = ok(await client.get(path(neha), headers=h_neha))[0]

    if recorded:  # this ticket is the problem: failed for good, the rest are handed over
        assert (leave["failed_count"], leave["moved_count"]) == (1, 1)
        assert await owner(app_sessionmaker, w, bad) == neha
        assert await owner(app_sessionmaker, w, good) == ravi
    else:  # it will pass: nothing is recorded and the whole batch is tried again
        assert (leave["failed_count"], leave["status"]) == (0, "activating")
        assert await owner(app_sessionmaker, w, good) == neha
        monkeypatch.setattr(leave_service, "_hand_over", original)
        await run(app_sessionmaker)
        assert {await owner(app_sessionmaker, w, t) for t in (bad, good)} == {ravi}


async def test_a_leave_stops_the_leavers_running_timer_and_drops_a_forgotten_one(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha, h_ravi = await as_(client, w, "Neha"), await as_(client, w, "Ravi")
    t = await ticket(client, w, "Timed", "Billing", "Neha")
    ok(await client.post(f"{T}/{t}/time/timer", headers=h_neha), 201)
    ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await run(app_sessionmaker)

    assert ok(await client.get("/api/v1/me/timer", headers=h_neha)) is None
    log = ok(await client.get(f"{T}/{t}/time", headers=w["h"]))
    assert [e["note"] for e in log["entries"]] == ["Timer stopped when the leave started"]
    assert log["entries"][0]["minutes"] >= 1

    # A timer forgotten for a day is dropped without an entry (its real minutes are unknown).
    u = await ticket(client, w, "Forgotten", "Billing", "Ravi")
    ok(await client.post(f"{T}/{u}/time/timer", headers=h_ravi), 201)
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_time_timer SET started_at = clock_timestamp() - interval '1 day' "
        "WHERE member_id = :m",
        m=UUID(ravi),
    )
    ok(await plan(client, h_ravi, ravi, mode="none", start=5), 201)
    await leave_service.run_everywhere(
        app_sessionmaker, now=datetime.now(UTC) + timedelta(days=5, minutes=1)
    )
    assert ok(await client.get("/api/v1/me/timer", headers=h_ravi)) is None
    assert ok(await client.get(f"{T}/{u}/time", headers=w["h"]))["entries"] == []


async def test_old_leaves_are_pruned_with_their_moves(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    t = await ticket(client, w, "Pruned", "Billing", "Neha")
    made = ok(await plan(client, h_neha, neha, mode="agent", cover=ravi, scope="all"), 201)
    await run(app_sessionmaker)
    ok(await client.delete(path(neha, made["id"]), headers=h_neha))
    assert await owner(app_sessionmaker, w, t) == ravi

    assert await leave_service.prune_everywhere(app_sessionmaker) == 0  # too recent
    removed = await leave_service.prune_everywhere(
        app_sessionmaker, now=datetime.now(UTC) + timedelta(days=400)
    )
    assert removed >= 1
    [left] = await sql(app_sessionmaker, w["ws"], "SELECT count(*) FROM hd_agent_leave_move")
    assert left[0] == 0
    assert await owner(app_sessionmaker, w, t) == ravi  # the ticket itself is untouched


async def test_a_customer_reply_does_not_wait_for_a_hand_over_batch(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    """A batch holds the leave row while it moves tickets, and takes each ticket's lock. A
    reply holds the ticket's lock first, so if it also touched the leave row the two would
    wait on each other. It must not touch it."""
    w = await desk(client, app_sessionmaker)
    await support_team(client, w)
    neha, ravi = w["ids"]["Neha"], w["ids"]["Ravi"]
    h_neha = await as_(client, w, "Neha")
    kept = await ticket(client, w, "Waiting", "Support", "Neha")
    await set_due(app_sessionmaker, w, kept, timedelta(days=10))
    made = ok(await plan(client, h_neha, neha, mode="agent", cover=ravi), 201)  # due: stays
    await run(app_sessionmaker)

    async with workspace_session(app_sessionmaker, w["ws"]) as held:
        assert await leave_repo.lock(held, UUID(made["id"])) is not None  # what a batch holds
        await asyncio.wait_for(
            customer_replies.customer_reply(app_sessionmaker, w["ws"], UUID(kept), "Hello?"),
            timeout=20,
        )

    assert await owner(app_sessionmaker, w, kept) == ravi
    assert ok(await client.get(path(neha), headers=h_neha))[0]["moved_count"] == 1
