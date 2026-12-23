"""Own AI key for AI Triage (own-key plan, Phase 1) end to end, with RLS on: save, view,
change, test and remove the key; Admin only; never shown or logged; per workspace. The
provider is faked (`FakeProvider`, also used by the Phase 2 tests): no real keys and no
network."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cedesk.ai_providers import ProviderClient
from cedesk.cevanos_client import make_cevanos
from cedesk.crypto import Sealer
from cedesk.helpdesk.service.ai_provider import OwnKeys
from cedesk.main import create_app
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import sql

# The fixtures from test_ai are taken as test arguments, which ruff reads as redefinitions.
# ruff: noqa: F811

pytestmark = pytest.mark.db

P = "/api/v1/ai/triage/provider"
KEY = "sk-test-0123456789abcdefghijWXYZ"
KEY2 = "sk-test-zyxwvutsrqponmlkji9876"
AWS = {"access_key_id": "AKIAABCDEFGHIJKL1234", "secret_access_key": "S" * 40}


class FakeProvider:
    """A fake OpenAI: "Test connection" (GET) answers `status`; a triage call (POST) answers
    `status` and, on 200, `answer` as the model's JSON text. Records every request."""

    def __init__(self) -> None:
        self.status = 200
        self.answer: dict[str, Any] | str = {}
        self.usage = {"prompt_tokens": 1200, "completion_tokens": 300}
        self.seen: list[httpx.Request] = []

    def client(self) -> ProviderClient:
        def handle(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            if self.status == 0:
                raise httpx.ConnectError("down", request=request)
            if request.method == "GET" or self.status != 200:
                return httpx.Response(self.status, json={})
            text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                "usage": self.usage,
            })  # fmt: skip

        return ProviderClient(http=httpx.AsyncClient(transport=httpx.MockTransport(handle)))

    def calls(self) -> list[httpx.Request]:
        return [r for r in self.seen if r.method == "POST"]


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
async def app(app_sessionmaker: Sm, world: FakeAi, provider: FakeProvider) -> FastAPI:
    settings = Settings(sign_in_limit=100_000)
    made = create_app(settings)
    made.state.sessionmaker = app_sessionmaker
    made.state.cevanos = make_cevanos(settings, connect=world.connect)
    made.state.own_keys = OwnKeys(Sealer(settings.secret_key.get_secret_value()),
                                  provider.client())  # fmt: skip
    return made


@pytest.fixture
async def cv(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


def openai(**extra: Any) -> dict[str, Any]:
    return {"provider": "openai", "model": "gpt-5.4-mini", "api_key": KEY, **extra}


async def audit(sm: Sm, w: dict[str, Any]) -> list[Any]:
    query = "SELECT action, detail FROM hd_audit WHERE action LIKE 'ai_provider%' ORDER BY seq"
    return await sql(sm, w["ws"], query)


async def test_nothing_saved_says_so_and_uses_cevanos_when_connected(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    got = ok(await cv.get(P, headers=w["admin"]))
    assert got["configured"] is False and got["in_use"] == "none"
    assert got["daily_limit"] == 500 and got["key_hint"] is None
    w2 = await desk(cv, app_sessionmaker, world)  # Cevanos connected
    got = ok(await cv.get(P, headers=w2["admin"]))
    assert got["cevanos_connected"] is True and got["in_use"] == "cevanos"


async def test_the_models_list_has_all_four_providers(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    items = ok(await cv.get(f"{P}/models", headers=w["admin"]))["items"]
    assert {i["provider"] for i in items} == {"bedrock", "openai", "google", "anthropic"}
    assert {"provider": "openai", "provider_name": "OpenAI", "id": "gpt-5.4-mini",
            "name": "GPT-5.4 Mini"} in items  # fmt: skip


async def test_save_shows_only_the_last_4_and_the_key_is_sealed(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    saved = ok(await cv.put(P, headers=w["admin"], json=openai(daily_limit=50)))
    assert saved["configured"] and saved["readable"] and saved["in_use"] == "own_key"
    assert saved["provider"] == "openai" and saved["model_name"] == "GPT-5.4 Mini"
    assert saved["key_hint"] == "WXYZ" and saved["daily_limit"] == 50
    assert saved["updated_by_name"] and saved["test_ok"] is None
    assert KEY not in str(saved) and KEY not in str(ok(await cv.get(P, headers=w["admin"])))
    [row] = await sql(sm, w["ws"], "SELECT credentials_sealed, key_hint FROM hd_ai_provider")
    assert KEY.encode() not in bytes(row["credentials_sealed"])
    [log] = await audit(sm, w)
    assert log["action"] == "ai_provider_added" and KEY not in str(log["detail"])


async def test_a_change_without_the_key_keeps_it_and_the_test_result(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
    provider: FakeProvider,
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    assert ok(await cv.post(f"{P}/test", headers=w["admin"]))["ok"] is True
    body = {"provider": "openai", "model": "gpt-5.4-mini", "daily_limit": 20}
    kept = ok(await cv.put(P, headers=w["admin"], json=body))
    assert kept["key_hint"] == "WXYZ" and kept["daily_limit"] == 20 and kept["test_ok"] is True
    # A new model needs a new test; the key stays.
    moved = ok(await cv.put(P, headers=w["admin"], json={**body, "model": "gpt-5.4"}))
    assert moved["key_hint"] == "WXYZ" and moved["test_ok"] is None
    ok(await cv.post(f"{P}/test", headers=w["admin"]))
    # A new key needs a new test too.
    rekeyed = ok(await cv.put(P, headers=w["admin"], json=openai(model="gpt-5.4", api_key=KEY2)))
    assert rekeyed["key_hint"] == "9876" and rekeyed["test_ok"] is None
    logs = await audit(sm, w)
    assert [x["action"] for x in logs] == ["ai_provider_added"] + ["ai_provider_changed"] * 3
    assert logs[-1]["detail"]["changes"]["credentials"] == ["(hidden)", "(hidden)"]
    assert KEY2 not in str(logs)


async def test_the_first_save_and_a_new_provider_need_a_key(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    error(await cv.put(P, headers=w["admin"], json={"provider": "openai",
                                                    "model": "gpt-5.4"}), 422)  # fmt: skip
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    error(await cv.put(P, headers=w["admin"], json={"provider": "anthropic",
                                                    "model": "claude-haiku-5-5"}), 422)  # fmt: skip


@pytest.mark.parametrize(
    "body",
    [
        openai(model="gpt-4o"),  # not in the list
        openai(model="claude-haiku-5-5"),  # another provider's model
        openai(region="us-east-1"),  # only Bedrock takes a region
        openai(api_key="short"),
        openai(daily_limit=0),
        {"provider": "bedrock", "model": "amazon.nova-pro-v1:0", **AWS},  # no region
        {"provider": "bedrock", "model": "us.amazon.nova-2-lite-v1:0", "region": "eu-west-1",
         **AWS},  # a US-only model from an EU region
        {"provider": "mistral", "model": "x", "api_key": KEY},
    ],
)  # fmt: skip
async def test_bad_settings_are_refused(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
    body: dict[str, Any],
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    error(await cv.put(P, headers=w["admin"], json=body), 422)
    assert ok(await cv.get(P, headers=w["admin"]))["configured"] is False


async def test_bedrock_saves_region_and_shows_the_access_key_ids_last_4(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    saved = ok(await cv.put(P, headers=w["admin"], json={
        "provider": "bedrock", "model": "us.amazon.nova-2-lite-v1:0", "region": "us-east-1",
        **AWS}))  # fmt: skip
    assert saved["region"] == "us-east-1" and saved["key_hint"] == "1234"
    assert AWS["secret_access_key"] not in str(saved)


async def test_test_connection_keeps_the_result_and_sends_no_ticket_text(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
    provider: FakeProvider,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    error(await cv.post(f"{P}/test", headers=w["admin"]), 404)  # nothing saved yet
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    result = ok(await cv.post(f"{P}/test", headers=w["admin"]))
    assert result["ok"] is True and result["tested_at"]
    [request] = provider.seen
    assert request.method == "GET" and request.url.path == "/v1/models/gpt-5.4-mini"
    assert request.content == b""
    provider.status = 401
    result = ok(await cv.post(f"{P}/test", headers=w["admin"]))
    assert result["ok"] is False and "refused the key" in result["message"]
    got = ok(await cv.get(P, headers=w["admin"]))
    assert got["test_ok"] is False and got["test_message"] == result["message"]


async def test_a_provider_that_cant_be_reached_is_503_and_the_last_result_stays(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
    provider: FakeProvider,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    ok(await cv.post(f"{P}/test", headers=w["admin"]))
    provider.status = 0
    error(await cv.post(f"{P}/test", headers=w["admin"]), 503)
    assert ok(await cv.get(P, headers=w["admin"]))["test_ok"] is True


async def test_remove_forgets_the_key_and_is_audited(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    assert (await cv.delete(P, headers=w["admin"])).status_code == 204
    assert ok(await cv.get(P, headers=w["admin"]))["configured"] is False
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_ai_provider") == []
    error(await cv.delete(P, headers=w["admin"]), 404)
    assert [x["action"] for x in await audit(sm, w)][-1] == "ai_provider_removed"


async def test_only_an_admin_with_manage_ai_may_see_or_change_it(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    ok(await cv.put(P, headers=w["admin"], json=openai()))
    for who in ("asha", "lee"):
        error(await cv.get(P, headers=w[who]), 403)
        error(await cv.get(f"{P}/models", headers=w[who]), 403)
        error(await cv.put(P, headers=w[who], json=openai()), 403)
        error(await cv.post(f"{P}/test", headers=w[who]), 403)
        error(await cv.delete(P, headers=w[who]), 403)


async def test_each_workspace_sees_only_its_own_key(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    sm = app_sessionmaker
    a = await desk(cv, sm, world, connect=False)
    b = await desk(cv, sm, world, connect=False)
    ok(await cv.put(P, headers=a["admin"], json=openai()))
    assert ok(await cv.get(P, headers=b["admin"]))["configured"] is False
    assert await sql(sm, b["ws"], "SELECT 1 FROM hd_ai_provider") == []
    error(await cv.delete(P, headers=b["admin"]), 404)
    assert ok(await cv.get(P, headers=a["admin"]))["configured"] is True


async def test_a_key_moved_to_another_workspace_cant_be_opened(
    cv: AsyncClient,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    sm = app_sessionmaker
    a = await desk(cv, sm, world, connect=False)
    b = await desk(cv, sm, world, connect=False)
    ok(await cv.put(P, headers=a["admin"], json=openai()))
    ok(await cv.put(P, headers=b["admin"], json=openai(api_key=KEY2)))
    [row] = await sql(sm, a["ws"], "SELECT credentials_sealed FROM hd_ai_provider")
    # a's sealed key copied onto b's row (as a database copy or a bad restore would)
    await sql(sm, b["ws"], "UPDATE hd_ai_provider SET credentials_sealed = :c",
              c=row["credentials_sealed"])  # fmt: skip
    got = ok(await cv.get(P, headers=b["admin"]))
    assert got["readable"] is False and got["in_use"] == "none"
    error(await cv.post(f"{P}/test", headers=b["admin"]), 409)


async def test_a_server_without_own_keys_answers_404(
    cv: AsyncClient,
    app: FastAPI,
    app_sessionmaker: Sm,
    world: FakeAi,
) -> None:
    w = await desk(cv, app_sessionmaker, world, connect=False)
    app.state.own_keys = None  # CEDESK_AI_OWN_KEY=false
    for call in (cv.get(P, headers=w["admin"]), cv.get(f"{P}/models", headers=w["admin"]),
                 cv.put(P, headers=w["admin"], json=openai()),
                 cv.post(f"{P}/test", headers=w["admin"]),
                 cv.delete(P, headers=w["admin"])):  # fmt: skip
        error(await call, 404)
