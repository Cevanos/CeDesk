"""Several SLA calendars through the API, with tenant RLS enabled."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import CursorResult

from cedesk.db import workspace_session
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, bearer, new_workspace, ok, sign_in

pytestmark = pytest.mark.db

SLA = "/api/v1/sla"
TICKETS = "/api/v1/tickets"
CALENDAR = {
    "name": "Night shift",
    "timezone": "UTC",
    "days": [1, 2, 3, 4, 5],
    "opens": "09:00",
    "closes": "17:00",
    "always_open": False,
}


@pytest.fixture
async def client(app_sessionmaker: Sm, tmp_path: Path) -> AsyncIterator[AsyncClient]:
    settings = Settings(sign_in_limit=100_000, storage_local_path=str(tmp_path / "files"))
    app = create_app(settings)
    app.state.sessionmaker = app_sessionmaker
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def desk(client: AsyncClient, sm: Sm) -> dict[str, Any]:
    slug = await new_workspace(sm)
    token = await sign_in(client, slug, "admin@example.com")
    await add(client, token, "neha@example.com", "agent", "Neha")
    return {
        "slug": slug,
        "admin": bearer(token),
        "agent": bearer(await sign_in(client, slug, "neha@example.com")),
        "workspace_id": UUID(token.split(".")[0]),
    }


async def sql(sm: Sm, w: dict[str, Any], query: str, **params: Any) -> list[Any]:
    async with workspace_session(sm, w["workspace_id"]) as session:
        result = await session.execute(text(query), params)
        cursor = cast("CursorResult[Any]", result)
        return list(result.mappings().all()) if cursor.returns_rows else []


async def create_calendar(client: AsyncClient, w: dict[str, Any], **changes: Any) -> dict[str, Any]:
    settings: dict[str, Any] = ok(
        await client.post(f"{SLA}/calendars", headers=w["admin"], json={**CALENDAR, **changes}),
        201,
    )
    return cast("dict[str, Any]", settings["calendars"][-1])


def policies(calendar_id: str | None) -> dict[str, Any]:
    return {
        "policies": [
            {"name": "Phone", "channels": ["phone"], "calendar_id": calendar_id},
            {"name": "Default"},
        ]
    }


async def phone_ticket(
    client: AsyncClient, w: dict[str, Any], subject: str = "Called"
) -> dict[str, Any]:
    found: dict[str, Any] = ok(
        await client.post(
            TICKETS,
            headers=w["admin"],
            json={
                "subject": subject,
                "channel": "phone",
                "priority": "urgent",
                "contact": {"email": f"{uuid4().hex}@shop.test", "name": "Ana"},
            },
        ),
        201,
    )
    return found


async def due(sm: Sm, w: dict[str, Any], ticket_id: str) -> str:
    [row] = await sql(sm, w, "SELECT sla_due_at FROM hd_ticket WHERE id = :id", id=ticket_id)
    return str(row["sla_due_at"])


async def audit_rows(sm: Sm, w: dict[str, Any]) -> list[Any]:
    return await sql(
        sm,
        w,
        "SELECT action, target, detail FROM hd_audit WHERE area = 'sla' ORDER BY seq",
    )


async def test_create_change_delete_rights_and_tenant_isolation(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    assert ok(await client.get(SLA, headers=w["admin"]))["calendars"] == []
    assert (
        await client.post(f"{SLA}/calendars", headers=w["agent"], json=CALENDAR)
    ).status_code == 403

    calendar = await create_calendar(client, w)
    assert calendar["name"] == "Night shift" and calendar["used_by_policies"] == []
    changed = ok(
        await client.put(
            f"{SLA}/calendars/{calendar['id']}",
            headers=w["admin"],
            json={**CALENDAR, "name": "London", "timezone": "Europe/London"},
        )
    )
    assert changed["calendars"][0]["name"] == "London"

    other = await desk(client, app_sessionmaker)
    assert ok(await client.get(SLA, headers=other["admin"]))["calendars"] == []
    url = f"{SLA}/calendars/{calendar['id']}"
    assert (await client.put(url, headers=other["admin"], json=CALENDAR)).status_code == 404
    assert (await client.delete(url, headers=other["admin"])).status_code == 404
    assert (await client.delete(url, headers=w["agent"])).status_code == 403
    assert (await client.delete(url, headers=w["admin"])).status_code == 200
    assert ok(await client.get(SLA, headers=w["admin"]))["calendars"] == []


async def test_names_and_ten_calendar_limit(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    await create_calendar(client, w, name="Regional")
    duplicate = await client.post(
        f"{SLA}/calendars", headers=w["admin"], json={**CALENDAR, "name": "rEgIoNaL"}
    )
    assert duplicate.status_code == 409
    for name in ("default", "DEFAULT", " Default "):
        assert (
            await client.post(
                f"{SLA}/calendars", headers=w["admin"], json={**CALENDAR, "name": name}
            )
        ).status_code == 422
    for number in range(2, 11):
        await create_calendar(client, w, name=f"Calendar {number}")
    assert (
        await client.post(
            f"{SLA}/calendars", headers=w["admin"], json={**CALENDAR, "name": "Eleventh"}
        )
    ).status_code == 409


async def test_calendar_cannot_be_deleted_while_a_policy_uses_it(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    calendar = await create_calendar(client, w)
    saved = ok(
        await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(calendar["id"]))
    )
    assert saved["calendars"][0]["used_by_policies"] == ["Phone"]
    url = f"{SLA}/calendars/{calendar['id']}"
    assert (await client.delete(url, headers=w["admin"])).status_code == 409
    ok(await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(None)))
    assert (await client.delete(url, headers=w["admin"])).status_code == 200


async def test_holidays_are_scoped_to_one_calendar(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    calendar = await create_calendar(client, w)
    day = "2026-12-25"
    extra = ok(
        await client.post(
            "/api/v1/holidays",
            headers=w["admin"],
            json={"day": day, "name": "Extra Christmas", "calendar_id": calendar["id"]},
        ),
        201,
    )
    assert extra["calendar"]["holidays"] == []
    assert [h["name"] for h in extra["calendars"][0]["holidays"]] == ["Extra Christmas"]
    both = ok(
        await client.post(
            "/api/v1/holidays", headers=w["admin"], json={"day": day, "name": "Christmas"}
        ),
        201,
    )
    assert [h["name"] for h in both["calendar"]["holidays"]] == ["Christmas"]
    assert len(both["calendars"][0]["holidays"]) == 1
    assert (
        await client.post(
            "/api/v1/holidays",
            headers=w["admin"],
            json={"day": day, "name": "Again", "calendar_id": calendar["id"]},
        )
    ).status_code == 409
    assert (
        await client.post(
            "/api/v1/holidays",
            headers=w["admin"],
            json={"day": day, "name": "Missing", "calendar_id": str(uuid4())},
        )
    ).status_code == 404


async def test_policy_calendar_moves_stored_due_and_unknown_is_rejected(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    calendar = await create_calendar(client, w, name="Always", always_open=True)
    ticket = await phone_ticket(client, w)
    await sql(
        app_sessionmaker,
        w,
        "UPDATE hd_ticket SET created_at = '2026-03-06 20:00+00' WHERE id = :id",
        id=ticket["id"],
    )
    # created_at was moved by SQL; a settings save works the stored deadline out again.
    ok(await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(None)))
    default_due = await due(app_sessionmaker, w, ticket["id"])
    ok(await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(calendar["id"])))
    named_due = await due(app_sessionmaker, w, ticket["id"])
    assert named_due != default_due
    assert named_due.startswith("2026-03-06 20:15:00")
    ok(await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(None)))
    assert await due(app_sessionmaker, w, ticket["id"]) == default_due
    assert (
        await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(str(uuid4())))
    ).status_code == 422


async def test_all_three_previews_save_nothing_and_release_the_lock(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    calendar = await create_calendar(client, w, name="Weekday")
    ticket = await phone_ticket(client, w)
    await sql(
        app_sessionmaker,
        w,
        "UPDATE hd_ticket SET created_at = '2026-12-19 10:00+00' WHERE id = :id",  # a Saturday
        id=ticket["id"],
    )
    ok(await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(calendar["id"])))
    before = ok(await client.get(SLA, headers=w["admin"]))
    before_due = await due(app_sessionmaker, w, ticket["id"])
    before_audit = len(await audit_rows(app_sessionmaker, w))

    changed_body = {**CALENDAR, "name": "Weekday", "always_open": True}
    preview = ok(
        await client.put(
            f"{SLA}/calendars/{calendar['id']}",
            headers=w["admin"],
            params={"preview": "true"},
            json=changed_body,
        )
    )
    assert preview["affected_open_tickets"] == 1
    policy_preview = ok(
        await client.put(
            f"{SLA}/policies",
            headers=w["admin"],
            params={"preview": "true"},
            json=policies(None),
        )
    )
    assert policy_preview["affected_open_tickets"] == 1
    holiday_preview_response = await client.post(
        "/api/v1/holidays",
        headers=w["admin"],
        params={"preview": "true"},
        json={"day": "2026-12-21", "name": "Preview", "calendar_id": calendar["id"]},
    )
    holiday_preview = ok(holiday_preview_response)
    assert holiday_preview["affected_open_tickets"] == 1

    after = ok(await client.get(SLA, headers=w["admin"]))
    assert after == before
    assert await due(app_sessionmaker, w, ticket["id"]) == before_due
    assert len(await audit_rows(app_sessionmaker, w)) == before_audit
    # A real mutation immediately after the previews proves the settings lock was released.
    real = ok(
        await client.put(f"{SLA}/calendars/{calendar['id']}", headers=w["admin"], json=changed_body)
    )
    assert real["calendars"][0]["always_open"] is True


async def test_settings_audit_tracks_calendar_changes_and_rename(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    calendar = await create_calendar(client, w, name="Old name")
    ok(
        await client.put(
            f"{SLA}/calendars/{calendar['id']}",
            headers=w["admin"],
            json={**CALENDAR, "name": "Old name", "opens": "08:00"},
        )
    )
    ok(
        await client.put(
            f"{SLA}/calendars/{calendar['id']}",
            headers=w["admin"],
            json={**CALENDAR, "name": "New name", "opens": "08:00"},
        )
    )
    rows = await audit_rows(app_sessionmaker, w)
    details = [row["detail"] for row in rows]
    assert any("Old name" in str(detail) and "08:00" in str(detail) for detail in details)
    before, after = details[-1]["changes"]["calendars"]
    assert set(before) == set(after) == {calendar["id"]}
    assert before[calendar["id"]]["name"] == "Old name"
    assert after[calendar["id"]]["name"] == "New name"


async def test_explanation_names_named_calendar_and_default_is_null(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    calendar = await create_calendar(client, w, name="Named")
    named = await phone_ticket(client, w, "Named ticket")
    ok(await client.put(f"{SLA}/policies", headers=w["admin"], json=policies(calendar["id"])))
    explanation = ok(
        await client.get(f"{TICKETS}/{named['id']}/sla-explanation", headers=w["admin"])
    )
    assert explanation["first_reply"]["calendar"]["name"] == "Named"
    assert explanation["resolve"]["calendar"]["name"] == "Named"

    default_ticket = ok(
        await client.post(
            TICKETS,
            headers=w["admin"],
            json={
                "subject": "Email ticket",
                "channel": "email",
                "contact": {"email": "default@shop.test", "name": "Default"},
            },
        ),
        201,
    )
    default_explanation = ok(
        await client.get(f"{TICKETS}/{default_ticket['id']}/sla-explanation", headers=w["admin"])
    )
    assert default_explanation["first_reply"]["calendar"]["name"] is None


async def test_existing_sla_settings_are_unchanged_without_extras(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    settings = ok(await client.get(SLA, headers=w["admin"]))
    assert settings["calendars"] == []
    assert [
        (t["priority"], t["first_reply_minutes"], t["resolve_minutes"]) for t in settings["targets"]
    ] == [
        ("urgent", 15, 240),
        ("high", 60, 480),
        ("medium", 240, 1440),
        ("low", 480, 4320),
    ]
    assert [p["name"] for p in settings["policies"]] == [
        "VIP customers",
        "Live chat & messaging",
        "Default",
    ]
    assert all(p["calendar_id"] is None for p in settings["policies"])
