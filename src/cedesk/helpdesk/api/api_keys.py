"""API keys for other systems (md PL1). Admins make, list, rotate and revoke them while signed in;
a key itself can't use these routes. Send a key as `Authorization: Bearer cdk_...`."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field, StringConstraints

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.domain.api_keys import EXPIRES_DAYS_MAX, NAME_MAX, KeyAccess
from cedesk.helpdesk.service import api_keys
from cedesk.helpdesk.service.api_keys import KeyView

router = APIRouter(tags=["api keys"])

_ACCESS = (
    "read: GET only. read_write: also tickets, customers, notes, tags, tasks, time and "
    "customer messages in (/inbound/tickets). admin: also teams, ticket types, saved "
    "replies, macros, rules and the help center. A key acts as the Admin who made it, "
    "within that level; it never reaches sign-in, members, roles, security, SSO, Cevanos, "
    "imports, privacy or API keys, and never approves. ai_agent: any AI agent, through "
    "/agent routes only (reads its teams' tickets, proposes; a person approves)."
)


class KeyBody(Body):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)
    ]
    access: KeyAccess = Field(description=_ACCESS)
    team_ids: list[UUID] = Field(
        default=[],
        max_length=50,
        description="ai_agent only: the teams whose tickets the agent may read. Empty: every team.",
    )
    expires_in_days: int | None = Field(
        default=None,
        ge=1,
        le=EXPIRES_DAYS_MAX,
        description="The key stops working after this many days. Empty: when it is revoked.",
    )


class RotateBody(Body):
    expires_in_days: int | None = Field(
        default=None,
        ge=1,
        le=EXPIRES_DAYS_MAX,
        description="Days from now the new secret works. Empty: the key's end date stays.",
    )


class KeyOut(BaseModel):
    id: UUID
    name: str
    access: KeyAccess
    hint: str = Field(description="cdk_… and the key's last 4 characters.")
    created_at: datetime
    created_by: UUID = Field(description="The member the key acts as.")
    created_by_name: str
    last_used_at: datetime | None = Field(description="To the minute.")
    revoked_at: datetime | None
    revoked_by_name: str | None
    team_ids: list[UUID] = Field(description="ai_agent keys: its teams (empty: every team).")
    expires_at: datetime | None = Field(description="null: works until it is revoked.")


class NewKeyOut(KeyOut):
    key: str = Field(description="The key. Shown this once: CeDesk keeps only its hash.")


def _out(view: KeyView) -> KeyOut:
    return KeyOut(**view.__dict__)


@router.get(
    "/api-keys",
    response_model=list[KeyOut],
    summary="API keys (Admin)",
    description="Live keys first, newest first; then revoked ones.",
    responses={403: {"description": "Admins only, signed in (not with a key)"}},
)
async def list_keys(caller: CallerDep, sm: SessionmakerDep) -> list[KeyOut]:
    return [_out(v) for v in await api_keys.all_keys(sm, caller)]


@router.post(
    "/api-keys",
    response_model=NewKeyOut,
    status_code=status.HTTP_201_CREATED,
    summary="Make an API key (Admin; the key is shown once)",
    description=_ACCESS + " Audited (area api_keys, action created).",
    responses={403: {"description": "Admins only, signed in (not with a key)"}},
)
async def create_key(body: KeyBody, caller: CallerDep, sm: SessionmakerDep) -> NewKeyOut:
    made = await api_keys.create_key(
        sm,
        caller,
        name=body.name,
        access=body.access,
        team_ids=body.team_ids,
        expires_in_days=body.expires_in_days,
    )
    return NewKeyOut(**made.view.__dict__, key=made.key)


@router.post(
    "/api-keys/{key_id}/rotate",
    response_model=NewKeyOut,
    summary="Rotate an API key (the Admin who made it; the new key is shown once)",
    description="A new secret for the same key: its name, access and teams stay. The old "
    "secret answers 401 at once. Audited (area api_keys, action rotated).",
    responses={
        403: {"description": "Only the Admin who made the key, signed in (not with a key)"},
        404: {"description": "No such key"},
        409: {"description": "The key was revoked"},
    },
)
async def rotate_key(
    key_id: UUID, caller: CallerDep, sm: SessionmakerDep, body: RotateBody | None = None
) -> NewKeyOut:
    days = body.expires_in_days if body is not None else None
    made = await api_keys.rotate_key(sm, caller, key_id, expires_in_days=days)
    return NewKeyOut(**made.view.__dict__, key=made.key)


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an API key (Admin)",
    description="The key answers 401 from now on. Revoking it again changes nothing. "
    "Audited (area api_keys, action revoked).",
    responses={404: {"description": "No such key"}},
)
async def revoke_key(key_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> Response:
    await api_keys.revoke_key(sm, caller, key_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
