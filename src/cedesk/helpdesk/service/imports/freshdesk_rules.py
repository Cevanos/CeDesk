"""Freshdesk automation rules, read-only, for the rule import (import plan Phase 7).

`GET /api/v2/automations/{1,3,4}/rules` (ticket creation, hourly, ticket updates), with
the connection's own key: only GET requests, nothing is changed in Freshdesk. A type the
key may not read (401/403, as the Phase 4 permission check reports) is skipped with a note,
not an error; any other failure stops the preview.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from cedesk.helpdesk.domain.imports import Group, SourceError, SourceRules
from cedesk.helpdesk.domain.rule_convert_freshdesk import TYPE_IDS, TYPE_TEXT

PATH = "/api/v2/automations/{}/rules"


def _rows(data: Any) -> list[Mapping[str, Any]]:
    """The rules of one answer: a list, or an object with `rules` (both are accepted)."""
    rows = data.get("rules") if isinstance(data, Mapping) else data
    return [r for r in rows or [] if isinstance(r, Mapping)] if isinstance(rows, list) else []


async def read(
    get: Callable[[str], Awaitable[Any]],
    groups: Callable[[], Awaitable[Sequence[Group]]],
) -> SourceRules:
    typed: list[tuple[str, Mapping[str, Any]]] = []
    refused: list[str] = []
    for kind, number in TYPE_IDS.items():
        try:
            rows = _rows(await get(PATH.format(number)))
        except SourceError as exc:
            if not exc.refused:  # only a refused key is skipped; anything else stops the preview
                raise
            refused.append(TYPE_TEXT[kind] + "s")
            continue
        typed += [(kind, row) for row in rows]
    note = None
    if refused:
        note = ("Freshdesk did not let this key read its " + ", ".join(refused)
                + ". An Admin key can.")  # fmt: skip
    book = {g.external_id: g.name for g in await groups()}
    return SourceRules([], [], [], book, note, typed=typed, platform="Freshdesk")
