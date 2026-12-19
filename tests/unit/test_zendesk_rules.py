"""Zendesk rule reads over a mock HTTP transport (no network)."""

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from cedesk.helpdesk.domain.imports import RateLimited, RuleSource, SourceConnector, SourceError
from cedesk.helpdesk.service.imports import freshdesk, zendesk

SECRET = "SECRET-TOKEN-123"


async def no_guard(host: str) -> None:
    return None


class Desk:
    """A small fake Zendesk that records each request and supports overrides."""

    def __init__(
        self, override: Callable[[httpx.Request], httpx.Response | None] | None = None
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.override = override

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.override and (response := self.override(request)) is not None:
            return response
        path = request.url.path
        after = request.url.params.get("page[after]")
        if path == "/api/v2/triggers.json":
            return page("triggers", after, "t", {"id": 1}, {"id": 2})
        if path == "/api/v2/automations.json":
            return page("automations", after, "a", {"id": 3}, {"id": 4})
        if path == "/api/v2/slas/policies.json":
            return httpx.Response(200, json={"sla_policies": [{"id": 5, "title": "SLA"}]})
        if path == "/api/v2/groups.json":
            return httpx.Response(
                200,
                json={
                    "groups": [{"id": 71, "name": "Billing"}],
                    "meta": {"has_more": False},
                },
            )
        return httpx.Response(500, json={"error": f"unrouted {path}"})


def page(
    key: str,
    after: str | None,
    cursor: str,
    first: dict[str, Any],
    second: dict[str, Any],
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            key: [second if after else first],
            "meta": {
                "has_more": after is None,
                "after_cursor": cursor if after is None else None,
            },
        },
    )


@pytest.fixture(autouse=True)
def _no_cached_tokens() -> None:
    zendesk._TOKENS.clear()


def connector(desk: Desk | None = None) -> SourceConnector:
    return zendesk.make(
        {"subdomain": "acme"},
        {"email": "sam@acme.test", "token": SECRET},
        transport=httpx.MockTransport(desk or Desk()),
        guard=no_guard,
    )


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_rules_read_cursor_pages_slas_and_groups() -> None:
    desk = Desk()
    source = connector(desk)
    assert isinstance(source, RuleSource)
    result = run(source.rules())
    assert [item["id"] for item in result.triggers] == [1, 2]
    assert [item["id"] for item in result.automations] == [3, 4]
    assert [item["id"] for item in result.sla_policies] == [5]
    assert result.groups == {"71": "Billing"}
    assert result.sla_note is None

    paths = [request.url.path for request in desk.requests]
    assert paths == [
        "/api/v2/triggers.json",
        "/api/v2/triggers.json",
        "/api/v2/automations.json",
        "/api/v2/automations.json",
        "/api/v2/slas/policies.json",
        "/api/v2/groups.json",
    ]
    paged = [
        request
        for request in desk.requests
        if request.url.path.endswith(("triggers.json", "automations.json"))
    ]
    assert [request.url.params.get("page[after]") for request in paged] == [None, "t", None, "a"]
    assert all(request.url.params["page[size]"] == "100" for request in paged)


def test_sla_403_is_a_note_not_an_error() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response | None:
        if request.url.path == "/api/v2/slas/policies.json":
            return httpx.Response(403, json={"error": "Forbidden"})
        return None

    source = connector(Desk(forbidden))
    assert isinstance(source, RuleSource)
    result = run(source.rules())
    assert result.sla_policies == []
    assert result.sla_note is not None
    assert "not available" in result.sla_note
    assert [item["id"] for item in result.triggers] == [1, 2]


def test_trigger_403_raises_source_error() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response | None:
        if request.url.path == "/api/v2/triggers.json":
            return httpx.Response(403, json={"error": "Forbidden"})
        return None

    source = connector(Desk(forbidden))
    assert isinstance(source, RuleSource)
    with pytest.raises(SourceError) as error:
        run(source.rules())
    assert error.value.permanent
    assert error.value.status == 403


def test_trigger_429_raises_rate_limited() -> None:
    def limited(request: httpx.Request) -> httpx.Response | None:
        if request.url.path == "/api/v2/triggers.json":
            return httpx.Response(429, headers={"Retry-After": "30"})
        return None

    source = connector(Desk(limited))
    assert isinstance(source, RuleSource)
    with pytest.raises(RateLimited) as error:
        run(source.rules())
    assert error.value.retry_after == 30


def test_zendesk_and_freshdesk_are_rule_sources() -> None:
    """Freshdesk became a rule source in import plan Phase 7 (automation rules)."""
    assert isinstance(connector(), RuleSource)
    other = freshdesk.make(
        {"domain": "acme"},
        {"api_key": "key"},
        transport=httpx.MockTransport(lambda _: httpx.Response(500)),
        guard=no_guard,
    )
    assert isinstance(other, RuleSource)
