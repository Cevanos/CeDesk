"""How much of a request's body is read before anything is known about its sender.

FastAPI reads and parses a JSON body before it runs any of a route's checks (sign-in, the
limit per address), so without this a stranger could make the server parse 30 MB of JSON,
again and again. Here, before the first byte of a JSON body is read:

- an address that used up the route's limit gets its 429 (nothing is counted here: the
  route's own check still counts each request once);
- a body over `MAX_BYTES` gets a 413, at once when its length is declared, else as soon as
  that much has arrived.

Routes that read the body themselves (file uploads, incoming email, signed webhooks) are left
alone: each has its own, larger or smaller, limit."""

from collections.abc import Callable, Iterator
from typing import Any

from fastapi import HTTPException, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cedesk.ratelimit import SlidingWindowLimiter

# The largest field any route takes is 100,000 characters: 600 KB when every one is escaped.
MAX_BYTES = 1024 * 1024

LimitedBy = Callable[[Any], str | None]  # a route's dependency -> the name of its limiter


def _calls(dependant: Any) -> Iterator[Any]:
    yield dependant.call
    for part in dependant.dependencies:
        yield from _calls(part)


class BodyLimit:
    def __init__(self, app: ASGIApp, *, limited_by: LimitedBy, max_bytes: int = MAX_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self._limited_by = limited_by

    def _check_address(self, scope: Scope, route: Any) -> None:
        for call in _calls(route.dependant):
            name = self._limited_by(call)
            if name is None:
                continue
            limiter: SlidingWindowLimiter = getattr(scope["app"].state, name)
            client = Request(scope).client
            wait = limiter.waiting(client.host if client else "unknown")
            if wait is not None:
                raise HTTPException(
                    429,
                    f"Too many requests from this address. Try again in {wait} seconds.",
                    headers={"Retry-After": str(wait)},
                )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        read = 0
        checked = False

        async def limited() -> Message:
            nonlocal read, checked
            # The route is known by now: the router puts it in the scope before it runs.
            route = scope.get("route")
            if getattr(route, "body_field", None) is None:
                return await receive()
            if not checked:
                checked = True
                self._check_address(scope, route)
                declared = Request(scope).headers.get("content-length", "")
                if declared.isascii() and declared.isdigit() and int(declared) > self.max_bytes:
                    raise self._too_large()
            message = await receive()
            if message["type"] == "http.request":
                read += len(message.get("body", b""))
                if read > self.max_bytes:
                    raise self._too_large()
            return message

        await self.app(scope, limited, send)

    def _too_large(self) -> HTTPException:
        return HTTPException(413, f"The request is larger than {self.max_bytes // 1024} KB.")
