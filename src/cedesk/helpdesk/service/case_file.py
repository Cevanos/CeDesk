"""Build a ticket's shareable or internal case-file ZIP."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import case_file as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.paging import MAX_LIMIT
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.seeds import DEMO_SOURCE
from cedesk.helpdesk.domain.tickets import label
from cedesk.helpdesk.repo import attachments as attachment_repo
from cedesk.helpdesk.repo import resolution as resolution_repo
from cedesk.helpdesk.repo import side_conversations as side_repo
from cedesk.helpdesk.repo import ticket_tools as tools_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import attachments, audit, scope, sla
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, NotFound, ServiceError, TooLarge
from cedesk.helpdesk.service.members import require
from cedesk.storage import ObjectStore


@dataclass(frozen=True)
class CaseFile:
    data: bytes
    name: str


def _rows(rows: Sequence[Mapping[Any, Any]], fields: Sequence[str]) -> list[dict[str, Any]]:
    return [{field: row.get(field) for field in fields} for row in rows]


def _related(row: Mapping[Any, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"label": label(int(row["number"])), "subject": row["subject"]}


async def _messages(
    s: AsyncSession, ticket_id: UUID, *, public_only: bool
) -> list[Mapping[Any, Any]]:
    """Every message, oldest first. A shareable export counts and holds public ones only."""
    newest: list[Mapping[Any, Any]] = []
    before: tuple[datetime, UUID] | None = None
    scanned = 0
    while True:
        page = list(await ticket_repo.messages(s, ticket_id, before=before, limit=MAX_LIMIT))
        scanned += len(page)
        if scanned > rules.MAX_SCANNED:
            raise TooLarge("This ticket has too many messages to export in one file.")
        newest.extend(row for row in page if not public_only or row["kind"] in rules.PUBLIC_KINDS)
        if len(newest) > rules.MAX_MESSAGES:
            raise TooLarge(f"A case file can hold at most {rules.MAX_MESSAGES:,} messages.")
        if len(page) < MAX_LIMIT:
            break
        last = page[-1]
        before = (last["created_at"], last["id"])
    newest.reverse()
    try:
        rules.check_messages(newest)
    except rules.CaseFileTooLarge as exc:
        raise TooLarge(str(exc)) from exc
    return newest


async def _attachment_rows(s: AsyncSession, ticket_id: UUID) -> list[attachment_repo.Row]:
    newest: list[attachment_repo.Row] = []
    before: tuple[datetime, UUID] | None = None
    while True:
        page = list(await attachment_repo.for_ticket(s, ticket_id, before=before, limit=MAX_LIMIT))
        newest.extend(page)
        if len(page) < MAX_LIMIT:
            break
        last = page[-1]
        before = (last["created_at"], last["id"])
    newest.reverse()
    return newest


def _blocked_reason(row: Mapping[Any, Any], scanning: bool) -> str | None:
    status = str(row["scan_status"])
    if status == "infected":
        return "infected"
    if status == "erased":
        return "erased"
    if status == "scan_failed":
        return "scan failed"
    if scanning and status == "not_scanned":
        return "still being scanned"
    return None


async def _files(
    store: ObjectStore,
    rows: Sequence[attachment_repo.Row],
    *,
    include_files: bool,
    scanning: bool,
) -> tuple[list[dict[str, Any]], list[rules.ArchivedFile]]:
    manifest: list[dict[str, Any]] = []
    archived: list[rules.ArchivedFile] = []
    included_bytes = 0
    for row in rows:
        name = str(row["name"])
        size = int(row["size"])
        entry: dict[str, Any] = {
            "name": name,
            "size": size,
            "mime": str(row["mime"]),
            "message_id": str(row["message_id"]),
            "included": False,
        }
        reason = "not requested" if not include_files else _blocked_reason(row, scanning)
        if reason is None:
            reason = rules.file_limit_reason(len(archived), included_bytes, size)
        data: bytes | None = None
        if reason is None:
            try:
                data = (await attachments.content_of(store, row, scanning=scanning)).data
            except ServiceError:
                reason = _blocked_reason(row, scanning) or "missing"
        if data is not None and included_bytes + len(data) > rules.MAX_FILE_BYTES:
            data = None
            reason = "size limit"
        if data is None:
            entry["reason"] = reason or "missing"
        else:
            included_bytes += len(data)
            entry["included"] = True
            entry["sha256"] = rules.sha256(data)
            archived.append(rules.ArchivedFile(rules.archive_path(row["id"], name), data))
        manifest.append(entry)
    return manifest, archived


async def _sections(s: AsyncSession, ticket: Mapping[Any, Any], ticket_id: UUID) -> dict[str, Any]:
    task_rows = await tools_repo.ticket_tasks(s, ticket_id)
    time_rows = await tools_repo.ticket_time(s, ticket_id)
    total, billable = await tools_repo.time_totals(s, ticket_id)
    approval_rows = await tools_repo.ticket_approvals(s, ticket_id)
    related = await tools_repo.related(s, ticket_id, 50)
    parent = await tools_repo.related_one(s, ticket.get("parent_id"))
    merged_into = await tools_repo.related_one(s, ticket.get("merged_into_id"))
    side_rows = list(await side_repo.for_ticket(s, ticket_id))
    side_messages = await side_repo.messages(s, [row["id"] for row in side_rows])
    messages_by_side: dict[UUID, list[dict[str, Any]]] = {}
    for message in side_messages:
        messages_by_side.setdefault(message["side_id"], []).append(
            {
                field: message.get(field)
                for field in ("direction", "author_name", "from_address", "body", "created_at")
            }
        )
    sides = [
        {
            "subject": row["subject"],
            "via": row["via"],
            "to": row["to_addresses"],
            "from_address": row["from_address"],
            "created_at": row["created_at"],
            "last_message_at": row["last_message_at"],
            "created_by_name": row["created_by_name"],
            "messages": messages_by_side.get(row["id"], []),
        }
        for row in side_rows
    ]
    view_sla = sla.state(ticket, await sla.config(s))
    receipt = await resolution_repo.get(s, ticket_id)
    shown_receipt = (
        None
        if receipt is None
        else {
            field: receipt.get(field)
            for field in (
                "request",
                "action_taken",
                "result",
                "verified",
                "verified_at",
                "customer_notified",
                "pending_item",
                "resolved_by_name",
                "created_at",
                "updated_at",
            )
        }
    )
    return {
        "tasks": _rows(
            task_rows, ("text", "owner_name", "due_at", "done_at", "done_by_name", "created_at")
        ),
        "time_log": {
            "entries": _rows(
                time_rows, ("member_name", "minutes", "note", "billable", "logged_at")
            ),
            "total_minutes": total,
            "billable_minutes": billable,
        },
        "approvals": _rows(
            approval_rows,
            (
                "what",
                "amount",
                "currency",
                "state",
                "decision_note",
                "requester_name",
                "approver_name",
                "decided_by_name",
                "decided_at",
                "created_at",
            ),
        ),
        "related": {
            "parent": _related(parent),
            "merged_into": _related(merged_into),
            "children": [_related(row) for row in related["children"]],
            "links": [_related(row) for row in related["links"]],
            "merged_from": [_related(row) for row in related["merged_from"]],
        },
        "sla": view_sla,
        "rating": ticket.get("csat"),
        "resolution_receipt": shown_receipt,
        "side_conversations": sides,
    }


async def export(
    sm: Sessionmaker,
    store: ObjectStore,
    caller: Caller,
    ticket_id: UUID,
    *,
    mode: rules.Mode,
    include_files: bool,
    scanning: bool,
    spend: Callable[[], None] | None = None,
) -> CaseFile:
    """Build after every refusal check; a refused request spends no rate-limit budget."""
    require(caller, Action.read_ticket)
    require(caller, Action.send_transcript if mode == "shareable" else Action.assign_others)
    async with workspace_session(sm, caller.workspace_id) as s:
        await scope.check(s, caller, ticket_id, edit=False)
        ticket = await ticket_repo.ticket_detail(s, ticket_id)
        if ticket is None:
            raise NotFound("Ticket not found.")
        brief = await tools_repo.brief(s, ticket_id)
        if brief is not None and brief["contact_erased_at"] is not None:
            raise Conflict("A case file can't be exported after the customer was erased.")
        if ticket["source"] == DEMO_SOURCE:
            raise Conflict("A demo ticket can't be exported.")
        all_messages = await _messages(s, ticket_id, public_only=mode == "shareable")
        if spend is not None:
            spend()
        included_messages = (
            all_messages
            if mode == "internal"
            else [row for row in all_messages if row["kind"] in rules.PUBLIC_KINDS]
        )
        included_ids = {row["id"] for row in included_messages}
        every_file = await _attachment_rows(s, ticket_id)
        file_rows = [row for row in every_file if row["message_id"] in included_ids]
        file_manifest, archived_files = await _files(
            store, file_rows, include_files=include_files, scanning=scanning
        )
        elsewhere = [row for row in every_file if row["message_id"] not in included_ids]
        omitted: list[dict[str, Any]] = (
            []
            if mode == "internal"
            else [
                {"section": name, "reason": "shareable mode"}
                for name in (
                    "internal ticket details",
                    "internal messages",
                    "tasks",
                    "time log",
                    "approvals",
                    "related tickets",
                    "SLA",
                    "rating",
                    "resolution receipt",
                    "side conversations",
                )
            ]
        )
        if mode == "internal":  # uploaded but never sent, or their message is gone
            for row in elsewhere:
                file_manifest.append(
                    {
                        "name": str(row["name"]),
                        "size": int(row["size"]),
                        "mime": str(row["mime"]),
                        "message_id": None,
                        "included": False,
                        "reason": "not attached to a message",
                    }
                )
        elif elsewhere:  # counted, not named: their names may be internal
            omitted.append(
                {
                    "section": "files not attached to a public message",
                    "reason": "shareable mode",
                    "count": len(elsewhere),
                }
            )
        if not include_files:
            omitted.append({"section": "file contents", "reason": "not requested"})
        sections = await _sections(s, ticket, ticket_id) if mode == "internal" else {}
        member = await ticket_repo.member_brief(s, caller.member_id)
        exported_by = caller.acting(str(member["name"]) if member else "someone")
        exported_at = datetime.now(UTC)
        ticket_label = label(int(ticket["number"]))
        case = rules.build_case(
            mode=mode,
            ticket=ticket,
            ticket_label=ticket_label,
            messages=all_messages,
            sections=sections,
            exported_by=exported_by,
            exported_at=exported_at,
        )
        manifest = rules.build_manifest(
            mode=mode,
            exported_at=exported_at,
            ticket_label=ticket_label,
            message_ids=[row["id"] for row in included_messages],
            files=file_manifest,
            omitted_sections=omitted,
        )
        data = rules.build_archive(case, manifest, archived_files)
        included_file_count = sum(bool(row["included"]) for row in file_manifest)
        omitted_count = len(file_manifest) - included_file_count
        await audit.record(
            s,
            caller,
            Area.tickets,
            "case_file_exported",
            ticket_label,
            target_id=ticket_id,
            detail={
                "mode": mode,
                "messages": len(included_messages),
                "files": included_file_count,
                "omitted": omitted_count,
            },
        )
    suffix = "-shareable" if mode == "shareable" else ""
    return CaseFile(data=data, name=f"{ticket_label}-case-file{suffix}.zip")
