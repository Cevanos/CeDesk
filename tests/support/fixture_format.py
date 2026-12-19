"""`test-fixture-v1`: a test-only export format (import plan Phase 1, task 1.16).

It exists so the shared file-import machinery (uploads, readers, `FileImportSource`, the
framework's file mode) can be tested end to end before any vendor format is written. It is
registered only by the `fixture_format` fixture (into `FILE_FORMATS` with monkeypatch);
production code never imports it.

An upload is either NDJSON files named `contacts.ndjson` and `tickets.ndjson`, or one ZIP
holding those two members and attachment members (`files/...`). One record per line:

    contacts: {"id", "email", "name"}
    tickets:  {"id", "subject", "status", "created_at", "requester": {"id", "email", "name"},
               "messages": [{"id", "kind", "body", "created_at", "author_email"?,
                             "author_name"?, "attachments": [{"name", "member", "size",
                             "mime"}]}]}
"""

import io
import json
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any

import pytest

from cedesk.helpdesk.domain.import_files import BadExport, FileProblem
from cedesk.helpdesk.domain.imports import Attachment, Contact, Message, Page, Ticket
from cedesk.helpdesk.service.imports import file_source
from cedesk.helpdesk.service.imports.file_source import (
    MEMBER_URL,
    FileImportSource,
    OpenedSet,
    Validation,
)

FORMAT_ID = "test-fixture-v1"
KIND_FILES = {"contacts": "contacts.ndjson", "tickets": "tickets.ndjson"}


def _where(files: OpenedSet, kind: str) -> tuple[int, str | None] | None:
    """The file (and ZIP member) holding `kind`."""
    want = KIND_FILES.get(kind)
    if want is None:
        return None
    for i, f in enumerate(files.files):
        if f.name == want:
            return i, None
        if f.name.endswith(".zip"):
            _, members = files.zip(i)
            if any(m.name == want for m in members):
                return i, want
    return None


class FixtureSource(FileImportSource):
    def read_page(self, kind: str, cursor: Mapping[str, Any] | None) -> Page[Any]:
        where = _where(self.files, kind)
        if where is None:
            return Page([], None)
        file, member = where
        records, after = self.take(file, member, "ndjson", cursor)
        build = _contact if kind == "contacts" else self._ticket
        return Page([build(r.value) for r in records], after)

    def _ticket(self, v: Mapping[str, Any]) -> Ticket:
        zip_index = next((i for i, f in enumerate(self.files.files) if f.name.endswith(".zip")),
                         None)  # fmt: skip
        messages = []
        for m in v.get("messages") or []:
            attachments = [
                Attachment(
                    a["name"], f"{MEMBER_URL}{zip_index}/{a['member']}", a.get("size"),
                    a.get("mime"),
                )
                for a in m.get("attachments") or []
            ]  # fmt: skip
            messages.append(
                Message(
                    kind=m["kind"], body=m["body"], created_at=_at(m["created_at"]),
                    external_id=str(m["id"]), author_name=m.get("author_name"),
                    author_email=m.get("author_email"), attachments=attachments,
                )
            )  # fmt: skip
        return Ticket(
            external_id=str(v["id"]), subject=v["subject"], status=v.get("status", "open"),
            created_at=_at(v["created_at"]), requester=_contact(v["requester"]),
            messages=messages, tags=v.get("tags", []),
        )  # fmt: skip


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _contact(v: Mapping[str, Any]) -> Contact:
    return Contact(str(v["id"]), v.get("email"), v.get("name") or "")


class FixtureFormat:
    id = FORMAT_ID
    label = "Test fixture"
    sources = ("csv",)

    def validate(self, files: OpenedSet) -> Validation:
        counts = {"contacts": 0, "tickets": 0, "articles": 0, "replies": 0, "groups": 0}
        kinds: dict[int, str] = {}
        problems: list[FileProblem] = []
        for kind in ("contacts", "tickets"):
            where = _where(files, kind)
            if where is None:
                continue
            file, member = where
            kinds[file] = "zip" if member else kind
            try:
                with files.stream(file, member) as stream:
                    for _ in file_source.reader.ndjson(stream, files.limits,
                                                       file=files.files[file].name,
                                                       member=member):  # fmt: skip
                        counts[kind] += 1
            except BadExport as exc:
                problems.append(exc.problem)
        if not kinds:
            problems.append(FileProblem("", "No contacts.ndjson or tickets.ndjson found."))
        return Validation(problems=problems, counts=counts, kinds=kinds)

    def connector(self, files: OpenedSet, settings: Mapping[str, Any]) -> FileImportSource:
        return FixtureSource(files, settings, source="csv")


@pytest.fixture
def fixture_format(monkeypatch: pytest.MonkeyPatch) -> Iterator[FixtureFormat]:
    """Registers `test-fixture-v1` for one test only."""
    fmt = FixtureFormat()
    monkeypatch.setitem(file_source.FILE_FORMATS, FORMAT_ID, fmt)
    yield fmt


# Building fixture data


def contact_line(i: int) -> dict[str, Any]:
    return {"id": f"c{i}", "email": f"person{i}@example.org", "name": f"Person {i}"}


def ticket_line(i: int, *, attachment: str | None = None, messages: int = 2) -> dict[str, Any]:
    msgs: list[dict[str, Any]] = []
    for k in range(messages):
        msgs.append({
            "id": f"t{i}-m{k}", "kind": "customer" if k % 2 == 0 else "agent",
            "body": f"Message {k} of ticket {i}",
            "created_at": f"2025-01-{1 + k % 28:02d}T09:00:00Z",
            "author_email": None if k % 2 == 0 else "agent@old.example",
            "author_name": None if k % 2 == 0 else "Old Agent", "attachments": [],
        })  # fmt: skip
    if attachment and msgs:
        msgs[0]["attachments"] = [{"name": "note.txt", "member": attachment, "size": None,
                                   "mime": "text/plain"}]  # fmt: skip
    return {
        "id": f"t{i}", "subject": f"Ticket {i}", "status": "solved" if i % 2 else "open",
        "created_at": "2025-01-01T08:00:00Z",
        "requester": {"id": f"c{i}", "email": f"person{i}@example.org", "name": f"Person {i}"},
        "messages": msgs,
    }  # fmt: skip


def ndjson_bytes(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


def fixture_zip(contacts: int, tickets: int, *, attachment: bytes = b"hello file") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("contacts.ndjson", ndjson_bytes([contact_line(i) for i in range(contacts)]))
        zf.writestr(
            "tickets.ndjson",
            ndjson_bytes([ticket_line(i, attachment="files/note.txt") for i in range(tickets)]),
        )
        zf.writestr("files/note.txt", attachment)
    return out.getvalue()
