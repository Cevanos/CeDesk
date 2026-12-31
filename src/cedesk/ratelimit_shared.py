"""The sign-in limit counted in a Redis-compatible store, so several API processes share it.

Used only when `CEDESK_REDIS_URL` is set. Each attempt is one member of a sorted set per
address, scored with the store's own clock (the API servers' clocks need not agree). It uses
plain commands, no Lua script, so any store that speaks the Redis protocol will do.

When the store can't be reached, attempts are counted in this process, as without it."""

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from cedesk.ratelimit import SlidingWindowLimiter

logger = logging.getLogger("cedesk.ratelimit")

TIMEOUT_SECONDS = 0.5
# After a failure the store is left alone this long, so sign-ins don't each wait for it.
RETRY_AFTER_SECONDS = 10.0


def make_client(url: str) -> Any:
    """Connects on first use. A URL that is not valid raises ValueError at start-up."""
    return Redis.from_url(
        url,
        socket_timeout=TIMEOUT_SECONDS,
        socket_connect_timeout=TIMEOUT_SECONDS,
        # Once more at once: a connection the server closed while idle is not an outage.
        retry=Retry(NoBackoff(), 1),
    )


class SharedWindowLimiter(SlidingWindowLimiter):
    """`hit` waits for the store: call it from a worker thread (a plain `def` dependency),
    never on the event loop. `waiting` never does; it knows what this process was told."""

    def __init__(
        self,
        client: Any,
        name: str,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(limit, window_seconds, clock)
        self._client = client
        self._prefix = f"cedesk:limit:{name}:"
        self._refused: dict[str, float] = {}  # key -> when the store allows it again
        self._down_until = float("-inf")

    def hit(self, key: str) -> int | None:
        # Counted here too, so an outage of the store does not start everyone at zero.
        here = super().hit(key)
        if self._down():
            return here
        try:
            wait = self._hit_store(key)
        except (RedisError, OSError) as exc:
            self._down_until = self._clock() + RETRY_AFTER_SECONDS
            logger.warning(
                "The shared store for the sign-in limit failed (%s); counting in this process",
                type(exc).__name__,
            )
            return here
        if wait is None:
            self._refused.pop(key, None)
        else:
            self._refused[key] = self._clock() + wait
        return wait

    def waiting(self, key: str) -> int | None:
        if self._down():
            return super().waiting(key)
        left = self._refused.get(key, 0.0) - self._clock()
        return max(1, int(left)) if left > 0 else None

    def _down(self) -> bool:
        return self._clock() < self._down_until

    def _hit_store(self, key: str) -> int | None:
        name = self._prefix + key
        attempt = uuid.uuid4().hex
        seconds, micros = self._client.time()
        now = seconds + micros / 1_000_000
        with self._client.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(name, "-inf", now - self.window)
            pipe.zadd(name, {attempt: now})
            pipe.zcard(name)
            pipe.zrange(name, 0, 0, withscores=True)
            pipe.pexpire(name, int(self.window * 1000) + 1000)
            _, _, count, oldest, _ = pipe.execute()
        if count <= self.limit:
            return None
        self._client.zrem(name, attempt)  # a refused attempt is not counted
        return max(1, int(oldest[0][1] + self.window - now) + 1)

    def _sweep(self, now: float) -> None:
        super()._sweep(now)
        for key in [k for k, until in self._refused.items() if until <= now]:
            self._refused.pop(key, None)
