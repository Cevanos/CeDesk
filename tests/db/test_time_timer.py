"""The ticket time timer through the real API, with tenant RLS enabled."""

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service import ticket_tools as time_service
from cedesk.helpdesk.service.errors import Forbidden
from tests.db.helpers import Sm, bearer, ok
from tests.db.inbox_helpers import T, as_, desk, sql, ticket

pytestmark = pytest.mark.db


def timer(ticket_id: str) -> str:
    return f"{T}/{ticket_id}/time/timer"


async def start(client: AsyncClient, ticket_id: str, headers: dict[str, str]) -> dict[str, Any]:
    return ok(await client.post(timer(ticket_id), headers=headers), 201)  # type: ignore[no-any-return]


async def age_timer(sm: Sm, w: dict[str, Any], seconds: int, member: str = "Neha") -> None:
    await sql(
        sm,
        w["ws"],
        "UPDATE hd_time_timer SET started_at = clock_timestamp() - "
        "make_interval(secs => :seconds) WHERE member_id = :member",
        seconds=seconds,
        member=w["ids"][member],
    )


async def test_start_is_visible_and_restarting_the_same_ticket_is_idempotent(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Timer", "Billing", "Neha")
    neha = await as_(client, w, "Neha")

    first = await start(client, t, neha)
    assert first["stopped"] is None
    assert first["running"]["ticket_id"] == t
    assert ok(await client.get("/api/v1/me/timer", headers=neha))["ticket_id"] == t
    assert ok(await client.get(f"{T}/{t}/time", headers=neha))["running"]["ticket_id"] == t

    again = await start(client, t, neha)
    assert again["stopped"] is None
    assert again["running"]["started_at"] == first["running"]["started_at"]
    rows = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT count(*) FROM hd_time_timer WHERE member_id = :member",
        member=w["ids"]["Neha"],
    )
    assert rows[0][0] == 1


async def test_starting_another_ticket_logs_and_replaces_the_old_timer(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await ticket(client, w, "Old", "Billing", "Neha")
    new = await ticket(client, w, "New", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    first = await start(client, old, neha)
    await age_timer(app_sessionmaker, w, 50)

    switched = await start(client, new, neha)
    assert switched["running"]["ticket_id"] == new
    assert switched["stopped"]["ticket_id"] == old
    assert switched["stopped"]["ticket_label"] == first["running"]["ticket_label"]
    assert switched["stopped"]["minutes"] >= 1
    rows = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT ticket_id FROM hd_time_timer WHERE member_id = :member",
        member=w["ids"]["Neha"],
    )
    assert len(rows) == 1 and str(rows[0][0]) == new


async def test_elapsed_time_rounds_up_to_whole_minutes(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Rounding", "Billing", "Neha")
    neha = await as_(client, w, "Neha")

    for seconds, minutes in ((30, 1), (70, 2)):
        await start(client, t, neha)
        await age_timer(app_sessionmaker, w, seconds)
        stopped = ok(await client.post(f"{timer(t)}/stop", headers=neha, json={}), 201)
        assert stopped["minutes"] == minutes


async def test_stop_can_override_minutes_note_and_billable(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Override", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    await start(client, t, neha)

    entry = ok(
        await client.post(
            f"{timer(t)}/stop",
            headers=neha,
            json={"minutes": 37, "note": "Customer call", "billable": True},
        ),
        201,
    )
    assert (entry["minutes"], entry["note"], entry["billable"]) == (
        37,
        "Customer call",
        True,
    )
    assert ok(await client.get("/api/v1/me/timer", headers=neha)) is None


async def test_stop_requires_a_timer_on_that_ticket(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    running = await ticket(client, w, "Running", "Billing", "Neha")
    other = await ticket(client, w, "Other", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    await start(client, running, neha)

    assert (await client.post(f"{timer(other)}/stop", headers=neha, json={})).status_code == 409
    ok(await client.post(f"{timer(running)}/stop", headers=neha, json={}), 201)
    assert (await client.post(f"{timer(running)}/stop", headers=neha, json={})).status_code == 409


async def test_stale_timer_needs_explicit_minutes_before_it_can_be_replaced(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await ticket(client, w, "Forgotten", "Billing", "Neha")
    new = await ticket(client, w, "Next", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    await start(client, old, neha)
    await age_timer(app_sessionmaker, w, 5 * 24 * 60 * 60)

    stale = await client.post(f"{timer(old)}/stop", headers=neha, json={})
    assert stale.status_code == 409
    error = stale.json()["error"]
    assert error["code"] == "TimerStale"
    assert error["details"][0]["ticket_id"] == old
    elapsed_minutes = int(error["details"][0]["elapsed_minutes"])
    assert elapsed_minutes == 1440
    assert "120 hours" in error["message"]

    replaced = await client.post(timer(new), headers=neha)
    assert replaced.status_code == 409
    assert replaced.json()["error"]["code"] == "TimerStale"
    assert ok(await client.get(f"{T}/{old}/time", headers=neha))["entries"] == []
    assert ok(await client.get("/api/v1/me/timer", headers=neha))["ticket_id"] == old

    stopped = ok(
        await client.post(f"{timer(old)}/stop", headers=neha, json={"minutes": elapsed_minutes}),
        201,
    )
    assert stopped["minutes"] == elapsed_minutes
    assert (await start(client, new, neha))["running"]["ticket_id"] == new


async def test_light_agents_and_api_keys_cannot_use_a_persons_timer(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "PeopleOnly", "Billing", "Neha")
    admin, meena = w["h"], await as_(client, w, "Meena")
    await start(client, t, admin)
    made = ok(
        await client.post(
            "/api/v1/api-keys",
            headers=admin,
            json={"name": "Timer test", "access": "read_write"},
        ),
        201,
    )
    key = bearer(made["key"])

    for headers in (meena, key):
        assert (await client.post(timer(t), headers=headers)).status_code == 403
        assert (await client.post(f"{timer(t)}/stop", headers=headers, json={})).status_code == 403
    assert ok(await client.get("/api/v1/me/timer", headers=meena)) is None
    # A key cannot reach /me at all (the key policy answers before the timer code runs).
    assert (await client.get("/api/v1/me/timer", headers=key)).status_code == 403
    assert ok(await client.get(f"{T}/{t}/time", headers=key))["running"] is None


async def test_time_entries_can_be_patched_by_the_owner_or_an_admin(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "EditTime", "Billing", "Neha")
    neha, ravi = await as_(client, w, "Neha"), await as_(client, w, "Ravi")
    meena = await as_(client, w, "Meena")
    entry = ok(
        await client.post(
            f"{T}/{t}/time",
            headers=neha,
            json={"minutes": 10, "note": "Draft", "billable": False},
        ),
        201,
    )
    path = f"/api/v1/time/{entry['id']}"

    changed = ok(
        await client.patch(
            path,
            headers=neha,
            json={"minutes": 25, "note": "Final", "billable": True},
        )
    )
    assert (changed["minutes"], changed["note"], changed["billable"]) == (25, "Final", True)
    cleared = ok(await client.patch(path, headers=neha, json={"note": None}))
    assert (cleared["minutes"], cleared["note"], cleared["billable"]) == (25, None, True)

    assert (await client.patch(path, headers=ravi, json={"minutes": 30})).status_code == 403
    assert (await client.patch(path, headers=meena, json={"minutes": 30})).status_code == 403

    scoped_role = ok(
        await client.post(
            "/api/v1/roles",
            headers=w["h"],
            json={
                "name": "Shipping only",
                "reply": True,
                "scope": "team_only",
                "team_id": w["teams"]["Shipping"],
            },
        ),
        201,
    )
    ok(
        await client.patch(
            f"/api/v1/members/{w['ids']['Ravi']}",
            headers=w["h"],
            json={"role": "custom", "role_id": scoped_role["id"]},
        )
    )
    ravi = await as_(client, w, "Ravi")
    assert (await client.patch(path, headers=ravi, json={"minutes": 30})).status_code == 404
    assert ok(await client.patch(path, headers=w["h"], json={"minutes": 30}))["minutes"] == 30
    for invalid in (0, 1441):
        assert (
            await client.patch(path, headers=neha, json={"minutes": invalid})
        ).status_code == 422
    assert (
        await client.patch(f"/api/v1/time/{uuid4()}", headers=neha, json={"minutes": 1})
    ).status_code == 404


async def test_other_workspace_timer_entry_and_ticket_are_not_found(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    ours, theirs = await desk(client, app_sessionmaker), await desk(client, app_sessionmaker)
    their_ticket = await ticket(client, theirs, "Private", "Billing", "Neha")
    their_neha = await as_(client, theirs, "Neha")
    await start(client, their_ticket, their_neha)
    their_entry = ok(
        await client.post(f"{T}/{their_ticket}/time", headers=their_neha, json={"minutes": 5}),
        201,
    )

    assert (await client.get(f"{T}/{their_ticket}/time", headers=ours["h"])).status_code == 404
    assert (await client.post(timer(their_ticket), headers=ours["h"])).status_code == 404
    assert (
        await client.post(f"{timer(their_ticket)}/stop", headers=ours["h"], json={})
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/v1/time/{their_entry['id']}", headers=ours["h"], json={"minutes": 1}
        )
    ).status_code == 404


async def test_concurrent_starts_leave_one_timer_and_log_the_replaced_one(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    a = await ticket(client, w, "RaceA", "Billing", "Neha")
    b = await ticket(client, w, "RaceB", "Billing", "Neha")
    neha = await as_(client, w, "Neha")

    responses = await asyncio.gather(
        client.post(timer(a), headers=neha),
        client.post(timer(b), headers=neha),
    )
    assert [r.status_code for r in responses] == [201, 201]
    bodies = [r.json() for r in responses]
    first = [body for body in bodies if body["stopped"] is None]
    second = [body for body in bodies if body["stopped"] is not None]
    assert len(first) == len(second) == 1
    assert second[0]["stopped"]["ticket_id"] == first[0]["running"]["ticket_id"]
    rows = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT ticket_id, 'timer' AS kind FROM hd_time_timer WHERE member_id = :member "
        "UNION ALL SELECT ticket_id, 'entry' AS kind FROM hd_time_log WHERE member_id = :member",
        member=w["ids"]["Neha"],
    )
    assert len(rows) == 2
    saved = {kind: str(ticket_id) for ticket_id, kind in rows}
    assert saved == {
        "timer": second[0]["running"]["ticket_id"],
        "entry": first[0]["running"]["ticket_id"],
    }


async def test_deleting_a_ticket_cascades_to_its_timer(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Disposable", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    await start(client, t, neha)

    # Remove API-created side effects first so this isolates the timer FK cascade instead
    # of depending on every unrelated ticket relation's delete behavior.
    await sql(
        app_sessionmaker, w["ws"], "DELETE FROM hd_outbox WHERE ticket_id = :ticket", ticket=t
    )
    await sql(
        app_sessionmaker, w["ws"], "DELETE FROM hd_message WHERE ticket_id = :ticket", ticket=t
    )
    await sql(app_sessionmaker, w["ws"], "DELETE FROM hd_ticket WHERE id = :ticket", ticket=t)
    rows = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT count(*) FROM hd_time_timer WHERE member_id = :member",
        member=w["ids"]["Neha"],
    )
    assert rows[0][0] == 0


async def test_manual_time_log_totals_and_billable_total_are_unchanged(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "ManualTime", "Billing", "Neha")
    neha, ravi = await as_(client, w, "Neha"), await as_(client, w, "Ravi")
    first = ok(
        await client.post(
            f"{T}/{t}/time",
            headers=neha,
            json={"minutes": 30, "note": "Call", "billable": True},
        ),
        201,
    )
    second = ok(await client.post(f"{T}/{t}/time", headers=ravi, json={"minutes": 15}), 201)

    log = ok(await client.get(f"{T}/{t}/time", headers=neha))
    assert (log["total_minutes"], log["billable_minutes"], log["running"]) == (45, 30, None)
    assert {entry["ticket_id"] for entry in log["entries"]} == {t}
    assert {entry["id"] for entry in log["entries"]} == {first["id"], second["id"]}


async def test_no_timer_on_a_merged_ticket(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    source = await ticket(client, w, "MergedA", "Billing", "Neha")
    target = await ticket(client, w, "MergedB", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    ok(await client.post(f"{T}/{source}/merge", headers=w["h"], json={"into": target}))

    assert (await client.post(timer(source), headers=neha)).status_code == 409
    await start(client, target, neha)  # the ticket it went into is fine


async def test_your_own_timer_can_be_stopped_even_without_edit_access_to_the_ticket(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Moved", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    other = await ticket(client, w, "Other", "Billing", "Neha")
    await start(client, t, neha)

    async def refuse(*args: Any, **kwargs: Any) -> None:  # the ticket moved to another team
        raise Forbidden("You can't edit this ticket.")

    monkeypatch.setattr(time_service.scope, "check", refuse)

    stopped = ok(await client.post(f"{timer(t)}/stop", headers=neha, json={}), 201)
    assert stopped["minutes"] >= 1  # no access check on your own timer
    # Not your timer: the access check still answers, so the ticket stays hidden.
    assert (await client.post(f"{timer(other)}/stop", headers=neha, json={})).status_code == 403
