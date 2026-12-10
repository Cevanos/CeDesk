"""Calls to Microsoft (Microsoft 365 email connect): the one place that talks to Microsoft.

- `GET  login.microsoftonline.com/<domain>/v2.0/.well-known/openid-configuration` (public):
  which tenant a domain belongs to.
- `POST login.microsoftonline.com/organizations/oauth2/v2.0/token`: a sign-in code for an
  identity token (who signed in and from which company), and the app's own token for one
  company (client credentials).
- `GET  graph.microsoft.com/v1.0/users/<mailbox>/mailFolders/inbox`: can the app open it.
- `GET  graph.microsoft.com/v1.0/users/<mailbox>/mailFolders/inbox/messages/delta`: where to
  start reading new mail.

No Microsoft token is stored: each is asked for when needed and kept in memory per company
until shortly before it expires. Nothing here logs an address, a message id, a subject or a
body; an error carries Microsoft's status and error code only.
"""

import asyncio
import contextlib
import logging
import time
from base64 import b64encode
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx

from cedesk.helpdesk.domain import microsoft as rules
from cedesk.mail import MailFile, OutgoingEmail, build
from cedesk.settings import Settings

logger = logging.getLogger("cedesk.microsoft")

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
TIMEOUT_SECONDS = 20
TOKEN_MARGIN_SECONDS = 300  # a token is renewed 5 minutes before it ends
USER_AGENT = "CeDesk/1 (+microsoft 365 connector)"
SIGN_IN_SCOPE = "openid profile"

ErrorKind = Literal["access", "busy", "temporary", "permanent", "server_config", "cursor"]


@dataclass(frozen=True)
class DeltaPage:
    ids: list[str]
    link: str
    more: bool


# Microsoft's answers that mean the customer's company has not approved CeDesk (or took the
# approval back), as opposed to CeDesk's own secret being wrong.
_NOT_APPROVED = ("AADSTS7000229", "AADSTS700016", "AADSTS65001", "AADSTS50020")
# CeDesk's own app is the problem (a wrong or expired secret): not the customer's doing.
_OUR_FAULT = ("AADSTS7000215", "AADSTS7000222", "AADSTS7000218", "AADSTS700024")


class MicrosoftError(Exception):
    """`kind`: access (the company or mailbox says no: reconnect), busy (try later, honour
    `retry_after`), temporary (Microsoft or the network), permanent (this request will never
    work), server_config (CeDesk's own app registration is wrong: not the customer's fault)."""

    def __init__(
        self,
        message: str,
        *,
        kind: ErrorKind,
        status: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.status = status
        self.retry_after = retry_after


class MessageTooLarge(Exception):
    """An email is bigger than the inbound size limit, so it was not downloaded."""


class MicrosoftApi(Protocol):
    async def tenant_for_domain(self, domain: str) -> str | None: ...

    async def exchange_code(self, code: str, redirect_uri: str) -> rules.IdClaims: ...

    async def check_mailbox(
        self, tenant_id: str, mailbox: str, *, owner_id: str | None = None
    ) -> None: ...

    async def start_delta(self, tenant_id: str, mailbox: str, since: datetime) -> str: ...


def _code_of(response: httpx.Response) -> tuple[str, str]:
    """(Microsoft's error code, its text), both shortened; ("", "") when not JSON."""
    try:
        body = response.json()
    except ValueError:
        return "", ""
    if not isinstance(body, dict):
        return "", ""
    error = body.get("error")
    if isinstance(error, dict):  # Graph: {"error": {"code": ..., "message": ...}}
        return str(error.get("code", ""))[:80], ""
    return str(error or "")[:80], str(body.get("error_description", ""))[:400]


def _retry_after(response: httpx.Response) -> int | None:
    wait = response.headers.get("retry-after", "")
    return min(int(wait), 3600) if wait.isdigit() else None


def error_for(response: httpx.Response, *, token_endpoint: bool = False) -> MicrosoftError:
    """Microsoft's refusal as one of our kinds. The message holds the status and error code
    only."""
    status = response.status_code
    code, description = _code_of(response)
    text = f"Microsoft answered {status}" + (f" {code}" if code else "")
    if token_endpoint and status in (400, 401):
        if any(m in description for m in _NOT_APPROVED):
            return MicrosoftError(text, kind="access", status=status)
        if code == "invalid_client" or any(m in description for m in _OUR_FAULT):
            return MicrosoftError(text, kind="server_config", status=status)
        return MicrosoftError(text, kind="permanent", status=status)
    if status == 410 or code == "SyncStateNotFound":
        return MicrosoftError(text, kind="cursor", status=status)
    if status in (401, 403, 404):
        return MicrosoftError(text, kind="access", status=status)
    if status in (429, 503, 504):
        return MicrosoftError(text, kind="busy", status=status, retry_after=_retry_after(response))
    if status >= 500 or status in (408,):
        return MicrosoftError(text, kind="temporary", status=status)
    return MicrosoftError(text, kind="permanent", status=status)


@dataclass
class _Token:
    value: str
    expires_at: float


class HttpMicrosoft:
    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._client_id = settings.microsoft_client_id
        secret = settings.microsoft_client_secret
        self._secret = secret.get_secret_value() if secret else ""
        self._transport = transport
        self._tokens: dict[str, _Token] = {}

    async def _send(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        token_endpoint: bool = False,
        content: bytes | None = None,
        json: dict[str, Any] | None = None,
        raw_limit: int | None = None,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        try:
            async with httpx.AsyncClient(
                timeout=TIMEOUT_SECONDS, follow_redirects=False, transport=self._transport
            ) as client:
                async with client.stream(
                    method, url, data=data, headers=merged, content=content, json=json
                ) as response:
                    if raw_limit is not None and response.is_success:
                        buffer = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            if len(buffer) + len(chunk) > raw_limit:
                                return None
                            buffer.extend(chunk)
                        return bytes(buffer)
                    await response.aread()
        except httpx.HTTPError as exc:
            raise MicrosoftError(
                f"Microsoft can't be reached: {type(exc).__name__}", kind="temporary"
            ) from None
        if response.status_code >= 300:
            error = error_for(response, token_endpoint=token_endpoint)
            logger.warning(
                "microsoft refused",
                extra={"event": "microsoft", "error": str(error), "kind": error.kind},
            )
            raise error
        try:
            return response.json() if response.content else None
        except ValueError:
            raise MicrosoftError(
                "Microsoft sent an answer that isn't JSON.", kind="temporary"
            ) from None

    async def tenant_for_domain(self, domain: str) -> str | None:
        """The company (tenant) a domain belongs to, from Microsoft's public discovery; None
        when the domain is not on Microsoft 365 (or not a valid name)."""
        if not rules.valid_domain(domain):
            return None
        url = f"{LOGIN}/{domain}/v2.0/.well-known/openid-configuration"
        try:
            found = await self._send("GET", url)
        except MicrosoftError as exc:
            if exc.status in (400, 404):
                return None
            raise
        return rules.tenant_from_issuer(found.get("issuer") if isinstance(found, dict) else None)

    async def exchange_code(self, code: str, redirect_uri: str) -> rules.IdClaims:
        """The sign-in's one-time code for the identity token: who is signed in, and from
        which company. Raises when Microsoft refuses it (a used or forged code)."""
        found = await self._send(
            "POST",
            f"{LOGIN}/organizations/oauth2/v2.0/token",
            data={
                "grant_type": "authorization_code",
                "client_id": self._client_id,
                "client_secret": self._secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "scope": SIGN_IN_SCOPE,
            },
            token_endpoint=True,
        )
        claims = rules.read_id_token(found.get("id_token") if isinstance(found, dict) else None)
        if claims is None:
            raise MicrosoftError("Microsoft sent no usable identity token.", kind="permanent")
        return claims

    async def _token(self, tenant_id: str) -> str:
        if not rules.valid_tenant(tenant_id):
            raise MicrosoftError("Not a company id.", kind="permanent")
        kept = self._tokens.get(tenant_id)
        if kept is not None and time.monotonic() < kept.expires_at - TOKEN_MARGIN_SECONDS:
            return kept.value
        found = await self._send(
            "POST",
            f"{LOGIN}/{tenant_id}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._secret,
                "scope": "https://graph.microsoft.com/.default",
            },
            token_endpoint=True,
        )
        token = found.get("access_token") if isinstance(found, dict) else None
        if not isinstance(token, str):
            raise MicrosoftError("Microsoft sent no access token.", kind="temporary")
        lifetime = found.get("expires_in")
        seconds = (
            int(lifetime) if isinstance(lifetime, int | str) and str(lifetime).isdigit() else 3600
        )
        self._tokens[tenant_id] = _Token(token, time.monotonic() + seconds)
        return token

    async def _graph(
        self,
        tenant_id: str,
        url: str,
        *,
        prefer: str | None = None,
        method: str = "GET",
        content: bytes | None = None,
        json: dict[str, Any] | None = None,
        raw_limit: int | None = None,
    ) -> Any:
        if not url.startswith(GRAPH + "/"):
            raise MicrosoftError("Not a Microsoft Graph address.", kind="permanent")
        headers = {"Authorization": f"Bearer {await self._token(tenant_id)}"}
        if prefer:
            headers["Prefer"] = prefer
        if content is not None:
            headers["Content-Type"] = "text/plain"
        if raw_limit is not None:
            headers["Accept"] = "*/*"
        try:
            return await self._send(
                method, url, headers=headers, content=content, json=json, raw_limit=raw_limit
            )
        except MicrosoftError as exc:
            if exc.status == 401:
                self._tokens.pop(tenant_id, None)  # a token Microsoft no longer accepts
            raise

    async def check_mailbox(
        self, tenant_id: str, mailbox: str, *, owner_id: str | None = None
    ) -> None:
        """Verify app access and, for a non-admin, that both names resolve to the same inbox."""
        if owner_id is not None and not rules.valid_tenant(owner_id):
            raise MicrosoftError("The Microsoft account is not valid.", kind="access")
        route = f"{GRAPH}/users"
        inbox = "/mailFolders/inbox?$select=id"
        target = await self._graph(tenant_id, f"{route}/{quote(mailbox, safe='@')}{inbox}")
        if owner_id is None:
            return
        own = await self._graph(tenant_id, f"{route}/{owner_id}{inbox}")
        target_id = target.get("id") if isinstance(target, dict) else None
        if not isinstance(target_id, str) or not target_id or not isinstance(own, dict):
            raise MicrosoftError("The mailbox owner could not be verified.", kind="access")
        if target_id != own.get("id"):
            raise MicrosoftError("The Microsoft account does not own the mailbox.", kind="access")

    async def start_delta(self, tenant_id: str, mailbox: str, since: datetime) -> str:
        """Check the delta endpoint, then let the worker consume the initial page."""
        url = delta_url(mailbox, since)
        await self.delta(tenant_id, url)
        return url

    async def delta(self, tenant_id: str, url: str) -> DeltaPage:
        page = await self._graph(tenant_id, url, prefer="odata.maxpagesize=50")
        if not isinstance(page, dict) or not isinstance(page.get("value"), list):
            raise MicrosoftError("Microsoft sent an invalid inbox page.", kind="temporary")
        more = "@odata.nextLink" in page
        link = page.get("@odata.nextLink" if more else "@odata.deltaLink")
        if not isinstance(link, str) or not link.startswith(GRAPH + "/"):
            raise MicrosoftError("Microsoft sent an unexpected link.", kind="temporary")
        ids: list[str] = []
        for item in page["value"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise MicrosoftError("Microsoft sent an invalid inbox item.", kind="temporary")
            if "@removed" not in item:
                ids.append(item["id"])
        return DeltaPage(ids, link, more)

    async def raw_message(
        self, tenant_id: str, mailbox: str, message_id: str, max_bytes: int
    ) -> bytes | None:
        url = f"{messages_url(mailbox)}/{quote(message_id, safe='')}/$value"
        try:
            raw = await self._graph(tenant_id, url, raw_limit=max_bytes)
        except MicrosoftError as exc:
            if exc.status == 404:
                # The item may have moved or been deleted since the delta query. Distinguish
                # that from loss of access to the entire mailbox.
                await self.check_mailbox(tenant_id, mailbox)
                return None
            raise
        if raw is None:  # only an over-limit download answers None
            raise MessageTooLarge
        return raw if isinstance(raw, bytes) else None

    async def send_mime(self, tenant_id: str, mailbox: str, email: OutgoingEmail) -> str | None:
        url = messages_url(mailbox)
        limit = 4 * 1024 * 1024
        files = email.attachments
        mime = (
            b64encode(build(email).as_bytes()) if sum(len(f.data) for f in files) < limit else b""
        )
        separate = not mime or len(mime) >= limit
        if separate:
            mime = b64encode(build(replace(email, attachments=[])).as_bytes())
        if len(mime) >= limit:
            raise MicrosoftError("The email body is too large for Microsoft.", kind="permanent")
        draft = await self._graph(tenant_id, url, method="POST", content=mime)
        if not isinstance(draft, dict) or not isinstance(draft.get("id"), str):
            raise MicrosoftError("Microsoft returned no draft id.", kind="temporary")
        draft_url = f"{url}/{quote(draft['id'], safe='')}"
        try:
            if separate:
                for file in files:
                    await self._attach(tenant_id, draft_url, file)
            await self._graph(tenant_id, f"{draft_url}/send", method="POST")
        except (MicrosoftError, asyncio.CancelledError):
            # Don't leave a draft behind in the shared mailbox for every retry. If the send
            # did go through, the draft is already gone and the delete is refused: ignored.
            with contextlib.suppress(MicrosoftError):
                await self._graph(tenant_id, draft_url, method="DELETE")
            raise
        message_id = draft.get("internetMessageId")
        return message_id if isinstance(message_id, str) else None

    async def _attach(self, tenant_id: str, draft_url: str, file: MailFile) -> None:
        url = f"{draft_url}/attachments"
        if len(file.data) < 3 * 1024 * 1024:
            await self._graph(
                tenant_id,
                url,
                method="POST",
                json={
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": file.name,
                    "contentType": file.mime,
                    "contentBytes": b64encode(file.data).decode("ascii"),
                },
            )
            return
        session = await self._graph(
            tenant_id,
            f"{url}/createUploadSession",
            method="POST",
            json={
                "AttachmentItem": {
                    "attachmentType": "file",
                    "name": file.name,
                    "size": len(file.data),
                }
            },
        )
        upload_url = session.get("uploadUrl") if isinstance(session, dict) else None
        if not isinstance(upload_url, str) or not upload_url.startswith(
            "https://outlook.office.com/"
        ):
            # Kept strict on purpose: the upload goes to whatever host Microsoft names, so an
            # unknown one is refused outright (and shows in the failed emails) rather than
            # retried.
            raise MicrosoftError("Microsoft sent an unexpected upload URL.", kind="permanent")
        size = len(file.data)
        chunk_size = 12 * 320 * 1024
        for start in range(0, size, chunk_size):
            end = min(start + chunk_size, size)
            await self._send(
                "PUT",
                upload_url,
                content=file.data[start:end],
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Range": f"bytes {start}-{end - 1}/{size}",
                },
            )


def messages_url(mailbox: str) -> str:
    return f"{GRAPH}/users/{quote(mailbox, safe='@')}/messages"


def delta_url(mailbox: str, since: datetime) -> str:
    stamp = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{GRAPH}/users/{quote(mailbox, safe='@')}/mailFolders/inbox/messages/delta"
        f"?$select=id,receivedDateTime&$filter=receivedDateTime ge {stamp}"
    )


def make_microsoft(settings: Settings) -> HttpMicrosoft | None:
    if not settings.microsoft_client_id or not settings.microsoft_client_secret:
        return None
    return HttpMicrosoft(settings)
