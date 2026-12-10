"""Bring source rules into the Sandbox through the real API with RLS on.

The source is the same injected fake used by the other import DB tests. These tests are
type-checked but deliberately not run by Codex: they require the test database.
"""

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, cast
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.imports import (
    AccountInfo,
    Counts,
    Group,
    Page,
    RateLimited,
    SourceConnector,
    SourceError,
    SourceRules,
)
from cedesk.helpdesk.service.imports import framework
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, add, bearer, new_workspace, ok, sign_in

pytestmark = pytest.mark.db

I = "/api/v1/imports"  # noqa: E741
S = "/api/v1/sandbox"
REFUND = {"kind": "text_contains_any", "words": ["refund"]}
HIGH = {"kind": "set_priority", "priority": "high"}
SETTINGS = Settings(sign_in_limit=100_000)


@pytest.fixture
async def im(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        client.desk_app = app  # type: ignore[attr-defined]
        yield client


def trigger(number: int, title: str | None = None) -> dict[str, Any]:
    return {
        "id": str(number),
        "title": title or f"Imported refund {number}",
        "active": True,
        "position": number,
        "conditions": {
            "all": [
                {"field": "update_type", "value": "Create"},
                {
                    "field": "subject_includes_word",
                    "operator": "includes",
                    "value": "refund",
                },
            ],
            "any": [],
        },
        "actions": [{"field": "priority", "value": "high"}],
    }


class Fake:
    source = "zendesk"
    status_map: Mapping[str, str] = {}

    async def check(self) -> AccountInfo:
        return AccountInfo("acme.zendesk.com")

    async def discover(self) -> Counts:
        return Counts()

    async def groups(self) -> Sequence[Group]:
        return []

    async def page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        return Page([], None)


class RuleFake(Fake):
    def __init__(
        self,
        triggers: Sequence[Mapping[str, Any]] | None = None,
        *,
        error: SourceError | RateLimited | None = None,
    ) -> None:
        super().__init__()
        self.rule_triggers = list(triggers or [trigger(1)])
        self.rule_error = error

    async def rules(self) -> SourceRules:
        if self.rule_error is not None:
            raise self.rule_error
        return SourceRules(
            triggers=self.rule_triggers,
            automations=[],
            sla_policies=[],
            groups={"g1": "Billing"},
        )


async def setup(
    client: AsyncClient, sm: Sm, source: Fake | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    connector = source or RuleFake()
    app = client.desk_app  # type: ignore[attr-defined]

    async def build(name: str, settings: Mapping[str, Any], secret: str | None) -> SourceConnector:
        return connector

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    slug = await new_workspace(sm)
    token = await sign_in(client, slug, "admin@example.com")
    admin = bearer(token)
    agent_id = await add(client, token, "asha@example.com", "agent", "Asha")
    team = ok(
        await client.post(
            "/api/v1/teams",
            headers=admin,
            json={"name": "Billing", "member_ids": [agent_id]},
        ),
        201,
    )
    workspace = {
        "ws": UUID(token.split(".")[0]),
        "admin": admin,
        "asha": bearer(await sign_in(client, slug, "asha@example.com")),
        "team": team["id"],
    }
    response = await client.post(
        f"{I}/connections",
        headers=admin,
        json={
            "source": "zendesk",
            "settings": {"subdomain": "acme"},
            "credentials": {"token": "tok-secret-1234"},
        },
    )
    connection = ok(response, 201)
    assert connection["credentials_hint"] == "1234" and "tok-secret" not in response.text
    return workspace, connection


async def sql(sm: Sm, workspace_id: UUID, query: str) -> list[Mapping[str, Any]]:
    async with workspace_session(sm, workspace_id) as session:
        result = await session.execute(text(query))
        return [dict(row) for row in result.mappings().all()]


async def import_rules(
    client: AsyncClient,
    workspace: dict[str, Any],
    connection: dict[str, Any],
    *,
    preview: bool,
) -> dict[str, Any]:
    response = await client.post(
        f"{I}/connections/{connection['id']}/rules",
        headers=workspace["admin"],
        params={"preview": str(preview).lower()},
    )
    return cast(dict[str, Any], ok(response))


async def live_rules(client: AsyncClient, workspace: dict[str, Any]) -> list[dict[str, Any]]:
    return cast(
        list[dict[str, Any]],
        ok(await client.get("/api/v1/rules", headers=workspace["admin"])),
    )


async def make_live_rule(client: AsyncClient, workspace: dict[str, Any]) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        ok(
            await client.post(
                "/api/v1/rules",
                headers=workspace["admin"],
                json={
                    "name": "Live refund",
                    "enabled": True,
                    "event": "created",
                    "conditions": [REFUND],
                    "actions": [HIGH],
                },
            ),
            201,
        ),
    )


async def test_preview_writes_nothing(im: AsyncClient, app_sessionmaker: Sm) -> None:
    w, connection = await setup(im, app_sessionmaker)
    await make_live_rule(im, w)
    before = await live_rules(im, w)
    audit_before = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT count(*) AS n FROM hd_audit WHERE action IN ('rules_converted', 'drafts_added')",
    )

    report = await import_rules(im, w, connection, preview=True)

    assert report["preview"] is True
    assert report["totals"]["would_create"] == 1
    assert report["items"][0]["can_replay"] is True
    assert await live_rules(im, w) == before
    assert await sql(app_sessionmaker, w["ws"], "SELECT 1 FROM hd_sandbox") == []
    assert (
        await sql(
            app_sessionmaker,
            w["ws"],
            "SELECT count(*) AS n FROM hd_audit "
            "WHERE action IN ('rules_converted', 'drafts_added')",
        )
        == audit_before
    )


async def test_save_copies_live_and_adds_disabled_drafts(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, connection = await setup(im, app_sessionmaker)
    live = await make_live_rule(im, w)

    report = await import_rules(im, w, connection, preview=False)

    assert report["totals"]["draft_created"] == 1
    [stored] = await sql(app_sessionmaker, w["ws"], "SELECT config FROM hd_sandbox")
    rules = stored["config"]["rules"]
    assert rules[0]["id"] == live["id"]
    assert rules[1] == {
        "id": None,
        "name": "Imported refund 1",
        "enabled": False,
        "event": "created",
        "conditions": [REFUND],
        "actions": [{**HIGH, "keep_urgent": False}],
    }
    assert await live_rules(im, w) == [live]

    created = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT action FROM hd_audit WHERE area = 'sandbox' AND action = 'created'",
    )
    assert created == [{"action": "created"}]


async def test_names_avoid_existing_and_same_run_collisions(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    source = RuleFake([trigger(1, "X"), trigger(2, "X")])
    w, connection = await setup(im, app_sessionmaker, source)
    ok(await im.post(S, headers=w["admin"]), 201)
    existing = {
        "name": "X (2)",
        "enabled": False,
        "event": "created",
        "conditions": [REFUND],
        "actions": [HIGH],
    }
    ok(await im.put(f"{S}/rules", headers=w["admin"], json={"items": [existing]}))

    report = await import_rules(im, w, connection, preview=False)

    assert [item["name"] for item in report["items"]] == ["X", "X (3)"]
    assert [item["outcome"] for item in report["items"]] == [
        "draft_created",
        "draft_created",
    ]


async def test_write_with_nothing_placed_creates_nothing(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    source = RuleFake(
        [
            {
                **trigger(1),
                "conditions": {
                    "all": [
                        {
                            "field": "update_type",
                            "operator": "is_not",
                            "value": "Create",
                        }
                    ],
                    "any": [],
                },
            }
        ]
    )
    w, connection = await setup(im, app_sessionmaker, source)

    report = await import_rules(im, w, connection, preview=False)

    assert report["totals"]["cannot_convert"] == 1
    assert await sql(app_sessionmaker, w["ws"], "SELECT 1 FROM hd_sandbox") == []
    assert (
        await sql(
            app_sessionmaker,
            w["ws"],
            "SELECT action FROM hd_audit WHERE area = 'sandbox' "
            "AND action IN ('created', 'drafts_added')",
        )
        == []
    )
    assert (
        await sql(
            app_sessionmaker,
            w["ws"],
            "SELECT action FROM hd_audit WHERE area = 'imports' AND action = 'rules_converted'",
        )
        == []
    )


async def test_save_keeps_admin_edits_and_a_second_run_makes_no_duplicate(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, connection = await setup(im, app_sessionmaker)
    box = ok(await im.post(S, headers=w["admin"]), 201)
    edit = {
        "name": "Admin edit",
        "enabled": False,
        "event": "created",
        "conditions": [REFUND],
        "actions": [HIGH],
    }
    ok(await im.put(f"{S}/rules", headers=w["admin"], json={"items": [*box["rules"], edit]}))

    first = await import_rules(im, w, connection, preview=False)
    second = await import_rules(im, w, connection, preview=False)

    assert first["totals"]["draft_created"] == 1
    assert second["totals"]["already_exists"] == 1
    names = [item["name"] for item in ok(await im.get(S, headers=w["admin"]))["rules"]]
    assert names == ["Admin edit", "Imported refund 1"]


async def test_simultaneous_saves_make_one_set_of_drafts(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, connection = await setup(im, app_sessionmaker)

    reports = await asyncio.gather(
        import_rules(im, w, connection, preview=False),
        import_rules(im, w, connection, preview=False),
    )

    assert sorted(report["items"][0]["outcome"] for report in reports) == [
        "already_exists",
        "draft_created",
    ]
    rules = ok(await im.get(S, headers=w["admin"]))["rules"]
    assert [item["name"] for item in rules] == ["Imported refund 1"]


async def test_rule_limit_reports_no_room(im: AsyncClient, app_sessionmaker: Sm) -> None:
    source = RuleFake([trigger(1), trigger(2)])
    w, connection = await setup(im, app_sessionmaker, source)
    ok(await im.post(S, headers=w["admin"]), 201)
    full = [
        {
            "name": f"Admin rule {number}",
            "enabled": False,
            "event": "created",
            "conditions": [REFUND],
            "actions": [HIGH],
        }
        for number in range(99)
    ]
    ok(await im.put(f"{S}/rules", headers=w["admin"], json={"items": full}))

    report = await import_rules(im, w, connection, preview=False)

    assert [item["outcome"] for item in report["items"]] == ["draft_created", "no_room"]
    assert len(ok(await im.get(S, headers=w["admin"]))["rules"]) == 100


async def test_access_unsupported_source_and_source_error_are_clear(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, connection = await setup(im, app_sessionmaker)
    assert (
        await im.post(f"{I}/connections/{connection['id']}/rules", headers=w["asha"])
    ).status_code == 403

    w, connection = await setup(im, app_sessionmaker, Fake())
    unsupported = await im.post(f"{I}/connections/{connection['id']}/rules", headers=w["admin"])
    assert unsupported.status_code == 422
    assert unsupported.json()["error"]["message"] == "This source can't bring rules over."

    failure = SourceError("Zendesk refused to list triggers", permanent=True, status=403)
    w, connection = await setup(im, app_sessionmaker, RuleFake(error=failure))
    refused = await im.post(f"{I}/connections/{connection['id']}/rules", headers=w["admin"])
    assert refused.status_code == 422
    assert "Zendesk refused to list triggers" in refused.json()["error"]["message"]


async def test_rate_limit_is_clear_and_writes_nothing(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, connection = await setup(im, app_sessionmaker, RuleFake(error=RateLimited(retry_after=30)))

    response = await im.post(
        f"{I}/connections/{connection['id']}/rules", headers=w["admin"], params={"preview": "false"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["message"] == (
        "Zendesk is rate limiting this request. Try again in 30 seconds."
    )
    assert await sql(app_sessionmaker, w["ws"], "SELECT 1 FROM hd_sandbox") == []
    assert (
        await sql(
            app_sessionmaker,
            w["ws"],
            "SELECT action FROM hd_audit WHERE area = 'imports' AND action = 'rules_converted'",
        )
        == []
    )


async def test_save_audit_contains_counts_only(im: AsyncClient, app_sessionmaker: Sm) -> None:
    w, connection = await setup(im, app_sessionmaker)
    await import_rules(im, w, connection, preview=False)

    entries = ok(await im.get("/api/v1/audit", headers=w["admin"], params={"area": "imports"}))[
        "entries"
    ]
    entry = next(item for item in entries if item["action"] == "rules_converted")
    assert entry["detail"]
    assert all(isinstance(value, int) for value in entry["detail"].values())
    assert "Imported refund" not in str(entry)


async def test_created_draft_can_be_replayed_then_deployed_disabled(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, connection = await setup(im, app_sessionmaker)
    await import_rules(im, w, connection, preview=False)
    box = ok(await im.get(S, headers=w["admin"]))
    draft = box["rules"][0]

    enabled = {**draft, "enabled": True}
    ok(await im.put(f"{S}/rules", headers=w["admin"], json={"items": [enabled]}))
    replay = ok(await im.post(f"{S}/replay", headers=w["admin"], json={"ticket_limit": 10}), 202)
    assert replay["event"] == "created" and replay["kind"] == "sandbox"
    assert await live_rules(im, w) == []
    ok(await im.post(f"/api/v1/replays/{replay['id']}/cancel", headers=w["admin"]))

    ok(
        await im.put(
            f"{S}/rules", headers=w["admin"], json={"items": [{**draft, "enabled": False}]}
        )
    )
    deployed = ok(await im.post(f"{S}/deploy", headers=w["admin"]))
    assert deployed["rules"]["added"] == ["Imported refund 1"]
    [live] = await live_rules(im, w)
    assert live["name"] == "Imported refund 1" and live["enabled"] is False
