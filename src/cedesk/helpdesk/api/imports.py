"""Imports from other help desks (md M1-M8, section 8). Admin only (Settings).

The flow: connect (or upload a CSV file) -> discover (counts, groups and the team each
probably maps to) -> dry run (saves nothing) -> run. A run is done by the worker, in the
background, in slices; poll `GET /imports/runs/{id}` for its state and counts. It can be
started again after it fails: records already imported are skipped, so nothing is made twice.
"""

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from cedesk.helpdesk.api.deps import (
    CallerDep,
    IdempotencyKey,
    SessionmakerDep,
    idempotency,
    mark_replayed,
    require_settings,
)
from cedesk.helpdesk.service.errors import NotFound, TooLarge
from cedesk.helpdesk.service.imports import ai_map, framework, rule_files, rule_import, uploads
from cedesk.helpdesk.service.imports.csv_source import MAX_BYTES

router = APIRouter(tags=["imports"])

Source = Literal["intercom", "zendesk", "freshdesk", "gorgias", "helpscout", "hubspot", "zoho"]
Kind = Literal["contacts", "tickets", "articles", "replies"]
Cursor = Annotated[
    str | None, Query(max_length=200, description="`next_cursor` from the previous page.")
]
Limit = Annotated[int, Query(ge=1, le=200)]


def _importers(request: Request) -> framework.Importers:
    found: framework.Importers = request.app.state.importers
    return found


class ConnectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    settings: dict[str, str] = Field(
        default_factory=dict,
        description="What isn't secret: a subdomain, a region. Which keys depends on the source.",
    )
    credentials: dict[str, SecretStr] = Field(
        description="The token or key for the source. Read-only use: nothing is ever written "
        "back. Stored encrypted; deleted when the run ends without syncing."
    )


class PermissionOut(BaseModel):
    area: str = Field(description="tickets, archived_tickets, contacts, companies, agents, "
                      "groups, knowledge_base, canned_responses, ticket_fields, contact_fields, "
                      "company_fields")  # fmt: skip
    readable: bool


class ConnectionOut(BaseModel):
    id: UUID
    source: str
    label: str = Field(description="The account, or the file's name.")
    state: Literal["connected", "closed"]
    credentials_hint: str | None = Field(description="The last 4 characters, to tell keys apart.")
    created_at: datetime
    credentials_stored: bool = Field(
        default=False, description="Source credentials are stored (encrypted) right now."
    )
    credentials_until: datetime | None = Field(
        default=None,
        description="When the server deletes the stored credentials and closes the connection "
        "(none: kept while a run is in progress, or nothing stored). In report mode the server "
        "only records that it would.",
    )
    files_until: datetime | None = Field(
        default=None, description="The same, for an uploaded CSV or export files."
    )
    sync_warn_at: datetime | None = Field(
        default=None,
        description="Syncing: from when the Admin is asked to extend (or let it end).",
    )
    sync_extensions: int = Field(
        default=0, description="How many times an Admin extended the sync by 30 days."
    )
    credential_kind: Literal["service_account", "agent", "unknown"] | None = Field(
        default=None,
        description="Whose key it is, when the source can tell (Freshdesk): a service account "
        "(recommended), a person's agent account, or unknown. Null: not checked.",
    )
    credential_admin: bool | None = Field(
        default=None, description="The key has administrator rights (null: can't be told)."
    )
    permissions: list[PermissionOut] = Field(
        default_factory=list,
        description="Each area the import reads, probed with one read when connecting.",
    )
    credential_notes: list[str] = Field(
        default_factory=list,
        description="Warnings for the Admin about the key (not recommended kind, refusals).",
    )


class OptionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kinds: list[Kind] | None = Field(
        default=None, description="What to bring. Default: contacts, tickets, articles, replies."
    )
    team_map: dict[str, UUID | None] = Field(
        default_factory=dict,
        description="A source group's id -> the CeDesk team its tickets go to (null: no team).",
    )
    tag_map: dict[str, str | None] = Field(
        default_factory=dict,
        description="A source tag -> the CeDesk tag it becomes (null: drop it). Tags not "
        "here are kept as they are.",
    )
    field_map: dict[str, str | None] = Field(
        default_factory=dict,
        description="A source field (as discover lists it) -> the CeDesk field key it fills "
        "(null: drop it). Fields not here keep their own key.",
    )
    status_map: dict[str, Literal["open", "pending", "resolved"]] = Field(
        default_factory=dict,
        description="A status the source defines itself (discover's `statuses`, by code) -> "
        "open, pending or resolved. A run with tickets can't start while one is unmapped.",
    )
    field_plan: dict[str, Literal["keep", "text", "select", "tags", "skip"]] = Field(
        default_factory=dict,
        description="The dry run's `fields` by `ref` -> the Admin's choice (one of that "
        "field's `allowed`). `exact` fields default to keep. A run can't start while a "
        "field needs a choice.",
    )
    sync: bool = Field(
        default=False,
        description="Keep syncing until go-live: after the import, the worker asks the source "
        "every 5 minutes for new tickets and new replies, and the credentials are kept until "
        "`sync-stop`. Not for a CSV file.",
    )


class GroupOut(BaseModel):
    external_id: str
    name: str
    suggested_team_id: UUID | None = Field(description="A team picked from the group's name.")
    suggested_team: str | None


class CountsOut(BaseModel):
    contacts: int
    tickets: int
    articles: int
    replies: int
    groups: int


class AiSuggestionsOut(BaseModel):
    made_at: datetime
    groups: list[dict[str, Any]] = Field(
        description="`{source_id, team_id, confidence, reason, check}`; `check`: under 0.7."
    )
    tags: list[dict[str, Any]] = Field(
        description="`{source, cedesk, confidence, reason, check}` (`cedesk` null: drop it)."
    )
    fields: list[dict[str, Any]] = Field(
        description="`{source, cedesk, confidence, reason, check}` (`cedesk`: a field key)."
    )


class DiscoveryAiOut(BaseModel):
    state: str = Field(
        description="AI import mapping for you: available, locked (no Cevanos), off, paused, "
        "no_access or not_built. Everything else in discover works in every state."
    )
    reason: str | None
    suggestions: AiSuggestionsOut | None = Field(
        description="The last ones (POST .../ai-suggest). Never applied by themselves."
    )


class SourceStatusOut(BaseModel):
    code: str
    label: str


class DiscoveryOut(BaseModel):
    counts: CountsOut
    group_name: str = Field(description='What the source calls groups: "Groups", "Mailboxes".')
    groups: list[GroupOut]
    status_map: dict[str, str] = Field(description="The source's status -> open/pending/resolved.")
    statuses: list[SourceStatusOut] = Field(
        default_factory=list,
        description="Statuses the source account defines itself (Freshdesk): each must be "
        "mapped in the run's `status_map` before a run with tickets can start.",
    )
    warnings: list[str]
    ai: DiscoveryAiOut


class FieldOutcomeOut(BaseModel):
    ref: str = Field(description='How `field_plan` names it: "contact:tier", "ticket:plan".')
    entity: Literal["contact", "company", "ticket"]
    source_key: str
    label: str
    source_kind: str = Field(description="The source's own type name.")
    status: Literal["builtin", "exact", "needs_choice", "unsupported", "over_limit"] = Field(
        description="builtin: the importer maps it itself; exact: stored as `target_kind` "
        "unless skipped; needs_choice / unsupported / over_limit: a run can't start until "
        "`field_plan` answers with one of `allowed`."
    )
    target_key: str = Field(description="The CeDesk field key the values go to.")
    target_kind: str | None = None
    options: list[str] = Field(default_factory=list)
    allowed: list[str] = Field(default_factory=list, description="keep, text, select, tags, skip")
    note: str = ""
    reuse: bool = Field(default=False, description="A CeDesk field with this key exists.")


class DryRunOut(BaseModel):
    will_create: dict[str, int] = Field(description="Per kind, what a run would add.")
    already_imported: dict[str, int] = Field(description="What this source brought before.")
    warnings: list[str] = Field(description='For example "No team picked for Billing."')
    fields: list[FieldOutcomeOut] = Field(
        default_factory=list,
        description="Every custom field the source defines, with its outcome (import plan "
        "Phase 5). Empty when the source gives no definitions.",
    )


class RuleImportItemOut(BaseModel):
    kind: Literal[
        "trigger", "automation", "sla_policy", "ticket_creation", "hourly", "ticket_update",
        "workflow",
    ] = Field(description="Zendesk: trigger, automation, sla_policy. Freshdesk automation "
              "types: ticket_creation, hourly, ticket_update. Intercom: workflow.")  # fmt: skip
    source_id: str
    title: str
    outcome: Literal[
        "would_create",
        "draft_created",
        "already_exists",
        "cannot_convert",
        "no_room",
        "report_only",
    ]
    name: str | None
    active: bool
    reasons: list[str]
    notes: list[str]
    lines: list[str]
    hint: str | None
    can_replay: bool
    compatibility: Literal["full", "review", "unsupported"] = Field(
        description="full: every part maps. review: a draft with notes to read before "
        "switching it on. unsupported: refused or report only."
    )
    original: dict[str, Any] | None = Field(
        description="The source rule's own conditions and actions (credentials removed)."
    )


class RuleImportOut(BaseModel):
    items: list[RuleImportItemOut]
    totals: dict[str, int]
    sla_note: str | None = Field(
        description="Why part of the source's rules could not be read (SLA policies, a "
        "Freshdesk automation type the key may not read)."
    )
    preview: bool
    source_total: int = Field(description="Every source rule read; the sum of `totals`.")


class RunOut(BaseModel):
    id: UUID
    connection_id: UUID
    source: str
    state: Literal["queued", "running", "done", "failed"]
    kinds: list[str]
    counts: dict[str, Any] = Field(
        description="Per kind: created and skipped (and, for tickets, unknown_agent_messages); "
        "failed: records left out because the source could not give them (listed by "
        "GET /imports/runs/{id}/failures); rows_left_out for a CSV."
    )
    sync_on: bool
    started_at: datetime
    finished_at: datetime | None
    last_error: str | None = Field(description="Why it paused or failed, in words.")
    last_sync_at: datetime | None = Field(
        default=None, description="When the source was last asked for changes (sync on)."
    )
    retry_attempts: int = Field(
        default=0,
        description="Failed tries of the page the run is on (a temporary error at the source). "
        "Back to 0 when a page is saved.",
    )
    outcome: Literal["in_progress", "complete", "complete_with_exceptions", "failed"] = Field(
        default="in_progress",
        description="complete: nothing was left out, cut, linked or noted. "
        "complete_with_exceptions: it ended, but see `report` (open failures, losses, a "
        "difference against the source's own counts). failed: it stopped; see last_error "
        "(a failed run can be resumed).",
    )
    report: "RunReportOut" = Field(default_factory=lambda: RunReportOut())
    open_checks: int = Field(
        default=0,
        description="Imported tickets whose record check has an open problem (listed by "
        "GET /imports/runs/{id}/checks).",
    )
    signed_off_at: datetime | None = Field(default=None, description="When it was signed off.")
    signed_off_by_id: UUID | None = None
    signed_off_by: str | None = Field(
        default=None, description="The Admin who signed it off (null if removed)."
    )
    sign_off_note: str | None = None
    accepted_exceptions: int | None = Field(
        default=None,
        description="Open record checks and failures accepted at sign-off (null: not signed off).",
    )


class LossOut(BaseModel):
    key: str = Field(description="What happened, e.g. files_linked, history_capped.")
    count: int
    meaning: str = Field(description="The same in words, for the Admin.")


class ReconciledOut(BaseModel):
    in_source: int | None = Field(
        description="What the source counted at the start (null: the source can't say)."
    )
    accounted_for: int = Field(description="Created + updated + already here + noted as failed.")
    difference: int | None = Field(description="in_source - accounted_for when positive.")


class RunReportOut(BaseModel):
    open_failures: int = Field(
        default=0, description="Records noted and not resolved: GET /imports/runs/{id}/failures."
    )
    losses: list[LossOut] = Field(default_factory=list)
    warnings: list[str] = Field(
        default_factory=list,
        description="What the source can't give: said before the run, or found during it "
        "(a part of the source refused mid-run). Each line once.",
    )
    reconciliation: dict[str, ReconciledOut] = Field(default_factory=dict)


class FailureOut(BaseModel):
    id: UUID
    kind: Literal["contact", "ticket", "article", "reply"]
    external_id: str = Field(description="The record's id in the source.")
    category: Literal["not_found", "temporary", "incomplete"] = Field(
        description="not_found: the source no longer has it (deleted after it was listed). "
        "temporary: it kept failing after every retry, so it was set aside. incomplete: it "
        "was imported, but part of its history could not be read (for example a Zendesk "
        "ticket whose comments answered 404: only its description came)."
    )
    attempts: int = Field(description="How many tries it got.")
    last_error: str = Field(description="What the source answered, in words.")
    first_failed_at: datetime
    last_failed_at: datetime
    status: Literal["open", "resolved", "dismissed"] = Field(
        description="resolved: read in full later (an import run again, or a sync look). "
        "dismissed: an Admin accepted what is missing."
    )
    resolved_at: datetime | None
    resolved_by_id: UUID | None = Field(
        default=None, description="The Admin who dismissed it (null otherwise, or if removed)."
    )


class FailuresOut(BaseModel):
    failures: list[FailureOut]
    next_cursor: str | None


class HistoryRunOut(BaseModel):
    id: UUID
    connection_id: UUID
    source: str = Field(
        description="intercom, zendesk, freshdesk, gorgias, helpscout, hubspot, zoho or csv."
    )
    account: str = Field(description="The account, or the file's name.")
    result: Literal["running", "finished", "syncing", "failed"]
    started_by_id: UUID | None
    started_by: str | None = Field(description="The Admin who started it (null if removed).")
    started_at: datetime
    finished_at: datetime | None
    kinds: list[str]
    counts: dict[str, Any] = Field(
        description="What it brought: per kind created and skipped; tickets also `files` "
        "copied and `files_linked`; `sync` has what the syncing looks added."
    )
    sync_on: bool
    last_sync_at: datetime | None
    last_error: str | None = Field(description="Why it failed or last paused, in words.")
    signed_off_at: datetime | None = None
    signed_off_by_id: UUID | None = None
    signed_off_by: str | None = Field(
        default=None, description="The Admin who signed it off (null if removed or not yet)."
    )


class HistoryOut(BaseModel):
    runs: list[HistoryRunOut]
    next_cursor: str | None


def _connection_out(view: framework.ConnectionView) -> ConnectionOut:
    return ConnectionOut(
        id=view.id,
        source=view.source,
        label=view.label,
        state="closed" if view.state == "closed" else "connected",
        credentials_hint=view.credentials_hint,
        created_at=view.created_at,
        credentials_stored=view.credentials_stored,
        credentials_until=view.credentials_until,
        files_until=view.files_until,
        sync_warn_at=view.sync_warn_at,
        sync_extensions=view.sync_extensions,
        credential_kind=view.credential_kind,
        credential_admin=view.credential_admin,
        permissions=[PermissionOut(area=a, readable=ok) for a, ok in view.permissions],
        credential_notes=list(view.credential_notes),
    )


@router.post(
    "/imports/connections",
    response_model=ConnectionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Connect a help desk to import from (Admin)",
    description="The credentials are checked with the source, then kept encrypted. 422 when "
    "the source refuses them, 503 when it can't be reached. 409 when the workspace already "
    "has data from another account of the source (Intercom, Help Scout, HubSpot, Zoho Desk). "
    "Intercom, Zendesk, Freshdesk, Gorgias, Help Scout, HubSpot and Zoho Desk. Help Scout, "
    "HubSpot and Zoho Desk can also be connected with their own sign-in page "
    "(`/imports/oauth`), where the server offers it. Accepts `Idempotency-Key`.",
)
async def connect(
    body: ConnectIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> ConnectionOut:
    credentials = {k: v.get_secret_value() for k, v in body.credentials.items()}
    sent = json.dumps([body.source, body.settings, credentials], sort_keys=True).encode()
    idem = idempotency(idempotency_key, "POST /imports/connections", sent)
    view = await framework.connect(
        sm,
        _importers(request),
        caller,
        source=body.source,
        settings=body.settings,
        credentials=credentials,
        idem=idem,
    )
    mark_replayed(idem, response)
    return _connection_out(view)


async def _read_file(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BYTES:
        raise TooLarge("The file is larger than 25 MB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise TooLarge("The file is larger than 25 MB.")
    return bytes(data)


@router.post(
    "/imports/csv",
    response_model=ConnectionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a CSV file to import (Admin)",
    description=(
        "The request body is the file itself (UTF-8 CSV), not a form. One row per message, "
        "grouped by `ticket_id`. Required columns: `ticket_id`, `subject`, `requester_email`, "
        "`message_from` (customer, agent or note), `message_body`, `message_created_at` "
        "(ISO 8601). Optional: `status`, `priority`, `channel`, `team`, `tags` (`;` between), "
        "`ticket_created_at`, `resolved_at`, `requester_name`, `assignee_email`, `csat_score`, "
        "`csat_comment`, `message_id`, `author_name`, `author_email`, and `field.<key>` for "
        "custom fields. At most 25 MB (413). The file is deleted when the run ends. Rows that "
        "can't be read are listed as warnings and left out; they never stop the import. "
        "Accepts `Idempotency-Key`."
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
    responses={413: {"description": "The file is larger than 25 MB."}},
)
async def upload_csv(
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    filename: Annotated[
        str, Query(min_length=1, max_length=200, description="The file's name, e.g. tickets.csv.")
    ],
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> ConnectionOut:
    data = await _read_file(request)
    idem = idempotency(idempotency_key, "POST /imports/csv", filename.encode(), data)
    view = await framework.upload_csv(
        sm, _importers(request), caller, name=filename, data=data, idem=idem
    )
    mark_replayed(idem, response)
    return _connection_out(view)


# Uploaded export files (import plan Phase 1): off unless CEDESK_IMPORT_FILE_UPLOADS=on


def _uploads_on(request: Request) -> None:
    """Every upload route is 404 while the setting is off: nothing new is reachable."""
    if not request.app.state.settings.import_file_uploads:
        raise NotFound("Not found.")


UploadSource = Literal[
    "intercom", "zendesk", "freshdesk", "gorgias", "helpscout", "hubspot", "zoho", "csv"
]


class UploadFileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200, description="A label; never a path.")
    size: int = Field(ge=1, description="Bytes.")


class UploadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: UploadSource = Field(description="The help desk the export comes from.")
    format: str = Field(min_length=1, max_length=60, description="The export format's id.")
    files: list[UploadFileIn] = Field(min_length=1, max_length=50)
    account: str | None = Field(
        default=None, max_length=64,
        description="Intercom and Gorgias exports only. Intercom: the Intercom workspace id "
        "(the code after /apps/ in the address of the Intercom inbox). Gorgias: the account "
        "(`acme` or `acme.gorgias.com`). Needed when the export's records carry none; refused "
        "when they carry another.",
    )  # fmt: skip


class UploadFileOut(BaseModel):
    index: int
    name: str
    size: int
    parts: int = Field(description="How many parts the file is sent in.")
    part_size: int = Field(description="Bytes in each part but the last.")
    received: list[int] = Field(description="The parts that arrived (numbers from 0).")
    kind: str = Field(description="What the file holds, once the upload is complete.")
    sha256: str = Field(description="Of the whole file, once the upload is complete.")


class UploadOut(BaseModel):
    id: UUID = Field(description="The upload's id; also its connection's id.")
    source: str
    format: str
    state: Literal["receiving", "checking", "complete", "closed"] = Field(
        description="checking: a big upload waiting for (or in) the worker's check; poll "
        "until it is complete, or back to receiving with `problems`."
    )
    files: list[UploadFileOut]
    problems: list[dict[str, Any]] = Field(
        description="`{file, reason, line?, member?, code?, acceptable?}`: why the upload "
        "can't be completed. `acceptable: true`: the Admin may continue anyway (`POST "
        ".../complete` with `accept: [code]`)."
    )
    counts: dict[str, int] = Field(description="What the files hold, once complete.")
    warnings: list[str]
    report: dict[str, Any] = Field(
        default_factory=dict,
        description="The format's discovery report, once checked (empty when the format has "
        "none). For `zendesk-export-v1`: counts of tickets, comments, private notes, users, "
        "agents, organizations, groups, tags, custom fields, attachments, statuses and "
        "priorities; the date range; deleted, duplicate and unsupported records; users and "
        "organizations the tickets name that the files lack; tickets whose comments are absent "
        "(imported incomplete); the account the files come from.",
    )
    created_at: str
    completed_at: str | None
    connection: ConnectionOut


class UploadCompleteIn(BaseModel):
    accept: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Problems (their `code`) the Admin chose to continue past, e.g. "
        "`bad_attachment_links`. Only problems that came with `acceptable: true`; anything "
        "else is 422.",
    )


class PartOut(BaseModel):
    file: int
    part: int
    sha256: str
    replayed: bool = Field(description="The part had already arrived with the same bytes.")


def _upload_out(view: uploads.UploadView) -> UploadOut:
    return UploadOut(
        id=view.id, source=view.source, format=view.format,
        state=view.state,
        files=[UploadFileOut(**f.__dict__) for f in view.files], problems=view.problems,
        counts=view.counts, warnings=view.warnings, report=view.report,
        created_at=view.created_at,
        completed_at=view.completed_at, connection=_connection_out(view.connection),
    )  # fmt: skip


@router.post(
    "/imports/uploads",
    response_model=UploadOut,
    status_code=status.HTTP_201_CREATED,
    summary="Start uploading export files (Admin)",
    description="Names and sizes of the files; then send each file's parts (PUT .../parts/{n}) "
    "and complete the upload. Its connection can't be discovered, dry run or run until then. "
    "404 unless the server allows uploads (CEDESK_IMPORT_FILE_UPLOADS). Accepts "
    "`Idempotency-Key`.",
)
async def start_upload(
    body: UploadIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> UploadOut:
    _uploads_on(request)
    sent = body.model_dump_json().encode()
    idem = idempotency(idempotency_key, "POST /imports/uploads", sent)
    view = await uploads.start_upload(
        sm, _importers(request), caller, source=body.source, format_id=body.format,
        files=[f.model_dump() for f in body.files], idem=idem, account=body.account,
    )  # fmt: skip
    mark_replayed(idem, response)
    return _upload_out(view)


async def _read_part(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise TooLarge(f"A part is at most {limit} bytes.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise TooLarge(f"A part is at most {limit} bytes.")
    return bytes(data)


@router.put(
    "/imports/uploads/{upload_id}/files/{file_index}/parts/{n}",
    response_model=PartOut,
    summary="Send one part of an uploaded file (Admin)",
    description="The body is the part's bytes (every part of a file but its last is exactly "
    "`part_size` long). `X-Content-SHA256` (optional): the part's SHA-256 in hex; when sent, "
    "the bytes must match it (422 otherwise). Browsers can hash only on HTTPS pages, so a page "
    "served over plain HTTP may leave it out. Sending a part again with the same bytes changes "
    "nothing (safe to retry); with other bytes it is refused (409). 413 over the part size.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def put_part(
    upload_id: UUID,
    file_index: Annotated[int, Path(ge=0, le=1000)],
    n: Annotated[int, Path(ge=0, le=10_000_000)],
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    x_content_sha256: Annotated[str | None, Header(min_length=64, max_length=64)] = None,
) -> PartOut:
    _uploads_on(request)
    importers = _importers(request)
    data = await _read_part(request, importers.limits.part_bytes)
    got = await uploads.put_part(
        sm, importers, caller, upload_id, file_index=file_index, n=n, data=data,
        sha256=x_content_sha256,
    )  # fmt: skip
    return PartOut(file=got.file, part=got.part, sha256=got.sha256, replayed=got.replayed)


@router.get(
    "/imports/uploads/{upload_id}",
    response_model=UploadOut,
    summary="An upload: the parts that arrived, its problems (Admin)",
    description="After a browser reload, send only the parts not in `received`.",
)
async def upload_status(
    upload_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> UploadOut:
    _uploads_on(request)
    return _upload_out(await uploads.upload_status(sm, _importers(request), caller, upload_id))


@router.post(
    "/imports/uploads/{upload_id}/complete",
    response_model=UploadOut,
    summary="Check a whole upload and make it importable (Admin)",
    description="Every part must have arrived. Each file is read once: its SHA-256 and the "
    "format's checks. Without problems the upload is `complete` and its connection is used "
    "like any other (discover, dry run, run). With problems, 422, and the upload keeps them "
    "(GET it). An upload over 256 MiB is checked by the worker instead: 202 with state "
    "`checking`; poll `GET /imports/uploads/{id}` until it is `complete` or back to "
    "`receiving` with `problems`. The body is optional: `accept` lists the problems the "
    "Admin chose to continue past (those listed with `acceptable: true`). Accepts "
    "`Idempotency-Key`.",
)
async def complete_upload(
    upload_id: UUID,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    body: UploadCompleteIn | None = None,
    idempotency_key: IdempotencyKey = None,
) -> UploadOut:
    _uploads_on(request)
    sent = body.model_dump_json().encode() if body is not None else b""
    idem = idempotency(idempotency_key, f"POST /imports/uploads/{upload_id}/complete", sent)
    view = await uploads.complete_upload(
        sm, _importers(request), caller, upload_id, idem=idem,
        accept=body.accept if body is not None else (),
    )  # fmt: skip
    mark_replayed(idem, response)
    if view.state == "checking":
        response.status_code = status.HTTP_202_ACCEPTED
    return _upload_out(view)


@router.delete(
    "/imports/uploads/{upload_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Abandon an upload: its parts are deleted (Admin)",
    description="The connection is closed; the history stays. Again: nothing more happens. "
    "409 while a run of it is in progress.",
)
async def abandon_upload(
    upload_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> None:
    _uploads_on(request)
    await uploads.abandon_upload(sm, _importers(request), caller, upload_id)


@router.get(
    "/imports/connections/{connection_id}/discover",
    response_model=DiscoveryOut,
    summary="What the source holds, and the team each group probably maps to (Admin)",
)
async def discover(
    connection_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> DiscoveryOut:
    found = await framework.discover(sm, _importers(request), caller, connection_id)
    shown = await ai_map.view(sm, request.app.state.cevanos, caller, connection_id)
    return DiscoveryOut(
        counts=CountsOut(
            contacts=found.counts.contacts,
            tickets=found.counts.tickets,
            articles=found.counts.articles,
            replies=found.counts.replies,
            groups=found.counts.groups,
        ),
        group_name=found.group_name,
        groups=[GroupOut(**g.__dict__) for g in found.groups],
        status_map=dict(found.status_map),
        statuses=[SourceStatusOut(code=st.code, label=st.label) for st in found.statuses],
        warnings=found.warnings,
        ai=DiscoveryAiOut(
            state=shown.state,
            reason=shown.reason,
            suggestions=AiSuggestionsOut.model_validate(shown.suggestions)
            if shown.suggestions
            else None,
        ),
    )


@router.post(
    "/imports/connections/{connection_id}/ai-suggest",
    response_model=AiSuggestionsOut,
    summary="Ask the AI how the source's groups, tags and fields map to CeDesk (Admin)",
    description="Locked without Cevanos (409 `cevanos_not_connected`); the AI gate applies. "
    "Only names and types go to Cevanos: the source's group names, the tag and custom field "
    "names on its first page of tickets, and CeDesk's team names, most used tags and ticket "
    "fields; never ticket content. Kept on the connection and shown in discover. Nothing is "
    "applied: send the mapping you want as `team_map`, `tag_map`, `field_map`.",
)
async def ai_suggest(
    connection_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> AiSuggestionsOut:
    found = await ai_map.suggest(
        sm, request.app.state.cevanos, _importers(request), caller, connection_id
    )
    return AiSuggestionsOut.model_validate(found)


def _options(body: OptionsIn) -> Mapping[str, Any]:
    return {
        "kinds": body.kinds,
        "team_map": {k: None if v is None else str(v) for k, v in body.team_map.items()},
        "tag_map": body.tag_map,
        "field_map": body.field_map,
        "status_map": dict(body.status_map),
        "field_plan": dict(body.field_plan),
    }


@router.post(
    "/imports/connections/{connection_id}/dry-run",
    response_model=DryRunOut,
    summary="What a run would do, saving nothing (Admin)",
)
async def dry_run(
    connection_id: UUID,
    body: OptionsIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
) -> DryRunOut:
    found = await framework.dry_run(sm, _importers(request), caller, connection_id, _options(body))
    return DryRunOut(
        will_create=found.will_create,
        already_imported=found.already_imported,
        warnings=found.warnings,
        fields=[FieldOutcomeOut.model_validate(o.as_json()) for o in found.fields],
    )


@router.post(
    "/imports/connections/{connection_id}/rules",
    response_model=RuleImportOut,
    summary="Bring a source's rules over as sandbox drafts (Admin)",
    description="Previews the conversion by default. With `preview=false`, convertible triggers "
    "are saved disabled in the Sandbox, never in live rules. Automations and SLA policies are "
    "described only, so an Admin can rebuild them by hand. A preview is a snapshot. If the "
    "Sandbox changes before you save, the saved names or outcomes can differ from the preview. "
    "422 when the source can't bring rules over or its rules can't be listed.",
)
async def bring_rules_over(
    connection_id: UUID,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    preview: bool = True,
) -> RuleImportOut:
    found = await rule_import.import_rules(
        sm, _importers(request), caller, connection_id, preview=preview
    )
    return _rules_out(found)


def _rules_out(found: rule_import.RuleImport) -> RuleImportOut:
    return RuleImportOut(
        items=[RuleImportItemOut(**item.__dict__) for item in found.items],
        totals=found.totals,
        sla_note=found.sla_note,
        preview=found.preview,
        source_total=found.source_total,
    )


@router.post(
    "/imports/rule-files/zendesk",
    response_model=RuleImportOut,
    summary="Bring rules from a Zendesk rules JSON file over as sandbox drafts (Admin)",
    dependencies=[Depends(require_settings)],
    description="The request body is the JSON file as Zendesk's API returns it "
    '(`{"triggers": [...]}` and/or `{"automations": [...]}`, at most 5 MB, 2,000 rules). '
    "Converted like `POST /imports/connections/{id}/rules`: a preview by default; with "
    "`preview=false` drafts are saved DISABLED in the Sandbox, never in live rules. The file "
    "is not kept. 422 when the file is not such JSON.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def bring_rule_file_over(
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    preview: bool = True,
) -> RuleImportOut:
    body = await _limited_body(request, rule_files.MAX_BYTES)
    found = await rule_import.convert_and_place(
        sm, caller, rule_files.parse(body), preview=preview, target_id=None
    )
    return _rules_out(found)


@router.post(
    "/imports/rule-files/intercom",
    response_model=RuleImportOut,
    summary="Bring Intercom workflows from export files over as sandbox drafts (Admin)",
    dependencies=[Depends(require_settings)],
    description="The request body is what Intercom's `GET /export/workflows/{id}` returns "
    '(one, a list, or `{"workflows": [...], "teams": [...]}` with a saved `GET /teams` '
    "to name teams), at most 5 MB. Intercom documents only the export's envelope: a "
    "workflow becomes a draft only when every condition and step is one the converter "
    "recognises; anything else is refused with its reasons. A preview by default; with "
    "`preview=false` drafts are saved DISABLED in the Sandbox, never in live rules. The file "
    "is not kept. 422 when the file is not such JSON.",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {}}},
        }
    },
)
async def bring_intercom_workflows_over(
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    preview: bool = True,
) -> RuleImportOut:
    body = await _limited_body(request, rule_files.MAX_BYTES)
    found = await rule_import.convert_and_place(
        sm, caller, rule_files.parse_intercom(body), preview=preview, target_id=None
    )
    return _rules_out(found)


async def _limited_body(request: Request, limit: int) -> bytes:
    out = bytearray()
    async for chunk in request.stream():
        out += chunk
        if len(out) > limit:
            raise TooLarge(f"The rules file is larger than {limit // (1024 * 1024)} MB.")
    return bytes(out)


class ReportItemOut(BaseModel):
    key: str = Field(
        description="contacts, tickets, articles, replies, groups, agents, automation, views, "
        "email, business_hours or history."
    )
    name: str
    status: Literal["imports", "needs_setup", "cannot_move"] = Field(
        description="imports: CeDesk brings it. needs_setup: CeDesk doesn't bring it; set it "
        "up in CeDesk (before importing, for agents and teams). cannot_move: this source "
        "can't give it to CeDesk."
    )
    count: int | None = Field(description="What the source holds (null: not counted).")
    note: str


class ReportTotalsOut(BaseModel):
    imports: int
    needs_setup: int
    cannot_move: int


class PreMigrationOut(BaseModel):
    source: str
    items: list[ReportItemOut]
    totals: ReportTotalsOut = Field(description="How many items have each status.")
    warnings: list[str] = Field(description="The source's own warnings, as in discover.")


@router.get(
    "/imports/connections/{connection_id}/report",
    response_model=PreMigrationOut,
    summary="Before importing: what will import, what needs setting up, what can't move (Admin)",
    description="Saves nothing. The source is asked for its counts and groups, like discover. "
    "409 when the connection was closed; 422 or 503 when the source refuses or can't be "
    "reached.",
)
async def pre_migration_report(
    connection_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> PreMigrationOut:
    found = await framework.pre_migration_report(sm, _importers(request), caller, connection_id)
    return PreMigrationOut(
        source=found.source,
        items=[ReportItemOut(**i.__dict__) for i in found.items],
        totals=ReportTotalsOut(
            imports=found.total("imports"),
            needs_setup=found.total("needs_setup"),
            cannot_move=found.total("cannot_move"),
        ),
        warnings=found.warnings,
    )


@router.post(
    "/imports/connections/{connection_id}/run",
    response_model=RunOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start importing (Admin)",
    description="The worker does the run in the background. 409 when this connection already "
    "has a run in progress, is syncing (stop it first) or was closed. 422 for `sync` on a "
    "CSV file. Poll `GET /imports/runs/{id}`. Accepts `Idempotency-Key`: a repeat returns "
    "the run the first one queued.",
)
async def start_run(
    connection_id: UUID,
    body: OptionsIn,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> RunOut:
    sent = json.dumps([_options(body), body.sync], sort_keys=True).encode()
    idem = idempotency(idempotency_key, f"POST /imports/connections/{connection_id}/run", sent)
    view = await framework.start_run(
        sm, caller, connection_id, _options(body), idem=idem, sync=body.sync
    )
    mark_replayed(idem, response)
    return _run_out(view)


class CredentialsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credentials: dict[str, SecretStr] = Field(
        description="New credentials for the same account (same keys as when connecting)."
    )


@router.post(
    "/imports/connections/{connection_id}/credentials",
    response_model=ConnectionOut,
    summary="Give an open connection new credentials (Admin)",
    description="For an import that stopped because the source refused the key (a revoked "
    "key, an expired token): the new credentials are checked with the source and must reach "
    "the same account, then replace the old ones; resume the failed run afterwards (POST "
    "/imports/runs/{id}/resume). 422 when the source refuses them, 409 when they are for "
    "another account or the connection was closed, 503 when the source can't be reached.",
)
async def update_credentials(
    connection_id: UUID,
    body: CredentialsIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
) -> ConnectionOut:
    credentials = {k: v.get_secret_value() for k, v in body.credentials.items()}
    view = await framework.update_credentials(
        sm, _importers(request), caller, connection_id, credentials=credentials
    )
    return _connection_out(view)


@router.get(
    "/imports/connections/{connection_id}",
    response_model=ConnectionOut,
    summary="A connection, and until when it keeps its credentials or files (Admin)",
    description="`credentials_until` / `files_until`: when the server closes it (import "
    "lifecycle). A failed run's connection is kept 14 days for a resume; one never run, 7 "
    "days; an upload never completed, 48 hours; a sync, while it looks successfully, up to 90 "
    "days (extendable).",
)
async def get_connection(
    connection_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> ConnectionOut:
    view = await framework.get_connection(sm, _importers(request), caller, connection_id)
    return _connection_out(view)


@router.post(
    "/imports/connections/{connection_id}/extend-sync",
    response_model=ConnectionOut,
    summary="Keep a syncing connection 30 days longer (Admin)",
    description="Moves the sync's maximum (`credentials_until`) 30 days later. Audited. 409 "
    "when the connection isn't syncing, is closed, or was extended 12 times.",
)
async def extend_sync(
    connection_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> ConnectionOut:
    view = await framework.extend_sync(sm, _importers(request), caller, connection_id)
    return _connection_out(view)


@router.post(
    "/imports/connections/{connection_id}/close",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete the stored credentials or file now (Admin)",
    description="The import history stays. 409 while a run is in progress.",
)
async def close_connection(
    connection_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> None:
    await framework.close_connection(sm, _importers(request), caller, connection_id)


@router.get("/imports/runs/{run_id}", response_model=RunOut, summary="A run's progress (Admin)")
async def get_run(run_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> RunOut:
    return _run_out(await framework.get_run(sm, caller, run_id))


@router.post(
    "/imports/runs/{run_id}/resume",
    response_model=RunOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Resume a failed import where it stopped (Admin)",
    description="The same run is queued again and the worker carries on from its last saved "
    "page: the page that failed is read again, the ones before it are not, and nothing is "
    "made twice. Counts, options, team mapping, the sync setting and the run's failures are "
    "kept; `retry_attempts` starts from 0. 409 when the run isn't failed (in progress, "
    "finished or syncing), when its connection was closed or its credentials can't be read "
    "(connect again and start a new import), or when another run of the connection is in "
    "progress or syncing. 404 for an unknown run. Two resumes at once queue it once. Accepts "
    "`Idempotency-Key`: a repeat returns the run the first one queued.",
)
async def resume_run(
    run_id: UUID,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> RunOut:
    idem = idempotency(idempotency_key, f"POST /imports/runs/{run_id}/resume", b"")
    view = await framework.resume_run(sm, _importers(request), caller, run_id, idem=idem)
    mark_replayed(idem, response)
    return _run_out(view)


@router.get(
    "/imports/runs/{run_id}/failures",
    response_model=FailuresOut,
    summary="Records a run could not read and left out (Admin)",
    description="Last failed first, cursor pages. A ticket deleted in the source after it was "
    "listed, or one that kept failing after every retry, is left out so the rest of the import "
    "goes on; one imported without all its history is listed as incomplete. They stay here "
    "after the run ends. Import again (or let a sync look run) to bring what comes back: the "
    "row shows resolved only once the record is read in full. 404 for an unknown run.",
)
async def run_failures(
    run_id: UUID, caller: CallerDep, sm: SessionmakerDep, cursor: Cursor = None, limit: Limit = 50
) -> FailuresOut:
    page = await framework.run_failures(sm, caller, run_id, cursor=cursor, limit=limit)
    return FailuresOut(
        failures=[FailureOut(**f.__dict__) for f in page.failures], next_cursor=page.next_cursor
    )


@router.post(
    "/imports/runs/{run_id}/failures/{failure_id}/dismiss",
    response_model=FailureOut,
    summary="Accept a record's loss: the failure ends as dismissed (Admin)",
    description="For an open failure only (409 otherwise; 404 for an unknown one). It records "
    "who decided. A later read of the record does not reopen or resolve it.",
)
async def dismiss_failure(
    run_id: UUID, failure_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> FailureOut:
    view = await framework.dismiss_failure(sm, caller, run_id, failure_id)
    return FailureOut(**view.__dict__)


class CheckOut(BaseModel):
    key: Literal[
        "import_finished", "counts_match", "no_open_failures", "sync_fresh",
        "agents_matched", "teams_set", "email_ready", "signed_off",
    ]  # fmt: skip
    status: Literal["ok", "warning", "problem", "skipped"]
    detail: str = Field(description="What was found, and what to do when it's a problem.")


class CutoverOut(BaseModel):
    run_id: UUID
    source: str
    ready: bool = Field(description="True when no check is a problem.")
    checks: list[CheckOut]


@router.get(
    "/imports/runs/{run_id}/cutover",
    response_model=CutoverOut,
    summary="Before go-live: the cutover checklist for an import (Admin)",
    description="Read from what CeDesk holds; the source isn't asked. Checks that the import "
    "finished, that nothing the source counted is missing, that no record waits to be read "
    "again, that the sync looked in the last 15 minutes (when syncing), that every agent "
    "matched a member, that every open imported ticket has a team, that a support "
    "address has verified forwarding, and that an Admin signed the import off. 404 for an "
    "unknown run.",
)
async def cutover(run_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> CutoverOut:
    found = await framework.cutover(sm, caller, run_id)
    return CutoverOut(
        run_id=found.run_id,
        source=found.source,
        ready=found.ready,
        checks=[CheckOut(**c.__dict__) for c in found.checks],
    )


ProblemKind = Literal["messages", "attachments", "tags", "status", "priority", "fields", "csat"]


class ProblemOut(BaseModel):
    kind: ProblemKind
    expected: Any = Field(
        description="What the source had, as CeDesk maps it: a count (messages, attachments), "
        "a value (status, priority), a list (tags, field keys) or true/false (csat)."
    )
    saved: Any = Field(description="What CeDesk holds, in the same shape.")
    changed_since_import: bool = Field(
        description="Fine when it was imported, different at the last recheck: it was "
        "changed in CeDesk since."
    )
    note: str | None = Field(description='"changed in CeDesk since import", or null.')


class RecordCheckOut(BaseModel):
    id: UUID
    ticket_id: UUID
    ticket_number: int
    ticket_subject: str
    external_id: str = Field(description="The ticket's id in the source.")
    state: Literal["open", "accepted"] = Field(
        description="accepted: the import was signed off with this exception."
    )
    checked_at: datetime
    problems: list[ProblemOut]


class RecordChecksOut(BaseModel):
    checks: list[RecordCheckOut]
    next_cursor: str | None


class RecheckOut(BaseModel):
    run_id: UUID
    checked: int = Field(description="Tickets read again.")
    with_problems: int
    open: int
    changed_since_import: int = Field(description="Tickets with a problem that is new since.")


class SignOffIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=2000)
    accept_exceptions: bool = Field(
        default=False,
        description="Sign off although record checks or failures are open; needs a note.",
    )


@router.get(
    "/imports/runs/{run_id}/checks",
    response_model=RecordChecksOut,
    summary="Imported tickets that don't match what the source said (Admin)",
    description="Each imported ticket is checked when it is written: its messages (the "
    "importer's own system lines left out), files (copied or kept as a link), tags (with "
    "`more_tags`), status, priority, field keys and rating, against what the source gave. "
    "Only tickets with a problem are listed, last checked first, cursor pages; `state` "
    "filters open or accepted ones. 404 for an unknown run.",
)
async def record_checks(
    run_id: UUID,
    caller: CallerDep,
    sm: SessionmakerDep,
    state: Literal["open", "accepted"] | None = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> RecordChecksOut:
    page = await framework.record_checks(
        sm, caller, run_id, state=state, cursor=cursor, limit=limit
    )
    return RecordChecksOut(
        checks=[
            RecordCheckOut(
                **{**c.__dict__, "problems": [ProblemOut(**p.__dict__) for p in c.problems]}
            )
            for c in page.checks
        ],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/imports/runs/{run_id}/checks/recheck",
    response_model=RecheckOut,
    summary="Check the run's imported tickets again, against what CeDesk holds now (Admin)",
    description="Every ticket the run last wrote is read again. A problem that wasn't there at "
    'import is labelled "changed in CeDesk since import"; a ticket that is fine now leaves '
    "the list. 404 for an unknown run.",
)
async def recheck(run_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> RecheckOut:
    return RecheckOut(**(await framework.recheck(sm, caller, run_id)).__dict__)


@router.post(
    "/imports/runs/{run_id}/sign-off",
    response_model=RunOut,
    summary="Sign the import off (Admin)",
    description="Once per run, for a finished import (409 otherwise, and for the second of two "
    "Admins signing at once). 409 while record checks or failures are open, unless "
    "`accept_exceptions` is true with a note: the open checks are then accepted and their "
    "number kept. Audited. Going live (sync-stop) doesn't need it; the cutover checklist "
    "shows it.",
)
async def sign_off(run_id: UUID, body: SignOffIn, caller: CallerDep, sm: SessionmakerDep) -> RunOut:
    view = await framework.sign_off(
        sm, caller, run_id, note=body.note, accept_exceptions=body.accept_exceptions
    )
    return _run_out(view)


@router.post(
    "/imports/runs/{run_id}/sync-now",
    response_model=RunOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask the source for changes now instead of in 5 minutes (Admin)",
    description="Only for a run that is syncing (`sync_on`, state `done`); the worker does the "
    "look within its next pass. 409 when the run isn't syncing or its first import is still "
    "running.",
)
async def sync_now(run_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> RunOut:
    return _run_out(await framework.sync_now(sm, caller, run_id))


@router.post(
    "/imports/runs/{run_id}/sync-stop",
    response_model=RunOut,
    summary="Go-live: stop syncing and delete the stored credentials (Admin)",
    description="CeDesk stops asking the source and keeps no access to it. The import history "
    "stays. 409 when the run isn't syncing.",
)
async def sync_stop(
    run_id: UUID, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> RunOut:
    return _run_out(await framework.sync_stop(sm, _importers(request), caller, run_id))


@router.get(
    "/imports/history",
    response_model=HistoryOut,
    summary="Every import: when, from where, by whom, how it went (Admin)",
    description="Newest first, cursor pages. `result` is running, finished, syncing (the "
    "import is done and still asking for changes) or failed (with `last_error`). To see the "
    "tickets an import brought, filter the ticket list with `imported`.",
)
async def history(
    caller: CallerDep, sm: SessionmakerDep, cursor: Cursor = None, limit: Limit = 50
) -> HistoryOut:
    page = await framework.history(sm, caller, cursor=cursor, limit=limit)
    return HistoryOut(
        runs=[HistoryRunOut(**r.__dict__) for r in page.runs], next_cursor=page.next_cursor
    )


def _run_out(view: framework.RunView) -> RunOut:
    return RunOut(
        id=view.id,
        connection_id=view.connection_id,
        source=view.source,
        state=view.state,
        kinds=view.kinds,
        counts=view.counts,
        sync_on=view.sync_on,
        started_at=view.started_at,
        finished_at=view.finished_at,
        last_error=view.last_error,
        last_sync_at=view.last_sync_at,
        retry_attempts=view.retry_attempts,
        outcome=view.outcome,
        report=RunReportOut.model_validate(view.report),
        open_checks=view.open_checks,
        signed_off_at=view.signed_off_at,
        signed_off_by_id=view.signed_off_by_id,
        signed_off_by=view.signed_off_by,
        sign_off_note=view.sign_off_note,
        accepted_exceptions=view.accepted_exceptions,
    )
