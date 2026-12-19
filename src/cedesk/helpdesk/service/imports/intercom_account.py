"""One Intercom workspace per CeDesk workspace (Intercom plan, Phase I-2).

Records are keyed by `source = "intercom"` and Intercom's own ids, with no account in any key
(`hd_import_map`, `hd_ticket.source_id`). Two Intercom workspaces in one CeDesk workspace
could collide on ids, so the second one is refused before anything is written.

The account is Intercom's stable workspace id, `app.id_code`, never the display name (a
workspace can be renamed; two can share a name):
- an API connection stores it in `settings.source_account` when it connects (`GET /me`), and a
  connection made before Phase I-2 is bound the first time its token is used again
  (`bind`: the run's first slice, a sync look, new credentials);
- an export takes it from its records (a contact's `workspace_id`) or, when the records
  carry none, from the id the Admin typed when starting the upload (`declared_account`: the
  id in the address of their Intercom inbox, `app.intercom.com/a/apps/<id>`). An export
  with neither is refused at validation: its account is never guessed, and never taken from
  a name. Both found and different: refused.

`check` refuses a connection whose account differs from any other Intercom connection of
the workspace that has had a run (closed ones too: their data is here). A connection made
before Phase I-2 whose token is gone (closed) can never be bound: it doesn't count
(documented limitation; there is nothing to compare).
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.import_files import is_file_mode
from cedesk.helpdesk.repo import imports as repo

SOURCE = "intercom"
ACCOUNT_KEY = "source_account"  # connection settings: the Intercom workspace's `app.id_code`
DECLARED_KEY = "declared_account"  # an export's settings: the id the Admin typed
EXPORT_FORMAT = "intercom-cloud-export-v1"

MANY_ACCOUNTS = (
    "This workspace already has data from the Intercom workspace {theirs}. These records are "
    "from the Intercom workspace {ours}. CeDesk imports one Intercom workspace per CeDesk "
    "workspace: import {ours} into another CeDesk workspace."
)
UNKNOWN_EXPORT = (
    "CeDesk can't tell which Intercom workspace this export is from: its records carry no "
    "workspace id. Start the upload again and give your Intercom workspace id (the code "
    "after /apps/ in the address of your Intercom inbox)."
)
DECLARED_DIFFERS = (
    "These records are from the Intercom workspace {found}, not {declared} as given when the "
    "upload was started."
)


class AccountClash(Exception):
    """The message is shown to the Admin."""


def clean(value: object) -> str | None:
    """An Intercom workspace id as typed or sent: trimmed, lower case (Intercom's ids are
    lower-case letters and digits). None for nothing usable."""
    text = str(value or "").strip().lower()
    if not text or len(text) > 64 or not text.replace("_", "").replace("-", "").isalnum():
        return None
    return text


def account_of(settings: Mapping[str, Any] | None) -> str | None:
    """The Intercom workspace a connection reads, or None when it isn't known (an API
    connection made before Phase I-2 and not bound yet)."""
    settings = settings or {}
    if is_file_mode(settings):
        if settings.get("format") != EXPORT_FORMAT:
            return None
        report = (settings.get("validation") or {}).get("report") or {}
        return clean(report.get("account"))
    return clean(settings.get(ACCOUNT_KEY))


def clash(ours: str | None, others: list[str | None]) -> str | None:
    """Why `ours` may not be imported next to `others`, or None. An unknown account on
    either side is not compared (see the module docstring)."""
    if ours is None:
        return None
    different = sorted({o for o in others if o and o != ours})
    if not different:
        return None
    return MANY_ACCOUNTS.format(theirs=", ".join(different), ours=ours)


async def check(
    s: AsyncSession, workspace_id: UUID, connection_id: UUID, source: str,
    settings: Mapping[str, Any],
) -> None:  # fmt: skip
    """Raises `AccountClash` when this Intercom connection's workspace differs from one
    already imported into the CeDesk workspace. Holds a transaction lock so two at once
    see each other. Other sources: nothing."""
    if source != SOURCE:
        return
    await repo.lock_source_accounts(s, workspace_id, SOURCE)
    rows = await repo.connections_with_runs(s, SOURCE, other_than=connection_id)
    why = clash(account_of(settings), [account_of(r["settings"]) for r in rows])
    if why:
        raise AccountClash(why)


def bound(settings: Mapping[str, Any], account_id: str | None) -> dict[str, Any] | None:
    """The settings with the account bound, when an API connection has none yet; None when
    nothing changes. An account already bound is never replaced here: a different one is
    the caller's refusal."""
    found = clean(account_id)
    if found is None or is_file_mode(settings) or clean(settings.get(ACCOUNT_KEY)):
        return None
    return {**settings, ACCOUNT_KEY: found}
