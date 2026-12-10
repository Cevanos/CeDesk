"""AI import mapping (AI-native plan PR 11, Feature 8): the hand-made tag and field maps,
and the AI's suggestions, against a fake help desk and the fake Cevanos, with RLS on."""

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.helpdesk.domain.imports import Group
from cedesk.helpdesk.service.imports import framework
from cedesk.main import create_app
from tests.db.helpers import Sm, ok
from tests.db.test_ai import SECRET, C, FakeAi, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import SETTINGS, Fake, desk, end_runs, sql, work

pytestmark = pytest.mark.db

I = "/api/v1/imports"  # noqa: E741
CONNECT = {
    "zendesk": {"settings": {"subdomain": "acme"}, "credentials": {"token": "tok-1234"}},
    "freshdesk": {"settings": {"domain": "acme"}, "credentials": {"api_key": "key-1234"}},
}


@pytest.fixture
async def im(app_sessionmaker: Sm, world: FakeAi) -> AsyncIterator[AsyncClient]:  # noqa: F811
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    app.state.cevanos = make_cevanos(SETTINGS, connect=world.connect)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.desk_app = app  # type: ignore[attr-defined]
        yield c


def source(name: str) -> Fake:
    src = Fake()
    src.source = name
    src.group_list = [Group("g1", "Billing"), Group("g2", "Returns desk")]
    src.tickets = [
        Fake.ticket(1, tags=["VIP Customer", "spam"], group_id="g2",
                    fields={"Order Number": "1042", "Gift": "true", "Old": "x"}),
        Fake.ticket(2, tags=["vip customer"], fields={"Order Number": "77"}),
    ]  # fmt: skip
    return src


async def connected(
    c: AsyncClient, sm: Sm, fake: FakeAi, name: str, *, cevanos: bool = True
) -> tuple[dict[str, Any], dict[str, Any], Fake]:
    src = source(name)
    app = c.desk_app  # type: ignore[attr-defined]

    async def build(_: str, settings: Mapping[str, Any], secret: str | None) -> Fake:
        return src

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    w = await desk(c, sm)
    if cevanos:
        ok(await c.put(C, headers=w["admin"], json={"api_key": fake.key, "webhook_secret": SECRET}))
    conn = ok(await c.post(f"{I}/connections", headers=w["admin"],
                           json={"source": name, **CONNECT[name]}), 201)  # fmt: skip
    return w, conn, src


def answer_for(w: dict[str, Any]) -> dict[str, Any]:
    return {"data": {
        "groups": [
            {"source_id": "g1", "team_id": w["team"], "confidence": 0.95, "reason": "Same name"},
            {"source_id": "g2", "team_id": None, "confidence": 0.4},
            {"source_id": "g9", "team_id": w["team"], "confidence": 0.9},  # not offered
        ],
        "tags": [
            {"source": "vip-customer", "cedesk": "vip", "confidence": 0.9},
            {"source": "spam", "cedesk": None, "confidence": 0.8},
            {"source": "late", "cedesk": "Not A Tag", "confidence": 0.9},  # bad: left out
        ],
        "fields": [
            {"source": "order_number", "cedesk": "order_id", "confidence": 0.85},
            {"source": "gift", "cedesk": "more_tags", "confidence": 0.9},  # CeDesk's own
        ],
    }}  # fmt: skip


@pytest.mark.parametrize("name", ["zendesk", "freshdesk"])
async def test_the_ai_suggests_a_mapping_and_nothing_changes_unless_sent(
    im: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
    name: str,
) -> None:
    sm = app_sessionmaker
    w, conn, _ = await connected(im, sm, world, name)
    path = f"{I}/connections/{conn['id']}"
    first = ok(await im.get(f"{path}/discover", headers=w["admin"]))
    assert first["ai"] == {"state": "available", "reason": None, "suggestions": None}
    world.answers["import_map"] = answer_for(w)
    found = ok(await im.post(f"{path}/ai-suggest", headers=w["admin"]))
    assert [(g["source_id"], g["check"]) for g in found["groups"]] == [("g1", False), ("g2", True)]
    assert [(t["source"], t["cedesk"]) for t in found["tags"]] == [
        ("vip-customer", "vip"), ("spam", None)]  # fmt: skip
    assert [f["source"] for f in found["fields"]] == ["order_number"]
    sent = next(b for a, b in world.sent if a == "import_map")
    assert sent["tags"] == ["vip-customer", "spam"]  # most used first
    assert {"key": "gift", "type": "boolean"} in sent["fields"]
    assert {"key": "order_number", "type": "number"} in sent["fields"]
    wire = json.dumps(sent)
    for content in ("Hello 1", "Subject 1", "user1@example.org", "1042"):
        assert content not in wire  # names and types only (rule 1)
    again = ok(await im.get(f"{path}/discover", headers=w["admin"]))
    assert again["ai"]["suggestions"]["groups"][0]["team_id"] == w["team"]
    # Nothing is applied until the Admin sends a mapping (rule 3): an import without one
    # keeps the source's tags and fields as they are.
    ok(await im.post(f"{path}/run", headers=w["admin"], json={}), 202)
    await work(im, sm)
    rows = await sql(sm, w["ws"], "SELECT tags, fields, team_id FROM hd_ticket "
                     "WHERE source = :s ORDER BY number", s=name)  # fmt: skip
    assert "vip-customer" in rows[0]["tags"] and rows[0]["team_id"] is None
    assert rows[0]["fields"]["order_number"] == "1042"
    await end_runs(sm, w["ws"])


async def test_the_same_options_import_the_same_with_or_without_cevanos(
    im: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    results = []
    for with_cevanos in (True, False):
        w, conn, _ = await connected(im, sm, world, "zendesk", cevanos=with_cevanos)
        options = {"team_map": {"g2": w["team"]},
                   "tag_map": {"VIP Customer": "vip", "spam": None},
                   "field_map": {"Order Number": "order_id", "Old": None}}  # fmt: skip
        if not with_cevanos:  # checked before the run: a finished run closes the connection
            shown = ok(await im.get(f"{I}/connections/{conn['id']}/discover", headers=w["admin"]))
            assert shown["ai"]["state"] == "locked"  # the rest of discover still works
            assert [g["name"] for g in shown["groups"]] == ["Billing", "Returns desk"]
            locked = error(await im.post(f"{I}/connections/{conn['id']}/ai-suggest",
                                         headers=w["admin"]), 409)  # fmt: skip
            assert locked["code"] == "cevanos_not_connected"
            for bad in ({"tag_map": {"a": "Not A Tag"}}, {"field_map": {"a": "more_tags"}}):
                assert (
                    await im.post(
                        f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"], json=bad
                    )
                ).status_code == 422
            assert (
                await im.post(f"{I}/connections/{conn['id']}/ai-suggest", headers=w["asha"])
            ).status_code == 403  # Admins only
        dry = ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"],
                               json=options))  # fmt: skip
        assert dry["will_create"]["tickets"] == 2
        ok(await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                         json=options), 202)  # fmt: skip
        await work(im, sm)
        rows = await sql(sm, w["ws"], "SELECT tags, fields, team_id = :t AS mapped FROM hd_ticket "
                         "WHERE source = 'zendesk' ORDER BY number", t=w["team"])  # fmt: skip
        results.append([(r["tags"], dict(r["fields"]), r["mapped"]) for r in rows])
        await end_runs(sm, w["ws"])
    assert results[0] == results[1]
    tags, fields, mapped = results[0][0]
    assert tags == ["imported-zendesk", "vip"] and mapped is True
    assert fields.get("order_id") == "1042" and "order_number" not in fields
    assert "old" not in fields and fields.get("gift") == "true"
