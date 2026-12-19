"""One Gorgias account per CeDesk workspace (Gorgias plan, Phase G-2).

Records are keyed by `source = "gorgias"` and Gorgias's own ids (`hd_import_map`,
`hd_ticket.source_id`, `hd_message.channel_message_id`), with no account in any key. Ticket
`123` of one Gorgias account and ticket `123` of another would be taken for one ticket, so a
second account is refused before anything is written.

**The account is the normalised Gorgias domain** (`acme` of `acme.gorgias.com`). Gorgias
documents no immutable account id: its Account object (`GET /api/account`) has `domain`,
`created_datetime`, `deactivated_datetime`, `settings` and `status`, nothing else. None is
invented here.
- An API connection's account is its `settings.domain`: required at connect, it is the host
  every request goes to, so it is never unknown, also for a connection made before Phase G-2,
  and for a closed one whose credentials were deleted (its settings stay).
- An uploaded export's account is the domain its records carry (the ticket links,
  `https://<domain>.gorgias.com/app/ticket/<id>`), else the domain the Admin typed when
  starting the upload (`declared_account`); both and different: refused; neither: refused.
  It is never guessed.

`check` refuses, under a per-workspace lock (two attempts at once can't both pass):
- another account than one already imported (any Gorgias connection of the workspace that
  has had a run, closed ones too: their records are here, so disconnecting keeps the
  protection);
- a renamed domain: Gorgias doesn't document whether a domain can change; a new name is
  treated as another account until someone checks it by hand;
- any import while the workspace already holds records of two Gorgias accounts (made before
  this guard existed): an administrator must look first;
- any import next to an earlier Gorgias connection whose account can't be told: it is never
  bound silently to the new one.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk import egress
from cedesk.helpdesk.domain.import_files import FileProblem, is_file_mode
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports.file_source import Validation

SOURCE = "gorgias"
DOMAIN_KEY = "domain"  # an API connection's settings: what the Admin typed
DECLARED_KEY = "declared_account"  # an export's settings: the domain the Admin typed
EXPORT_FORMAT = "gorgias-export-v1"

MANY_ACCOUNTS = (
    "This workspace already has data from the Gorgias account {theirs}. This is the Gorgias "
    "account {ours}. CeDesk imports one Gorgias account per CeDesk workspace: import {ours} "
    "into another CeDesk workspace. If {ours} is the same account under a new name, contact "
    "support: a renamed account is checked by hand before it is imported."
)
MIXED_ALREADY = (
    "This workspace already holds data from more than one Gorgias account ({theirs}), from "
    "imports made before CeDesk checked this. No more Gorgias imports can run here until an "
    "administrator has reviewed it."
)
BUSY = (
    "Another Gorgias import is in progress in this workspace. Start this one when it has "
    "finished, so the two never write the same records at once."
)
UNKNOWN_EARLIER = (
    "This workspace has an earlier Gorgias import whose account can't be told. CeDesk won't "
    "add another Gorgias import next to it until an administrator has reviewed it."
)
UNKNOWN_EXPORT = (
    "CeDesk can't tell which Gorgias account these files are from: they carry no ticket "
    "links. Start the upload again and give your Gorgias account (the part before "
    ".gorgias.com in its address)."
)
DECLARED_DIFFERS = (
    "These files are from the Gorgias account {found}, not {declared} as given when the "
    "upload was started."
)
ANSWERED_DIFFERS = (
    "Gorgias answered for the account {answered}, not {ours}. If the account was renamed, "
    "contact support: a renamed account is checked by hand before it is imported."
)


class AccountClash(Exception):
    """The message is shown to the Admin."""


def clean(value: object) -> str | None:
    """A Gorgias account as typed or found (`acme`, `ACME.gorgias.com`,
    `https://acme.gorgias.com/app/ticket/1`): its name, lower case. None for nothing usable."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return egress.account_label(SOURCE, text)
    except egress.BadAddress:
        return None


def account_of(settings: Mapping[str, Any] | None) -> str | None:
    """The Gorgias account a connection reads, or None when it can't be told."""
    settings = settings or {}
    if is_file_mode(settings):
        if settings.get("format") != EXPORT_FORMAT:
            return None
        report = (settings.get("validation") or {}).get("report") or {}
        return clean(report.get("account"))
    return clean(settings.get(DOMAIN_KEY))


def clash(ours: str | None, others: list[str | None]) -> str | None:
    """Why `ours` may not be imported next to `others` (the accounts of the workspace's
    earlier Gorgias imports), or None."""
    if any(o is None for o in others):
        return UNKNOWN_EARLIER
    known = sorted({o for o in others if o})
    if len(known) > 1:
        return MIXED_ALREADY.format(theirs=", ".join(known))
    if ours is None:
        return UNKNOWN_EARLIER if known else None
    different = [o for o in known if o != ours]
    if different:
        return MANY_ACCOUNTS.format(theirs=", ".join(different), ours=ours)
    return None


async def check(
    s: AsyncSession, workspace_id: UUID, connection_id: UUID, source: str,
    settings: Mapping[str, Any],
) -> None:  # fmt: skip
    """Raises `AccountClash` when this Gorgias connection may not be imported next to the
    workspace's earlier Gorgias imports. Holds a transaction lock, so two at once see each
    other. Other sources: nothing."""
    if source != SOURCE:
        return
    await repo.lock_source_accounts(s, workspace_id, SOURCE)
    rows = await repo.connections_with_runs(s, SOURCE, other_than=connection_id)
    why = clash(account_of(settings), [account_of(r["settings"]) for r in rows])
    if why:
        raise AccountClash(why)


async def check_idle(s: AsyncSession, workspace_id: UUID, connection_id: UUID, source: str) -> None:
    """Raises `AccountClash` while another Gorgias import of the workspace is queued or
    running: two runs over overlapping data (an export and the API, or two exports) would
    write the same records at once. One after the other, each skips what the other made."""
    if source != SOURCE:
        return
    await repo.lock_source_accounts(s, workspace_id, SOURCE)
    if await repo.busy_connections(s, SOURCE, other_than=connection_id):
        raise AccountClash(BUSY)


def answered_differs(settings: Mapping[str, Any], answered: str | None) -> str | None:
    """Why an API connection may not go on when Gorgias answers `GET /api/account` for
    another domain than the one it was made for (a renamed account), else None."""
    ours, found = account_of(settings), clean(answered)
    if ours and found and ours != found:
        return ANSWERED_DIFFERS.format(answered=found, ours=ours)
    return None


def settle_account(validation: Validation, settings: Mapping[str, Any]) -> Validation:
    """An export's Gorgias account: the one its records carry, else the one the Admin gave
    when starting the upload; refused when they differ or when there is neither."""
    if validation.problems:
        return validation
    report = dict(validation.report)
    found = clean(report.get("account_found"))
    declared = clean(settings.get(DECLARED_KEY))
    problem = None
    if found and declared and found != declared:
        problem = DECLARED_DIFFERS.format(found=found, declared=declared)
    elif not found and not declared:
        problem = UNKNOWN_EXPORT
    report["account"] = found or declared
    report["account_from"] = "records" if found else ("declared" if declared else None)
    if problem:
        return replace(validation, problems=[FileProblem("", problem)], report=report)
    return replace(validation, report=report)
