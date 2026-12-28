"""Reading a customer's form with files (portal and public web form)."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from fastapi import Request

from cedesk.helpdesk.domain import portal as rules
from cedesk.helpdesk.domain import portal_form
from cedesk.helpdesk.service.errors import Invalid, TooLarge, TooManyAttempts
from cedesk.settings import Settings

TOO_BIG = "That is too much to send at once. Attach fewer or smaller files."
PUBLIC_READ_SECONDS = 60
PUBLIC_GRACE_SECONDS = 10
PUBLIC_MIN_BYTES_PER_SECOND = 50 * 1024


def file_max(request: Request) -> int:
    settings: Settings = request.app.state.settings
    return min(rules.FILE_MAX_BYTES, settings.attachment_max_bytes)


async def read_form(request: Request, *, seconds: float | None = None) -> portal_form.PortalForm:
    """The form's fields and files. Refused as soon as the body passes the cap, so an
    oversized upload is never held in full. `seconds`: how long the body may take; such a
    body must also keep arriving (see `PUBLIC_MIN_BYTES_PER_SECOND`)."""
    cap = rules.FORM_MAX_BYTES
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        raise TooLarge(TOO_BIG)
    body = bytearray()
    start = asyncio.get_running_loop().time()

    def due() -> float | None:
        if seconds is None:
            return None
        allowed = PUBLIC_GRACE_SECONDS + len(body) / PUBLIC_MIN_BYTES_PER_SECOND
        return start + min(seconds, allowed)

    try:
        async with asyncio.timeout_at(due()) as timer:
            async for chunk in request.stream():
                body += chunk
                if len(body) > cap:
                    raise TooLarge(TOO_BIG)
                timer.reschedule(due())
    except TimeoutError:
        raise Invalid("The upload took too long. Try again.") from None
    try:
        # Off the event loop: a few MB of parts is real work.
        return await asyncio.to_thread(
            portal_form.parse, request.headers.get("content-type", ""), body
        )
    except ValueError as exc:
        raise Invalid(str(exc)) from exc


class UploadSlots:
    """Uploads nobody signed in for, at once in this process: each holds its whole body in
    memory, so `total` of them, one per address and `per_workspace` for one workspace, so
    that one workspace's form can't take them all."""

    def __init__(self, total: int = 4, per_workspace: int = 2) -> None:
        self.total = total
        self.per_workspace = per_workspace
        self._busy: dict[str, UUID] = {}

    @contextmanager
    def hold(self, address: str, workspace_id: UUID) -> Iterator[None]:
        if (
            address in self._busy
            or len(self._busy) >= self.total
            or list(self._busy.values()).count(workspace_id) >= self.per_workspace
        ):
            raise TooManyAttempts("Files are being received. Try again in a moment.", 10)
        self._busy[address] = workspace_id
        try:
            yield
        finally:
            self._busy.pop(address, None)


def form_body(fields: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """The OpenAPI request body of a form with files."""
    files = {"type": "array", "items": {"type": "string", "format": "binary"}}
    schema = {"type": "object", "properties": {**fields, "files": files}, "required": required}
    return {"required": True, "content": {"multipart/form-data": {"schema": schema}}}
