"""What keeps unauthenticated callers from making CeDesk work: a refused metadata document
is not fetched again for a while, and a refused bearer token is not looked up again."""

from typing import Any

import pytest

from cedesk.helpdesk.service import oauth
from cedesk.mcp import server


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_refused_document_is_remembered_for_five_minutes() -> None:
    clock = Clock()
    refused = oauth.RefusedDocuments(clock=clock)
    url = "https://evil.example/client.json"
    assert refused.reason(url) is None
    refused.remember(url, "the client metadata document answered 404")
    clock.now += 299
    assert refused.reason(url) == "the client metadata document answered 404"
    clock.now += 2
    assert refused.reason(url) is None


def test_the_refused_document_memory_is_bounded() -> None:
    refused = oauth.RefusedDocuments(max_entries=3, clock=Clock())
    for n in range(10):
        refused.remember(f"https://e{n}.example/c.json", "no")
    assert refused.reason("https://e0.example/c.json") is None
    assert refused.reason("https://e9.example/c.json") == "no"


async def test_a_refused_bearer_token_is_not_looked_up_again_for_a_few_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[str] = []

    async def verify_access(sm: Any, token: str) -> None:
        lookups.append(token)

    monkeypatch.setattr(oauth, "verify_access", verify_access)
    clock = Clock()
    verifier = server.Verifier(lambda: None, clock=clock)  # type: ignore[arg-type, return-value]
    for _ in range(5):
        assert await verifier.verify_token("cdoa_dead") is None
    assert lookups == ["cdoa_dead"]
    clock.now += server.Verifier.REFUSED_SECONDS + 0.1
    assert await verifier.verify_token("cdoa_dead") is None
    assert lookups == ["cdoa_dead", "cdoa_dead"]
