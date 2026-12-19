"""The tokens of a connection made with OAuth (remaining importers plan, shared foundation).

A connection made through the vendor's consent page keeps, sealed: the access token, when it
runs out (`expires_at`, a wall-clock second) and the refresh token. Its connector asks
`Refresher.token()` before each call. The token is used while it is good; when it is about to
run out, or the source refused it (401/403) though it looked good, a new one is asked for
with the refresh token and CeDesk's own app id and secret (server settings, never stored per
connection, so a renewed app secret takes effect at once).

A source may hand out a new refresh token with each refresh (Help Scout's answer carries one;
whether the old one then stops working isn't stated: NEEDS_LIVE_VENDOR_VALIDATION). Two
connectors of one connection can be alive at once (a run's slice in the worker, a dry run in
the API), each with the credentials it read when it was built. So a renewal goes through the
framework's `coordinate` (`framework._coordinator`): with the connection's row locked, the
credentials stored now are read again; if another connector already renewed them (a
different access token, still good) that token is taken as it is, else the stored refresh
token (the newest) is used and the answer sealed before the lock is let go. Only one
renewal per connection happens at a time and a rotated refresh token is never lost or used
twice. Without a coordinator (a connector built outside the framework) the renewal is local.

Nothing here puts a token or a secret in a message.
"""

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from cedesk.egress import Guard
from cedesk.helpdesk.domain import import_oauth as oauth_rules
from cedesk.helpdesk.domain.imports import SourceError
from cedesk.helpdesk.service.imports.http import SourceHttp

MARGIN = 300  # seconds before `expires_at` at which a new access token is asked for

Renew = Callable[[Mapping[str, str]], Awaitable[Mapping[str, str]]]
Coordinate = Callable[[Renew], Awaitable[Mapping[str, str]]]


@dataclass(frozen=True)
class OAuthApp:
    """CeDesk's own app at a source (`CEDESK_IMPORT_<SOURCE>_CLIENT_ID` / `_SECRET`)."""

    client_id: str
    client_secret: str


def _wall() -> float:
    return time.time()


class Refresher:
    def __init__(
        self,
        http: SourceHttp,
        token_path: str,
        app: OAuthApp | None,
        credentials: Mapping[str, str],
        *,
        label: str,
        coordinate: Coordinate | None = None,
    ) -> None:
        self._http = http
        self._path = token_path
        self._app = app
        self._credentials = dict(credentials)
        self._label = label
        self._coordinate = coordinate
        self.refreshed = 0  # new access tokens this connector took (asked for or adopted)

    def set_coordinate(self, coordinate: Coordinate | None) -> None:
        self._coordinate = coordinate

    @property
    def credentials(self) -> Mapping[str, str]:
        return dict(self._credentials)

    @staticmethod
    def _good(credentials: Mapping[str, str]) -> bool:
        try:
            until = int(credentials.get("expires_at", "0"))
        except ValueError:
            return False
        return bool(credentials.get("access_token")) and _wall() < until - MARGIN

    async def token(self, *, fresh: bool = False) -> str:
        """The access token to send. `fresh`: the source refused the current one."""
        if not fresh and self._good(self._credentials):
            return self._credentials["access_token"]
        stale = self._credentials.get("access_token")

        async def renew(latest: Mapping[str, str]) -> Mapping[str, str]:
            if latest.get("access_token") != stale and self._good(latest):
                return dict(latest)  # another connector of this connection just renewed it
            return await self._exchange(latest)

        if self._coordinate is None:
            renewed = await renew(self._credentials)
        else:
            renewed = await self._coordinate(renew)
        self._credentials = dict(renewed)
        self.refreshed += 1
        return self._credentials["access_token"]

    async def _exchange(self, current: Mapping[str, str]) -> dict[str, str]:
        refresh_token = current.get("refresh_token")
        if not refresh_token:
            raise SourceError(
                f"{self._label} gave no way to renew this connection's access. Connect again.",
                permanent=True,
            )
        if self._app is None:
            raise SourceError(
                f"Connecting {self._label} with its sign-in page isn't set up on this server "
                "any more. Ask whoever runs CeDesk, or connect again.",
                permanent=True,
            )
        try:
            data = await self._http.exchange_token(
                self._path,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": self._app.client_id,
                    "client_secret": self._app.client_secret,
                },
            )
        except SourceError as exc:
            if exc.permanent:  # revoked, expired, or the app was removed at the source
                raise SourceError(
                    f"{self._label} no longer accepts this connection (it was disconnected "
                    "there, or its access ran out). Connect again.",
                    permanent=True,
                ) from None
            raise
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise SourceError(f"{self._label} sent no access token.", permanent=True)
        rotated = data.get("refresh_token") if isinstance(data, dict) else None
        kept = rotated if isinstance(rotated, str) and rotated else refresh_token
        fresh = oauth_rules.stored(token, kept, data.get("expires_in"), now=_wall())
        return {**current, **fresh}


class RefreshingHttp:
    """A `SourceHttp` for a connector that calls its source through one client (HubSpot,
    Zoho Desk) with an OAuth connection's access token: same `get`, `read` and `download`,
    the token taken from the `Refresher` and renewed once when the source answers 401. A 403
    is never retried (HubSpot answers it for a scope the portal didn't grant: renewing the
    token wouldn't change that, and every renewal counts against the vendor's limits)."""

    def __init__(
        self,
        host: str,
        refresher: Refresher,
        *,
        guard: Guard | None,
        transport: httpx.AsyncBaseTransport | None,
        label: str,
        scheme: str = "Bearer",
        base_path: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.host = host
        self.refresher = refresher
        self._guard = guard
        self._transport = transport
        self._label = label
        self._scheme = scheme
        self._base_path = base_path
        self._headers = dict(headers or {})
        self._token: str | None = None
        self._http: SourceHttp | None = None

    async def _client(self, *, fresh: bool = False) -> SourceHttp:
        token = await self.refresher.token(fresh=fresh)
        if self._http is None or token != self._token:
            self._token = token
            self._http = SourceHttp(
                self.host,
                headers={**self._headers, "Authorization": f"{self._scheme} {token}"},
                guard=self._guard,
                transport=self._transport,
                base_path=self._base_path,
                label=self._label,
            )
        return self._http

    async def _call[T](self, call: Callable[[SourceHttp], Awaitable[T]]) -> T:
        before = self.refresher.refreshed
        http = await self._client()
        try:
            return await call(http)
        except SourceError as exc:
            if exc.status != 401 or self.refresher.refreshed != before:
                raise  # not about the token, or the token is already brand new
        return await call(await self._client(fresh=True))

    async def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        missing_ok: bool = False,
        record: bool = False,
    ) -> Any:
        return await self._call(lambda h: h.get(path, params, missing_ok=missing_ok, record=record))

    async def read(self, path: str, body: Mapping[str, Any]) -> Any:
        return await self._call(lambda h: h.read(path, body))

    async def download(
        self,
        url: str,
        limit: int,
        *,
        hosts: Callable[[str], bool] | None = None,
        refused: str | None = None,
    ) -> bytes | None:
        """As `SourceHttp.download`: the token goes only to the source's own host."""
        return await self._call(lambda h: h.download(url, limit, hosts=hosts, refused=refused))
