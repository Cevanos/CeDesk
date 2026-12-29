"""The import framework (md M1-M8, section 8.2): connect, discover, dry run, run.

- **Connect** (Admin): a source's credentials are sealed in the database (bound to the
  connection) and deleted when the run ends without "keep syncing". A CSV file is uploaded
  to the object store instead and deleted the same way.
- **Discover**: counts, and each source group with the team it probably maps to.
- **Dry run**: saves nothing; says what will be created, what is already here, and warns
  ("No team picked for ...").
- **Run** (the worker, `run_due`): contacts, then tickets, then articles, then saved
  replies. Each page is one transaction that also saves the cursor, so a crash resumes at
  the page it was on. A slice lasts `BUDGET_SECONDS`, then the worker's other work gets its
  turn and the run goes on next pass. A 429 pauses the run for the source's Retry-After.

**One record never stops a run** (audit P0-2): a ticket the source deleted after listing it
(a 404 on its messages) is left out, written to `hd_import_failure` (`not_found`) in the same
transaction as the page and its cursor, and the rest of the page goes on. A temporary error
(a 5xx, a timeout) retries the page with exponential backoff and jitter (`RetryPolicy`,
never less than the source's Retry-After); the count of tries is kept on the run
(`retry_attempts`), so a worker restart doesn't reset it. When the tries run out, one last try
isolates the records that keep failing (noted as `temporary`, their files kept as links) and
saves the rest; a page that still can't be read stops the run with a message that says so,
and its cursor never moves past it. Refused credentials and other permanent errors still stop
the run at once; a record imported later (an import run again, a sync look) resolves its
failure.

What an imported ticket is (md 8.2 step 5): its own dates, status, tags, custom fields and
CSAT; `source` and `source_id` (so running again creates no duplicates); the tag
`imported-<source>`; a first system line saying where it came from. Triage and card
redaction run; **rules, routing, notifications, outbox events and webhooks do not**. Agents
are matched by email; one who isn't in CeDesk keeps their name on their messages and the
ticket stays unassigned. Ticket numbers are reserved a batch at a time in their own short
transaction, so writing a batch never holds the counter that live tickets need.

**Files** (md 8.2 step 5): a message's attachments are copied to the object store, in the
same way as a file in a customer's email (the virus scan sees them like any other). They are
fetched and stored *before* the page's transaction opens, so no transaction waits on a
download; if the page then fails, the copies are deleted. A file over 25 MB, or one the
source no longer serves, is kept as a link in a system line under its message.

**Keep syncing until go-live** (M9): a run started with `sync` doesn't delete the
credentials when its first import ends. It stays `done` with `sync_on`, and the worker asks
the source "what changed since the last look" every 5 minutes (`run_due`, the same pass that
does imports): a new ticket is imported, a ticket already here gets only its new messages
(found by their source ids), its new status, its owner and team when the source names ones
CeDesk knows, and the tags it gained. An import run again does the same for every ticket
already here, so changes made in the source between two imports aren't lost. `sync-now`
makes the next look due at once; `sync-stop` turns it off and deletes the credentials.
"""

import asyncio
import contextlib
import itertools
import json
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.crypto import CannotOpen, Sealer
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import companies as company_rules
from cedesk.helpdesk.domain import import_fields as plan_rules
from cedesk.helpdesk.domain import import_files as file_rules
from cedesk.helpdesk.domain import import_lifecycle as life
from cedesk.helpdesk.domain import import_map as map_rules
from cedesk.helpdesk.domain import import_oauth as oauth_rules
from cedesk.helpdesk.domain import import_readiness as readiness
from cedesk.helpdesk.domain import import_verify as verify
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain import paging
from cedesk.helpdesk.domain import saved_replies as reply_rules
from cedesk.helpdesk.domain.attachments import clean_mime, clean_name, object_key
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.import_files import BadExport
from cedesk.helpdesk.domain.imports import (
    Article,
    ChangeSource,
    Contact,
    FileSource,
    LeaseLost,
    Message,
    RateLimited,
    Reply,
    SourceConnector,
    SourceError,
    Ticket,
)
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.portal import normalise_email
from cedesk.helpdesk.repo import archive as archive_repo
from cedesk.helpdesk.repo import attachments as attach_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import companies as company_repo
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.repo import saved_replies as reply_repo
from cedesk.helpdesk.repo import ticket_tools as tools_repo
from cedesk.helpdesk.repo import tickets as ticket_repo
from cedesk.helpdesk.service import audit, sla, triage
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound, TooLarge, Unavailable
from cedesk.helpdesk.service.idempotency import Idempotency, begin, remember
from cedesk.helpdesk.service.imports import (
    api_accounts,
    field_plan,
    gorgias_account,
    gorgias_parse,
    intercom_account,
    zendesk_account,
)
from cedesk.helpdesk.service.imports import gorgias_export as _gorgias_export  # registers it
from cedesk.helpdesk.service.imports import intercom_export as _intercom_export  # registers it
from cedesk.helpdesk.service.imports import zendesk_export as _zendesk_export  # registers it
from cedesk.helpdesk.service.imports.connectors import build_connector
from cedesk.helpdesk.service.imports.csv_source import MAX_BYTES, BadFile, CsvConnector
from cedesk.helpdesk.service.imports.file_source import open_file_source
from cedesk.helpdesk.service.imports.oauth_tokens import Coordinate, OAuthApp, Renew
from cedesk.helpdesk.service.members import require
from cedesk.storage import ObjectMissing, ObjectStore

logger = logging.getLogger("cedesk.imports")

Build = Callable[[str, Mapping[str, Any], str | None], Awaitable[SourceConnector]]
Row = RowMapping


@dataclass(frozen=True)
class Importers:
    """What the framework needs from outside: the sealer for stored credentials, the object
    store for uploaded files, and how a source's connector is built (replaced in tests)."""

    sealer: Sealer
    store: ObjectStore
    build: Build
    retry: rules.RetryPolicy = field(default_factory=rules.RetryPolicy)
    limits: file_rules.Limits = field(default_factory=file_rules.Limits)
    lifecycle: life.Policy = field(default_factory=life.Policy)
    # `CEDESK_IMPORT_ZENDESK_EXPORT`: offer the Zendesk export importer (import plan Phase 3).
    # Off: starting an upload in its format is refused; the API importer is not affected.
    zendesk_export: bool = False
    # `CEDESK_IMPORT_INTERCOM_EXPORT`: offer the Intercom export importer (Intercom plan I-3).
    # Off: starting an upload in its format is refused; the Intercom API importer is not
    # affected.
    intercom_export: bool = False
    # `CEDESK_IMPORT_GORGIAS_EXPORT`: offer the Gorgias export importer (Gorgias plan G-4).
    # Off: starting an upload in its format is refused; the Gorgias API importer is not
    # affected.
    gorgias_export: bool = False
    # CeDesk's own OAuth apps at Help Scout, HubSpot and Zoho Desk (`CEDESK_IMPORT_<SOURCE>_
    # CLIENT_ID` / `_SECRET`, remaining importers plan): what renews an OAuth connection's
    # tokens. A source without one is connected only the legacy way.
    oauth_apps: Mapping[str, OAuthApp] = field(default_factory=dict)


def oauth_apps(settings: Any) -> dict[str, OAuthApp]:
    """The OAuth apps configured in `Settings` (a source with no id or no secret: none)."""
    out: dict[str, OAuthApp] = {}
    for source in oauth_rules.SOURCES:
        client_id = str(getattr(settings, f"import_{source}_client_id", "") or "").strip()
        secret = getattr(settings, f"import_{source}_client_secret", None)
        value = secret.get_secret_value().strip() if secret is not None else ""
        if client_id and value:
            out[source] = OAuthApp(client_id, value)
    return out


def lifecycle_policy(settings: Any) -> life.Policy:
    """How long connections keep credentials and files, from `Settings.import_*_days/hours`
    (import plan Phase 2; raises ValueError on a bad combination, so a bad setting stops the
    process at start)."""
    return life.Policy(
        unused=timedelta(days=settings.import_unused_days),
        upload_abandon=timedelta(hours=settings.import_upload_abandon_hours),
        failed_keep=timedelta(days=settings.import_failed_keep_days),
        sync_stale=timedelta(days=settings.import_sync_stale_days),
        sync_warn=timedelta(days=settings.import_sync_warn_days),
        sync_max=timedelta(days=settings.import_sync_max_days),
    )


def retry_policy(settings: Any) -> rules.RetryPolicy:
    """The import retry policy from `Settings.import_retry_*` (raises ValueError when the cap
    is under the base, so a bad setting stops the process at start)."""
    return rules.RetryPolicy(
        attempts=settings.import_retry_attempts,
        base_seconds=settings.import_retry_base_seconds,
        max_seconds=settings.import_retry_max_seconds,
    )


def file_limits(settings: Any) -> file_rules.Limits:
    """The limits of uploaded export files from `Settings.import_*` (raises ValueError on a
    bad combination, so a bad setting stops the process at start)."""
    return file_rules.Limits(
        part_bytes=settings.import_upload_part_bytes,
        upload_max_bytes=settings.import_upload_max_bytes,
        zip_max_members=settings.import_zip_max_members,
        zip_max_ratio=settings.import_zip_max_ratio,
        zip_max_uncompressed=settings.import_zip_max_uncompressed,
    )


def make_importers(
    secret_key: str,
    store: ObjectStore,
    build: Build | None = None,
    retry: rules.RetryPolicy | None = None,
    limits: file_rules.Limits | None = None,
    lifecycle: life.Policy | None = None,
    zendesk_export: bool = False,
    intercom_export: bool = False,
    gorgias_export: bool = False,
    oauth_apps: Mapping[str, OAuthApp] | None = None,
) -> Importers:
    chosen = limits or file_rules.Limits()
    apps = dict(oauth_apps or {})

    async def default(
        source: str, settings: Mapping[str, Any], secret: str | None
    ) -> SourceConnector:
        # Uploaded export files first (import plan Phase 1): a file-mode connection may carry
        # any source's name; then a CSV file; then the source's API.
        if file_rules.is_file_mode(settings):
            return await open_file_source(store, settings, chosen, source)
        if source == "csv":
            return await CsvConnector.load(store, settings)
        return await build_connector(source, settings, secret, oauth_apps=apps)

    return Importers(
        Sealer(secret_key), store, build or default, retry or rules.RetryPolicy(), chosen,
        lifecycle or life.Policy(), zendesk_export, intercom_export, gorgias_export, apps,
    )  # fmt: skip


def _bound(workspace_id: UUID, connection_id: UUID) -> str:
    return f"{workspace_id}:import:{connection_id}:credentials"


# Views


@dataclass(frozen=True)
class ConnectionView:
    id: UUID
    source: str
    label: str
    state: str
    credentials_hint: str | None
    created_at: datetime
    # Import plan Phase 2: whether credentials are stored, and until when (L-2..L-6).
    credentials_stored: bool = False
    credentials_until: datetime | None = None
    files_until: datetime | None = None
    sync_warn_at: datetime | None = None
    sync_extensions: int = 0
    # Import plan Phase 4: what "Test connection" found (sources that can tell).
    credential_kind: str | None = None
    credential_admin: bool | None = None
    permissions: tuple[tuple[str, bool], ...] = ()
    credential_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class GroupView:
    external_id: str
    name: str
    suggested_team_id: UUID | None
    suggested_team: str | None


@dataclass(frozen=True)
class Discovery:
    counts: rules.Counts
    group_name: str
    groups: list[GroupView]
    status_map: Mapping[str, str]
    warnings: list[str]
    # Import plan Phase 4: statuses the source defines that need the Admin's mapping.
    statuses: list[rules.SourceStatus] = field(default_factory=list)


@dataclass(frozen=True)
class DryRun:
    will_create: dict[str, int]
    already_imported: dict[str, int]
    warnings: list[str]
    # Phase 5: every custom field the source defines, with its outcome (empty: none known)
    fields: list[plan_rules.Outcome] = field(default_factory=list)


@dataclass(frozen=True)
class RunView:
    id: UUID
    connection_id: UUID
    source: str
    state: str
    kinds: list[str]
    counts: dict[str, Any]
    sync_on: bool
    started_at: datetime
    finished_at: datetime | None
    last_error: str | None
    last_sync_at: datetime | None = None
    retry_attempts: int = 0  # failed tries of the page it is on (P0-2)
    outcome: str = "in_progress"  # rules.OUTCOMES (P0-3)
    report: dict[str, Any] = field(default_factory=dict)
    open_checks: int = 0  # record checks with problems, not accepted (PDF 04)
    signed_off_at: datetime | None = None
    signed_off_by_id: UUID | None = None
    signed_off_by: str | None = None
    sign_off_note: str | None = None
    accepted_exceptions: int | None = None


@dataclass(frozen=True)
class FailureView:
    id: UUID
    kind: str
    external_id: str
    category: str
    attempts: int
    last_error: str
    first_failed_at: datetime
    last_failed_at: datetime
    status: str
    resolved_at: datetime | None
    resolved_by_id: UUID | None = None


@dataclass(frozen=True)
class FailurePage:
    failures: list[FailureView]
    next_cursor: str | None


@dataclass(frozen=True)
class HistoryItem:
    id: UUID
    connection_id: UUID
    source: str
    account: str
    result: str  # running | finished | syncing | failed
    started_by_id: UUID | None
    started_by: str | None
    started_at: datetime
    finished_at: datetime | None
    kinds: list[str]
    counts: dict[str, Any]
    sync_on: bool
    last_sync_at: datetime | None
    last_error: str | None
    signed_off_at: datetime | None = None
    signed_off_by_id: UUID | None = None
    signed_off_by: str | None = None


@dataclass(frozen=True)
class HistoryPage:
    runs: list[HistoryItem]
    next_cursor: str | None


def result_word(state: str, sync_on: bool) -> str:
    """What an Admin reads for a run: `running` covers queued and running."""
    if state == "failed":
        return "failed"
    if state == "done":
        return "syncing" if sync_on else "finished"
    return "running"


# Each record a page counts lands in one of these: a ticket already here that changed moves
# from `skipped` to `updated`; `incomplete` ones are also `created` or `updated`.
ACCOUNTED: tuple[str, ...] = ("created", "updated", "skipped", "failed")


def run_report(row: Mapping[Any, Any]) -> dict[str, Any]:
    """What a run brought and what it couldn't, for the Admin (P0-3): the open failures
    (listed one by one by `run_failures`), what was cut, linked or replaced (`losses`, each
    with its meaning), the source's warnings, and the source's own counts against what was
    imported (`reconciliation`: a positive `difference` is records the source counted that
    the run neither imported nor found already here nor noted)."""
    counts: Mapping[str, Any] = row["counts"] or {}
    losses = {k: int(v) for k, v in (counts.get("losses") or {}).items() if v}
    found = counts.get("discovered") or {}
    reconciliation: dict[str, Any] = {}
    for kind in row["options"].get("kinds", rules.KINDS):
        mine = counts.get(kind) or {}
        accounted = sum(int(mine.get(k) or 0) for k in ACCOUNTED)
        source = found.get(kind) if isinstance(found, Mapping) else None
        reconciliation[kind] = {
            "in_source": source,
            "accounted_for": accounted,
            "difference": None if source is None else max(0, int(source) - accounted),
        }
    return {
        "open_failures": int(row.get("open_failures") or 0),
        "losses": [{"key": k, "count": n, "meaning": rules.LOSS_KEYS.get(k, k)}
                   for k, n in sorted(losses.items())],
        "warnings": list(counts.get("warnings") or []),
        "reconciliation": reconciliation,
    }  # fmt: skip


def counts_unknown(row: Mapping[Any, Any]) -> bool:
    """The run asked the source for its counts and never got them: what was imported can't be
    compared, so the run is never `complete` and the cutover can't say the counts match. A
    run from before the counts were asked has no `discovered` at all: left as it was."""
    counts: Mapping[str, Any] = row["counts"] or {}
    return "discovered" in counts and counts["discovered"] is None


def _outcome(row: Mapping[Any, Any], report: Mapping[str, Any]) -> str:
    losses = {item["key"]: item["count"] for item in report["losses"]}
    gaps = sum(int(r["difference"] or 0) for r in report["reconciliation"].values())
    found = rules.outcome(row["state"], report["open_failures"], losses, gaps)
    if found == "complete" and counts_unknown(row):
        return "complete_with_exceptions"
    return found


def _run_view(row: Mapping[Any, Any]) -> RunView:
    report = run_report(row)
    return RunView(
        id=row["id"],
        connection_id=row["connection_id"],
        source=row["source"],
        state=row["state"],
        kinds=list(row["options"].get("kinds", rules.KINDS)),
        counts=dict(row["counts"]),
        sync_on=bool(row["sync_on"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        last_error=row["last_error"],
        last_sync_at=row["last_sync_at"],
        retry_attempts=int(row.get("retry_attempts") or 0),
        outcome=_outcome(row, report),
        report=report,
        open_checks=int(row.get("open_checks") or 0),
        signed_off_at=row.get("signed_off_at"),
        signed_off_by_id=row.get("signed_off_by"),
        signed_off_by=row.get("signed_off_by_name"),
        sign_off_note=row.get("sign_off_note"),
        accepted_exceptions=row.get("accepted_exceptions"),
    )


def _connection_view(
    row: Mapping[Any, Any],
    policy: life.Policy | None = None,
    runs: Sequence[Mapping[Any, Any]] = (),
) -> ConnectionView:
    """`policy` and `runs`: to show until when its credentials and files are kept."""
    shown = life.shown(row, runs, datetime.now(UTC), policy or life.Policy())
    return ConnectionView(
        id=row["id"],
        source=row["source"],
        label=row["label"],
        state=row["state"],
        credentials_hint=row["credentials_hint"],
        created_at=row["created_at"],
        credentials_stored=shown.credentials_stored,
        credentials_until=shown.credentials_until,
        files_until=shown.files_until,
        sync_warn_at=shown.sync_warn_at,
        sync_extensions=shown.sync_extensions,
        **_checked(row["settings"]),
    )


CHECK_KEY = "credential_check"  # where a connection keeps what its credentials' check found


def check_json(info: rules.AccountInfo) -> dict[str, Any]:
    """What the source said about the credentials, kept on the connection (never a secret:
    a kind, a yes/no and the names of the areas probed)."""
    return {
        "kind": info.credential_kind, "admin": info.admin,
        "permissions": [[name, ok] for name, ok in info.permissions],
        "notes": list(info.notes), "checked_at": datetime.now(UTC).isoformat(),
    }  # fmt: skip


def _checked(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    found = (settings or {}).get(CHECK_KEY)
    found = found if isinstance(found, dict) else {}
    return {
        "credential_kind": found.get("kind"),
        "credential_admin": found.get("admin"),
        "permissions": tuple((str(n), bool(ok)) for n, ok in found.get("permissions") or []),
        "credential_notes": tuple(str(n) for n in found.get("notes") or []),
    }


def connection_view(row: Mapping[Any, Any], policy: life.Policy | None = None) -> ConnectionView:
    """A connection as the API shows it (for the upload service)."""
    return _connection_view(row, policy)


async def get_connection(
    sm: Sessionmaker, importers: Importers, caller: Caller, connection_id: UUID
) -> ConnectionView:
    """One connection, with until when it keeps its credentials and files (Phase 2)."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await _connection(s, connection_id)
        runs = await repo.connection_runs(s, connection_id)
    return _connection_view(row, importers.lifecycle, runs)


async def extend_sync(
    sm: Sessionmaker, importers: Importers, caller: Caller, connection_id: UUID
) -> ConnectionView:
    """Keeps a syncing connection's credentials 30 days longer than its maximum (L-6).
    Audited. Only while the connection syncs, and at most `EXTENSIONS_MAX` times."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _connection(s, connection_id, lock=True)
        if row["state"] == "closed":
            raise Conflict("This connection was closed. Connect again.")
        if await repo.syncing_run(s, connection_id) is None:
            raise Conflict("This connection isn't syncing; there is nothing to extend.")
        if life.extensions(row["settings"]) >= life.EXTENSIONS_MAX:
            raise Conflict("This sync was extended as often as allowed. Connect again.")
        count = await repo.add_sync_extension(s, connection_id)
        if count is None:
            raise Conflict("This connection was closed. Connect again.")
        await audit.record(
            s, caller, Area.imports, "sync_extended", f"Import from {rules.label(row['source'])}",
            target_id=connection_id, detail={"extensions": count, "days": life.EXTENSION.days},
        )  # fmt: skip
        found = await _connection(s, connection_id)
        runs = await repo.connection_runs(s, connection_id)
    return _connection_view(found, importers.lifecycle, runs)


async def discard_files(store: ObjectStore, keys: Sequence[str]) -> None:
    """Deletes stored objects best effort (an unreferenced object is harmless)."""
    await _discard(store, keys)


# Talking to a source from a request: its failures become the API's


async def _asked[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except RateLimited:
        raise Unavailable(
            "The source is rate limiting this account. Try again in a minute."
        ) from None
    except SourceError as exc:
        raise (Invalid(str(exc)) if exc.permanent else Unavailable(str(exc))) from None
    except BadFile as exc:
        raise Invalid(str(exc)) from None
    except BadExport as exc:
        raise Invalid(str(exc.problem)) from None


async def _build(
    importers: Importers,
    workspace_id: UUID,
    row: Mapping[Any, Any],
    sm: Sessionmaker | None = None,
) -> SourceConnector:
    """The connector for a stored connection. Raises what the source or the sealer raises:
    the worker decides what that means for a run, a request turns it into an API error."""
    secret = None
    if row["credentials_sealed"] is not None:
        secret = importers.sealer.open(
            row["credentials_sealed"], bound_to=_bound(workspace_id, row["id"])
        )
    connector = await importers.build(row["source"], row["settings"], secret)
    refresher = getattr(connector, "oauth_refresher", None)
    if refresher is not None and sm is not None:
        refresher.set_coordinate(_coordinator(sm, importers, workspace_id, row["id"]))
    return connector


def _coordinator(
    sm: Sessionmaker, importers: Importers, workspace_id: UUID, connection_id: UUID
) -> Coordinate:
    """One OAuth renewal per connection at a time (`oauth_tokens` module notes): the row is
    locked, the credentials stored now are read again and handed to `renew`, and what it
    returns is sealed before the lock is let go. The source is asked inside this short
    transaction; nothing else the framework does holds this row while it asks a source."""
    bound_to = _bound(workspace_id, connection_id)
    closed = "This connection was closed and its credentials deleted. Connect again."

    async def coordinate(renew: Renew) -> Mapping[str, str]:
        async with workspace_session(sm, workspace_id) as s:
            row = await repo.connection(s, connection_id, lock=True)
            if row is None or row["state"] == "closed" or row["credentials_sealed"] is None:
                raise SourceError(closed, permanent=True)
            try:
                latest = json.loads(
                    importers.sealer.open(row["credentials_sealed"], bound_to=bound_to)
                )
            except CannotOpen as exc:
                raise SourceError(str(exc), permanent=True) from None
            renewed = dict(await renew(latest))
            if renewed != latest:
                sealed = importers.sealer.seal(json.dumps(renewed), bound_to=bound_to)
                if not await repo.replace_credentials(
                    s, connection_id, sealed=sealed, hint=_hint(renewed)
                ):
                    raise SourceError(closed, permanent=True)
            return renewed

    return coordinate


def _upload_finished(row: Mapping[Any, Any]) -> None:
    """An upload whose parts are still coming in can't be read, run or listed as ready."""
    state = file_rules.upload_state(row["settings"])
    if state == "checking":
        raise Conflict("This upload is still being checked. Try again when it is complete.")
    if state == "receiving":
        raise Conflict("This upload isn't complete yet. Send its last parts, then complete it.")


async def _open(
    importers: Importers,
    workspace_id: UUID,
    row: Mapping[Any, Any],
    sm: Sessionmaker | None = None,
) -> SourceConnector:
    _upload_finished(row)
    try:
        return await _asked(_build(importers, workspace_id, row, sm))
    except CannotOpen as exc:
        raise Invalid(str(exc)) from None
    except ObjectMissing:
        raise Invalid("The uploaded file is no longer stored. Upload it again.") from None


async def open_connector(
    importers: Importers,
    workspace_id: UUID,
    row: Mapping[Any, Any],
    sm: Sessionmaker | None = None,
) -> SourceConnector:
    """Open a stored connection for another import service. `sm`: where an OAuth
    connection's renewed tokens are saved (without it they live only as long as the
    connector)."""
    return await _open(importers, workspace_id, row, sm)


def _hint(credentials: Mapping[str, Any]) -> str | None:
    """The last 4 characters of the secret (never of an email address), to tell keys apart.
    None for an OAuth connection: its tokens change with every renewal."""
    if oauth_rules.is_oauth(credentials):
        return None
    for name in ("token", "api_key", "app_secret", "client_id", "access_token"):
        value = credentials.get(name)
        if isinstance(value, str) and value:
            return value[-4:]
    return None


# Connect (Admin)


async def connect(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    *,
    source: str,
    settings: Mapping[str, Any],
    credentials: Mapping[str, Any],
    idem: Idempotency | None = None,
) -> ConnectionView:
    """Checks the credentials with the source, then keeps them sealed. With an
    `Idempotency-Key`, a repeat returns the connection the first one made."""
    require(caller, Action.settings)
    if source not in rules.AVAILABLE_SOURCES:
        raise Invalid("Pick one of: " + ", ".join(rules.AVAILABLE_SOURCES) + ".")
    ws, connection_id = caller.workspace_id, uuid4()
    secret = json.dumps(dict(credentials))
    # What the server itself keeps in settings can't come from the caller (Phase 4).
    settings = {k: v for k, v in settings.items() if k not in SERVER_KEYS and k not in FILE_KEYS}
    connector = await _asked(importers.build(source, settings, secret))
    info = await _asked(connector.check())
    if info.credential_kind is not None or info.permissions:
        settings = {**settings, CHECK_KEY: check_json(info)}
    settings = intercom_account.bound(settings, info.account_id) or settings  # Phase I-2
    if source == gorgias_account.SOURCE:  # a renamed Gorgias account (Phase G-2)
        renamed = gorgias_account.answered_differs(settings, info.name)
        if renamed:
            raise Conflict(renamed)
    settings = api_accounts.bound(source, settings, info.account_id) or settings
    sealed = importers.sealer.seal(secret, bound_to=_bound(ws, connection_id))
    async with workspace_session(sm, ws) as s:
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            row = await repo.connection(s, earlier)
        else:
            try:  # one Intercom workspace / Gorgias account per CeDesk workspace
                await intercom_account.check(s, ws, connection_id, source, settings)
                await gorgias_account.check(s, ws, connection_id, source, settings)
                await api_accounts.check(s, ws, connection_id, source, settings)
            except (
                intercom_account.AccountClash,
                gorgias_account.AccountClash,
                api_accounts.AccountClash,
            ) as exc:
                raise Conflict(str(exc)) from None
            await repo.insert_connection(
                s, connection_id=connection_id, workspace_id=ws, source=source,
                label=info.name[:200] or rules.label(source), settings=settings, sealed=sealed,
                hint=_hint(credentials), created_by=caller.member_id,
            )  # fmt: skip
            await repo.add_event(
                s, ws, connection_id, "connected", member_id=caller.member_id,
                detail={"source": source, "account": info.name[:200]},
            )  # fmt: skip
            await audit.record(
                s, caller, Area.imports, "connected", f"Import from {rules.label(source)}",
                target_id=connection_id, detail={"account": info.name[:200]},
            )  # fmt: skip
            await remember(s, caller, idem, connection_id)
            row = await repo.connection(s, connection_id)
    assert row is not None
    return _connection_view(row, importers.lifecycle)


async def update_credentials(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    connection_id: UUID,
    *,
    credentials: Mapping[str, Any],
) -> ConnectionView:
    """New credentials for an open connection (the source refused the old ones: a revoked
    key, an expired token), so a run that failed on that can be resumed. They are checked
    with the source first and must reach the same account the connection was made for: a
    run never mixes two accounts. Nothing else changes (settings, runs); the history and the
    audit log record it, never the credentials."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await repo.connection(s, connection_id)
    if row is None:
        raise NotFound("No such connection.")
    if file_rules.is_file_mode(row["settings"]):
        raise Conflict("Uploaded files have no credentials. Upload the files again.")
    if row["source"] == "csv":
        raise Conflict("A CSV file has no credentials. Upload the file again.")
    if row["state"] == "closed":
        raise Conflict("This connection was closed and its credentials deleted. Connect again.")
    secret = json.dumps(dict(credentials))
    connector = await _asked(importers.build(row["source"], row["settings"], secret))
    info = await _asked(connector.check())
    refused = _credentials_refused(row, info)
    if refused:
        raise Conflict(refused)
    sealed = importers.sealer.seal(secret, bound_to=_bound(ws, connection_id))
    async with workspace_session(sm, ws) as s:
        locked = await repo.connection(s, connection_id, lock=True)
        if locked is None or not await repo.replace_credentials(
            s, connection_id, sealed=sealed, hint=_hint(credentials)
        ):
            raise Conflict("This connection was closed and its credentials deleted. Connect again.")
        settings = dict(locked["settings"] or {})
        try:  # one Gorgias account per CeDesk workspace (Phase G-2)
            await gorgias_account.check(s, ws, connection_id, row["source"], settings)
        except gorgias_account.AccountClash as exc:
            raise Conflict(str(exc)) from None
        if info.credential_kind is not None or info.permissions:
            settings[CHECK_KEY] = check_json(info)
        upgraded = intercom_account.bound(settings, info.account_id)  # made before Phase I-2
        if upgraded is None:
            upgraded = api_accounts.bound(row["source"], settings, info.account_id)
        if upgraded is not None:
            try:
                await intercom_account.check(s, ws, connection_id, row["source"], upgraded)
                await api_accounts.check(s, ws, connection_id, row["source"], upgraded)
            except (intercom_account.AccountClash, api_accounts.AccountClash) as exc:
                raise Conflict(str(exc)) from None
            settings = upgraded
        if settings != dict(locked["settings"] or {}):
            await repo.put_settings(s, connection_id, settings)
        await repo.add_event(
            s, ws, connection_id, "credentials_updated", member_id=caller.member_id,
            detail={"account": info.name[:200]},
        )  # fmt: skip
        what = f"Import from {rules.label(row['source'])}"
        await audit.record(
            s, caller, Area.imports, "credentials_updated", what, target_id=connection_id,
            detail={"account": info.name[:200]},
        )  # fmt: skip
        found = await repo.connection(s, connection_id)
        runs = await repo.connection_runs(s, connection_id)
    assert found is not None
    return _connection_view(found, importers.lifecycle, runs)


# Sources whose every request goes to the address kept in the connection's settings: new
# credentials can only reach that account (a key of another one is refused by it).
HOST_BOUND: tuple[str, ...] = ("zendesk", "freshdesk", "gorgias")
OTHER_ACCOUNT = "These credentials are for another account ({other}). Connect it as a new import."
ACCOUNT_UNTOLD = (
    "CeDesk can't tell which {source} account these credentials reach, so it can't make sure "
    "they are for the account this connection was made for. Connect them as a new import."
)


def _generic(name: str | None, source: str) -> bool:
    """A name that tells no account apart: empty, or only the source's own name."""
    text = (name or "").strip().lower()
    label = rules.label(source).lower()
    return text in ("", label, f"{label} account")


def _credentials_refused(row: Row, info: rules.AccountInfo) -> str | None:
    """Why new credentials may not replace the connection's, else None. The account is the
    address (host-bound sources), else the stable id when the connection has one (the new
    credentials must give that id); with no stored id, the connection's name must equal a real
    (non-generic) name the credentials give. Help Scout's name is the key's user, never the
    account: an old connection there binds the id the credentials give."""
    source, settings = row["source"], row["settings"]
    if source in HOST_BOUND:  # the account is the address; a source answering for another
        ours = _account_key(source, settings)
        if source == gorgias_account.SOURCE:  # a renamed domain (Phase G-2)
            theirs = gorgias_account.clean(info.name)
            other = f"{theirs}.gorgias.com"
        else:
            theirs = other = info.name.strip().lower()[:200]
        if theirs and ours and theirs != ours:
            return OTHER_ACCOUNT.format(other=other)
        return None
    untold = ACCOUNT_UNTOLD.format(source=rules.label(source))
    if source == intercom_account.SOURCE or source in api_accounts.BOUND_BY_ID:
        if source == intercom_account.SOURCE:
            kept = intercom_account.account_of(settings)
            found = intercom_account.clean(info.account_id)
            what = "workspace"
        else:
            kept = api_accounts.account_of(settings, source)
            found = api_accounts.clean(info.account_id)
            what = api_accounts.WHAT[source]
        if kept is not None:
            if found is None:
                return untold
            other = f"{info.name[:200]}, {what} {found}"
            return None if kept == found else OTHER_ACCOUNT.format(other=other)
        if source == "helpscout":
            return None if found is not None else untold
    if _generic(row["label"], source) or _generic(info.name, source):
        return untold
    if info.name[:200] != row["label"]:
        return OTHER_ACCOUNT.format(other=info.name[:200])
    return None


async def upload_csv(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    *,
    name: str,
    data: bytes,
    idem: Idempotency | None = None,
) -> ConnectionView:
    """The file is checked (header, UTF-8, size) and stored until the run ends. With an
    `Idempotency-Key`, a repeat returns the connection the first one made and keeps only
    the first file."""
    require(caller, Action.settings)
    if len(data) > MAX_BYTES:
        raise TooLarge("The file is larger than 25 MB.")
    try:
        # In a thread: up to 25 MB are read, and the server answers others meanwhile.
        connector = await asyncio.to_thread(CsvConnector, data, filename=name)
    except BadFile as exc:
        raise Invalid(str(exc)) from None
    ws, connection_id = caller.workspace_id, uuid4()
    key = f"imports/{ws}/{connection_id}.csv"
    await importers.store.put(key, data, content_type="text/csv")
    replayed = False
    try:
        async with workspace_session(sm, ws) as s:
            earlier = await begin(s, caller, idem)
            if earlier is not None:
                replayed = True
                row = await repo.connection(s, earlier)
            else:
                await repo.insert_connection(
                    s, connection_id=connection_id, workspace_id=ws, source="csv",
                    label=(name.strip()[:200] or "CSV file"),
                    settings={"file_key": key, "filename": name.strip()[:200]},
                    sealed=None, hint=None, created_by=caller.member_id,
                )  # fmt: skip
                counts = await connector.discover()
                await repo.add_event(
                    s, ws, connection_id, "connected", member_id=caller.member_id,
                    detail={
                        "source": "csv", "tickets": counts.tickets,
                        "rows_left_out": len(connector.bad_rows),
                    },
                )  # fmt: skip
                await audit.record(
                    s, caller, Area.imports, "connected", "Import from a CSV file",
                    target_id=connection_id, detail={"tickets": counts.tickets},
                )  # fmt: skip
                await remember(s, caller, idem, connection_id)
                row = await repo.connection(s, connection_id)
    except Exception:
        await importers.store.delete(key)
        raise
    if replayed:  # the first request's file is the one kept
        await importers.store.delete(key)
    assert row is not None
    return _connection_view(row, importers.lifecycle)


async def _connection(s: AsyncSession, connection_id: UUID, *, lock: bool = False) -> Row:
    row = await repo.connection(s, connection_id, lock=lock)
    if row is None:
        raise NotFound("No such connection.")
    return row


async def close_connection(
    sm: Sessionmaker, importers: Importers, caller: Caller, connection_id: UUID
) -> None:
    """Deletes the credentials (or the uploaded file) now. The history stays."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _connection(s, connection_id, lock=True)
        if await repo.active_run(s, connection_id) is not None:
            raise Conflict("A run is in progress on this connection.")
        if await delete_connection_secrets(s, ws, connection_id, member_id=caller.member_id):
            await audit.record(
                s, caller, Area.imports, "closed", f"Import from {rules.label(row['source'])}",
                target_id=connection_id,
            )  # fmt: skip
    await delete_files(importers.store, row)


async def delete_connection_secrets(
    s: AsyncSession,
    workspace_id: UUID,
    connection_id: UUID,
    *,
    reason: str | None = None,
    run_id: UUID | None = None,
    member_id: UUID | None = None,
) -> bool:
    """Closes the connection: its credentials (and the reference to its file) are deleted
    and a `credentials_deleted` event says so, with `reason` when the server did it (import
    plan Phase 2). The one way `/close`, sync-stop and the lifecycle sweep delete them. False
    when it was already closed. Stored files are deleted by the caller after the commit
    (`delete_files`), so a rolled-back close never loses them."""
    if not await repo.close_connection(s, connection_id):
        return False
    await repo.add_event(
        s, workspace_id, connection_id, "credentials_deleted", run_id=run_id,
        member_id=member_id, detail={"reason": reason} if reason else None,
    )  # fmt: skip
    return True


async def delete_files(store: ObjectStore, conn: Mapping[Any, Any]) -> None:
    """Deletes what a connection was uploaded with, once it is closed: a CSV file (as
    before: an error surfaces), or the parts of uploaded export files (import plan Phase 1),
    best effort, so one storage hiccup never stops the rest. Nothing for an API connection."""
    settings = conn["settings"] or {}
    if file_rules.is_file_mode(settings):
        await _discard(store, file_rules.stored_keys(settings))
        _zendesk_export.forget_index(settings)  # its lookup cache on this host, if any
        _intercom_export.forget_index(settings)
        _gorgias_export.forget_index(settings)
        return
    key = settings.get("file_key")
    if key and conn["source"] == "csv":  # only `upload_csv` sets it
        await store.delete(str(key))


# Discover and dry run


async def _group_views(s: AsyncSession, groups: Sequence[rules.Group]) -> list[GroupView]:
    """Each source group with the team it probably maps to (by name, else by words)."""
    teams = await repo.team_names(s)
    names = list(teams.values())
    by_name = {v: k for k, v in teams.items()}
    views = []
    for group in groups:
        suggested = rules.suggest_team(group.name, names)
        views.append(
            GroupView(group.external_id, group.name, by_name.get(suggested or ""), suggested)
        )
    return views


async def discover(
    sm: Sessionmaker, importers: Importers, caller: Caller, connection_id: UUID
) -> Discovery:
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _connection(s, connection_id)
    if row["state"] == "closed":
        raise Conflict("This connection was closed. Connect again.")
    # The source is asked outside any transaction: it may be slow.
    connector = await _open(importers, ws, row, sm)
    counts = await _asked(connector.discover())
    groups = await _asked(connector.groups())
    statuses = await _custom_statuses(connector)
    async with workspace_session(sm, ws) as s:
        views = await _group_views(s, groups)
        if statuses is not None:
            await _remember_statuses(s, connection_id, statuses)
    return Discovery(
        counts=counts,
        group_name=rules.GROUP_NAMES.get(row["source"], "Groups"),
        groups=views,
        status_map=dict(connector.status_map),
        warnings=_warnings(connector),
        statuses=list(statuses or []),
    )


STATUSES_KEY = "custom_statuses"  # the source's own statuses, as discovery last found them
DECIDED_KEY = "field_plan_decided"  # Phase 5: {run_id, decisions} of the connection's run
SERVER_KEYS = (CHECK_KEY, STATUSES_KEY, field_plan.OPEN_KEY, DECIDED_KEY,
               intercom_account.ACCOUNT_KEY, intercom_account.DECLARED_KEY)  # fmt: skip
# Keys only the server writes for uploaded files: a caller's API connection can never claim
# stored objects (closing it deletes what these name: review finding 1.F2).
FILE_KEYS = ("file_key", "mode", "upload", "files", "validation", "lifecycle")


async def _custom_statuses(
    connector: Any, *, worker: bool = False
) -> list[rules.SourceStatus] | None:
    """None: the source has no statuses of its own. `worker`: the source's own errors are
    raised as they are, so the run pauses or retries on them (not the API's errors)."""
    if not isinstance(connector, rules.StatusSource):
        return None
    call = connector.custom_statuses()
    return list(await call) if worker else list(await _asked(call))


async def _remember_statuses(
    s: AsyncSession, connection_id: UUID, statuses: Sequence[rules.SourceStatus]
) -> None:
    """Kept on the connection so `start_run` can refuse an unmapped one without asking the
    source (the worker asks again before the first page anyway)."""
    row = await repo.connection(s, connection_id, lock=True)
    if row is None:
        return
    found = [{"code": st.code, "label": st.label} for st in statuses]
    if (row["settings"] or {}).get(STATUSES_KEY) != found:
        await repo.put_settings(s, connection_id, {**row["settings"], STATUSES_KEY: found})


def _unmapped_message(missing: Sequence[rules.SourceStatus]) -> str:
    names = ", ".join(f"{st.label} ({st.code})" for st in missing[:10])
    return (
        f"Map every custom ticket status before importing ({names}): pick open, pending or "
        "resolved for each in status_map. CeDesk never makes them open on its own."
    )


@dataclass(frozen=True)
class SourceNames:
    """What AI import mapping (Feature 8) may send: names and types, never content."""

    source: str
    groups: list[GroupView]
    tags: list[str]  # cleaned as an import makes them, most used first
    fields: list[tuple[str, str]]  # (cleaned key, guessed type)


async def source_names(
    sm: Sessionmaker, importers: Importers, caller: Caller, connection_id: UUID
) -> SourceNames:
    """The source's groups, and the tags and custom fields its first page of tickets uses."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _connection(s, connection_id)
    if row["state"] == "closed":
        raise Conflict("This connection was closed. Connect again.")
    connector = await _open(importers, ws, row, sm)
    groups = await _asked(connector.groups())
    page = await _asked(connector.page("tickets", None))
    tags: dict[str, int] = {}
    values: dict[str, list[Any]] = {}
    for ticket in page.items:
        for raw in ticket.tags:
            tag = rules.tag_of(raw)
            if tag:
                tags[tag] = tags.get(tag, 0) + 1
        for key, value in ticket.fields.items():
            name = rules.field_key(key)
            if name and name not in rules.OWN_FIELDS:
                values.setdefault(name, []).append(value)
    async with workspace_session(sm, ws) as s:
        views = await _group_views(s, groups)
    most = sorted(tags, key=lambda k: (-tags[k], k))[: map_rules.TAGS_MAX]
    fields = [(k, map_rules.guess_kind(v)) for k, v in list(values.items())[: map_rules.FIELDS_MAX]]
    return SourceNames(str(row["source"]), views, most, fields)


def _warnings(connector: Any) -> list[str]:
    found = getattr(connector, "warnings", None)
    return list(found()) if callable(found) else []


async def _checked_options(s: AsyncSession, raw: Mapping[str, Any] | None) -> rules.Options:
    try:
        chosen = rules.options(raw)
    except rules.BadOptions as exc:
        raise Invalid(str(exc)) from None
    teams = await repo.team_names(s)
    for team in chosen.team_map.values():
        if team is not None and team not in teams:
            raise Invalid("That team does not exist.")
    return chosen


async def dry_run(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    connection_id: UUID,
    raw_options: Mapping[str, Any] | None,
) -> DryRun:
    """What a run would do, without doing any of it. `already_imported` counts what this
    source brought before, so running again shows how much is new. That is an estimate
    (totals, not ids: asking the source for every id would take as long as the run), and
    wrong when some came from another account of the same help desk or were deleted there,
    so then a warning says so. The run itself checks each one by its id."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _connection(s, connection_id)
        chosen = await _checked_options(s, raw_options)
    connector = await _open(importers, ws, row, sm)
    found = await _asked(connector.discover())
    source_groups = await _asked(connector.groups())
    defs = await _asked(field_plan.definitions(connector))
    outcomes: list[plan_rules.Outcome] = []
    async with workspace_session(sm, ws) as s:
        groups = await _group_views(s, source_groups)
        have = await repo.mapped_counts(s, row["source"])
        have_tickets = await repo.ticket_count(s, row["source"])
        if defs is not None:
            outcomes = field_plan.check(defs, await field_plan.existing(s))
            await _remember_open_fields(s, connection_id, outcomes)
    already = {
        "contacts": have.get("contact", 0),
        "tickets": have_tickets,
        "articles": have.get("article", 0),
        "replies": have.get("reply", 0),
    }
    discovered = {
        "contacts": found.contacts, "tickets": found.tickets,
        "articles": found.articles, "replies": found.replies,
    }  # fmt: skip
    warnings = _warnings(connector)
    warnings += _estimate_warnings(row["source"], chosen.kinds, discovered, already)
    if "tickets" in chosen.kinds:
        warnings += [
            f"No team picked for '{g.name}'."
            for g in groups
            if chosen.team_map.get(g.external_id) is None
        ]
        missing = rules.unmapped_statuses(
            await _custom_statuses(connector) or [], chosen.status_map
        )
        if missing:  # the run itself would be refused
            warnings.append(_unmapped_message(missing))
    if {"contacts", "tickets"} & set(chosen.kinds):
        try:
            plan_rules.decide(outcomes, chosen.field_plan)
        except plan_rules.PlanError as exc:  # the run itself would be refused
            warnings.append(str(exc))
    return DryRun(
        will_create={
            k: max(0, discovered[k] - already[k]) if k in chosen.kinds else 0 for k in rules.KINDS
        },
        already_imported={k: already[k] if k in chosen.kinds else 0 for k in rules.KINDS},
        warnings=warnings,
        fields=outcomes,
    )


async def _remember_open_fields(
    s: AsyncSession, connection_id: UUID, outcomes: Sequence[plan_rules.Outcome]
) -> None:
    row = await repo.connection(s, connection_id, lock=True)
    if row is None:
        return
    found = field_plan.open_refs(outcomes)
    if (row["settings"] or {}).get(field_plan.OPEN_KEY) != found:
        await repo.put_settings(s, connection_id, {**row["settings"], field_plan.OPEN_KEY: found})


def _estimate_warnings(
    source: str, kinds: Sequence[str], discovered: Mapping[str, int], already: Mapping[str, int]
) -> list[str]:
    """When something from this help desk is here already, "to create" is a guess."""
    label = rules.label(source)
    out = []
    for kind in kinds:
        found, have = discovered.get(kind, 0), already.get(kind, 0)
        if not have:
            continue
        if have > found:
            out.append(
                f"CeDesk already has {have} {kind} from {label}, more than this account has "
                f"({found}): some came from another {label} account or were deleted there. "
                f"So '{kind} to create' can't be counted ahead; the run checks each one: new "
                "ones are created, ones already here are updated, none are copied twice."
            )
        else:
            out.append(
                f"'{kind} to create' assumes the {have} {kind} already here from {label} came "
                "from this account. The run checks each one: new ones are created, ones "
                "already here are updated, none are copied twice."
            )
    return out


# Before and after a migration (differentiator plan #4)


async def pre_migration_report(
    sm: Sessionmaker, importers: Importers, caller: Caller, connection_id: UUID
) -> readiness.PreMigrationReport:
    """What will import, what needs setting up in CeDesk, and what can't move, before any
    import starts. Saves nothing. The source is asked for its counts and groups (outside
    any transaction), like `discover`."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await _connection(s, connection_id)
    if row["state"] == "closed":
        raise Conflict("This connection was closed. Connect again.")
    connector = await _open(importers, ws, row, sm)
    found = await _asked(connector.discover())
    groups = await _asked(connector.groups())
    async with workspace_session(sm, ws) as s:
        views = await _group_views(s, groups)
    counts = {
        "contacts": found.contacts, "tickets": found.tickets,
        "articles": found.articles, "replies": found.replies,
    }  # fmt: skip
    unmatched = [v.name for v in views if v.suggested_team_id is None]
    return readiness.pre_migration_report(
        row["source"], counts, len(views), unmatched, _warnings(connector)
    )


@dataclass(frozen=True)
class Cutover:
    run_id: UUID
    source: str
    ready: bool
    checks: list[readiness.Check]


async def cutover(sm: Sessionmaker, caller: Caller, run_id: UUID) -> Cutover:
    """The go-live checklist for a run: read from what CeDesk holds; the source isn't asked."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.run(s, run_id)
        if row is None:
            raise NotFound("No such run.")
        without_team = await repo.open_without_team(s, row["source"])
        addresses = await repo.verified_addresses(s)
    report = run_report(row)
    tickets = (row["counts"] or {}).get("tickets") or {}
    facts = readiness.CutoverFacts(
        source=row["source"],
        state=row["state"],
        sync_on=bool(row["sync_on"]),
        last_sync_at=row["last_sync_at"],
        open_failures=report["open_failures"],
        missing=sum(int(r["difference"] or 0) for r in report["reconciliation"].values()),
        counts_unknown=counts_unknown(row),
        unknown_agent_messages=int(tickets.get("unknown_agent_messages") or 0),
        open_without_team=without_team,
        verified_addresses=addresses,
        open_checks=int(row["open_checks"] or 0),
        signed_off_at=row["signed_off_at"],
        signed_off_by=row["signed_off_by_name"],
        accepted_exceptions=row["accepted_exceptions"],
    )
    checks = readiness.cutover_checks(facts, datetime.now(UTC))
    return Cutover(run_id, row["source"], readiness.ready(checks), checks)


# Start and read a run


def _account_key(source: str, settings: Mapping[str, Any] | None) -> str | None:
    """The source account a connection reads, by each source's own guard; None: unknown."""
    if source == zendesk_account.SOURCE:
        return zendesk_account.account_of(settings)
    if source == intercom_account.SOURCE:
        return intercom_account.account_of(settings)
    if source == gorgias_account.SOURCE:
        return gorgias_account.account_of(settings)
    if api_accounts.guarded(source):
        return api_accounts.account_of(settings, source)
    return None


ACCOUNT_BUSY = (
    "Another connection to this {source} account ({other}) is importing or syncing. Start this "
    "one when it has finished, or stop its sync first, so the two never write the same records "
    "at once."
)


async def _account_idle(
    s: AsyncSession, ws: UUID, connection_id: UUID, source: str, settings: Mapping[str, Any]
) -> None:
    """Refuses (409) while another connection of the source that may read the same account
    has a run queued, running or syncing. Accounts are compared only when both are known; an
    unknown one may be the same, so it refuses too. Under the source's account lock, so two
    starts at once see each other. A CSV file is no account: never refused here."""
    if source not in rules.AVAILABLE_SOURCES:
        return
    await repo.lock_source_accounts(s, ws, source)
    ours = _account_key(source, settings)
    for other in await repo.working_connections(s, source, other_than=connection_id):
        theirs = _account_key(source, other["settings"])
        if ours is not None and theirs is not None and ours != theirs:
            continue
        name = str(other["label"] or theirs or rules.label(source))[:200]
        raise Conflict(ACCOUNT_BUSY.format(source=rules.label(source), other=name))


async def start_run(
    sm: Sessionmaker,
    caller: Caller,
    connection_id: UUID,
    raw_options: Mapping[str, Any] | None,
    idem: Idempotency | None = None,
    *,
    sync: bool = False,
) -> RunView:
    """Queues the run; the worker does it. One run at a time per connection. `sync`: keep
    asking the source for changes after the import, until the Admin stops it (M9). With an
    `Idempotency-Key`, a repeat returns the run the first one queued."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            again = await repo.run(s, earlier)
            assert again is not None
            return _run_view(again)
        row = await _connection(s, connection_id, lock=True)
        if row["state"] == "closed":
            raise Conflict("This connection was closed. Connect again.")
        _upload_finished(row)
        chosen = await _checked_options(s, raw_options)
        if sync and not rules.sync_allowed(row["source"], row["settings"]):
            if file_rules.is_file_mode(row["settings"]):
                raise Invalid("Uploaded files can't keep syncing: there is nothing to ask again.")
            raise Invalid("This source can't keep syncing: there is nothing to ask again.")
        if await repo.active_run(s, connection_id) is not None:
            raise Conflict("A run is already in progress on this connection.")
        if await repo.syncing_run(s, connection_id) is not None:
            raise Conflict("This connection is syncing. Stop the sync before starting again.")
        try:  # one Zendesk account per workspace (D-18, zendesk_account.py)
            await zendesk_account.check(s, ws, connection_id, row["source"], row["settings"])
        except zendesk_account.AccountClash as exc:
            raise Conflict(str(exc)) from None
        try:  # one Intercom workspace per CeDesk workspace (Phase I-2, intercom_account.py)
            await intercom_account.check(s, ws, connection_id, row["source"], row["settings"])
        except intercom_account.AccountClash as exc:
            raise Conflict(str(exc)) from None
        try:  # one Gorgias account per CeDesk workspace (Phase G-2, gorgias_account.py)
            await gorgias_account.check(s, ws, connection_id, row["source"], row["settings"])
            await gorgias_account.check_idle(s, ws, connection_id, row["source"])
        except gorgias_account.AccountClash as exc:
            raise Conflict(str(exc)) from None
        try:  # two connections made before either ran each passed the check at connect
            await api_accounts.check(s, ws, connection_id, row["source"], row["settings"])
        except api_accounts.AccountClash as exc:
            raise Conflict(str(exc)) from None
        await _account_idle(s, ws, connection_id, row["source"], row["settings"])
        known = [rules.SourceStatus(str(x["code"]), str(x.get("label") or x["code"]))
                 for x in (row["settings"] or {}).get(STATUSES_KEY) or []]  # fmt: skip
        missing = rules.unmapped_statuses(known, chosen.status_map)
        if missing and "tickets" in chosen.kinds:
            raise Invalid(_unmapped_message(missing))
        if {"contacts", "tickets"} & set(chosen.kinds):
            try:
                field_plan.check_stored(
                    (row["settings"] or {}).get(field_plan.OPEN_KEY), chosen.field_plan
                )
            except plan_rules.PlanError as exc:
                raise Invalid(str(exc)) from exc
        run_id = await repo.insert_run(
            s, workspace_id=ws, connection_id=connection_id, source=row["source"],
            options=chosen.as_json(), started_by=caller.member_id, sync_on=sync,
        )  # fmt: skip
        await repo.add_event(
            s, ws, connection_id, "started", run_id=run_id, member_id=caller.member_id,
            detail={"kinds": list(chosen.kinds), "sync": sync},
        )  # fmt: skip
        await audit.record(
            s, caller, Area.imports, "started", f"Import from {rules.label(row['source'])}",
            target_id=run_id, detail={"kinds": list(chosen.kinds), "sync": sync},
        )  # fmt: skip
        await remember(s, caller, idem, run_id)
        found = await repo.run(s, run_id)
    assert found is not None
    return _run_view(found)


async def get_run(sm: Sessionmaker, caller: Caller, run_id: UUID) -> RunView:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.run(s, run_id)
    if row is None:
        raise NotFound("No such run.")
    return _run_view(row)


async def run_failures(
    sm: Sessionmaker, caller: Caller, run_id: UUID, *, cursor: str | None = None, limit: int = 50
) -> FailurePage:
    """The records a run could not read and left out, last failed first (P0-2). They stay
    after the run ends; one imported later shows as resolved."""
    require(caller, Action.settings)
    before = None
    if cursor:
        try:
            before = paging.decode_time(cursor, "import_failure")
        except paging.CursorError as exc:
            raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.run(s, run_id) is None:
            raise NotFound("No such run.")
        rows = await repo.failures(s, run_id, before=before, limit=limit + 1)
    page, next_cursor = paging.time_page(rows, limit, "import_failure")
    return FailurePage(failures=[_failure_view(r) for r in page], next_cursor=next_cursor)


def _failure_view(r: Mapping[Any, Any]) -> FailureView:
    return FailureView(
        id=r["id"], kind=r["kind"], external_id=r["external_id"], category=r["category"],
        attempts=r["attempts"], last_error=r["last_error"],
        first_failed_at=r["first_failed_at"], last_failed_at=r["last_failed_at"],
        status=r["status"], resolved_at=r["resolved_at"], resolved_by_id=r["resolved_by_id"],
    )  # fmt: skip


async def dismiss_failure(
    sm: Sessionmaker, caller: Caller, run_id: UUID, failure_id: UUID
) -> FailureView:
    """An Admin accepts that a record (or part of its history) will not come: the failure
    ends as `dismissed`, with who decided. Only an open one; a later read never reopens it."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.failure(s, run_id, failure_id) is None:
            raise NotFound("No such failure on this run.")
        if not await repo.dismiss_failure(s, failure_id, caller.member_id):
            raise Conflict("This failure is not open any more.")
        found = await repo.failure(s, run_id, failure_id)
    if found is None:  # the run was deleted meanwhile
        raise NotFound("No such failure on this run.")
    return _failure_view(found)


# Record checks and sign-off (PDF 04)


@dataclass(frozen=True)
class Problem:
    kind: str  # verify.PROBLEMS
    expected: Any  # what the source had, as CeDesk maps it
    saved: Any  # what CeDesk holds
    changed_since_import: bool  # fine at import, different now: changed in CeDesk since
    note: str | None


@dataclass(frozen=True)
class RecordCheckView:
    id: UUID
    ticket_id: UUID
    ticket_number: int
    ticket_subject: str
    external_id: str
    state: str  # open | accepted
    checked_at: datetime
    problems: list[Problem]


@dataclass(frozen=True)
class RecordCheckPage:
    checks: list[RecordCheckView]
    next_cursor: str | None


@dataclass(frozen=True)
class Recheck:
    run_id: UUID
    checked: int  # tickets read again
    with_problems: int
    open: int
    changed_since_import: int


async def record_checks(
    sm: Sessionmaker,
    caller: Caller,
    run_id: UUID,
    *,
    state: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> RecordCheckPage:
    """The run's imported tickets whose saved record doesn't match what the source said,
    last checked first. Only tickets with a problem are listed."""
    require(caller, Action.settings)
    before = None
    if cursor:
        try:
            before = paging.decode_time(cursor, "import_check")
        except paging.CursorError as exc:
            raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.run(s, run_id) is None:
            raise NotFound("No such run.")
        rows = await repo.checks(s, run_id, state=state, before=before, limit=limit + 1)
    page, next_cursor = paging.time_page(rows, limit, "import_check")
    return RecordCheckPage(checks=[_check_view(r) for r in page], next_cursor=next_cursor)


def _check_view(r: Mapping[Any, Any]) -> RecordCheckView:
    changed = set(r["changed"] or ())
    problems = [
        Problem(
            kind=kind, expected=r["expected"].get(kind), saved=r["saved"].get(kind),
            changed_since_import=kind in changed,
            note=verify.CHANGED_SINCE_IMPORT if kind in changed else None,
        )
        for kind in r["problems"]
    ]  # fmt: skip
    return RecordCheckView(
        id=r["id"], ticket_id=r["ticket_id"], ticket_number=r["ticket_number"],
        ticket_subject=r["ticket_subject"], external_id=r["external_id"], state=r["state"],
        checked_at=r["checked_at"], problems=problems,
    )  # fmt: skip


RECHECK_BATCH = 500  # tickets read again per query


async def recheck(sm: Sessionmaker, caller: Caller, run_id: UUID) -> Recheck:
    """Reads again what CeDesk holds now for every ticket the run last wrote, against what
    the source said then. A problem that wasn't there at import is labelled "changed in
    CeDesk since import"; a ticket that is fine now loses its row."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    checked = 0
    async with workspace_session(sm, ws) as s:
        if await repo.run(s, run_id) is None:
            raise NotFound("No such run.")
    after: UUID | None = None
    while True:  # one transaction per batch: a large import never holds one long one
        async with workspace_session(sm, ws) as s:
            rows = await repo.run_checked(s, run_id, after=after, limit=RECHECK_BATCH)
            if not rows:
                break
            after = rows[-1]["ticket_id"]
            saved = await repo.saved_now(s, [r["ticket_id"] for r in rows])
            fine: list[UUID] = []
            for r in rows:
                want, have = r["checked"].get("expected") or {}, _saved(saved[r["ticket_id"]])
                problems = verify.compare(want, have)
                if not problems:
                    fine.append(r["ticket_id"])
                    continue
                changed = verify.changed_since_import(problems, r["checked"].get("problems") or ())
                await repo.put_check(
                    s, ws, run_id, r["ticket_id"], r["source_id"], expected=want, saved=have,
                    problems=problems, changed=changed,
                )  # fmt: skip
            await repo.clear_checks(s, fine, run_id=run_id)
            checked += len(rows)
    async with workspace_session(sm, ws) as s:
        counts = await repo.check_counts(s, run_id)
    return Recheck(run_id=run_id, checked=checked, **counts)


async def sign_off(
    sm: Sessionmaker, caller: Caller, run_id: UUID, *, note: str | None, accept_exceptions: bool
) -> RunView:
    """An Admin signs the import off, once. With open record checks or open failures, only
    with `accept_exceptions` and a note saying why: the checks are then accepted and their
    number recorded. "We're live" (sync-stop) doesn't need it; the checklist shows it."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    said = (note or "").strip() or None
    async with workspace_session(sm, ws) as s:
        row = await repo.run(s, run_id)
        if row is None:
            raise NotFound("No such run.")
        if row["signed_off_at"] is not None:
            raise Conflict("This import is signed off already.")
        if row["state"] != "done":
            raise Conflict("The import hasn't finished. Sign it off when it has.")
        exceptions = int(row["open_checks"] or 0) + int(row["open_failures"] or 0)
        if exceptions and not accept_exceptions:
            raise Conflict(
                f"{exceptions} {'exception is' if exceptions == 1 else 'exceptions are'} open "
                "(record checks or failures). Fix them, or accept them with a note."
            )
        if exceptions and said is None:
            raise Conflict("Accepting exceptions needs a note saying why.")
        if not await repo.sign_off(s, run_id, caller.member_id, said, exceptions):
            raise Conflict("This import is signed off already.")
        if exceptions:
            await repo.accept_checks(s, run_id)
        await repo.add_event(
            s, ws, row["connection_id"], "signed_off", run_id=run_id,
            member_id=caller.member_id, detail={"accepted_exceptions": exceptions},
        )  # fmt: skip
        await audit.record(
            s, caller, Area.imports, "signed_off", f"Import from {rules.label(row['source'])}",
            target_id=run_id, detail={"accepted_exceptions": exceptions, "has_note": bool(said)},
        )  # fmt: skip
        found = await repo.run(s, run_id)
    assert found is not None
    return _run_view(found)


async def resume_run(
    sm: Sessionmaker,
    importers: Importers,
    caller: Caller,
    run_id: UUID,
    idem: Idempotency | None = None,
) -> RunView:
    """Queues a failed import again where it stopped: the worker carries on from its last
    saved page (the page that failed is read again; the ones before it are not). The same run
    keeps its counts, options, team mapping, sync setting and failure notes; its tries start
    from 0. Only a failed run whose connection still has readable credentials (or its file),
    and no other run of that connection in progress or syncing. Nothing changes when it is
    refused. The connection row is locked meanwhile, and the run moves out of `failed` in one
    statement, so two resumes at once queue it once."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    await _csv_file_kept(sm, importers, ws, run_id)
    async with workspace_session(sm, ws) as s:
        earlier = await begin(s, caller, idem)
        if earlier is not None:
            again = await repo.run(s, earlier)
            assert again is not None
            return _run_view(again)
        first = await repo.run(s, run_id)
        if first is None:
            raise NotFound("No such run.")
        conn = await repo.connection(s, first["connection_id"], lock=True)
        row = await repo.run(s, run_id)  # read again now that the connection is ours
        assert row is not None
        _resumable(row)
        _credentials_kept(importers, ws, conn)
        others = await repo.active_run(s, row["connection_id"])
        if others is not None or await repo.syncing_run(s, row["connection_id"]) is not None:
            raise Conflict(
                "Another run on this connection is in progress or syncing. Let it finish (or "
                "stop the sync) before resuming this one."
            )
        if conn is not None:
            await _account_idle(s, ws, conn["id"], conn["source"], conn["settings"])
        if not await repo.resume(s, run_id):
            raise Conflict("This run is in progress.")
        detail = _resume_detail(row)
        await repo.add_event(
            s, ws, row["connection_id"], "resumed", run_id=run_id, member_id=caller.member_id,
            detail=detail,
        )  # fmt: skip
        await audit.record(
            s, caller, Area.imports, "resumed", f"Import from {rules.label(row['source'])}",
            target_id=run_id, detail=detail,
        )  # fmt: skip
        await remember(s, caller, idem, run_id)
        found = await repo.run(s, run_id)
    assert found is not None
    return _run_view(found)


async def _csv_file_kept(sm: Sessionmaker, importers: Importers, ws: UUID, run_id: UUID) -> None:
    """A CSV run is resumed only while its file is still stored: the setting alone could
    point at a file that storage lost or a cleanup removed, and the run would then fail again
    at once. Read before any lock is taken (the file can be 25 MB)."""
    async with workspace_session(sm, ws) as s:
        row = await repo.run(s, run_id)
        conn = None if row is None else await repo.connection(s, row["connection_id"])
    if conn is not None and conn["state"] != "closed" and file_rules.is_file_mode(conn["settings"]):
        await _parts_kept(importers.store, conn["settings"])
        return
    key = None if conn is None or conn["source"] != "csv" else conn["settings"].get("file_key")
    if not key:
        return  # not a CSV, or the checks under the lock refuse it with their own words
    try:
        await importers.store.get(str(key))
    except ObjectMissing:
        raise Conflict(
            "This run's CSV file is no longer stored. Upload the file again and start a new "
            "import: what is already here is skipped."
        ) from None


async def _parts_kept(store: ObjectStore, settings: Mapping[str, Any]) -> None:
    """An uploaded export is resumed only while its parts are still stored: the first part of
    each file is read (the rest are checked as the run reads them)."""
    prefix = (settings.get("upload") or {}).get("prefix")
    files = settings.get("files") or []
    try:
        if not prefix or not files:
            raise ObjectMissing("no parts")
        for i in range(len(files)):
            await store.get(file_rules.part_key(str(prefix), i, 0))
    except ObjectMissing:
        raise Conflict(
            "This run's uploaded files are no longer stored. Upload them again and start a new "
            "import: what is already here is skipped."
        ) from None


def _resumable(row: Mapping[Any, Any]) -> None:
    if row["state"] in ("queued", "running"):
        raise Conflict("This run is in progress.")
    if row["state"] == "done":
        if row["sync_on"]:
            raise Conflict("This run finished and is syncing; there is nothing to resume.")
        raise Conflict("This run finished; there is nothing to resume.")


def _credentials_kept(importers: Importers, ws: UUID, conn: Mapping[Any, Any] | None) -> None:
    """The connection can still be read: never reconnected, nothing new asked for, nothing
    about the credentials said back."""
    gone = Conflict(
        "This run's connection was closed and its credentials deleted. Connect again and start "
        "a new import: what is already here is skipped."
    )
    if conn is None or conn["state"] == "closed":
        raise gone
    if file_rules.is_file_mode(conn["settings"]):
        if file_rules.upload_state(conn["settings"]) != "complete":
            raise gone
        return
    if conn["source"] == "csv":
        if not conn["settings"].get("file_key"):
            raise gone
        return
    if conn["credentials_sealed"] is None:
        raise gone
    try:
        importers.sealer.open(conn["credentials_sealed"], bound_to=_bound(ws, conn["id"]))
    except (CannotOpen, ValueError):
        raise Conflict(
            "This run's stored credentials can't be read any more. Connect again and start a "
            "new import: what is already here is skipped."
        ) from None


def _resume_detail(row: Mapping[Any, Any]) -> dict[str, Any]:
    """Where the run carries on from, in words safe to keep: the kinds already done, whether
    a page of the next was saved, what it made so far and why it had stopped. Never the raw
    cursor (a source's paging token)."""
    cursor = row["cursor"] or {}
    counts = row["counts"] or {}
    created = {
        kind: int(c["created"])
        for kind, c in counts.items()
        if isinstance(c, Mapping) and "created" in c
    }
    return {
        "kinds_done": list(cursor.get("done", [])),
        "page_saved": "page" in cursor,
        "created": created,
        "error": (row["last_error"] or "")[:300],
    }


async def sync_now(sm: Sessionmaker, caller: Caller, run_id: UUID) -> RunView:
    """Makes the next look at the source due now (the worker does it within its next pass)."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        row = await repo.run(s, run_id)
        if row is None:
            raise NotFound("No such run.")
        if not row["sync_on"]:
            raise Conflict("This run isn't syncing.")
        if row["state"] != "done":
            raise Conflict("The first import is still running; syncing starts when it ends.")
        await repo.sync_now(s, run_id)
        found = await repo.run(s, run_id)
    assert found is not None
    return _run_view(found)


async def sync_stop(
    sm: Sessionmaker, importers: Importers, caller: Caller, run_id: UUID
) -> RunView:
    """Go-live: stops asking the source and deletes the stored credentials, so CeDesk keeps
    no access to the old help desk. While the first import is still running, only the sync
    is turned off; the credentials go when the import ends. A worker on the run keeps its
    lease; whichever of the stop and the import's end commits first, the other sees it (the
    worker reads the run locked, the stop decides on the state its update returns). On a
    failed run the credentials go too, so it can't be resumed."""
    require(caller, Action.settings)
    ws = caller.workspace_id
    async with workspace_session(sm, ws) as s:
        row = await repo.run(s, run_id)
        if row is None:
            raise NotFound("No such run.")
        state = await repo.stop_sync(s, run_id)  # waits for a worker ending the import
        if state is None:
            raise Conflict("This run isn't syncing.")
        label = rules.label(row["source"])
        await repo.add_event(
            s, ws, row["connection_id"], "sync_stopped", run_id=run_id, member_id=caller.member_id
        )
        await audit.record(
            s, caller, Area.imports, "sync_stopped", f"Import from {label}", target_id=run_id
        )
        # A later run may be using a failed run's connection: its key then stays.
        in_use = state == "failed" and (
            await repo.active_run(s, row["connection_id"])
            or await repo.syncing_run(s, row["connection_id"])
        )
        if state in ("done", "failed") and not in_use:
            await delete_connection_secrets(
                s, ws, row["connection_id"], run_id=run_id, member_id=caller.member_id
            )
        found = await repo.run(s, run_id)
    assert found is not None
    return _run_view(found)


async def history(
    sm: Sessionmaker, caller: Caller, *, cursor: str | None = None, limit: int = 50
) -> HistoryPage:
    """Every import, newest first: when, from where, by whom, and how it went (M10)."""
    require(caller, Action.settings)
    before = None
    if cursor:
        try:
            before = paging.decode_time(cursor, "import")
        except paging.CursorError as exc:
            raise Invalid(str(exc)) from None
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.history(s, before=before, limit=limit + 1)
    page, next_cursor = paging.time_page(rows, limit, "import")
    return HistoryPage(
        runs=[
            HistoryItem(
                id=r["id"], connection_id=r["connection_id"], source=r["source"],
                account=r["label"], result=result_word(r["state"], bool(r["sync_on"])),
                started_by_id=r["started_by"], started_by=r["started_by_name"],
                started_at=r["started_at"], finished_at=r["finished_at"],
                kinds=list(r["options"].get("kinds", rules.KINDS)), counts=dict(r["counts"]),
                sync_on=bool(r["sync_on"]), last_sync_at=r["last_sync_at"],
                last_error=r["last_error"], signed_off_at=r["signed_off_at"],
                signed_off_by_id=r["signed_off_by"], signed_off_by=r["signed_off_by_name"],
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )  # fmt: skip


# The worker: runs that are due


@dataclass(frozen=True)
class _Kept:
    """A file copied to the object store, waiting for its row."""

    attachment_id: UUID
    key: str
    name: str
    size: int
    mime: str


@dataclass(frozen=True)
class _Linked:
    """A file kept as a link: the system line that says so."""

    line: str


@dataclass
class _Ctx:
    sm: Sessionmaker
    ws: UUID
    run_id: UUID
    source: str
    started_by: UUID | None
    team_map: Mapping[str, UUID | None]
    status_map: Mapping[str, str]
    group_names: Mapping[str, str]
    store: ObjectStore
    tag_map: Mapping[str, str | None] = field(default_factory=dict)
    field_map: Mapping[str, str | None] = field(default_factory=dict)
    field_plan: Mapping[str, plan_rules.Decision] = field(default_factory=dict)  # Phase 5
    names: int = rules.NAMES_NOW  # the run's tag and field naming rules (`rules.options`)
    update_existing: bool = False  # a sync look: tickets already here get their new messages
    cfg: triage.Config | None = None
    members: dict[str, Row | None] = field(default_factory=dict)
    contacts: dict[str, UUID] = field(default_factory=dict)
    categories: dict[str, UUID] = field(default_factory=dict)
    # Set by `_prepare` for the page about to be written:
    have: dict[str, UUID] = field(default_factory=dict)  # source id -> ticket already here
    archived: set[str] = field(default_factory=set)  # source ids already in the archive (O3)
    ticket_ids: dict[str, UUID] = field(default_factory=dict)  # source id -> ticket id to use
    seen: dict[UUID, repo.MessageKeys] = field(default_factory=dict)
    # Source id -> the ticket its CeDesk ticket was merged into (the survivor of the merge).
    survivors: dict[str, UUID] = field(default_factory=dict)
    files: dict[int, list[_Kept | _Linked]] = field(default_factory=dict)  # by id(message)
    unresolved: set[str] = field(default_factory=set)  # this page's noted tickets (P0-2)
    file_notes: list[rules.Failure] = field(default_factory=list)  # files that couldn't be copied
    # Gorgias plan G-8: tickets of this page whose message history can't be reconciled with
    # what is here (source ids against synthetic ids): left exactly as they are.
    blocked: set[str] = field(default_factory=set)
    # This page's lines for the run's warnings (records left out by `_admit`, named).
    warnings: list[str] = field(default_factory=list)
    # A connector that never changes what an earlier import brought (`keeps_existing`: the
    # Gorgias export, whose status may be inferred): existing tickets only gain messages.
    keep_existing: bool = False


async def run_due(
    sm: Sessionmaker, importers: Importers, *, budget: float = rules.BUDGET_SECONDS
) -> int:
    """One slice of import work, at most `budget` seconds, shared fairly: in rounds, each
    workspace with work due gets one run worked for its share of the time left (never less
    than `SHARE_MIN_SECONDS`), until the time is up or nothing is due. The pass starts at a
    different workspace each time, and a workspace alternates its imports with its due sync
    looks, so no workspace or sync waits behind another's long import. Returns how many runs
    it worked on. Run by the worker every pass; it does nothing when no import is due."""
    deadline = time.monotonic() + budget
    async with sm() as s, s.begin():
        workspace_ids = sorted(await auth_repo.all_workspace_ids(s), key=str)
    if not workspace_ids:
        return 0
    start = next(_PASSES) % len(workspace_ids)
    waiting = workspace_ids[start:] + workspace_ids[:start]
    worked = 0
    while waiting and time.monotonic() < deadline:
        due = [ws for ws in waiting if await _has_due(sm, ws)]
        this_round = 0
        for i, ws in enumerate(due):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            share = min(left, max(left / (len(due) - i), SHARE_MIN_SECONDS))
            claimed = await _claim(sm, ws, sync_first=ws in _SYNC_NEXT)
            if claimed is None:
                continue
            if claimed["state"] == "done":  # a sync look: this workspace's import goes next
                _SYNC_NEXT.discard(ws)
            else:
                _SYNC_NEXT.add(ws)
            worked += 1
            this_round += 1
            await _work(sm, importers, claimed, time.monotonic() + share)
        if this_round == 0:  # what looked due was taken by another worker meanwhile
            break
        waiting = due
    return worked


SHARE_MIN_SECONDS = 5.0  # a workspace's turn in a pass is never shorter (a page gets read)
_PASSES = itertools.count()  # each pass starts one workspace further along
# Workspaces whose next turn tries a due sync look before an import (they just had one).
_SYNC_NEXT: set[UUID] = set()


async def _has_due(sm: Sessionmaker, workspace_id: UUID) -> bool:
    async with workspace_session(sm, workspace_id) as s:
        return await repo.has_due(s, datetime.now(UTC))


async def _claim(sm: Sessionmaker, workspace_id: UUID, *, sync_first: bool) -> Row | None:
    """A due run of the workspace, leased to this worker: an import, else a sync look (or
    the other way round, `sync_first`); None when neither is due."""
    now = datetime.now(UTC)
    lease = now + timedelta(seconds=rules.LEASE_SECONDS)
    claims = (repo.claim_sync, repo.claim_due) if sync_first else (repo.claim_due, repo.claim_sync)
    async with workspace_session(sm, workspace_id) as s:
        for claim in claims:
            claimed = await claim(s, now, lease)
            if claimed is not None:
                return claimed
    return None


async def _work(sm: Sessionmaker, importers: Importers, run: Row, deadline: float) -> None:
    """One slice of a run this worker took. If its lease ran out and another worker took the
    run meanwhile, every write it tries raises `LeaseLost` and changes nothing: it stops here
    and leaves the run to its new owner."""
    beat = asyncio.create_task(_heartbeat(sm, run)) if run.get("lease_token") else None
    try:
        await _work_owned(sm, importers, run, deadline)
    except LeaseLost:
        logger.warning("import run taken over by another worker", extra={"event": "import"})
    finally:
        if beat is not None:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await beat


HEARTBEAT_SECONDS = rules.LEASE_SECONDS / 3  # the lease is renewed this often while working


async def _heartbeat(sm: Sessionmaker, run: Row) -> None:
    """Keeps the run's lease while this worker is on it, however long one page takes (a
    ticket with a long history, slow files): every `HEARTBEAT_SECONDS` the lease is moved to
    `LEASE_SECONDS` from now, only while the run still carries this worker's token. Stops
    once another worker has the run; the fencing stops this worker's writes then."""
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            async with workspace_session(sm, run["workspace_id"]) as s:
                kept = await repo.renew_lease(
                    s, run["id"], token=run["lease_token"],
                    lease_until=datetime.now(UTC) + timedelta(seconds=rules.LEASE_SECONDS),
                )  # fmt: skip
        except Exception:  # a failed renewal is retried on the next beat
            logger.warning("import lease not renewed", extra={"event": "import"})
            continue
        if not kept:
            return


async def _work_owned(sm: Sessionmaker, importers: Importers, run: Row, deadline: float) -> None:
    ws = run["workspace_id"]
    syncing = run["state"] == "done"  # a finished run being asked for changes (M9)
    try:
        if syncing:
            await _sync_slice(sm, importers, run, deadline)
        else:
            await _slice(sm, importers, run, deadline)
    except RateLimited as exc:
        await _rate_limited(sm, run, exc)
    except SourceError as exc:
        if exc.permanent:
            await _stop(sm, ws, run, str(exc))
        else:
            await _retry(sm, importers.retry, run, exc)
    except (CannotOpen, BadFile) as exc:
        await _stop(sm, ws, run, str(exc))
    except BadExport as exc:
        await _stop(sm, ws, run, str(exc.problem))
    except ObjectMissing:
        await _stop(sm, ws, run, "The uploaded file is no longer stored. Upload it again.")
    except LeaseLost:
        raise  # not a failure of the run: `_work` stops this worker
    except Exception as exc:
        # Never the message: a database error can quote the customer's data.
        logger.error("import run failed: %s", type(exc).__name__, extra={"event": "import"})
        await _stop(sm, ws, run, "The import stopped on an unexpected error. See the server log.")


SYNC_RETRY_SECONDS = 3600  # a sync look that failed for good is tried again in an hour


async def _stop(sm: Sessionmaker, workspace_id: UUID, run: Row, message: str) -> None:
    """An import that can't go on fails. A sync that can't (a key that was revoked) is not
    ended: it says so in `last_error`, once in the history, and tries again in an hour."""
    if run["state"] != "done":
        await _fail(sm, workspace_id, run, message)
        return
    async with workspace_session(sm, workspace_id) as s:
        await repo.sync_error(
            s, run["id"], error=message, token=run["lease_token"],
            next_run_at=datetime.now(UTC) + timedelta(seconds=SYNC_RETRY_SECONDS),
        )  # fmt: skip
        if run["last_error"] != message[:500]:
            await repo.add_event(
                s, workspace_id, run["connection_id"], "failed", run_id=run["id"],
                detail={"error": message[:300], "sync": True},
            )  # fmt: skip


async def _retry(sm: Sessionmaker, policy: rules.RetryPolicy, run: Row, exc: SourceError) -> None:
    """A temporary error: the page is tried again after a backoff, up to `policy.attempts`
    failed tries, then once more isolating the records that fail (`_slice`). When even that
    try fails, the page can't be read: the run stops there (an import fails; a sync look is
    tried again in an hour), with its cursor still before the page."""
    ws, run_id = run["workspace_id"], run["id"]
    async with workspace_session(sm, ws) as s:
        current = await repo.run(s, run_id)  # pages saved this slice set the count back to 0
        attempts = int((current or run)["retry_attempts"] or 0) + 1
        if attempts <= policy.attempts:
            wait = policy.delay(attempts, exc.retry_after)
            await repo.retry_later(
                s, run_id, next_run_at=datetime.now(UTC) + timedelta(seconds=wait),
                error=str(exc), attempts=attempts, token=run["lease_token"],
            )  # fmt: skip
            return
    await _stop(sm, ws, run, rules.gave_up(run["source"], attempts, str(exc), run["state"]))


RATE_LIMIT_GIVE_UP = timedelta(hours=24)  # refused this long without a page read: it stops
RATE_LIMITED_TOO_LONG = (
    "The source kept refusing requests for being too many (rate limit) for 24 hours. Resume "
    "the run to try again."
)


async def _rate_limited(sm: Sessionmaker, run: Row, exc: RateLimited) -> None:
    """A 429: the run waits for the source's Retry-After. Once the source has refused it for
    `RATE_LIMIT_GIVE_UP` with no page read in between, it stops instead (an import fails and
    can be resumed; a sync look is tried again in an hour)."""
    async with workspace_session(sm, run["workspace_id"]) as s:
        since = await repo.rate_limit_streak(s, run["id"], token=run["lease_token"])
    if datetime.now(UTC) - since >= RATE_LIMIT_GIVE_UP:
        await _stop(sm, run["workspace_id"], run, RATE_LIMITED_TOO_LONG)
        return
    wait = rules.wait_seconds(exc.retry_after)
    await _pause(sm, run, wait, "The source is rate limiting this import.")


async def _pause(sm: Sessionmaker, run: Row, seconds: int, why: str) -> None:
    async with workspace_session(sm, run["workspace_id"]) as s:
        await repo.release(
            s, run["id"], next_run_at=datetime.now(UTC) + timedelta(seconds=seconds),
            token=run["lease_token"], error=why,
        )  # fmt: skip


async def _fail(sm: Sessionmaker, workspace_id: UUID, run: Row, message: str) -> None:
    async with workspace_session(sm, workspace_id) as s:
        await repo.finish(s, run["id"], state="failed", token=run["lease_token"], error=message)
        await repo.add_event(
            s, workspace_id, run["connection_id"], "failed", run_id=run["id"],
            detail={"error": message[:300]},
        )  # fmt: skip
        await audit.record_server(
            s, workspace_id, Area.imports, "failed", f"Import from {rules.label(run['source'])}",
            detail={"error": message[:300]},
        )  # fmt: skip


async def _slice(sm: Sessionmaker, importers: Importers, run: Row, deadline: float) -> None:
    ws, run_id = run["workspace_id"], run["id"]
    async with workspace_session(sm, ws) as s:
        conn = await repo.connection(s, run["connection_id"])
    if conn is None or conn["state"] == "closed":
        await _fail(sm, ws, run, "The connection was closed.")
        return
    connector = await _build(importers, ws, conn, sm)
    chosen = rules.options(run["options"], saved=True)
    groups = {g.external_id: g.name for g in await connector.groups()}
    ctx = _Ctx(
        sm=sm, ws=ws, run_id=run_id, source=run["source"], started_by=run["started_by"],
        team_map=chosen.team_map, status_map={**connector.status_map, **chosen.status_map},
        group_names=groups,
        store=importers.store, update_existing=True, tag_map=chosen.tag_map,
        field_map=chosen.field_map, names=chosen.names,
        keep_existing=bool(getattr(connector, "keeps_existing", False)),
    )  # fmt: skip
    noter = _isolating(connector, ctx, run, importers.retry)
    losses = rules.Losses()
    cursor: dict[str, Any] = dict(run["cursor"])
    counts: dict[str, Any] = dict(run["counts"])
    done: list[str] = list(cursor.get("done", []))
    if "discovered" not in counts:
        refused = await _bind_account(sm, ws, conn, connector) or await _account_refused(
            sm, ws, conn)  # fmt: skip
        if refused:  # before anything is written (Phases I-2, G-2)
            await _fail(sm, ws, run, refused)
            return
        # Before anything is written: a status the source defines that nobody mapped stops
        # the run (Phase 4), even when the run was started without a discovery.
        statuses = await _custom_statuses(connector, worker=True)
        missing = rules.unmapped_statuses(statuses or [], chosen.status_map)
        if missing and "tickets" in chosen.kinds:
            await _fail(sm, ws, run, _unmapped_message(missing))
            return
        if not _planned(conn, run_id):  # a slice that ran out of time after it is not redone
            try:
                planned = rules.Losses()
                conn = await _start_plan(sm, ws, run, conn, connector, chosen, planned)
            except plan_rules.PlanError as exc:
                await _fail(sm, ws, run, str(exc))
                return
            # Already saved with the plan; kept here so this slice's pages don't write over it.
            counts["losses"] = rules.merge_losses(counts.get("losses"), planned.take())
        counts.update(await _baseline(connector))
    elif _baseline_missing(counts):
        counts.update(await _recount(connector, counts))
    ctx.field_plan = _decided(conn, run_id)
    while True:
        kind = rules.next_kind(chosen.kinds, done)
        if kind is None:
            if _baseline_missing(counts):  # a last try, so a one-slice run gets one too
                counts.update(await _recount(connector, counts))
            await _complete(sm, importers, ws, run, conn, counts)
            return
        if time.monotonic() >= deadline:
            async with workspace_session(sm, ws) as s:
                await repo.release(
                    s, run_id, next_run_at=datetime.now(UTC), token=run["lease_token"]
                )
            return
        ctx.file_notes, ctx.warnings = [], []  # this page's own (`_prepare`, `_admit`)
        with rules.collecting(losses):
            page = await connector.page(kind, cursor.get("page"))
            items = rules.without_nul(list(page.items))
            if kind == "tickets":
                items = await _admit(ctx, items)
            kept = await _prepare(ctx, connector, items) if kind == "tickets" else []
        noted = (noter.take() if noter is not None else []) + ctx.file_notes
        ctx.unresolved = {f.external_id for f in noted if f.kind == "ticket"}
        try:
            async with workspace_session(sm, ws) as s:
                with rules.collecting(losses):
                    stats = await _write(s, ctx, kind, items)
                stats = await _note(s, ctx, run, noted, stats)
                counts[kind] = _add(counts.get(kind, {}), stats)
                counts["losses"] = rules.merge_losses(counts.get("losses"), losses.take())
                counts["warnings"] = _more_warnings(
                    connector, [*(counts.get("warnings") or []), *ctx.warnings]
                )
                skipped = getattr(connector, "bad_rows", None)
                if skipped is not None:
                    counts["rows_left_out"] = len(skipped)
                if page.cursor is None:
                    done.append(kind)
                    cursor = {"done": done}
                else:
                    cursor = {"done": done, "page": dict(page.cursor)}
                await repo.save_progress(
                    s, run_id, cursor=cursor, counts=counts,
                    lease_until=datetime.now(UTC) + timedelta(seconds=rules.LEASE_SECONDS),
                    token=run["lease_token"],
                )  # fmt: skip
        except Exception:
            await _discard(importers.store, kept)
            losses.take()  # the page wasn't saved: what it counted goes with it
            raise
        _isolate(noter, ctx, False)  # the page is saved: the next one starts with fresh tries


async def _start_plan(
    sm: Sessionmaker,
    ws: UUID,
    run: Row,
    conn: Row,
    connector: Any,
    chosen: rules.Options,
    losses: rules.Losses | None = None,
) -> Row:
    """The run's first slice, before anything is written (Phase 5): the field plan is decided
    again with what the source and the workspace have now (raises PlanError while anything
    is open), the approved contact and company fields are made, the decisions are kept on
    the connection for every later slice and sync pass, and the source's companies are
    stored with their metadata. What storing them counted (`company_over_limit`) is added to
    the run's losses in the same transaction, and left in `losses` for the caller's copy of
    the counts. Returns the connection as it is now."""
    if not {"contacts", "tickets"} & set(chosen.kinds):
        return conn
    # The source's own errors are raised as they are: the run pauses or retries on them.
    defs = await field_plan.definitions(connector) if isinstance(
        connector, rules.FieldSource) else None  # fmt: skip
    companies: list[rules.SourceCompany] = []
    if isinstance(connector, rules.CompanySource):
        companies = rules.without_nul(list(await connector.companies()))
    plan_losses = rules.Losses() if losses is None else losses
    async with workspace_session(sm, ws) as s:
        decisions: dict[str, plan_rules.Decision] = {}
        if defs is not None:
            outcomes = field_plan.check(defs, await field_plan.existing(s), chosen.names)
            decisions = plan_rules.decide(outcomes, chosen.field_plan)
            decisions = await field_plan.ensure(s, ws, decisions)
        locked = await repo.connection(s, conn["id"], lock=True)
        if locked is None:
            return conn
        with rules.collecting(plan_losses):  # into the run's report (final pre-push review)
            await _companies(s, ws, companies, decisions)
        # Kept with the companies in one transaction: `planned` tells later slices of this
        # run that this step is done (a big account's plan can outlast one slice).
        if decisions or companies or DECIDED_KEY in (locked["settings"] or {}):
            settings = {**locked["settings"], DECIDED_KEY: {
                "run_id": str(run["id"]), "decisions": field_plan.to_json(decisions),
                "planned": True}}  # fmt: skip
            await repo.put_settings(s, conn["id"], settings)
        counted = plan_losses.take()
        await repo.add_losses(s, run["id"], counted, token=run["lease_token"])
        for key, n in counted.items():
            plan_losses.add(key, n)
        found = await repo.connection(s, conn["id"])
    return found or conn


async def _bind_account(sm: Sessionmaker, ws: UUID, conn: Row, connector: Any) -> str | None:
    """An Intercom API connection made before Phase I-2 has no workspace id: it is asked
    once (`GET /me`) and bound, then checked against the workspace's other Intercom data.
    Returns why the run may not go on, or None. Other connections: nothing is asked."""
    settings = conn["settings"] or {}
    source = conn["source"]
    guarded = api_accounts.guarded(source)
    if source != intercom_account.SOURCE and not guarded:
        return None
    known = (
        api_accounts.account_of(settings, source)
        if guarded
        else intercom_account.account_of(settings)
    )
    if file_rules.is_file_mode(settings) or known:
        return None
    info = await connector.check()
    async with workspace_session(sm, ws) as s:
        locked = await repo.connection(s, conn["id"], lock=True)
        if locked is None:
            return None
        current = locked["settings"] or {}
        upgraded = (
            api_accounts.bound(source, current, info.account_id)
            if guarded
            else intercom_account.bound(current, info.account_id)
        )
        if upgraded is None:
            return None
        try:
            await intercom_account.check(s, ws, conn["id"], source, upgraded)
            await api_accounts.check(s, ws, conn["id"], source, upgraded)
        except (intercom_account.AccountClash, api_accounts.AccountClash) as exc:
            return str(exc)
        await repo.put_settings(s, conn["id"], upgraded)
    return None


async def _account_refused(sm: Sessionmaker, ws: UUID, conn: Row) -> str | None:
    """The Gorgias and one-account guards (Freshdesk, Help Scout, HubSpot, Zoho) again in the
    worker, before a run's first page and before every sync look (Phase G-2): a run started
    before the guard existed, or one that raced another account's import, stops before it
    writes. Nothing is asked of the source."""
    source = conn["source"]
    if source != gorgias_account.SOURCE and not api_accounts.guarded(source):
        return None
    async with workspace_session(sm, ws) as s:
        try:
            await gorgias_account.check(s, ws, conn["id"], source, conn["settings"] or {})
            await api_accounts.check(s, ws, conn["id"], source, conn["settings"] or {})
        except (gorgias_account.AccountClash, api_accounts.AccountClash) as exc:
            return str(exc)
    return None


def _planned(conn: Row, run_id: UUID) -> bool:
    found = (conn["settings"] or {}).get(DECIDED_KEY)
    return isinstance(found, Mapping) and found.get("run_id") == str(run_id) and bool(
        found.get("planned"))  # fmt: skip


def _decided(conn: Row, run_id: UUID) -> dict[str, plan_rules.Decision]:
    found = (conn["settings"] or {}).get(DECIDED_KEY)
    if not isinstance(found, Mapping) or found.get("run_id") != str(run_id):
        return {}
    return field_plan.from_json(found.get("decisions"))


async def _companies(
    s: AsyncSession,
    ws: UUID,
    companies: Sequence[rules.SourceCompany],
    decisions: Mapping[str, plan_rules.Decision],
) -> None:
    """The source's companies with their domains, description and approved custom values
    (Phase 5). Matched by name as contacts are linked; what a company already has in
    CeDesk is never replaced."""
    past = len(companies) - company_rules.MAX_COMPANIES
    if past > 0:  # never read past the cap, but never dropped unseen either
        rules.loss("company_over_limit", past)
    for found in companies[: company_rules.MAX_COMPANIES]:
        name = company_rules.tidy(found.name)
        if not name:
            continue
        company_id = await company_repo.ensure(s, ws, name, cap=company_rules.MAX_COMPANIES)
        if company_id is None:
            rules.loss("company_over_limit")
            continue
        values, rejected = _planned_values("company", found.fields, decisions)
        description = (found.description or "").strip()[:5000] or None
        note = rejected.note("company") if rejected.items else None
        if note:
            description = ((description or "") + "\n\n" + note).strip()[:5000]
        domains = [d for d in dict.fromkeys(x.strip().lower() for x in found.domains) if d]
        await company_repo.fill_metadata(
            s,
            company_id,
            domains=domains[:100],
            description=description,
            attributes=values,
            note=note,
        )


def _planned_values(
    entity: str, raw: Mapping[str, Any], decisions: Mapping[str, plan_rules.Decision]
) -> tuple[dict[str, Any], plan_rules.Rejections]:
    """A contact's or a company's custom values as the plan stores them. With a plan, a key
    with no decision (the source sent no definition for it: a refused definitions list, a
    key past the export's inference sample) is never dropped silently: it is counted
    (`field_value_rejected`) and kept as text with the rejected values. Without any plan
    (a source with no definitions) such values are left out, as before Phase 5."""
    out: dict[str, Any] = {}
    rejected = plan_rules.Rejections()
    for key, value in raw.items():
        if value is None or value == "" or value == []:
            continue
        d = _decision(decisions, entity, key)[1]
        if d is None:
            if decisions:
                rules.loss("field_value_rejected")
                rejected.add(f"{key} (no field definition)", value)
            continue
        if d.action != "store":
            rules.loss("field_skipped")
            continue
        try:
            out[d.target_key] = plan_rules.convert(d, value)
        except plan_rules.Rejected:
            rules.loss("field_value_rejected")
            rejected.add(str(key), value)
    return out, rejected


def _decision(
    decisions: Mapping[str, plan_rules.Decision], entity: str, key: object
) -> tuple[str, plan_rules.Decision | None]:
    """The plan's decision for a source field, and the key it is under. Its key is the one
    the run's naming rules give, or the old rule's: a run that began before they changed,
    or a field an earlier import made, keeps its old key (`plan_rules.check`)."""
    clean = rules.field_key(key)
    found = decisions.get(f"{entity}:{clean}")
    if found is None:
        old = rules.field_key(key, rules.NAMES_OLD)
        if (d := decisions.get(f"{entity}:{old}")) is not None:
            return old, d
    return clean, found


def _planned_ticket(t: Ticket, decisions: Mapping[str, plan_rules.Decision]) -> Ticket:
    """A ticket's custom values as the plan has them: converted, moved to tags (a
    multi-select the Admin chose tags for), or dropped (skip). A value the field can't hold
    is counted and kept as text in `source_rejected` (never dropped silently)."""
    if not decisions or not t.fields:
        return t
    fields: dict[str, Any] = {}
    tags = list(t.tags)
    rejected = plan_rules.Rejections()
    claimed: set[str] = set()
    for key, value in t.fields.items():
        clean, d = _decision(decisions, "ticket", key)
        if d is not None and clean in claimed:
            # Two source fields that clean to one key (`Order #`, `Order`): the plan covers
            # one; the other is kept as before the plan (a suffixed key), never overwritten
            # or skipped by a decision made for another field (final pre-push review).
            d = None
        claimed.add(clean)
        if d is None or value is None or value == "":
            fields[key] = value
            continue
        if d.action == "skip":
            rules.loss("field_skipped")
        elif d.action == "tags":
            tags += [x for x in plan_rules.tags_of(value) if x not in tags]
        else:
            try:
                fields[d.target_key] = plan_rules.convert(d, value)
            except plan_rules.Rejected:
                rules.loss("field_value_rejected")
                rejected.add(str(key), value)
    if rejected.items:
        fields["source_rejected"] = "; ".join(f"{k}: {v}" for k, v in rejected.items)
    return replace(t, fields=fields, tags=tags)


BASELINE_TRIES = 3  # slices that ask the source for its counts before the report says unknown


def _baseline_missing(counts: Mapping[str, Any]) -> bool:
    """The source's counts weren't obtained yet and may still be asked for."""
    tries = int(counts.get("discover_tries") or 0)
    return counts.get("discovered") is None and 0 < tries < BASELINE_TRIES


async def _recount(connector: SourceConnector, counts: Mapping[str, Any]) -> dict[str, Any]:
    """The source's counts asked again on a later slice, after the first slice couldn't get
    them; saved with the slice's next page."""
    tries = int(counts.get("discover_tries") or 0) + 1
    try:
        found = await connector.discover()
    except (SourceError, RateLimited):
        return {"discover_tries": tries}
    return {"discovered": {k: int(getattr(found, k)) for k in rules.KINDS}, "discover_tries": 0}


async def _baseline(connector: SourceConnector) -> dict[str, Any]:
    """What the run starts from, for its report (P0-3): the source's own counts (to compare
    with what was imported) and its warnings (what it can't bring). Asked on the run's first
    slice; when the source can't say then, later slices ask again (`_recount`, at most
    `BASELINE_TRIES` in all) and the run goes on. Counts never obtained read as unknown."""
    out: dict[str, Any] = {"discovered": None, "warnings": []}
    try:
        found = await connector.discover()
        out["discovered"] = {k: int(getattr(found, k)) for k in rules.KINDS}
    except (SourceError, RateLimited):
        out["discover_tries"] = 1
    warn = getattr(connector, "warnings", None)
    if callable(warn):
        try:
            said = warn()
            if isinstance(said, Awaitable):
                said = await said
            out["warnings"] = [str(w)[:300] for w in list(said or [])[:50]]
        except (SourceError, RateLimited):
            pass
    return out


WARNINGS_MAX = 50


def _more_warnings(connector: SourceConnector, had: Any) -> list[str]:
    """The run's warnings, plus any the connector found while reading (C21): a part of the
    source it was refused mid-run (ratings on a plan without them, a scope the key lacks).
    Before, those reached only a dry run. Each line once, in order, at most 50."""
    out = [str(w) for w in (had or [])]
    warn = getattr(connector, "warnings", None)
    if callable(warn):
        try:
            said = warn()
        except Exception:  # a connector's own report never stops the page being saved
            said = []
        if isinstance(said, list | tuple):
            out += [str(w)[:300] for w in said]
    return list(dict.fromkeys(out))[:WARNINGS_MAX]


class _SyncStopped(Exception):
    """The sync was stopped (go-live) while a look was reading: its page is not written."""


async def _sync_slice(sm: Sessionmaker, importers: Importers, run: Row, deadline: float) -> None:
    """One look at the source for what changed since the last one, as many pages as the
    time allows. The look's place is in the run's cursor, so a long one carries on."""
    ws, run_id = run["workspace_id"], run["id"]
    async with workspace_session(sm, ws) as s:
        conn = await repo.connection(s, run["connection_id"])
    if conn is None or conn["state"] == "closed":
        async with workspace_session(sm, ws) as s:
            await repo.stop_sync(s, run_id)  # the credentials are gone: nothing to ask with
        return
    connector = await _build(importers, ws, conn, sm)
    if not isinstance(connector, ChangeSource):
        raise SourceError("This source can't be asked what changed.", permanent=True)
    refused = await _bind_account(sm, ws, conn, connector) or await _account_refused(sm, ws, conn)
    if refused:  # a sync started before Phase I-2/G-2, next to another account's data
        raise SourceError(refused, permanent=True)
    chosen = rules.options(run["options"], saved=True)
    groups = {g.external_id: g.name for g in await connector.groups()}
    ctx = _Ctx(
        sm=sm, ws=ws, run_id=run_id, source=run["source"], started_by=run["started_by"],
        team_map=chosen.team_map, status_map={**connector.status_map, **chosen.status_map},
        group_names=groups,
        store=importers.store, update_existing=True, tag_map=chosen.tag_map,
        field_map=chosen.field_map, names=chosen.names,
        keep_existing=bool(getattr(connector, "keeps_existing", False)),
    )  # fmt: skip
    ctx.field_plan = _decided(conn, run_id)
    noter = _isolating(connector, ctx, run, importers.retry)
    mark: dict[str, Any] = dict((run["cursor"] or {}).get("sync") or {})
    if not mark.get("page") and "tickets" in chosen.kinds:
        # A status added in the source since the run started is never imported as Open
        # unseen: the sync stops and says which (final pre-push review).
        missing = rules.unmapped_statuses(
            await _custom_statuses(connector, worker=True) or [], chosen.status_map
        )
        if missing:
            raise SourceError(_unmapped_message(missing), permanent=True)
    now = datetime.now(UTC)
    started = datetime.fromisoformat(mark["started"]) if mark.get("started") else now
    if mark.get("since"):
        since = datetime.fromisoformat(mark["since"])
    else:  # a little before the last look, so a change made while it ran is not missed
        since = (run["last_sync_at"] or run["started_at"]) - timedelta(
            seconds=rules.SYNC_OVERLAP_SECONDS
        )
    counts: dict[str, Any] = dict(run["counts"])
    total: dict[str, int] = dict(counts.get("sync") or {})
    this_look: dict[str, int] = dict(mark.get("look") or {})
    page_cursor: Mapping[str, Any] | None = mark.get("page")
    losses = rules.Losses()
    while True:
        if time.monotonic() >= deadline:
            async with workspace_session(sm, ws) as s:
                await repo.release(
                    s, run_id, next_run_at=datetime.now(UTC), token=run["lease_token"]
                )
            return
        ctx.warnings = []
        with rules.collecting(losses):
            page = await connector.changed_tickets(since, page_cursor)
            items = await _admit(ctx, rules.without_nul(list(page.items)))
            kept = await _prepare(ctx, connector, items)
        noted = (noter.take() if noter is not None else []) + ctx.file_notes
        ctx.unresolved = {f.external_id for f in noted if f.kind == "ticket"}
        try:
            async with workspace_session(sm, ws) as s:
                with rules.collecting(losses):
                    stats = await _tickets(s, ctx, items)
                stats = await _note(s, ctx, run, noted, stats)
                if closed := await _close_gone(s, ctx, page.gone):
                    stats = _add(stats, {"closed_at_source": closed})
                total, this_look = _add(total, stats), _add(this_look, stats)
                # Read locked, as the cursor is saved: a stop that committed first (go-live)
                # rolls this page back; a later one waits for it.
                if not await repo.still_syncing(s, run_id, token=run["lease_token"]):
                    raise _SyncStopped
                counts["sync"] = total
                counts["losses"] = rules.merge_losses(counts.get("losses"), losses.take())
                counts["warnings"] = _more_warnings(
                    connector, [*(counts.get("warnings") or []), *ctx.warnings]
                )
                if page.cursor is None:
                    done_at = datetime.now(UTC)
                    await repo.sync_pass_done(
                        s, run_id, last_sync_at=started, counts=counts,
                        next_run_at=done_at + timedelta(seconds=rules.SYNC_EVERY_SECONDS),
                        token=run["lease_token"],
                    )  # fmt: skip
                else:
                    page_cursor = dict(page.cursor)
                    mark = {
                        "since": since.isoformat(), "started": started.isoformat(),
                        "page": page_cursor, "look": this_look,
                    }  # fmt: skip
                    await repo.save_progress(
                        s, run_id, cursor={"sync": mark}, counts=counts,
                        lease_until=datetime.now(UTC) + timedelta(seconds=rules.LEASE_SECONDS),
                        token=run["lease_token"],
                    )  # fmt: skip
        except _SyncStopped:
            await _discard(importers.store, kept)
            async with workspace_session(sm, ws) as s:
                await repo.release(
                    s, run_id, next_run_at=datetime.now(UTC), token=run["lease_token"]
                )
            return
        except Exception:
            await _discard(importers.store, kept)
            raise
        _isolate(noter, ctx, False)
        if page.cursor is None:
            return


async def _close_gone(s: AsyncSession, ctx: _Ctx, gone: Mapping[str, str]) -> int:
    """Tickets the source has since marked spam, trashed or deleted: their open or pending
    CeDesk copy is resolved, with a line saying why; nothing is deleted and an agent can
    reopen it. A copy merged into another ticket is left as the merge left it. Their SLA due
    time is worked out again, as for every other status change a sync makes."""
    if not gone:
        return 0
    found = await repo.ticket_ids_by_source(s, ctx.source, list(gone))
    merged = await repo.merge_survivors(s, list(found.values()))
    closed: list[UUID] = []
    now = datetime.now(UTC)
    for ext, ticket_id in sorted(found.items()):
        if ticket_id in merged:
            continue
        here = await repo.current(s, ticket_id)
        if here["status"] not in ("open", "pending"):
            continue
        await repo.apply_changes(
            s, ticket_id, {"status": "resolved", "resolved_at": now},
            first_reply_at=None, updated_at=now,
        )  # fmt: skip
        await repo.insert_message(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system",
            body=f"Resolved by the {rules.label(ctx.source)} sync: the ticket was marked "
            f"{gone[ext]} there. Reopen it if it still needs an answer.",
            created_at=now, author_member_id=None, author_name=None, channel_message_id=None,
        )  # fmt: skip
        closed.append(ticket_id)
    if closed:
        await sla.refresh(s, ticket_ids=closed)
    return len(closed)


# Records left out (P0-2)


def _isolate(noter: rules.RecordFailures | None, ctx: _Ctx, on: bool) -> None:
    if noter is not None:
        noter.isolate = on


def _isolating(
    connector: SourceConnector, ctx: _Ctx, run: Row, policy: rules.RetryPolicy
) -> rules.RecordFailures | None:
    """The connector's notes of records it left out (None: it notes none, as CSV), set to
    isolate failing records when this slice is the last try after the run's retries."""
    found = getattr(connector, "failures", None)
    noter = found if isinstance(found, rules.RecordFailures) else None
    _isolate(noter, ctx, int(run["retry_attempts"] or 0) >= policy.attempts)
    return noter


async def _note(
    s: AsyncSession, ctx: _Ctx, run: Row, noted: Sequence[rules.Failure], stats: dict[str, int]
) -> dict[str, int]:
    """Writes the page's noted records in its own transaction, before its cursor moves, and
    counts them: `failed` (left out) and `incomplete` (imported without all its history)."""
    if not noted:
        return stats
    await repo.note_failures(
        s, ctx.ws, ctx.run_id, ctx.source, noted, attempts=int(run["retry_attempts"] or 0) + 1
    )
    last = {(f.kind, f.external_id): f.category for f in noted}  # noted twice: the last
    partial = sum(1 for category in last.values() if category == "incomplete")
    extra = {"failed": len(last) - partial, "incomplete": partial}
    return _add(stats, {k: n for k, n in extra.items() if n})


# Files


async def _discard(store: ObjectStore, keys: Sequence[str]) -> None:
    for key in keys:
        try:
            await store.delete(key)
        except Exception:  # best effort: an unreferenced object is harmless
            logger.warning("import file left in storage", extra={"event": "import"})


def _fresh(
    messages: Sequence[Message], known: repo.MessageKeys | None
) -> tuple[list[Message], list[Message]]:
    """Of a ticket's source messages (oldest first), those not on the CeDesk ticket yet, and
    those that are, kept by an import without their id (as a description kept when the
    comments couldn't be read) and now read with one: they take that id, not a second copy.
    Without a known ticket, all are new. One with a source id is known by it; else it takes
    the place of one message kept without an id of its kind and second, each such message
    taken once. One without an id is known by (kind, second)."""
    if known is None:
        return list(messages), []
    ids, stamps, bare = known
    left = dict(bare)
    fresh: list[Message] = []
    adopted: list[Message] = []
    for message in messages:
        stamp = (message.kind, int(message.created_at.timestamp()))
        if message.external_id:
            if message.external_id[:200] in ids:
                continue
            if left.get(stamp, 0) > 0:
                left[stamp] -= 1
                adopted.append(message)
            else:
                fresh.append(message)
        elif stamp not in stamps:
            fresh.append(message)
    return fresh, adopted


def _worth_keeping(message: Message) -> bool:
    return bool(rules.body(message.body)) or bool(message.attachments)


SOURCE_ID_MAX = 200  # hd_ticket.source_id's limit
CSV_SOURCE = "csv"


async def _admit(ctx: _Ctx, items: list[Ticket]) -> list[Ticket]:
    """A page's tickets less those that can't be written as they are, each counted and named
    in the run's warnings, so the page and the run go on:
    - an id longer than `hd_ticket.source_id` holds (a CSV `ticket_id`): it would stop the
      page, and every resume of it, on the database's refusal;
    - a CSV ticket whose `ticket_id` is taken by a ticket of another customer (another file
      using the same ids). The same file again, or a split file, has the same customer, so
      it still updates its ticket; another customer's is never merged into it. The customer
      is the same when the requester's address is the ticket contact's, or when the import
      map leads from the requester to the ticket's contact (which still holds after the
      contact was merged or its email edited)."""
    out: list[Ticket] = []
    for t in items:
        if len(t.external_id) > SOURCE_ID_MAX:
            rules.loss("ticket_id_too_long")
            ctx.warnings.append(f"Ticket id over {SOURCE_ID_MAX} characters left out: "
                                f"{t.external_id[:60]}...")  # fmt: skip
        else:
            out.append(t)
    if ctx.source != CSV_SOURCE or not out:
        return out
    async with workspace_session(ctx.sm, ctx.ws) as s:
        have = await repo.ticket_ids_by_source(s, ctx.source, [t.external_id for t in out])
        addresses = await repo.ticket_addresses(s, list(set(have.values())))
        contacts = await repo.ticket_contacts(s, list(set(have.values())))
        requesters = await repo.mapped(
            s, ctx.source, "contact", list({t.requester.external_id for t in out})
        )
    taken: set[str] = set()
    for t in out:
        ticket_id = have.get(t.external_id)
        if ticket_id is None or t.external_id in taken:
            continue
        email = normalise_email(t.requester.email or "") or rules.placeholder_email(
            ctx.source, t.requester.external_id
        )
        if email.lower() in addresses.get(ticket_id, set()):
            continue
        contact = contacts.get(ticket_id)
        if contact is None or requesters.get(t.requester.external_id) != contact:
            taken.add(t.external_id)
            rules.loss("ticket_id_taken")
            ctx.warnings.append(
                f"ticket_id {t.external_id[:100]} is already used here by another customer's "
                "ticket (an earlier file): this file's ticket was left out, not merged into it."
            )
    return [t for t in out if t.external_id not in taken]


async def _prepare(ctx: _Ctx, connector: SourceConnector, items: list[Ticket]) -> list[str]:
    """Before a page of tickets is written: which are already here, and the files of the
    messages about to be added, copied to the object store. Runs outside any transaction (a
    download can be slow). Returns the stored keys, for `_discard` if the page then fails."""
    unique = {t.external_id: t for t in items}
    async with workspace_session(ctx.sm, ctx.ws) as s:
        ctx.have = await repo.ticket_ids_by_source(s, ctx.source, list(unique))
        # An archived ticket (md O3) was imported already: skipped, never made again, and a
        # sync look leaves it as archived (it is read only).
        ctx.archived = await archive_repo.source_ids(s, ctx.source, list(unique))
        merged = await repo.merge_survivors(s, list(ctx.have.values()))
        ctx.survivors = {ext: merged[t] for ext, t in ctx.have.items() if t in merged}
        ctx.seen = (
            await repo.message_keys(s, list({*ctx.have.values(), *merged.values()}))
            if ctx.update_existing
            else {}
        )
        ctx.cfg = ctx.cfg or await triage.config(s)
    for ticket_id, survivor in merged.items():  # what either has is known (merges copy)
        if ticket_id in ctx.seen and survivor in ctx.seen:
            mine, theirs = ctx.seen[ticket_id], ctx.seen[survivor]
            ctx.seen[ticket_id] = (mine[0] | theirs[0], mine[1] | theirs[1], mine[2] | theirs[2])
    ctx.blocked = _unreconciled(ctx, unique) if ctx.source == gorgias_parse.SOURCE else set()
    ctx.ticket_ids = {ext: ctx.survivors.get(ext) or ctx.have.get(ext) or uuid4() for ext in unique}
    ctx.files = {}
    ctx.file_notes = [
        rules.Failure("ticket", ext, "incomplete", gorgias_parse.CROSS_MODE_CONFLICT)
        for ext in sorted(ctx.blocked)
    ]
    stored: list[str] = []
    files = connector if isinstance(connector, FileSource) else None
    try:
        for ext, ticket in unique.items():
            known_id = ctx.have.get(ext)
            if ext in ctx.archived or (known_id is not None and not ctx.update_existing):
                continue
            if ext in ctx.blocked:
                continue
            known = ctx.seen.get(known_id) if known_id is not None else None
            kept_ones = sorted((m for m in ticket.messages if _worth_keeping(m)),
                               key=lambda m: m.created_at)  # fmt: skip
            new_ones = {id(m) for m in _fresh(kept_ones, known)[0]}
            for message in ticket.messages:
                if id(message) not in new_ones:
                    continue
                kept: list[_Kept | _Linked] = []
                if len(rules.body(message.body)) > rules.BODY_MAX:
                    kept.append(await _body_file(ctx, ctx.ticket_ids[ext], message, stored))
                if message.attachments:
                    kept += await _copy_files(ctx, files, ctx.ticket_ids[ext], ext, message, stored)
                if kept:
                    ctx.files[id(message)] = kept
    except BaseException:
        await _discard(ctx.store, stored)
        raise
    return stored


def _unreconciled(ctx: _Ctx, unique: Mapping[str, Ticket]) -> set[str]:
    """Gorgias tickets already here whose messages are in another identity space than the
    page's (Gorgias plan G-8): their source message ids against synthetic export ids. Such a
    ticket is left exactly as it is (nothing added or changed) and noted, never merged by
    text or time."""
    out: set[str] = set()
    for ext, ticket in unique.items():
        known_id = ctx.have.get(ext)
        if known_id is None or ext in ctx.archived:
            continue
        here = ctx.seen.get(known_id, (set(), set(), {}))[0]
        coming = [m.external_id for m in ticket.messages if _worth_keeping(m)]
        if gorgias_parse.cross_mode_conflict(here, coming):
            rules.loss("cross_mode_conflict")
            out.add(ext)
    return out


async def _body_file(ctx: _Ctx, ticket_id: UUID, message: Message, stored: list[str]) -> _Kept:
    """A message longer than `hd_message.body` holds: its whole text, as a .txt file on the
    message (the message itself shows the start and says so). Nothing is cut (P0-6)."""
    attachment_id = uuid4()
    key = object_key(ctx.ws, ticket_id, attachment_id)
    text = rules.body(message.body)
    if message.kind == "customer":  # card numbers, as in the message itself
        assert ctx.cfg is not None  # `_prepare` read it
        text = triage.clean(ctx.cfg, text, rules.TEXT_SAFETY_MAX).text
    data = text.encode()
    await ctx.store.put(key, data, content_type="text/plain")
    stored.append(key)
    rules.loss("body_as_file")
    return _Kept(attachment_id, key, "full-message.txt", len(data), "text/plain")


FILE_TRIES = 3  # a file that fails for a moment is tried this often, then kept as a link
FILE_RETRY_SECONDS = 2.0  # the wait before the 2nd try; doubled before the 3rd


async def _fetch(connector: FileSource, att: rules.Attachment) -> tuple[bytes | None, str]:
    """The file's bytes, or None and why not. A temporary error is tried `FILE_TRIES` times
    with a short wait; a 429 still pauses the whole run (`RateLimited` is raised). One file
    never holds a page: before (live B-29, B-42) a host the server couldn't reach made the
    page retry for hours and the import stalled."""
    for attempt in range(1, FILE_TRIES + 1):
        try:
            data = await connector.fetch(att, rules.FILE_MAX)
        except rules.FileUnusable as exc:
            return None, exc.key
        except rules.RecordGone:
            return None, "file_gone"
        except ValueError:  # the link isn't an address (`urlsplit` refuses it)
            return None, "file_unreachable"
        except SourceError as exc:
            if exc.permanent:
                return None, "file_gone"
            if attempt == FILE_TRIES:
                return None, "file_unreachable"
            await asyncio.sleep(FILE_RETRY_SECONDS * 2 ** (attempt - 1))
            continue
        return data, "" if data is not None else "file_gone"
    return None, "file_unreachable"  # pragma: no cover


_LINK_WHY = {
    "files_over_limit": "more than 20 files on the message",
    "file_too_big": "over 25 MB",
    "file_gone": "over 25 MB or no longer in the source",
    "file_unreachable": "the file's host couldn't be reached",
    "file_empty": "an empty file",
    "file_no_access": "this source's files can't be read by the importer",
    "file_placeholder": "the source sent a placeholder picture instead of the file",
}


async def _copy_files(
    ctx: _Ctx,
    connector: FileSource | None,
    ticket_id: UUID,
    external_id: str,
    message: Message,
    stored: list[str],
) -> list[_Kept | _Linked]:
    """Copies the message's files to the object store. A file that can't be copied (past
    20 on the message, over 25 MB, gone, unreachable, empty) is never dropped: it becomes a
    link line, is counted by reason, and one that should have been copied (gone,
    unreachable) notes its ticket `incomplete` with why (P0-3, P0-6)."""
    out: list[_Kept | _Linked] = []
    trouble: dict[str, int] = {}
    for i, att in enumerate(message.attachments):
        data: bytes | None = None
        if connector is None:
            why = "file_no_access"
        elif i >= rules.FILES_PER_MESSAGE:
            why = "files_over_limit"
        elif att.size is not None and att.size > rules.FILE_MAX:
            why = "file_too_big"
        else:
            data, why = await _fetch(connector, att)
            if data is not None and not data:
                why = "file_empty"
        if why:
            text = _LINK_WHY.get(why, rules.LOSS_KEYS.get(why, "it couldn't be copied"))
            out.append(_Linked(rules.link_line(att.name, att.size, att.url, text)))
            if why in rules.LOSS_KEYS:
                rules.loss(why)
            # A file the connector itself refused (sign-in needed: the Zendesk export) was
            # meant to be copied, so it counts too; with no connector at all it never was.
            refused = why == "file_no_access" and connector is not None
            if why in ("file_gone", "file_unreachable", "file_placeholder") or refused:
                trouble[why] = trouble.get(why, 0) + 1
            continue
        assert data is not None
        attachment_id = uuid4()
        key = object_key(ctx.ws, ticket_id, attachment_id)
        mime = clean_mime(att.mime)
        await ctx.store.put(key, data, content_type=mime)
        stored.append(key)
        out.append(_Kept(attachment_id, key, clean_name(att.name), len(data), mime))
    if trouble:
        said = "; ".join(f"{n} {_LINK_WHY.get(w, w)}" for w, n in sorted(trouble.items()))
        ctx.file_notes.append(
            rules.Failure("ticket", external_id[:200], "incomplete",
                          f"Files kept as links instead of copies: {said}.")
        )  # fmt: skip
    return out


def _add(total: Mapping[str, int], more: Mapping[str, int]) -> dict[str, int]:
    out = dict(total)
    for key, value in more.items():
        out[key] = out.get(key, 0) + value
    return out


async def _complete(
    sm: Sessionmaker, importers: Importers, ws: UUID, run: Row, conn: Row, counts: Mapping[str, Any]
) -> None:
    closed = False
    async with workspace_session(sm, ws) as s:
        # Locked: a sync stop sent now waits, then sees the run done and deletes the
        # credentials; one sent before shows here as sync off.
        current = await repo.run(s, run["id"], lock=True)
        syncing = bool(current and current["sync_on"])
        if syncing:
            now = datetime.now(UTC)
            await repo.finish_to_sync(
                s, run["id"], last_sync_at=run["started_at"], counts=counts,
                next_run_at=now + timedelta(seconds=rules.SYNC_EVERY_SECONDS),
                token=run["lease_token"],
            )  # fmt: skip
        else:
            await repo.finish(s, run["id"], state="done", token=run["lease_token"], counts=counts)
        await repo.add_event(
            s, ws, run["connection_id"], "finished", run_id=run["id"], detail=counts
        )
        await audit.record_server(
            s, ws, Area.imports, "finished", f"Import from {rules.label(run['source'])}",
            detail={"syncing": syncing},
        )  # fmt: skip
        if not syncing and await repo.close_connection(s, run["connection_id"]):
            await repo.add_event(
                s, ws, run["connection_id"], "credentials_deleted", run_id=run["id"]
            )
            closed = True
    if closed:
        await delete_files(importers.store, conn)


# Writing a page


async def _write(s: AsyncSession, ctx: _Ctx, kind: str, items: list[Any]) -> dict[str, int]:
    if kind == "contacts":
        return await _contacts(s, ctx, items)
    if kind == "tickets":
        return await _tickets(s, ctx, items)
    if kind == "articles":
        return await _articles(s, ctx, items)
    return await _replies(s, ctx, items)


async def _contact(s: AsyncSession, ctx: _Ctx, contact: Contact) -> UUID:
    known = ctx.contacts.get(contact.external_id)
    if known is not None:
        return known
    found = (await repo.mapped(s, ctx.source, "contact", [contact.external_id])).get(
        contact.external_id
    )
    if found is None:
        email = normalise_email(contact.email or "") or rules.placeholder_email(
            ctx.source, contact.external_id
        )
        found = await ticket_repo.upsert_contact(
            s, ctx.ws, email, (contact.name or "").strip()[:120] or email
        )
        await repo.put_map(s, ctx.ws, ctx.source, "contact", contact.external_id, found)
        phone = (contact.phone or "").strip()[:50] or None
        if phone:
            await repo.contact_details(s, found, phone=phone)
        organization = company_rules.tidy(contact.organization or "")
        if organization and await company_repo.can_take_company(s, found):
            company = await company_repo.ensure(
                s, ctx.ws, organization, cap=company_rules.MAX_COMPANIES
            )
            if company is not None:
                await company_repo.link_if_none(s, company, found)
            else:
                rules.loss("company_over_limit")
        values, rejected = _planned_values("contact", contact.attributes, ctx.field_plan)
        if values:
            await repo.fill_attributes(s, found, values)
        if rejected.items:
            await repo.add_contact_note(s, ctx.ws, found, rejected.note("contact"))
    await _aliases(s, ctx, found, contact)
    await _source_notes(s, ctx, found, contact)
    ctx.contacts[contact.external_id] = found
    return found


async def _source_notes(s: AsyncSession, ctx: _Ctx, contact_id: UUID, contact: Contact) -> None:
    """The source's notes about the customer (`Contact.notes`, a Gorgias custom export): one
    contact note, added once, also to a contact an earlier import made (nothing else of it
    is changed); the same text again adds nothing."""
    body = (contact.notes or "").strip()
    if body and not await repo.has_contact_note(s, contact_id, body):
        await repo.add_contact_note(s, ctx.ws, contact_id, body)


async def _aliases(s: AsyncSession, ctx: _Ctx, contact_id: UUID, contact: Contact) -> None:
    """The source's other addresses of a contact become its aliases (Phase 4; every
    connector that gives `other_emails`). One that belongs to another contact is counted
    (`alias_conflict`) and left there: never taken, never merged."""
    primary = normalise_email(contact.email or "")
    for raw in list(contact.other_emails)[:ALIASES_MAX]:
        email = normalise_email(raw)
        if not email or email == primary or not 3 <= len(email) <= 254:
            continue
        if await repo.add_alias(s, ctx.ws, contact_id, email) == "conflict":
            rules.loss("alias_conflict")


ALIASES_MAX = 20  # other addresses kept per contact


async def _contacts(s: AsyncSession, ctx: _Ctx, items: list[Contact]) -> dict[str, int]:
    have = set(await repo.mapped(s, ctx.source, "contact", [c.external_id for c in items]))
    created = 0
    for contact in items:
        if contact.external_id not in have:  # the same contact twice on a page: once
            await _contact(s, ctx, contact)
            have.add(contact.external_id)
            created += 1
        elif contact.notes:  # here already: only its notes may be new
            await _contact(s, ctx, contact)
    return {"created": created, "skipped": len(items) - created}


async def _member(s: AsyncSession, ctx: _Ctx, email: str | None) -> Row | None:
    if not email:
        return None
    key = email.strip().lower()
    if key not in ctx.members:
        ctx.members[key] = await auth_repo.active_member_for_email(s, key)
    return ctx.members[key]


async def _tickets(s: AsyncSession, ctx: _Ctx, items: list[Ticket]) -> dict[str, int]:
    """Writes a page prepared by `_prepare`: new tickets are created; ones already here get
    their new messages, status, owner and new tags (an import run again, or a sync look), and
    count as skipped when nothing changed. Archived ones (md O3) are always skipped."""
    items = [_planned_ticket(t, ctx.field_plan) for t in items]
    if ctx.team_map:  # a team deleted since the run started is as if never mapped
        teams = await repo.team_names(s)
        ctx.team_map = {k: v for k, v in ctx.team_map.items() if v is None or v in teams}
    unique = {t.external_id: t for t in items}
    fresh = [t for key, t in unique.items() if key not in ctx.have and key not in ctx.archived]
    stats = {
        "created": 0, "skipped": len(unique) - len(fresh) + len(items) - len(unique),
        "updated": 0, "new_messages": 0, "unknown_agent_messages": 0,
        "files": 0, "files_linked": 0,
    }  # fmt: skip
    cfg = ctx.cfg = ctx.cfg or await triage.config(s)
    ids: list[UUID] = []
    if fresh:
        # The numbers are taken in their own short transaction: the counter row stays locked
        # only for that statement, not for the whole batch.
        async with workspace_session(ctx.sm, ctx.ws) as reserved:
            first = await ticket_repo.reserve_numbers(reserved, ctx.ws, len(fresh))
        for offset, ticket in enumerate(fresh):
            ids.append(await _ticket(s, ctx, cfg, ticket, first + offset, stats))
            stats["created"] += 1
    if ctx.update_existing:
        for key, ticket in unique.items():
            if key in ctx.have and key not in ctx.blocked:
                if key in ctx.survivors:
                    ticket_id = ctx.survivors[key]
                    changed = await _into_survivor(s, ctx, cfg, ctx.have[key], ticket_id, ticket,
                                                   stats)  # fmt: skip
                else:
                    ticket_id, changed = await _refresh(s, ctx, cfg, ctx.have[key], ticket, stats)
                if changed:  # one with nothing new stays "skipped"
                    stats["skipped"] -= 1
                    ids.append(ticket_id)
    # An old open ticket has a due time in the past; the SLA code files that breach as
    # already alerted when a change (an import) makes it, so nobody is paged for it.
    if ids:
        await sla.refresh(s, ticket_ids=ids)
    # Their failures are resolved only when this read got all of them: a ticket noted on this
    # page (part of its history missing) stays open however often it is imported (P0-2).
    complete = [key for key in unique if key not in ctx.unresolved]
    await repo.resolve_failures(s, ctx.source, "ticket", complete)
    return stats


_CUT_NOTE = "\n\n[This message is longer than CeDesk shows: the whole text is in full-message.txt.]"


async def _add_message(
    s: AsyncSession,
    ctx: _Ctx,
    cfg: triage.Config,
    ticket_id: UUID,
    t: Ticket,
    message: Message,
    seen: set[str],
    removed: set[Any],
    stats: dict[str, int],
) -> set[Any]:
    """One source message on a ticket, with its files; returns the card numbers removed so far."""
    body = rules.body(message.body) or ("(attachment)" if message.attachments else "")
    long = len(body) > rules.BODY_MAX  # the whole text is then a .txt too (`_body_file`)
    author_member, name = None, message.author_name
    if message.kind == "customer":  # cleaned before it is cut: no half a number stays
        cleaned = triage.clean(cfg, body, rules.TEXT_SAFETY_MAX if long else rules.BODY_MAX)
        body, removed = cleaned.text, removed | cleaned.numbers
        name = name or t.requester.name
    else:
        member = await _member(s, ctx, message.author_email)
        if member is not None:
            author_member, name = member["id"], member["name"]
        else:
            name = rules.unknown_agent(name, ctx.source)
            if message.kind == "agent":
                stats["unknown_agent_messages"] += 1
    if long:
        body = body[: rules.BODY_MAX - len(_CUT_NOTE)] + _CUT_NOTE
    external = message.external_id[:200] if message.external_id else None
    if external in seen:
        external = None
    if external:
        seen.add(external)
    message_id = await repo.insert_message(
        s, workspace_id=ctx.ws, ticket_id=ticket_id, kind=message.kind, body=body,
        created_at=message.created_at, author_member_id=author_member, author_name=name,
        channel_message_id=external, recipients=_recipients(message),
    )  # fmt: skip
    for file in ctx.files.get(id(message), []):
        if isinstance(file, _Kept):
            await attach_repo.insert(
                s, attachment_id=file.attachment_id, workspace_id=ctx.ws, ticket_id=ticket_id,
                object_key=file.key, name=file.name, size=file.size, mime=file.mime,
                uploaded_by=None, message_id=message_id,
            )  # fmt: skip
            stats["files"] += 1
        else:
            await repo.insert_message(
                s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system", body=file.line,
                created_at=message.created_at + timedelta(milliseconds=1),
                author_member_id=None, author_name=None, channel_message_id=None,
            )  # fmt: skip
            stats["files_linked"] += 1
    return removed


async def _refresh(
    s: AsyncSession,
    ctx: _Ctx,
    cfg: triage.Config,
    ticket_id: UUID,
    t: Ticket,
    stats: dict[str, int],
) -> tuple[UUID, bool]:
    """A ticket already imported, seen again (a sync look, or the import run again): its
    messages that aren't here yet, where the source now has its status (M9), its assignee
    and team when they map to CeDesk, and tags it gained. No message is changed or removed,
    no tag is taken off, and an owner the source doesn't name is left as it is. Returns the
    ticket and whether anything changed."""
    known = ctx.seen.get(ticket_id, (set(), set(), {}))
    messages = sorted((m for m in t.messages if _worth_keeping(m)), key=lambda m: m.created_at)
    fresh, adopted = _fresh(messages, known)
    for message in adopted:  # kept before without its id: it is known by it from now on
        stamp = (message.kind, int(message.created_at.timestamp()))
        await repo.adopt_message_id(s, ticket_id, stamp, message.external_id or "")
    seen = set(known[0])
    removed: set[Any] = set()
    removed_at: datetime | None = None
    for message in fresh:
        before = len(removed)
        removed = await _add_message(s, ctx, cfg, ticket_id, t, message, seen, removed, stats)
        if removed_at is None and len(removed) > before:
            removed_at = message.created_at
    last = messages[-1].created_at if messages else t.created_at
    if removed:
        await repo.insert_message(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system",
            body=triage.removed_line(len(removed)),
            created_at=(removed_at or last) + timedelta(milliseconds=2),
            author_member_id=None, author_name=None, channel_message_id=None,
        )  # fmt: skip
    state = rules.status(t.status, ctx.status_map)
    resolved_at = (t.resolved_at or t.updated_at or last) if state == "resolved" else None
    # A rating is history whatever the ticket's status now (P1-12).
    if t.csat is not None and not ctx.keep_existing:
        contact_id = await _contact(s, ctx, t.requester)
        await repo.insert_csat(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, contact_id=contact_id,
            score=t.csat.score, comment=_rating_comment(ctx, t.csat.comment),
            source=ctx.source, rated_at=t.csat.rated_at or resolved_at or last,
        )  # fmt: skip
    if fresh:
        await triage.retriage(s, ticket_id, cfg=cfg)
        stats["new_messages"] += len(fresh)
    if ctx.keep_existing:  # its status, owner, tags and values stay as they are here
        enriched = await _enrich(s, ctx, ticket_id, t, resolved_at or last, len(fresh))
        if fresh or enriched:
            stats["updated"] += 1
        return ticket_id, bool(fresh or enriched)
    # A linked ticket may have been imported since. A ticket from before links were
    # recorded gets none added: one an agent removed can't be told from a new one.
    seen_before = await repo.seen(s, ticket_id) or {}
    linked = await _link(
        s, ctx, ticket_id, t, seen_before.get("linked") or (), add="linked" in seen_before
    )
    notes, now, synced = await _apply_source_changes(
        s, ctx, ticket_id, t, resolved_at, messages, last
    )
    if notes:
        await repo.insert_message(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system",
            body=f"Updated from {rules.label(ctx.source)}: " + "; ".join(notes),
            created_at=datetime.now(UTC), author_member_id=None, author_name=None,
            channel_message_id=None,
        )  # fmt: skip
    # Its record check is replaced: the old problem goes. A value the sync left as it is (a
    # CeDesk change the source didn't change again) isn't a problem; a recheck shows it.
    await repo.clear_checks(s, [ticket_id], run_id=ctx.run_id)  # other runs' rows stay
    with rules.collecting(rules.Losses()):  # already counted when the ticket was imported
        now["check"] = await _check(
            s, ctx, ticket_id, t, messages, skip={"status", "priority", "tags", "fields"} - synced
        )
    now["linked"] = linked
    await repo.put_seen(s, ctx.ws, ticket_id, now)
    touched = bool(fresh or notes)
    if touched:  # a status-only change is an update too
        stats["updated"] += 1
    return ticket_id, touched


async def _into_survivor(
    s: AsyncSession,
    ctx: _Ctx,
    cfg: triage.Config,
    merged_id: UUID,
    survivor: UUID,
    t: Ticket,
    stats: dict[str, int],
) -> bool:
    """A ticket merged into another in CeDesk, seen again: its new messages go to the ticket
    it was merged into, and its rating when that one has none. The source's status, owner,
    team, tags, fields and links are not applied: the survivor is another CeDesk ticket, and
    the merged one stays as the merge left it. Whether anything was added."""
    known = ctx.seen.get(merged_id, (set(), set(), {}))
    messages = sorted((m for m in t.messages if _worth_keeping(m)), key=lambda m: m.created_at)
    fresh = _fresh(messages, known)[0]
    seen = set(known[0])
    removed: set[Any] = set()
    removed_at: datetime | None = None
    for message in fresh:
        before = len(removed)
        removed = await _add_message(s, ctx, cfg, survivor, t, message, seen, removed, stats)
        if removed_at is None and len(removed) > before:
            removed_at = message.created_at
    last = messages[-1].created_at if messages else t.created_at
    if removed:
        await repo.insert_message(
            s, workspace_id=ctx.ws, ticket_id=survivor, kind="system",
            body=triage.removed_line(len(removed)),
            created_at=(removed_at or last) + timedelta(milliseconds=2),
            author_member_id=None, author_name=None, channel_message_id=None,
        )  # fmt: skip
    rated = t.csat is not None and not await repo.has_csat(s, survivor)
    if t.csat is not None and rated:
        here = await repo.current(s, survivor)
        await repo.insert_csat(
            s, workspace_id=ctx.ws, ticket_id=survivor, contact_id=here["contact_id"],
            score=t.csat.score, comment=_rating_comment(ctx, t.csat.comment),
            source=ctx.source, rated_at=t.csat.rated_at or t.resolved_at or last,
        )  # fmt: skip
    if fresh:
        await triage.retriage(s, survivor, cfg=cfg)
        stats["new_messages"] += len(fresh)
    if fresh or rated:
        stats["updated"] += 1
    return bool(fresh or rated)


def _seen_values(t: Ticket, ctx: _Ctx) -> dict[str, Any]:
    """The source's values for a ticket, as CeDesk maps them: what `hd_import_seen` keeps."""
    return {
        "status": rules.status(t.status, ctx.status_map),
        "priority": rules.priority(t.priority),
        "assignee": (t.assignee_email or "").strip().lower() or None,
        "group": t.group_id,
        "subject": rules.subject(t.subject),
        "tags": rules.clean_tags(t.tags, ctx.source, ctx.tag_map, ctx.names),
        "fields": _fields(t, ctx),
    }


def _rating_comment(ctx: _Ctx, comment: str | None) -> str | None:
    assert ctx.cfg is not None  # `_prepare` read it
    return triage.clean(ctx.cfg, comment or "", rules.BODY_MAX).text[:2000] or None


async def _enrich(
    s: AsyncSession,
    ctx: _Ctx,
    ticket_id: UUID,
    t: Ticket,
    rated_fallback: datetime,
    messages: int = 0,
) -> bool:
    """What an export may add to a ticket CeDesk already has (`keeps_existing`, Gorgias plan
    §23): only what is missing, never a value that is here. A field whose key the ticket
    doesn't have yet is added; a rating is added when the ticket has none. Status, priority,
    subject, assignee, team, tags, existing field values and messages are left as they are
    (they may be CeDesk changes). Says what it added in a system line, with `messages`: how
    many of its messages the caller added (ones that weren't here)."""
    added: list[str] = [f"{messages} message{'s' if messages != 1 else ''}"] if messages else []
    with rules.collecting(rules.Losses()):  # counted when the ticket was first imported
        coming = _fields(t, ctx)
    here = await repo.current(s, ticket_id)
    fields = dict(here["fields"] or {})
    new = {k: v for k, v in coming.items() if k not in fields and v not in (None, "")}
    if new:
        fields.update(new)
        await repo.apply_changes(s, ticket_id, {"fields": fields}, first_reply_at=None,
                                 updated_at=datetime.now(UTC))  # fmt: skip
        added.append("fields " + ", ".join(sorted(new)))
    if t.csat is not None and not await repo.has_csat(s, ticket_id):
        await repo.insert_csat(  # the ticket's own customer: no contact is made for it
            s, workspace_id=ctx.ws, ticket_id=ticket_id, contact_id=here["contact_id"],
            score=t.csat.score, comment=_rating_comment(ctx, t.csat.comment),
            source=ctx.source, rated_at=t.csat.rated_at or rated_fallback,
        )  # fmt: skip
        added.append("satisfaction rating")
    if added:
        await repo.insert_message(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system",
            body=f"Added from a {rules.label(ctx.source)} export (nothing here was changed): "
            + "; ".join(added),
            created_at=datetime.now(UTC), author_member_id=None, author_name=None,
            channel_message_id=None,
        )  # fmt: skip
    return bool(added)


async def _apply_source_changes(
    s: AsyncSession,
    ctx: _Ctx,
    ticket_id: UUID,
    t: Ticket,
    resolved_at: datetime | None,
    messages: Sequence[Message],
    last: datetime,
) -> tuple[list[str], dict[str, Any], set[str]]:
    """Applies what changed in the source since it was last read, and only that (P1-10,
    `rules.sync_decision`). Returns the words of the system line (none when nothing
    changed), what the source shows now (for `hd_import_seen`, written by the caller), and
    which of status, priority, tags and fields the source changed."""
    with rules.collecting(rules.Losses()):  # already counted when the ticket was imported
        now = _seen_values(t, ctx)
    before = await repo.seen(s, ticket_id)
    here = await repo.current(s, ticket_id)
    plan = rules.sync_decision(before, now)
    changes: dict[str, Any] = {}
    notes: list[str] = []

    def note(what: str, field_name: str, before_value: Any) -> None:
        edited = (
            before is not None and before_value is not None and here[field_name] != before_value
        )
        notes.append(what + (" (replacing a CeDesk change)" if edited else ""))

    for key, value in plan.apply.items():
        if key == "status" and value != here["status"]:
            changes["status"] = value
            changes["resolved_at"] = resolved_at
            note(f"status {value}", "status", (before or {}).get("status"))
        elif key == "priority" and value != here["priority"]:
            changes["priority"] = value
            note(f"priority {value}", "priority", (before or {}).get("priority"))
        elif key == "subject" and value and value != here["subject"]:
            cleaned = triage.clean(ctx.cfg or await triage.config(s), value, rules.SUBJECT_MAX)
            changes["subject"] = cleaned.text or rules.subject(None)
            note("subject", "subject", None)
        elif key == "assignee":
            member = await _member(s, ctx, value)
            if value and member is None:  # someone CeDesk doesn't know: the owner stays
                continue
            new_id = member["id"] if member else None
            if new_id != here["assignee_id"]:
                changes["assignee_id"] = new_id
                notes.append(
                    f"assigned to {member['name'] or member['email']}" if member else "unassigned"
                )
        elif key == "group":
            team = ctx.team_map.get(value) if value else None
            if value and team is None:  # a group with no team here: the team stays
                continue
            if team != here["team_id"]:
                changes["team_id"] = team
                notes.append(
                    f"team {ctx.group_names.get(value or '', value)}" if team else "no team"
                )
    tags = list(here["tags"] or [])
    added = [x for x in plan.tags_added if x not in tags][: max(0, rules.TAG_MAX - len(tags))]
    removed = [x for x in plan.tags_removed if x in tags and not x.startswith("imported-")]
    if added or removed:
        changes["tags"] = [x for x in tags if x not in removed] + added
        if added:
            notes.append("tags added: " + ", ".join(added))
        if removed:
            notes.append("tags removed: " + ", ".join(removed))
    fields = dict(here["fields"] or {})
    set_now = {k: v for k, v in plan.fields_set.items() if fields.get(k) != v}
    gone = [k for k in plan.fields_removed if k in fields]
    if set_now or gone:
        fields.update(set_now)
        for key in gone:
            fields.pop(key, None)
        changes["fields"] = fields
        notes.append("fields: " + ", ".join(sorted([*set_now, *gone])))
    await repo.apply_changes(
        s, ticket_id, changes,
        first_reply_at=next((m.created_at for m in messages if m.kind == "agent"), None),
        updated_at=max(t.updated_at or t.created_at, last),
    )  # fmt: skip
    synced = {k for k in ("status", "priority") if k in plan.apply}
    if plan.tags_added or plan.tags_removed:
        synced.add("tags")
    if plan.fields_set or plan.fields_removed:
        synced.add("fields")
    return notes, now, synced


async def _check(
    s: AsyncSession,
    ctx: _Ctx,
    ticket_id: UUID,
    t: Ticket,
    kept: Sequence[Message],
    *,
    skip: Collection[str] = (),
) -> dict[str, Any]:
    """The ticket's record check (PDF 04), in the page's transaction: what the source gave
    against what was saved (one read of counts, no message text). A ticket with problems
    gets a row in `hd_import_check`. Returns what `hd_import_seen` keeps for a recheck."""
    want = verify.expected(
        t, kept, status=rules.status(t.status, ctx.status_map),
        priority=rules.priority(t.priority),
        tags=rules.all_tags(t.tags, ctx.source, ctx.tag_map, names=ctx.names),
        fields=_fields(t, ctx),
    )  # fmt: skip
    have = _saved((await repo.saved_now(s, [ticket_id]))[ticket_id])
    problems = verify.compare(want, have, skip=skip)
    if problems:
        await repo.put_check(
            s, ctx.ws, ctx.run_id, ticket_id, t.external_id, expected=want, saved=have,
            problems=problems,
        )  # fmt: skip
    return {"run": str(ctx.run_id), "expected": want, "problems": problems}


def _saved(row: Mapping[Any, Any]) -> dict[str, Any]:
    return verify.saved(
        messages=int(row["messages"]), attachments=int(row["attachments"]),
        links=int(row["links"]), status=row["status"], priority=row["priority"],
        tags=list(row["tags"] or []), fields=dict(row["fields"] or {}), csat=bool(row["csat"]),
    )  # fmt: skip


async def _link(
    s: AsyncSession,
    ctx: _Ctx,
    ticket_id: UUID,
    t: Ticket,
    made: Collection[str] = (),
    *,
    add: bool = True,
) -> list[str]:
    """The source's links to tickets already imported become CeDesk links (P2-23): parent,
    child, related, merged or duplicate are all one CeDesk "linked" (the kind is in the
    field `source_links`). A link to a ticket not imported yet stays in that field only;
    the other ticket, when it carries the link back, makes it then. One in `made` was linked
    before and is left alone, so a link an agent removed stays removed. Returns the source
    ids now dealt with."""
    others = [x.external_id for x in t.links if x.external_id != t.external_id]
    if not others:
        return sorted(made)
    found = await repo.ticket_ids_by_source(s, ctx.source, others)
    for external_id, other in found.items():
        if other != ticket_id and external_id not in made:
            if add:
                a, b = sorted((ticket_id, other))
                await tools_repo.add_link(s, ctx.ws, a, b, None)
            await repo.note_linked(s, other, t.external_id)
    return sorted({*made, *found})


RECIPIENTS_MAX = 50  # addresses kept per list (to, cc, bcc) on one message


def _recipients(message: Message) -> dict[str, list[str]] | None:
    """Who the source says the message was addressed to (P2-21), cleaned and capped."""
    out: dict[str, list[str]] = {}
    for key, values in (("to", message.to), ("cc", message.cc), ("bcc", message.bcc)):
        kept = list(dict.fromkeys(v.strip()[:254] for v in values if v and v.strip()))
        if kept:
            out[key] = kept[:RECIPIENTS_MAX]
    return out or None


def _joined(values: Sequence[str]) -> str:
    return ", ".join(dict.fromkeys(v.strip() for v in values if v and v.strip()))


def _with_historical(fields: dict[str, str], t: Ticket, assignee: Row | None) -> dict[str, str]:
    """The source's assignee when no active member has that address (Phase 5, D-7), kept on
    the new ticket as `source_assignee` ("Name <email>"), shown as historical; never made a
    member. Set when the ticket is created only: it isn't part of what a sync compares."""
    email = (t.assignee_email or "").strip().lower()
    name = (t.assignee_name or "").strip()
    if assignee is not None or (not email and not name) or "source_assignee" in fields:
        return fields
    kept = f"{name} <{email}>" if name and email else (name or f"<{email}>")
    return {**fields, "source_assignee": kept[: rules.FIELD_TEXT_MAX]}


def _fields(t: Ticket, ctx: _Ctx) -> dict[str, str]:
    """The ticket's custom fields, plus what CeDesk has no column for, so nothing the source
    gave is lost: tags past CeDesk's 20 (`more_tags`), the source's ticket type, its address
    in the source, who was copied or followed it, its links to other tickets, and its own
    SLA (CeDesk's SLA policies apply on top; these are the source's history). Agents see
    them; the portal never shows them."""
    out = rules.map_fields(rules.clean_fields(t.fields, ctx.names), ctx.field_map)
    extra = {
        "more_tags": rules.more_tags(t.tags, ctx.source, ctx.tag_map, ctx.names),
        "source_type": t.ticket_type,
        "source_url": t.source_url,
        "source_cc": _joined(t.cc),
        "source_followers": _joined(t.followers),
        "source_links": "; ".join(f"{x.relation} {x.external_id}" for x in t.links),
        "source_sla_due_at": t.sla_due_at.isoformat() if t.sla_due_at else None,
        "source_sla_breached": None if t.sla_breached is None else str(t.sla_breached).lower(),
    }
    for key, value in extra.items():
        if value and key not in out:
            out[key] = str(value)[: rules.FIELD_TEXT_MAX]
    if extra["more_tags"]:
        rules.loss("tags_over_limit")
    return out


async def _ticket(
    s: AsyncSession, ctx: _Ctx, cfg: triage.Config, t: Ticket, number: int, stats: dict[str, int]
) -> UUID:
    contact_id = await _contact(s, ctx, t.requester)
    state = rules.status(t.status, ctx.status_map)
    messages = sorted((m for m in t.messages if _worth_keeping(m)), key=lambda m: m.created_at)
    last = messages[-1].created_at if messages else t.created_at
    resolved_at = (t.resolved_at or t.updated_at or last) if state == "resolved" else None
    assignee = await _member(s, ctx, t.assignee_email)
    subject = triage.clean(cfg, rules.subject(t.subject), rules.SUBJECT_MAX)
    removed = set(subject.numbers)
    ticket_id = await repo.insert_ticket(
        s,
        {
            "id": ctx.ticket_ids[t.external_id],
            "workspace_id": ctx.ws,
            "number": number,
            "subject": subject.text or rules.subject(None),
            "status": state,
            "priority": rules.priority(t.priority),
            "team_id": ctx.team_map.get(t.group_id) if t.group_id else None,
            "assignee_id": assignee["id"] if assignee else None,
            "contact_id": contact_id,
            "channel": rules.channel(t.channel),
            "fields": _with_historical(_fields(t, ctx), t, assignee),
            "tags": rules.clean_tags(t.tags, ctx.source, ctx.tag_map, ctx.names),
            "first_reply_at": next((m.created_at for m in messages if m.kind == "agent"), None),
            "resolved_at": resolved_at,
            "created_at": t.created_at,
            "updated_at": max(t.updated_at or t.created_at, last, t.created_at),
            "source": ctx.source,
            "source_id": t.external_id,
        },
    )
    group = ctx.group_names.get(t.group_id) if t.group_id else None
    first_at = min(t.created_at, messages[0].created_at) if messages else t.created_at
    await repo.insert_message(
        s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system",
        body=rules.history_line(ctx.source, group, t.external_id, t.status, t.history),
        created_at=first_at - timedelta(milliseconds=1), author_member_id=None,
        author_name=None, channel_message_id=None,
    )  # fmt: skip
    seen: set[str] = set()
    removed_numbers: set[Any] = set(removed)
    # Live B-32: the "card number removed" line sits right after the first message a number
    # was taken from (or the subject), not at the end of the thread.
    removed_at = first_at if removed_numbers else None
    for message in messages:
        before = len(removed_numbers)
        removed_numbers = await _add_message(
            s, ctx, cfg, ticket_id, t, message, seen, removed_numbers, stats
        )
        if removed_at is None and len(removed_numbers) > before:
            removed_at = message.created_at
    removed = removed_numbers
    if removed:
        await repo.insert_message(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, kind="system",
            body=triage.removed_line(len(removed)),
            created_at=(removed_at or last) + timedelta(milliseconds=2),
            author_member_id=None, author_name=None, channel_message_id=None,
        )  # fmt: skip
    if t.csat is not None:  # a rating is history whatever the ticket's status now (P1-12)
        await repo.insert_csat(
            s, workspace_id=ctx.ws, ticket_id=ticket_id, contact_id=contact_id,
            score=t.csat.score, comment=_rating_comment(ctx, t.csat.comment),
            source=ctx.source, rated_at=t.csat.rated_at or resolved_at or last,
        )  # fmt: skip
    await triage.retriage(s, ticket_id, cfg=cfg)
    await repo.contact_since(s, contact_id, t.created_at)
    linked = await _link(s, ctx, ticket_id, t)
    with rules.collecting(rules.Losses()):  # counted once, above
        values = _seen_values(t, ctx)
        values["linked"] = linked
        values["check"] = await _check(s, ctx, ticket_id, t, messages)
    await repo.put_seen(s, ctx.ws, ticket_id, values)
    return ticket_id


ARTICLE_MAX = 100_000  # hd_article.body's limit


async def _articles(s: AsyncSession, ctx: _Ctx, items: list[Article]) -> dict[str, int]:
    created = 0
    for article in items:
        category_id = None
        if article.category is not None:
            category_id = await _category(s, ctx, article.category)
        title = article.title.strip() or "(untitled)"
        if article.translation_of and article.locale:  # a translation: its own article
            title = f"{title} ({article.locale.strip()[:20]})"
        if len(article.body) > ARTICLE_MAX:
            rules.loss("article_cut")
        made = await repo.insert_article(
            s, ctx.ws, category_id=category_id, title=title[:200],
            body=article.body[:ARTICLE_MAX], published=article.published, source=ctx.source,
            source_id=article.external_id[:200], updated_by=ctx.started_by,
            published_at=rules.valid_date(article.published_at),
            updated_at=rules.valid_date(article.updated_at),
            meta_title=article.meta_title, meta_description=article.meta_description,
        )  # fmt: skip
        if made is not None:
            await repo.put_map(s, ctx.ws, ctx.source, "article", article.external_id, made)
            created += 1
    return {"created": created, "skipped": len(items) - created}


async def _category(s: AsyncSession, ctx: _Ctx, category: rules.Category) -> UUID:
    known = ctx.categories.get(category.external_id)
    if known is not None:
        return known
    found = (await repo.mapped(s, ctx.source, "category", [category.external_id])).get(
        category.external_id
    )
    if found is None:
        name = category.name.strip()[:80] or "Imported"
        found = await repo.category_by_name(s, name) or await repo.insert_category(
            s, ctx.ws, name=name, source=ctx.source, source_id=category.external_id[:200]
        )
        await repo.put_map(s, ctx.ws, ctx.source, "category", category.external_id, found)
    ctx.categories[category.external_id] = found
    return found


async def _replies(s: AsyncSession, ctx: _Ctx, items: list[Reply]) -> dict[str, int]:
    have = await repo.mapped(s, ctx.source, "reply", [r.external_id for r in items])
    taken = await reply_repo.shortcuts(s)
    created = 0
    for reply in items:
        body = reply.body.strip()[: reply_rules.MAX_BODY]
        if reply.external_id in have or not body:
            continue
        try:
            # A source's name can make a longer shortcut than CeDesk's 32; cut, not skipped.
            shortcut = reply_rules.free_shortcut(reply.shortcut[:32].strip("-_"), taken)
        except reply_rules.ShortcutError:
            rules.loss("reply_skipped")
            continue
        made = await reply_repo.insert_reply(
            s, ctx.ws, shortcut=shortcut, body=body, source=ctx.source, created_by=ctx.started_by
        )
        if made is not None:
            taken.add(shortcut)
            await repo.put_map(s, ctx.ws, ctx.source, "reply", reply.external_id, made)
            created += 1
    return {"created": created, "skipped": len(items) - created}
