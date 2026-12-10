"""Connect a support address to Microsoft 365 (Admin). CeDesk then reads and sends that
mailbox itself through Microsoft Graph, with no forwarding. The two Microsoft redirects
(`/microsoft/consent`, `/microsoft/callback`) are opened by Microsoft in the Admin's browser,
so they carry no CeDesk sign-in: a signed `state` protects them, and the callback proves
the company with a Microsoft sign-in before it saves anything."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, MicrosoftDep, SessionmakerDep, SettingsDep
from cedesk.helpdesk.service import email_microsoft as service

router = APIRouter(tags=["email"])


class MicrosoftAvailabilityOut(BaseModel):
    available: bool = Field(description="Connect Microsoft 365 can be offered on this server.")
    reason: str | None = Field(description="Why not, for the Admin; null when available.")


class AuthorizeOut(BaseModel):
    authorize_url: str = Field(
        description="Open this in the browser: Microsoft asks a company admin to approve "
        "CeDesk. The link may be passed to the company's Microsoft admin; it works for 24 "
        "hours."
    )


@router.get(
    "/email/microsoft",
    response_model=MicrosoftAvailabilityOut,
    summary="Can Microsoft 365 be connected on this server (Admin)",
)
async def availability(caller: CallerDep, settings: SettingsDep) -> MicrosoftAvailabilityOut:
    found = service.status(caller, settings)
    return MicrosoftAvailabilityOut(available=found.available, reason=found.reason)


@router.post(
    "/email-addresses/{address_id}/microsoft/connect",
    response_model=AuthorizeOut,
    summary="Start connecting an address to Microsoft 365 (Admin)",
    description="404: no such address. 409: Microsoft 365 isn't available here, the address "
    "is already connected, that Microsoft company is already connected to another workspace, "
    "or a campaign still sends from this address. 422: a personal mailbox (Outlook.com, "
    "Gmail, ...) or a domain that isn't on Microsoft 365.",
)
async def connect(
    address_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    settings: SettingsDep,
    microsoft: MicrosoftDep,
) -> AuthorizeOut:
    url = await service.connect(sm, caller, address_id, settings=settings, microsoft=microsoft)
    return AuthorizeOut(authorize_url=url)


@router.delete(
    "/email-addresses/{address_id}/microsoft",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect an address from Microsoft 365 (Admin)",
    description="Emails for it still waiting to go through Microsoft fail (see Failed emails). "
    "Access in Microsoft stays approved until the company's Microsoft admin removes the "
    "CeDesk app there.",
)
async def disconnect(address_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await service.disconnect(sm, caller, address_id)


@router.get(
    "/microsoft/consent",
    status_code=status.HTTP_303_SEE_OTHER,
    response_class=RedirectResponse,
    summary="Microsoft sends the admin back here after the approval screen",
    description="Saves nothing: sends the admin on to Microsoft's sign-in. Not called by an app.",
)
async def consent(
    settings: SettingsDep,
    state: Annotated[str | None, Query(max_length=1000)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
    admin_consent: Annotated[str | None, Query(max_length=10)] = None,
) -> RedirectResponse:
    where = service.consent(settings, state=state, error=error, admin_consent=admin_consent)
    return RedirectResponse(where, status_code=status.HTTP_303_SEE_OTHER)


@router.get(
    "/microsoft/callback",
    status_code=status.HTTP_303_SEE_OTHER,
    response_class=RedirectResponse,
    summary="Microsoft sends the admin back here after signing in",
    description="Proves the company and the mailbox, then saves the connection and redirects "
    "to `<app_url>/settings/email?microsoft=<result>&address=<id>`. Results: connected, "
    "denied, expired, wrong_tenant, tenant_taken, no_access, campaigns, try_again, "
    "unavailable. Not called by an app.",
)
async def callback(
    sm: SessionmakerDep,
    settings: SettingsDep,
    microsoft: MicrosoftDep,
    state: Annotated[str | None, Query(max_length=1000)] = None,
    code: Annotated[str | None, Query(max_length=4000)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
) -> RedirectResponse:
    where = await service.callback(sm, settings, microsoft, state=state, code=code, error=error)
    return RedirectResponse(where, status_code=status.HTTP_303_SEE_OTHER)
