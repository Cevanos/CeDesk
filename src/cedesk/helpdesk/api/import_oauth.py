"""Connect Help Scout, HubSpot or Zoho Desk to import from with the vendor's own sign-in
page (Admin; remaining importers plan). The Admin never copies an id, a secret or a token.

The callback is opened by the vendor in the Admin's browser, so it carries no CeDesk sign-in
and saves nothing: it hands the vendor's answer to the app, which posts it to `finish` signed
in. A signed `state` (15 minutes, bound to the workspace, the Admin and the source) must name
the member who finishes it, so a consent link sent to someone else can't connect their
account to the sender's workspace. The legacy ways to connect (`POST /imports/connections`
with credentials) keep working."""

from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep, SettingsDep
from cedesk.helpdesk.service.imports import framework
from cedesk.helpdesk.service.imports import oauth_connect as service

router = APIRouter(tags=["imports"])

OAuthSource = Literal["helpscout", "hubspot", "zoho"]


class OAuthSourceOut(BaseModel):
    source: OAuthSource
    label: str
    available: bool = Field(description="Connect with the vendor's sign-in page is offered.")
    reason: str | None = Field(description="Why not, for the Admin; null when available.")


class OAuthStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID | None = Field(
        default=None,
        description="Reconnect this open connection (its access ended or was refused): new "
        "tokens for the same account. Null: a new connection.",
    )
    settings: dict[str, str | bool] = Field(
        default_factory=dict,
        description="Zoho Desk only: org_id (when the account has several organisations), "
        "include_archived. Ignored for the other sources.",
    )


class OAuthStartOut(BaseModel):
    authorize_url: str = Field(
        description="Open this in the browser: the vendor asks the Admin to approve CeDesk's "
        "read-only access. It works for 15 minutes."
    )


class OAuthFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: str = Field(min_length=1, max_length=1500, description="From the URL fragment.")
    code: str = Field(min_length=1, max_length=2048, description="From the URL fragment.")
    location: str | None = Field(
        default=None, max_length=20, description="From the URL fragment, when there (Zoho)."
    )


FinishResult = Literal[
    "connected", "expired", "wrong_member", "denied", "refused", "wrong_account",
    "account_taken", "pick_org", "unsupported_region", "try_again", "unavailable",
]  # fmt: skip


class OAuthFinishOut(BaseModel):
    result: FinishResult
    connection_id: UUID | None = Field(
        description="The connection made or reconnected; null when nothing was saved."
    )


def _transport(request: Request) -> service.Transport:
    found: Any = getattr(request.app.state, "import_oauth_transport", None)
    return found if isinstance(found, service.Transport) else service.Transport()


def _importers(request: Request) -> framework.Importers:
    found: framework.Importers = request.app.state.importers
    return found


@router.get(
    "/imports/oauth",
    response_model=list[OAuthSourceOut],
    summary="Which help desks can be connected with their sign-in page (Admin)",
)
async def availability(caller: CallerDep, settings: SettingsDep) -> list[OAuthSourceOut]:
    return [
        OAuthSourceOut(source=a.source, label=a.label, available=a.available, reason=a.reason)
        for a in service.status(caller, settings)
    ]


@router.post(
    "/imports/oauth/{source}/start",
    response_model=OAuthStartOut,
    summary="Start connecting a help desk with its sign-in page (Admin)",
    description="503: not set up on this server. 404: reconnecting a connection that doesn't "
    "exist (or is of another source). 409: that connection was closed.",
)
async def start(
    source: OAuthSource,
    body: OAuthStartIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    settings: SettingsDep,
) -> OAuthStartOut:
    url = await service.start(
        sm, caller, source, settings=settings, connection_id=body.connection_id,
        options=body.settings,
    )  # fmt: skip
    return OAuthStartOut(authorize_url=url)


@router.get(
    "/imports/oauth/{source}/callback",
    status_code=status.HTTP_303_SEE_OTHER,
    response_class=RedirectResponse,
    summary="The help desk sends the Admin back here after the approval screen",
    description="Saves nothing. Redirects to `<app_url>/settings/imports?import_oauth=finish&"
    "source=<source>[&connection=<id>]#state=...&code=...[&location=...]`: the app posts the "
    "fragment's values to `POST /imports/oauth/{source}/finish`. Or, when there is nothing to "
    "finish, `?import_oauth=<result>&source=<source>[&connection=<id>]` with expired or denied. "
    "Not called by an app.",
)
async def callback(
    source: str,
    settings: SettingsDep,
    state: Annotated[str | None, Query(max_length=1500)] = None,
    code: Annotated[str | None, Query(max_length=2048)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
    location: Annotated[str | None, Query(max_length=20)] = None,
) -> RedirectResponse:
    where = service.callback(
        settings, source, state_token=state, code=code, error=error, location=location
    )
    return RedirectResponse(where, status_code=status.HTTP_303_SEE_OTHER)


@router.post(
    "/imports/oauth/{source}/finish",
    response_model=OAuthFinishOut,
    summary="Finish connecting a help desk after its sign-in page (Admin)",
    description="Send the `state`, `code` and `location` the callback put in the URL fragment, "
    "signed in as the member who started. Exchanges the one-time code, checks the account and "
    "saves the connection (credentials encrypted). Results: connected, expired, wrong_member "
    "(started by someone else, or in another workspace: nothing saved), refused, "
    "wrong_account, account_taken, pick_org, unsupported_region, try_again, unavailable. "
    "A code works once: sending it again answers refused.",
)
async def finish(
    source: OAuthSource,
    body: OAuthFinishIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    settings: SettingsDep,
) -> OAuthFinishOut:
    done = await service.finish(
        sm, _importers(request), caller, source, settings=settings, state_token=body.state,
        code=body.code, location=body.location, transport=_transport(request),
    )  # fmt: skip
    return OAuthFinishOut(result=cast(FinishResult, done.result), connection_id=done.connection_id)
