"""One Zendesk account per workspace, for now (import plan Phase 3, the user's decision of
14 Dec 2026: "Option 1 — Guard").

Imported records are matched by `(workspace, source, kind, external id)` (D-8), with no
account in the key. So a ticket `#123` of `acme.zendesk.com` and a ticket `#123` of
`other.zendesk.com` would be taken for the same ticket. Until the account-scoped identity of
Phase 5 exists, a Zendesk import (API or export) is refused, before anything is written, when
the workspace already holds data imported from a *different* Zendesk account, whether that
data came by API or by export. The same account again (API then export, the export twice, or
a second API connection to it) is allowed: that is what the shared keys are for, and it
brings no duplicates.

Temporary: remove with Phase 5's account-scoped identity.
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.egress import BadAddress, account_host
from cedesk.helpdesk.domain import import_files as file_rules
from cedesk.helpdesk.repo import imports as repo

SOURCE = "zendesk"
EXPORT_FORMAT = "zendesk-export-v1"
MANY_ACCOUNTS = (
    "This workspace already has data imported from the Zendesk account {theirs}; these come "
    "from {ours}. Importing more than one Zendesk account into one workspace isn't supported "
    "yet: use a separate workspace for {ours}."
)
UNKNOWN_ACCOUNT = (
    "This workspace already has data imported from the Zendesk account {theirs}, and it can't "
    "be told which account these files come from (their records carry no account address). "
    "Importing more than one Zendesk account into one workspace isn't supported yet."
)

EARLIER_UNKNOWN = (
    "This workspace already has data imported from a Zendesk export whose account can't be "
    "told (its records carry no account address), so it may be another account than {ours}. "
    "Importing more than one Zendesk account into one workspace isn't supported yet."
)


class AccountClash(Exception):
    """Another Zendesk account's data is already in the workspace. The text is for the
    Admin."""


def account_of(settings: Mapping[str, Any] | None) -> str | None:
    """The Zendesk account (`acme.zendesk.com`) a connection reads, or None when unknown:
    an API connection's `subdomain`; an export's account found by its validation."""
    settings = settings or {}
    if file_rules.is_file_mode(settings):
        if settings.get("format") != EXPORT_FORMAT:
            return None
        report = (settings.get("validation") or {}).get("report") or {}
        found = report.get("account")
        return str(found).lower() if found else None
    raw = settings.get("subdomain")
    if not raw:
        return None
    try:
        return account_host(SOURCE, str(raw))
    except BadAddress:
        return None


def clash(ours: str | None, others: list[str | None]) -> str | None:
    """Why `ours` may not be imported next to `others` (accounts already imported), or None.
    Only an export can be unknown: it is then refused when any other account is known, and
    a known account is refused next to an unknown one."""
    known = sorted({o for o in others if o})
    different = [o for o in known if o != ours]
    if not different:
        if ours is not None and any(o is None for o in others):
            # An earlier export's account is unknown: it may be another one (final pre-push
            # review: the reverse order was refused, this order was let through).
            return EARLIER_UNKNOWN.format(ours=ours)
        return None
    theirs = ", ".join(different)
    if ours is None:
        return UNKNOWN_ACCOUNT.format(theirs=theirs)
    return MANY_ACCOUNTS.format(theirs=theirs, ours=ours)


async def check(
    s: AsyncSession, workspace_id: UUID, connection_id: UUID, source: str,
    settings: Mapping[str, Any],
) -> None:  # fmt: skip
    """Raises `AccountClash` when this Zendesk connection's account differs from one already
    imported into the workspace, by API or by export. Holds a transaction lock so two at
    once see each other. Only Zendesk is checked."""
    if source != SOURCE:
        return
    await repo.lock_source_accounts(s, workspace_id, SOURCE)
    rows = await repo.connections_with_runs(s, SOURCE, other_than=connection_id)
    others = [account_of(r["settings"]) for r in rows]
    why = clash(account_of(settings), others)
    if why:
        raise AccountClash(why)
