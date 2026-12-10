"""Download a ticket's public or internal record as a ZIP case file."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import Field

from cedesk.helpdesk.api.attachments import file_response
from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep, StoreDep, within
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.service import case_file
from cedesk.settings import ScanBackend

router = APIRouter(tags=["tickets"])


class CaseFileIn(Body):
    mode: Literal["shareable", "internal"] = Field(
        default="shareable",
        description="shareable: public conversation only; internal: the complete working record.",
    )
    include_files: bool = Field(
        default=True, description="Put eligible attached file bytes in the ZIP."
    )


@router.post(
    "/tickets/{ticket_id}/case-file",
    response_class=Response,
    summary="Export a ticket as a case-file ZIP",
    description="The shareable file contains public messages and their files. The internal "
    "file also contains notes, system lines, ticket details, tasks, time, approvals, links, "
    "SLA, rating, resolution receipt and side conversations. Refused and oversized exports "
    "are never shortened silently. Rate limited per person and workspace.",
    responses={
        200: {
            "description": "The case-file ZIP.",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        },
        409: {"description": "The customer was erased, or this is a demo ticket."},
        413: {"description": "Too many messages or too much message text."},
        429: {"description": "Too many case-file exports; see Retry-After."},
    },
)
async def export_case_file(
    ticket_id: UUID,
    body: CaseFileIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    store: StoreDep,
    request: Request,
) -> Response:

    def spend() -> None:
        within(request.app.state.case_file_requests, str(caller.member_id), "case-file exports")
        within(
            request.app.state.case_file_workspace,
            str(caller.workspace_id),
            "case-file exports",
        )

    found = await case_file.export(
        sm,
        store,
        caller,
        ticket_id,
        mode=body.mode,
        include_files=body.include_files,
        scanning=request.app.state.settings.scan_backend is not ScanBackend.none,
        spend=spend,
    )
    return file_response(found.data, found.name, "application/zip")
