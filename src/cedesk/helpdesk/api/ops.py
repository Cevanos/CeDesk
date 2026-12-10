"""The self-hosting control center (differentiator plan #10): one page for the owner of a
CeDesk server. Off (404) unless `CEDESK_OPS_ADMIN_WORKSPACE` is set; then only that
workspace's Admins see it."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.domain.ops import OpsResult
from cedesk.helpdesk.service import ops

router = APIRouter(tags=["ops"])


class OpsCheckOut(BaseModel):
    name: str = Field(
        description="api, database, worker, virus_scanner, disk_uploads, "
        "disk_database, memory, cpu, backup, version, outbox or cost."
    )
    result: OpsResult
    detail: str = Field(description="One line saying why, for the owner.")
    data: dict[str, Any] | None = Field(description="The numbers behind it.")


class OpsStatusOut(BaseModel):
    overall: OpsResult = Field(description="problem when any check is.")
    checked_at: datetime
    checks: list[OpsCheckOut]


@router.get(
    "/ops/status",
    response_model=OpsStatusOut,
    summary="Server health, backups, version and cost (the server owner's Admins)",
    description="404 unless CEDESK_OPS_ADMIN_WORKSPACE names your workspace and you are its "
    "Admin. Nothing here calls home.",
)
async def status(request: Request, caller: CallerDep, sm: SessionmakerDep) -> OpsStatusOut:
    state = request.app.state
    found = await ops.status(
        sm, caller, state.settings, getattr(state, "scanner", None), head_in_code=state.ops_head
    )
    return OpsStatusOut(
        overall=found.overall,
        checked_at=found.checked_at,
        checks=[
            OpsCheckOut(
                name=c.name, result=c.result, detail=c.detail, data=dict(c.data) if c.data else None
            )
            for c in found.checks
        ],
    )
