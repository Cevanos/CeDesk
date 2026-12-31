"""The sign-in limit shared through a Redis-compatible store, and its in-memory fallback.

Runs on fakeredis; set CEDESK_TEST_REDIS_URL to run the same tests on a real server."""

import os
import time
import uuid
from collections.abc import Callable
from typing import Any

import fakeredis
import pytest
from pydantic import SecretStr
from redis.exceptions import ConnectionError as StoreDown

from cedesk.main import create_app
from cedesk.ratelimit import SlidingWindowLimiter
from cedesk.ratelimit_shared import RETRY_AFTER_SECONDS, SharedWindowLimiter, make_client
from cedesk.settings import Settings


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Broken:
    """A store that can't be reached, until `real` is set."""

    def __init__(self) -> None:
        self.calls = 0
        self.real: Any = None

    def __getattr__(self, name: str) -> Any:
        if self.real is not None:
            return getattr(self.real, name)

        def fail(*args: object, **kwargs: object) -> None:
            self.calls += 1
            raise StoreDown("refused")

        return fail


@pytest.fixture
def connect() -> Callable[[], Any]:
    """Each call is a new client of the same store, like another API process."""
    url = os.environ.get("CEDESK_TEST_REDIS_URL")
    if url:
        return lambda: make_client(url)
    server = fakeredis.FakeServer()
    return lambda: fakeredis.FakeRedis(server=server)


@pytest.fixture
def name() -> str:
    return uuid.uuid4().hex


def test_processes_share_one_count(connect: Callable[[], Any], name: str) -> None:
    one = SharedWindowLimiter(connect(), name, 3, 60)
    two = SharedWindowLimiter(connect(), name, 3, 60)
    assert [one.hit("a"), two.hit("a"), one.hit("a")] == [None, None, None]
    for limiter in (one, two):
        wait = limiter.hit("a")
        assert wait is not None and 55 <= wait <= 61
    assert two.hit("b") is None  # other addresses are not affected


def test_the_window_slides_and_refused_attempts_are_not_counted(
    connect: Callable[[], Any], name: str
) -> None:
    limiter = SharedWindowLimiter(connect(), name, 2, 1)
    assert [limiter.hit("a"), limiter.hit("a")] == [None, None]
    time.sleep(0.6)
    assert limiter.hit("a") is not None
    time.sleep(0.6)  # past the first two; the refused one would still be inside the window
    assert [limiter.hit("a"), limiter.hit("a")] == [None, None]


def test_the_store_forgets_idle_addresses(connect: Callable[[], Any], name: str) -> None:
    client = connect()
    SharedWindowLimiter(client, name, 3, 60).hit("a")
    assert 0 < client.pttl(f"cedesk:limit:{name}:a") <= 61_000


def test_waiting_answers_without_the_store(connect: Callable[[], Any], name: str) -> None:
    clock = Clock()
    store = Broken()
    store.real = connect()
    limiter = SharedWindowLimiter(store, name, 1, 60, clock)
    limiter.hit("a")
    assert limiter.waiting("a") is None
    wait = limiter.hit("a")
    assert wait is not None
    store.real = None
    assert limiter.waiting("a") == wait
    assert store.calls == 0
    clock.t += wait
    assert limiter.waiting("a") is None


def test_without_the_store_the_limit_is_kept_in_memory() -> None:
    clock = Clock()
    store = Broken()
    limiter = SharedWindowLimiter(store, "x", 2, 60, clock)
    assert [limiter.hit("a"), limiter.hit("a")] == [None, None]
    assert limiter.hit("a") == 61
    assert limiter.waiting("a") == 61
    assert store.calls == 1  # not asked again on every sign-in


def test_the_store_is_used_again_once_it_is_back(connect: Callable[[], Any], name: str) -> None:
    clock = Clock()
    store = Broken()
    limiter = SharedWindowLimiter(store, name, 2, 60, clock)
    assert limiter.hit("a") is None
    store.real = connect()
    other = SharedWindowLimiter(connect(), name, 2, 60)
    assert [other.hit("a"), other.hit("a")] == [None, None]
    clock.t += RETRY_AFTER_SECONDS
    assert limiter.hit("a") is not None  # sees what the other process counted


def test_an_outage_keeps_what_this_process_counted(connect: Callable[[], Any], name: str) -> None:
    store = Broken()
    store.real = connect()
    limiter = SharedWindowLimiter(store, name, 2, 60, Clock())
    assert [limiter.hit("a"), limiter.hit("a")] == [None, None]
    store.real = None
    assert limiter.hit("a") == 61


def test_the_store_is_optional() -> None:
    assert type(create_app(Settings(redis_url=None)).state.attempts) is SlidingWindowLimiter
    shared = create_app(Settings(redis_url=SecretStr("redis://localhost:6379/0")))
    assert isinstance(shared.state.attempts, SharedWindowLimiter)
    with pytest.raises(ValueError, match="scheme"):
        create_app(Settings(redis_url=SecretStr("localhost:6379")))
