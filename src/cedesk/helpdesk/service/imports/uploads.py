"""Uploading export files in parts (import plan Phase 1). Admin only.

An upload is a connection (`hd_import_connection`) in file mode: no credentials, and its
`settings` say which format it is, which files it has and which of their parts arrived
(`settings.upload.state`: `receiving`, then `complete`). No table is added.

1. `start_upload`: the files' names and sizes; the connection is made, `receiving`. While it
   is, discover, dry run, run and resume refuse it.
2. `put_part`: one part of one file (at most `Limits.part_bytes`; every part of a file but its
   last is exactly that long), with its SHA-256. Sending a part again with the same bytes
   changes nothing; with other bytes it is refused. Parts are stored at
   `imports/{ws}/{connection}/parts/{file}/{n}` and never served back to anyone.
3. `upload_status`: which parts arrived, so a browser reloaded mid-upload sends only the rest.
4. `complete_upload`: every part present; each file read once (its SHA-256, and the format's
   `validate`: counts and problems). With no problem the upload is `complete` and the
   connection can be discovered and run like any other; with problems it stays `receiving`
   and says them.
5. `abandon_upload`: the parts are deleted and the connection closed (the history stays).

The parts of a finished run are deleted when it ends, as a CSV file is (`framework`).
"""

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import import_files as files_rules
from cedesk.helpdesk.domain import import_lifecycle as life
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.import_files import BadExport, FileEntry, FileProblem
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import audit as audit_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.idempotency import Idempotency, begin, remember
from cedesk.helpdesk.service.imports import gorgias_account, intercom_account, zendesk_account
from cedesk.helpdesk.service.imports.file_source import (
    OpenedSet,
    Validation,
    file_format,
    in_file_thread,
)
from cedesk.helpdesk.service.imports.framework import (
    ConnectionView,
    Importers,
    connection_view,
    discard_files,
)
from cedesk.helpdesk.service.imports.gorgias_export import forget_index as forget_gorgias_index
from cedesk.helpdesk.service.imports.intercom_export import forget_index as forget_intercom_index
from cedesk.helpdesk.service.imports.intercom_export import settle_account
from cedesk.helpdesk.service.imports.zendesk_export import forget_index
from cedesk.helpdesk.service.members import require
from cedesk.storage import ObjectMissing

logger = logging.getLogger(__name__)

_SHA = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class UploadFile:
    index: int
    name: str
    size: int
    parts: int
    part_size: int
    received: list[int]
    kind: str
    sha256: str


@dataclass(frozen=True)
class UploadView:
    id: UUID
    source: str
    format: str
    state: str  # receiving | complete | closed
    files: list[UploadFile]
    problems: list[dict[str, Any]]
    counts: dict[str, int]
    warnings: list[str]
    report: dict[str, Any]
    created_at: str
    completed_at: str | None
    connection: ConnectionView


@dataclass(frozen=True)
class PartReceived:
    file: int
    part: int
    sha256: str
    replayed: bool  # this part had already arrived with the same bytes


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _view(row: Mapping[Any, Any], policy: life.Policy) -> UploadView:
    settings = row["settings"] or {}
    upload = settings.get("upload") or {}
    validation = settings.get("validation") or {}
    files = []
    for i, f in enumerate(settings.get("files") or []):
        received = sorted(int(n) for n in (f.get("received") or {}))
        files.append(
            UploadFile(
                index=i, name=str(f["name"]), size=int(f["size"]), parts=int(f["parts"]),
                part_size=int(f["part_size"]), received=received, kind=str(f.get("kind") or ""),
                sha256=str(f.get("sha256") or ""),
            )
        )  # fmt: skip
    state = "closed" if row["state"] == "closed" else str(upload.get("state") or "receiving")
    return UploadView(
        id=row["id"], source=row["source"], format=str(settings.get("format") or ""),
        state=state, files=files, problems=list(validation.get("problems") or []),
        counts={k: int(v) for k, v in (validation.get("counts") or {}).items()},
        warnings=list(validation.get("warnings") or []),
        report=dict(validation.get("report") or {}),
        created_at=str(upload.get("created_at") or row["created_at"].isoformat()),
        completed_at=upload.get("completed_at"), connection=connection_view(row, policy),
    )  # fmt: skip


async def _upload(s: Any, upload_id: UUID, *, lock: bool = False) -> Mapping[Any, Any]:
    row = await repo.connection(s, upload_id, lock=lock)
    if row is None or not files_rules.is_file_mode(row["settings"]):
        raise NotFound("No such upload.")
    return row


def _said(problems: Sequence[FileProblem | Mapping[str, Any]], head: str) -> str:
    shown = [str(p) if isinstance(p, FileProblem) else _problem_text(p) for p in problems[:5]]
    more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
    return f"{head} " + "; ".join(shown) + more


def _problem_text(p: Mapping[str, Any]) -> str:
    return str(FileProblem(str(p.get("file", "")), str(p.get("reason", "")), p.get("line"),
                           p.get("member")))  # fmt: skip


# 1. Start


async def start_upload(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    *,
    source: str,
    format_id: str,
    files: Sequence[Mapping[str, Any]],
    idem: Idempotency | None = None,
    account: str | None = None,
) -> UploadView:
    """Makes the upload (a connection that is `receiving`). With an `Idempotency-Key`, a
    repeat returns the upload the first one made. `account`: an Intercom export's workspace
    id (`intercom_account.py`) or a Gorgias export's account domain (`gorgias_account.py`),
    as the Admin gave it."""
    require(caller, Action.settings)
    fmt = file_format(format_id)
    if fmt is None or (format_id == zendesk_account.EXPORT_FORMAT
                       and not importers.zendesk_export) or (
            format_id == intercom_account.EXPORT_FORMAT
            and not importers.intercom_export) or (
            format_id == gorgias_account.EXPORT_FORMAT
            and not importers.gorgias_export):  # fmt: skip
        raise Invalid("This export format isn't available on this server.")
    if source not in fmt.sources:
        raise Invalid(f"This format is for: {', '.join(fmt.sources)}.")
    declared = None
    if account is not None and account.strip():
        if format_id == gorgias_account.EXPORT_FORMAT:
            declared = gorgias_account.clean(account)
            if declared is None:
                raise Invalid("That isn't a Gorgias account (the part before .gorgias.com).")
        elif format_id != intercom_account.EXPORT_FORMAT:
            raise Invalid("An account is only given for an Intercom or Gorgias export.")
        else:
            declared = intercom_account.clean(account)
            if declared is None:
                raise Invalid("That isn't an Intercom workspace id (letters and digits).")
    limits = importers.limits
    problems = files_rules.check_upload(files, limits)
    if problems:
        raise Invalid(_said(problems, "These files can't be uploaded:"))
    ws, connection_id = caller.workspace_id, uuid4()
    prefix = f"imports/{ws}/{connection_id}/parts"
    now = _now()
    entries = []
    for f in files:
        size = int(f["size"])
        entries.append({
            "name": files_rules.clean_name(str(f["name"])), "size": size,
            "parts": files_rules.parts_for(size, limits.part_bytes),
            "part_size": limits.part_bytes, "kind": "", "sha256": "", "received": {},
        })  # fmt: skip
    label = (fmt.label + " export")[:200]
    settings = {
        "mode": "export", "format": format_id, "label": label,
        "upload": {"id": str(connection_id), "state": "receiving", "prefix": prefix,
                   "created_at": now, "last_part_at": None, "completed_at": None},
        "files": entries, "validation": {"problems": [], "counts": {}, "warnings": []},
    }  # fmt: skip
    if declared:
        settings[intercom_account.DECLARED_KEY] = declared
    async with workspace_session(sm, ws) as s:
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            return _view(await _upload(s, earlier), importers.lifecycle)
        await repo.insert_connection(
            s, connection_id=connection_id, workspace_id=ws, source=source, label=label,
            settings=settings, sealed=None, hint=None, created_by=caller.member_id,
        )  # fmt: skip
        await audit.record(
            s, caller, Area.imports, "upload_started", f"Import from {rules.label(source)}",
            target_id=connection_id,
            detail={"format": format_id, "files": len(entries),
                    "bytes": sum(e["size"] for e in entries)},
        )  # fmt: skip
        await remember(s, caller, idem, connection_id)
        row = await _upload(s, connection_id)
    return _view(row, importers.lifecycle)


# 2. Parts


async def put_part(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    upload_id: UUID,
    *,
    file_index: int,
    n: int,
    data: bytes,
    sha256: str | None = None,
) -> PartReceived:
    """Stores one part. Idempotent: the same bytes again change nothing. Two different
    contents for one part are never both trusted: the later one is refused, and when they
    raced, the part is forgotten so the uploader sends it again. `sha256` is the uploader's
    hash of the part: checked when given; left out by a browser that can't hash (a page on
    plain HTTP), when the part is kept under the hash the server computes itself."""
    require(caller, Action.settings)
    got = hashlib.sha256(data).hexdigest()
    if sha256 is not None:
        said = sha256.strip().lower()
        if not _SHA.match(said):
            raise Invalid("Send the part's SHA-256 (64 hex characters) in X-Content-SHA256.")
        if got != said:
            raise Invalid("The part doesn't match its X-Content-SHA256. Send it again.")
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _upload(s, upload_id)
    settings = row["settings"]
    entry = _entry(settings, file_index)
    if n < 0 or n >= entry.parts:
        raise NotFound("No such part.")
    if len(data) != entry.part_length(n):
        raise Invalid(f"Part {n} of {entry.name} must be {entry.part_length(n)} bytes long.")
    recorded = ((settings["files"][file_index].get("received")) or {}).get(str(n))
    if recorded == got:
        return PartReceived(file_index, n, got, True)
    if row["state"] == "closed":
        raise Conflict("This upload was abandoned. Start a new one.")
    if files_rules.upload_state(settings) != "receiving":
        raise Conflict("This upload is being checked or is complete; its parts can't change.")
    if recorded is not None:
        raise Conflict(
            "This part was already received with other bytes. Abandon the upload and start again."
        )
    prefix = str(settings["upload"]["prefix"])
    await importers.store.put(
        files_rules.part_key(prefix, file_index, n), data, content_type="application/octet-stream"
    )
    async with workspace_session(sm, ws) as s:
        locked = await _upload(s, upload_id, lock=True)
        now_said = ((locked["settings"]["files"][file_index].get("received")) or {}).get(str(n))
        if now_said is None:
            if not await repo.set_part(s, upload_id, file_index, n, got, _now()):
                raise Conflict("This upload is no longer receiving parts.")
            return PartReceived(file_index, n, got, False)
        if now_said == got:
            return PartReceived(file_index, n, got, True)
        # Another request stored other bytes for this part at the same time: neither copy can
        # be trusted (the object holds whichever was written last).
        await repo.drop_part(s, upload_id, file_index, n)
    raise Conflict("Two different contents were sent for this part at once. Send it again.")


def _entry(settings: Mapping[str, Any], file_index: int) -> FileEntry:
    found = settings.get("files") or []
    if file_index < 0 or file_index >= len(found):
        raise NotFound("No such file in this upload.")
    f = found[file_index]
    return FileEntry(str(f["name"]), int(f["size"]), int(f["parts"]), int(f["part_size"]))


# 3. Status


async def upload_status(
    sm: Sessionmaker, importers: Importers, caller: Caller, upload_id: UUID
) -> UploadView:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        return _view(await _upload(s, upload_id), importers.lifecycle)


# 4. Complete


def _missing(settings: Mapping[str, Any]) -> list[str]:
    out = []
    for f in settings.get("files") or []:
        received = f.get("received") or {}
        gone = [n for n in range(int(f["parts"])) if str(n) not in received]
        if gone:
            shown = ", ".join(str(n) for n in gone[:10]) + (" ..." if len(gone) > 10 else "")
            out.append(f"{f['name']}: parts {shown}")
    return out


def _check(importers: Importers, settings: Mapping[str, Any], loop: asyncio.AbstractEventLoop,
           ) -> tuple[list[str], Validation]:  # fmt: skip
    """Reads every file once (blocking: in a thread): its SHA-256 (each part checked against
    the SHA-256 it was received with), then the format's own check."""
    fmt = file_format(str(settings.get("format") or ""))
    if fmt is None:
        problem = FileProblem("", "This export format isn't available on this server.")
        return [], Validation(problems=[problem])
    opened = OpenedSet.on_loop(
        importers.store, loop, prefix=str(settings["upload"]["prefix"]),
        files=settings.get("files") or [], limits=importers.limits,
    )  # fmt: skip
    try:
        hashes = [opened.sha256(i) for i in range(len(opened.files))]
        withsha = [
            FileEntry(f.name, f.size, f.parts, f.part_size, f.kind, h)
            for f, h in zip(opened.files, hashes, strict=True)
        ]
        duplicates = files_rules.check_set(withsha)
        if duplicates:
            return hashes, Validation(problems=duplicates)
        checked = OpenedSet.on_loop(
            importers.store, loop, prefix=str(settings["upload"]["prefix"]),
            files=[{**raw, "sha256": h} for raw, h in zip(settings["files"], hashes, strict=True)],
            limits=importers.limits,
            accepted=frozenset(settings["upload"].get("accept") or []),
        )  # fmt: skip
        try:
            return hashes, fmt.validate(checked)
        finally:
            checked.close()
    except BadExport as exc:
        return [], Validation(problems=[exc.problem])
    except ObjectMissing:
        problem = FileProblem(
            "", "A part is no longer stored. Abandon this upload and start again."
        )
        return [], Validation(problems=[problem])
    finally:
        opened.close()


# Uploads up to this size are checked inside the request (about 2 s); larger ones by the
# worker (1.F1: 2 GiB took 14 s, so 20 GiB could pass a proxy's 60 s timeout).
INLINE_CHECK_BYTES = 256 * 1024 * 1024
CHECK_LEASE_SECONDS = 30 * 60  # a check the worker started but didn't finish is retried
CHECK_ATTEMPTS = 3  # worker checks of one upload that may fail before it goes back


@dataclass(frozen=True)
class _Actor:
    """Who completed the upload: the caller (inline) or, for the worker, the member who
    asked, read back from the upload."""

    member_id: UUID | None
    caller: Caller | None = None


async def complete_upload(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    upload_id: UUID,
    idem: Idempotency | None = None,
    accept: Sequence[str] = (),
) -> UploadView:
    """Checks the whole upload. Without problems it becomes usable (`complete`): the history
    and the audit log say it was connected, as for an API source. With problems, they are
    kept on the upload (see `upload_status`) and the call is refused with the first ones.
    An upload over `INLINE_CHECK_BYTES` is only queued (`checking`): the worker checks it
    and the client polls `upload_status` until it is `complete` or back to `receiving`
    with its problems. `accept`: problems (by `code`) the Admin chose to continue past; they
    are kept on the upload, so the worker's check reads them too."""
    require(caller, Action.settings)
    chosen = _accepted_codes(accept)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            found = await _upload(s, earlier)
            if earlier != upload_id or files_rules.upload_state(found["settings"]) in (
                "complete", "checking",
            ) or found["state"] == "closed":  # fmt: skip
                return _view(found, importers.lifecycle)
            assert idem is not None
            idem.replayed = False  # not finished: this retry checks it again
        row = await _upload(s, upload_id)
        # Completing is safe to repeat and always about this upload: the key is kept with
        # its claim, so a retry after a refusal (a missing part, problems) can use it again
        # and gets the upload as it is then.
        await remember(s, caller, idem, upload_id)
    if row["state"] == "closed":
        raise Conflict("This upload was abandoned. Start a new one.")
    settings = row["settings"]
    if files_rules.upload_state(settings) in ("complete", "checking"):
        return _view(row, importers.lifecycle)
    missing = _missing(settings)
    if missing:
        raise Invalid("Some parts haven't arrived yet: " + "; ".join(missing[:5]) + ".")
    if chosen:
        settings = await _remember_accepted(sm, ws, upload_id, chosen)
    if sum(int(f["size"]) for f in settings["files"]) > INLINE_CHECK_BYTES:
        return await _queue_check(sm, importers, caller, upload_id, settings, idem)
    loop = asyncio.get_running_loop()
    hashes, validation = await in_file_thread(_check, importers, settings, loop)
    ok, found = await _finish(
        sm, importers, ws, upload_id, settings, hashes, validation,
        _Actor(caller.member_id, caller), idem,
    )  # fmt: skip
    if not ok:  # the problems as saved (`_finish` may add one: another Zendesk account)
        saved = (found["settings"].get("validation") or {}).get("problems") or []
        raise Invalid(_said(list(saved), "The upload has problems:"))
    return _view(found, importers.lifecycle)


def _accepted_codes(accept: Sequence[str]) -> frozenset[str]:
    codes = frozenset(accept)
    unknown = sorted(codes - files_rules.ACCEPTABLE_CODES)
    if unknown:
        raise Invalid("These problems can't be continued past: " + ", ".join(unknown[:5]) + ".")
    return codes


async def _remember_accepted(
    sm: Sessionmaker, ws: UUID, upload_id: UUID, codes: frozenset[str]
) -> Mapping[str, Any]:
    """Keeps the Admin's choice on the upload (its `settings`, no table) and returns the
    settings as they are now."""
    async with workspace_session(sm, ws) as s:
        locked = await _upload(s, upload_id, lock=True)
        now = locked["settings"]
        if locked["state"] == "closed":
            raise Conflict("This upload was abandoned. Start a new one.")
        kept: dict[str, Any] = dict(now)
        if files_rules.upload_state(now) in ("complete", "checking"):
            return kept  # already checked: the choice no longer matters
        have = set(now["upload"].get("accept") or [])
        if codes <= have:
            return kept
        kept["upload"] = {**now["upload"], "accept": sorted(have | codes)}
        if not await repo.put_settings(s, upload_id, kept):
            raise Conflict("This upload was abandoned. Start a new one.")
        return kept


async def _queue_check(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    upload_id: UUID,
    settings: Mapping[str, Any],
    idem: Idempotency | None,
) -> UploadView:
    async with workspace_session(sm, caller.workspace_id) as s:
        locked = await _upload(s, upload_id, lock=True)
        now = locked["settings"]
        if locked["state"] == "closed":
            raise Conflict("This upload was abandoned. Start a new one.")
        if files_rules.upload_state(now) in ("complete", "checking"):
            return _view(locked, importers.lifecycle)
        if [f.get("received") for f in now["files"]] != [
            f.get("received") for f in settings["files"]
        ]:
            raise Conflict("Parts changed while the upload was being completed. Complete it again.")
        check = {"by": str(caller.member_id), "at": _now(), "lease_until": ""}
        updated = {**now, "upload": {**now["upload"], "state": "checking", "check": check}}
        if not await repo.put_settings(s, upload_id, updated):
            raise Conflict("This upload was abandoned. Start a new one.")
        found = await _upload(s, upload_id)
    return _view(found, importers.lifecycle)


async def check_due(sm: Sessionmaker, importers: Importers, *, budget: float = 60.0) -> int:
    """The worker's part of completing big uploads (1.F1): checks the uploads waiting in
    `checking`, one at a time, starting new ones only within `budget` seconds (a check, once
    started, runs to its end). Returns how many were checked."""
    deadline = time.monotonic() + budget
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    done = 0
    for ws in workspace_ids:
        while time.monotonic() < deadline:
            lease = datetime.now(UTC) + timedelta(seconds=CHECK_LEASE_SECONDS)
            async with workspace_session(sm, ws) as s:
                upload_id = await repo.claim_upload_check(s, _now(), lease.isoformat())
                row = await _upload(s, upload_id) if upload_id is not None else None
            if upload_id is None or row is None:
                break
            settings = row["settings"]
            check = settings["upload"].get("check") or {}
            by = check.get("by")
            hashes: list[str] = []
            if int(check.get("attempts") or 0) > CHECK_ATTEMPTS:
                # Failed every time: back to the Admin, never re-read for ever (final
                # pre-push review).
                problem = FileProblem("", "The upload couldn't be checked. Upload it again, "
                                          "or contact support if it keeps happening.")  # fmt: skip
                validation = Validation(problems=[problem])
            else:
                try:
                    loop = asyncio.get_running_loop()
                    hashes, validation = await in_file_thread(_check, importers, settings, loop)
                except Exception as exc:  # retried when the lease ends, up to CHECK_ATTEMPTS
                    logger.error("upload check failed: %s", type(exc).__name__,
                                 extra={"event": "import"})  # fmt: skip
                    break  # one try per pass: the next workspace, this one after its lease
            try:
                await _finish(
                    sm, importers, ws, upload_id, settings, hashes, validation,
                    _Actor(UUID(by) if by else None), None,
                )  # fmt: skip
            except Conflict as exc:  # abandoned or changed meanwhile: nothing to save
                logger.info("upload check not saved: %s", exc, extra={"event": "import"})
            done += 1
    return done


async def _finish(
    sm: Sessionmaker,
    importers: Importers,
    ws: UUID,
    upload_id: UUID,
    settings: Mapping[str, Any],
    hashes: list[str],
    validation: Validation,
    actor: _Actor,
    idem: Idempotency | None,
) -> tuple[bool, Mapping[Any, Any]]:
    """Saves a check's result: `complete` (with the connected event and audit entry), or
    the problems with the upload back to `receiving`."""
    async with workspace_session(sm, ws) as s:
        locked = await _upload(s, upload_id, lock=True)
        now = locked["settings"]
        if locked["state"] == "closed":
            raise Conflict("This upload was abandoned. Start a new one.")
        if files_rules.upload_state(now) == "complete":
            return True, locked
        if [f.get("received") for f in now["files"]] != [
            f.get("received") for f in settings["files"]
        ]:
            raise Conflict("Parts changed while the upload was being checked. Complete it again.")
        updated = dict(now)
        updated["files"] = [
            {**f, "sha256": hashes[i] if i < len(hashes) else "",
             "kind": str(validation.kinds.get(i, f.get("kind") or ""))}
            for i, f in enumerate(now["files"])
        ]  # fmt: skip
        if now.get("format") == intercom_account.EXPORT_FORMAT:
            validation = settle_account(validation, now)  # Phase I-2/I-3: its workspace
        if now.get("format") == gorgias_account.EXPORT_FORMAT:
            validation = gorgias_account.settle_account(validation, now)  # Phase G-2
        if now.get("format") in (intercom_account.EXPORT_FORMAT, gorgias_account.EXPORT_FORMAT):
            if not validation.problems:
                validation = await _seen_before(s, upload_id, locked["source"], hashes,
                                                validation)  # fmt: skip
        try:  # one Zendesk account per workspace (D-18, zendesk_account.py)
            probe = {**now, "validation": validation.as_json()}
            if not validation.problems:
                await zendesk_account.check(s, ws, upload_id, locked["source"], probe)
                await intercom_account.check(s, ws, upload_id, locked["source"], probe)
                await gorgias_account.check(s, ws, upload_id, locked["source"], probe)
        except (zendesk_account.AccountClash, intercom_account.AccountClash,
                gorgias_account.AccountClash) as exc:  # fmt: skip
            validation = replace(validation, problems=[FileProblem("", str(exc))])
        updated["validation"] = validation.as_json()
        ok = not validation.problems
        upload = {k: v for k, v in now["upload"].items() if k != "check"}
        upload["state"] = "complete" if ok else "receiving"
        if ok:
            upload["completed_at"] = _now()
        updated["upload"] = upload
        await repo.put_settings(s, upload_id, updated)
        if ok:
            counts = dict(validation.counts)
            await repo.add_event(
                s, ws, upload_id, "connected", member_id=actor.member_id,
                detail={"source": locked["source"], "format": now.get("format"),
                        "files": len(now["files"]), "counts": counts},
            )  # fmt: skip
            target = f"Import from {rules.label(locked['source'])}"
            detail = {"format": now.get("format"), "counts": counts}
            if actor.caller is not None:
                await audit.record(
                    s, actor.caller, Area.imports, "connected", target,
                    target_id=upload_id, detail=detail,
                )  # fmt: skip
            else:
                name = await audit_repo.member_name(s, actor.member_id) if actor.member_id else None
                await audit_repo.append(
                    s, ws, at=datetime.now(UTC), actor_id=actor.member_id,
                    actor_name=name or "Import worker", ip=None, area=Area.imports.value,
                    action="connected", target=target, target_id=upload_id, detail=detail,
                )  # fmt: skip
        found = await _upload(s, upload_id)
    return ok, found


async def _seen_before(
    s: Any, upload_id: UUID, source: str, hashes: Sequence[str], validation: Validation
) -> Validation:
    """A warning when files of this upload were uploaded (and run) before: importing them
    again is harmless (every record already imported is skipped), so it is not refused."""
    mine = {h for h in hashes if h}
    if not mine:
        return validation
    rows = await repo.connections_with_runs(s, source, other_than=upload_id)
    again = 0
    for r in rows:
        theirs = {str(f.get("sha256") or "") for f in (r["settings"] or {}).get("files") or []}
        again += len(mine & theirs)
        mine -= theirs
    if not again:
        return validation
    note = (f"{again} of these files were imported before (same contents): their records "
            "are skipped as already imported.")  # fmt: skip
    return replace(validation, warnings=[*validation.warnings, note])


# 5. Abandon


async def abandon_upload(
    sm: Sessionmaker, importers: Importers, caller: Caller, upload_id: UUID
) -> None:
    """Deletes the parts and closes the connection; its history stays. Again on an abandoned
    upload: nothing more happens. Refused while a run of it is in progress."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _upload(s, upload_id, lock=True)
        if await repo.active_run(s, upload_id) is not None:
            raise Conflict("A run is in progress on this upload.")
        keys = files_rules.stored_keys(row["settings"])
        if await repo.close_connection(s, upload_id):
            await repo.add_event(
                s, ws, upload_id, "credentials_deleted", member_id=caller.member_id,
                detail={"files": len(row["settings"].get("files") or []), "reason": "abandoned"},
            )  # fmt: skip
            await audit.record(
                s, caller, Area.imports, "upload_abandoned",
                f"Import from {rules.label(row['source'])}", target_id=upload_id,
            )  # fmt: skip
    # Again on an abandoned upload too: deleting a part that is gone is not an error, and a
    # part a storage hiccup left behind the first time goes now.
    await discard_files(importers.store, keys)
    forget_index(row["settings"])  # this host's lookup cache of names and emails, if any
    forget_intercom_index(row["settings"])
    forget_gorgias_index(row["settings"])
