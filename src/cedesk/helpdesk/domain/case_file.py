"""A ticket's downloadable case file: pure filtering and archive building.

The shareable case is the public conversation and a small ticket summary. The internal
case also carries the help desk's working record. Every omission is named in the
manifest, and every value put in the printable HTML is escaped here.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from html import escape
from io import BytesIO
from typing import Any, Literal
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

Mode = Literal["shareable", "internal"]

PUBLIC_KINDS = frozenset({"customer", "agent", "ai"})
MAX_MESSAGES = 5_000
MAX_SCANNED = 20_000  # rows read of every kind, so a shareable export of a ticket full of
# system lines cannot page for ever
MAX_MESSAGE_BYTES = 20 * 1024 * 1024
MAX_FILES = 100
MAX_FILE_BYTES = 50 * 1024 * 1024
PER_HOUR = 10
PER_HOUR_WORKSPACE = 100

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_BAD = re.compile(r'[:*?"<>|]')  # an extractor on Windows rejects these
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.IGNORECASE)
_NAME_MAX = 180


class CaseFileTooLarge(ValueError):
    """The synchronous case-file limits were passed."""


@dataclass(frozen=True)
class ArchivedFile:
    path: str
    data: bytes


def check_messages(messages: Sequence[Mapping[Any, Any]]) -> None:
    """Refuse an oversized conversation; nothing is silently shortened."""
    if len(messages) > MAX_MESSAGES:
        raise CaseFileTooLarge(f"A case file can hold at most {MAX_MESSAGES:,} messages.")
    size = sum(len(str(row["body"]).encode()) for row in messages)
    if size > MAX_MESSAGE_BYTES:
        raise CaseFileTooLarge("Message text in a case file can be at most 20 MB.")


def file_limit_reason(index: int, included_bytes: int, size: int) -> str | None:
    """Why this file cannot be added under the count and total-byte caps."""
    if index >= MAX_FILES:
        return "file limit"
    if included_bytes + size > MAX_FILE_BYTES:
        return "size limit"
    return None


def sanitise_name(name: str) -> str:
    """A non-empty, bounded file name that cannot make a path or a Windows device."""
    cleaned = _WINDOWS_BAD.sub("_", _CONTROL.sub("", name).replace("/", "_").replace("\\", "_"))
    while ".." in cleaned:
        cleaned = cleaned.replace("..", ".")
    cleaned = cleaned.strip(" .") or "file"
    if _RESERVED.match(cleaned):
        cleaned = "_" + cleaned
    if len(cleaned) > _NAME_MAX:
        dot = cleaned.rfind(".")
        suffix = cleaned[dot:] if 0 < dot and len(cleaned) - dot <= 20 else ""
        cleaned = cleaned[: _NAME_MAX - len(suffix)].rstrip(" .") + suffix
    return cleaned or "file"


def archive_path(attachment_id: object, name: str) -> str:
    return f"files/{str(attachment_id)[:8]}-{sanitise_name(name)}"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal, Enum)):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _json(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json(item) for item in value]
    return str(value)


def _author(row: Mapping[Any, Any], customer_name: str) -> str:
    kind = str(row["kind"])
    if kind == "customer":
        return str(row["author_name"] or customer_name)
    if kind == "ai":
        return "AI agent"
    if kind == "system":
        return "System"
    return str(row["author_name"] or "Support")


def _email(row: Mapping[Any, Any]) -> dict[str, Any] | None:
    raw = row.get("email")
    recipients = row.get("recipients")
    email = dict(raw) if isinstance(raw, Mapping) else {}
    if isinstance(recipients, Mapping):
        email |= {key: recipients[key] for key in ("to", "cc") if key in recipients}
    picked = {key: _json(email[key]) for key in ("from", "to", "cc", "subject") if key in email}
    return picked or None


def _message(row: Mapping[Any, Any], customer_name: str, mode: Mode) -> dict[str, Any]:
    files = [str(item["name"]) for item in row.get("attachments") or []]
    out: dict[str, Any] = {
        "author": _author(row, customer_name),
        "time": _json(row["created_at"]),
        "kind": str(row["kind"]),
        "text": str(row["body"]),
        "files": files,
    }
    if mode == "internal":
        out["email"] = _email(row)
    return out


def build_case(
    *,
    mode: Mode,
    ticket: Mapping[Any, Any],
    ticket_label: str,
    messages: Sequence[Mapping[Any, Any]],
    sections: Mapping[str, Any],
    exported_by: str,
    exported_at: datetime,
) -> dict[str, Any]:
    """The JSON and HTML snapshot; both modes are filters over the same input."""
    public = ("label", "subject", "status", "created_at", "updated_at", "resolved_at")
    internal = (
        "priority",
        "channel",
        "type_name",
        "team_name",
        "assignee_name",
        "tags",
        "fields",
        "first_reply_at",
        "waiting_since",
        "snoozed_until",
        "reopen_count",
    )
    summary = {
        key: _json(ticket_label if key == "label" else ticket.get(key))
        for key in public + (internal if mode == "internal" else ())
    }
    included = (
        messages if mode == "internal" else [m for m in messages if m["kind"] in PUBLIC_KINDS]
    )
    out: dict[str, Any] = {
        "mode": mode,
        "exported_at": _json(exported_at),
        "exported_by": exported_by,
        "ticket": summary,
        "messages": [_message(row, str(ticket["contact_name"]), mode) for row in included],
    }
    if mode == "internal":
        out["sections"] = _json(sections)
    return out


def build_manifest(
    *,
    mode: Mode,
    exported_at: datetime,
    ticket_label: str,
    message_ids: Sequence[object],
    files: Sequence[Mapping[str, Any]],
    omitted_sections: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    return {
        "mode": mode,
        "exported_at": _json(exported_at),
        "ticket": ticket_label,
        "messages": {"count": len(message_ids), "ids": [str(value) for value in message_ids]},
        "files": [_json(row) for row in files],
        "omitted_sections": [_json(row) for row in omitted_sections],
    }


def _text(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    return "" if value is None else str(value)


def _details(values: Mapping[str, Any]) -> str:
    rows = "".join(
        f"<tr><th>{escape(str(key).replace('_', ' ').title())}</th>"
        f"<td>{escape(_text(value))}</td></tr>"
        for key, value in values.items()
    )
    return f"<table>{rows}</table>"


def build_html(case: Mapping[str, Any]) -> str:
    """A self-contained printable view. Values enter markup only through `escape`."""
    ticket = case["ticket"]
    assert isinstance(ticket, Mapping)
    messages = case["messages"]
    assert isinstance(messages, Sequence)
    labels = {
        "customer": "Customer",
        "agent": "Reply",
        "ai": "AI",
        "note": "Internal note",
        "system": "System line",
    }
    blocks: list[str] = []
    for message in messages:
        assert isinstance(message, Mapping)
        kind = str(message["kind"])
        names = message.get("files") or []
        files = ""
        if names:
            items = "".join(f"<li>{escape(str(name))}</li>" for name in names)
            files = f"<div class=files><strong>Files</strong><ul>{items}</ul></div>"
        email = message.get("email")
        headers = _details(email) if isinstance(email, Mapping) else ""
        blocks.append(
            "<article class=message>"
            f"<header><strong>{escape(labels.get(kind, kind.title()))}</strong> | "
            f"{escape(str(message['author']))} | {escape(str(message['time']))}</header>"
            f"{headers}<pre>{escape(str(message['text']))}</pre>{files}</article>"
        )
    sections = case.get("sections")
    extra = ""
    if isinstance(sections, Mapping):
        extra = "".join(
            f"<section><h2>{escape(str(name).replace('_', ' ').title())}</h2>"
            f"<pre>{escape(_text(value))}</pre></section>"
            for name, value in sections.items()
        )
    title = f"{ticket.get('label', '')}: {ticket.get('subject', '')}"
    header = (
        f"Exported by {case.get('exported_by', '')} on {case.get('exported_at', '')} "
        f"({case.get('mode', '')})"
    )
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        f"<title>{escape(title)}</title><style>"
        "body{font:14px/1.45 system-ui,sans-serif;max-width:900px;margin:32px auto;color:#222}"
        "h1,h2{line-height:1.2}small,header{color:#555}.message{border-top:1px solid #ddd;"
        "padding:16px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f6f7f8;"
        "padding:12px;border-radius:4px}table{border-collapse:collapse;width:100%;margin:8px 0}"
        "th,td{text-align:left;vertical-align:top;border:1px solid #ddd;padding:6px}"
        "th{width:25%;background:#f6f7f8}.files ul{margin-top:4px}"
        "@media print{body{margin:0;max-width:none}.message{break-inside:avoid}"
        "pre{background:none;border:1px solid #ddd}}"
        "</style></head><body>"
        f"<h1>{escape(title)}</h1><p><small>{escape(header)}</small></p>"
        f"<section><h2>Ticket details</h2>{_details(ticket)}</section>"
        f"<section><h2>Messages</h2>{''.join(blocks)}</section>{extra}</body></html>"
    )


def build_archive(
    case: Mapping[str, Any], manifest: Mapping[str, Any], files: Sequence[ArchivedFile]
) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("case.html", build_html(case))
        archive.writestr("case.json", json.dumps(case, ensure_ascii=False, indent=2))
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for file in files:
            archive.writestr(file.path, file.data)
    return output.getvalue()
