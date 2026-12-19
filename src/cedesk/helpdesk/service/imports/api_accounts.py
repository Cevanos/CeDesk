"""One Help Scout account, one HubSpot portal, one Zoho Desk organisation, one Freshdesk account
per CeDesk workspace (remaining importers plan: HS-2, HUB-2, ZD-3).

Imported records are matched by `(workspace, source, kind, external id)` with no account in
the key (see `intercom_account.py`, `zendesk_account.py`). HubSpot's object ids are small
numbers counted per portal, so two portals' ticket `42` would be taken for one ticket; Help
Scout and Zoho ids are less likely to meet, but nothing guarantees they don't. So, as for
Intercom (Phase I-2), a second account of the same source is refused before anything is
written.

The account is the source's stable id, never a display name:
- Help Scout: `companyId` of `GET /v2/users/me` (the account the key's user belongs to);
- HubSpot: `portalId` of `GET /account-info/v3/details`;
- Zoho Desk: the organisation's id (`GET /organizations`, the one the connection reads);
- Freshdesk: the account's host (`acme.freshdesk.com`) from the connection's `domain`. Its
  ticket ids are small numbers counted per account, like HubSpot's. The domain is required
  to connect and is where every request goes, so it is never bound or asked for later.

It is stored in the connection's settings (`source_account`, the key Intercom uses) when a
connection is made. A connection made before this was added is bound the first time its
credentials are used again (a run's first slice, a sync look, new credentials), as Intercom
API connections were. A connection whose credentials are gone can never be bound and isn't
compared (documented limitation: there is nothing to compare).
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk import egress
from cedesk.helpdesk.domain.import_files import is_file_mode
from cedesk.helpdesk.domain.imports import label
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service.imports import intercom_account

SOURCES: tuple[str, ...] = ("helpscout", "hubspot", "zoho", "freshdesk")
BOUND_BY_ID: tuple[str, ...] = ("helpscout", "hubspot", "zoho")  # bound from `check()`'s id
ACCOUNT_KEY = intercom_account.ACCOUNT_KEY
WHAT = {"helpscout": "account", "hubspot": "portal", "zoho": "organisation", "freshdesk": "account"}
FRESHDESK = "freshdesk"

MANY_ACCOUNTS = (
    "This workspace already has data from the {source} {what} {theirs}. These credentials are "
    "for the {source} {what} {ours}. CeDesk imports one {source} {what} per CeDesk workspace: "
    "import {ours} into another CeDesk workspace."
)


class AccountClash(Exception):
    """The message is shown to the Admin."""


def guarded(source: str) -> bool:
    return source in SOURCES


def clean(value: object) -> str | None:
    """An account id as the source sends it (these three: digits). None for nothing usable."""
    text = str(value or "").strip()
    if not text or len(text) > 64 or not text.isdigit():
        return None
    return text


def account_of(settings: Mapping[str, Any] | None, source: str | None = None) -> str | None:
    """The account an API connection reads, or None when it isn't known (made before this
    guard and not bound yet). Uploaded files of these sources: none (no export importer).
    Freshdesk (`source`): the host its `domain` names."""
    settings = settings or {}
    if is_file_mode(settings):
        return None
    if source == FRESHDESK:
        try:
            return egress.account_host(FRESHDESK, str(settings.get("domain") or ""))
        except egress.BadAddress:
            return None
    return clean(settings.get(ACCOUNT_KEY))


def clash(source: str, ours: str | None, others: list[str | None]) -> str | None:
    if ours is None:
        return None
    different = sorted({o for o in others if o and o != ours})
    if not different:
        return None
    return MANY_ACCOUNTS.format(
        source=label(source), what=WHAT.get(source, "account"), theirs=", ".join(different),
        ours=ours,
    )  # fmt: skip


async def check(
    s: AsyncSession, workspace_id: UUID, connection_id: UUID, source: str,
    settings: Mapping[str, Any],
) -> None:  # fmt: skip
    """Raises `AccountClash` when this connection's account differs from one already imported
    into the workspace (any connection of the source that has had a run, closed ones too).
    Holds a transaction lock so two at once see each other. Other sources: nothing."""
    if not guarded(source):
        return
    await repo.lock_source_accounts(s, workspace_id, source)
    rows = await repo.connections_with_runs(s, source, other_than=connection_id)
    why = clash(
        source, account_of(settings, source), [account_of(r["settings"], source) for r in rows]
    )
    if why:
        raise AccountClash(why)


def bound(
    source: str, settings: Mapping[str, Any], account_id: str | None
) -> dict[str, Any] | None:
    """The settings with the account bound, when this connection has none yet; None when
    nothing changes. An account already bound is never replaced here."""
    found = clean(account_id)
    if source not in BOUND_BY_ID or found is None or is_file_mode(settings):
        return None
    if clean(settings.get(ACCOUNT_KEY)):
        return None
    return {**settings, ACCOUNT_KEY: found}
