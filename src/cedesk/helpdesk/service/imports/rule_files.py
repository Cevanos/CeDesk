"""Zendesk rules from a JSON file (import plan Phase 7, task 7.6).

The file is what Zendesk's API returns: `{"triggers": [...]}`, `{"automations": [...]}`
(both may be in one file), or one `{"trigger": {...}}` / `{"automation": {...}}`. It is
converted exactly like rules read over the API (`rule_import.convert_and_place`). Nothing
is stored but the disabled drafts: the file itself is not kept.

The file has no group names, so a "set group" action is refused (no team to match);
SLA policies are not read from files.
"""

import json
from collections.abc import Mapping
from typing import Any

from cedesk.helpdesk.domain import rule_convert_intercom
from cedesk.helpdesk.domain.imports import SourceRules
from cedesk.helpdesk.service.errors import Invalid

MAX_BYTES = 5 * 1024 * 1024
MAX_RULES = 2000


def _list(
    data: Mapping[str, Any], many: str, one: str, skipped: list[int]
) -> list[Mapping[str, Any]]:
    rows = data.get(many)
    if rows is None and isinstance(data.get(one), Mapping):
        rows = [data[one]]
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise Invalid(f"`{many}` in the file is not a list.")
    kept = [r for r in rows if isinstance(r, Mapping)]
    skipped.append(len(rows) - len(kept))
    return kept


def parse(body: bytes) -> SourceRules:
    if len(body) > MAX_BYTES:
        raise Invalid(f"The rules file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    try:
        data = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Invalid("The rules file is not JSON.") from None
    if not isinstance(data, Mapping):
        raise Invalid("The rules file is not a Zendesk triggers or automations export.")
    skipped: list[int] = []
    triggers = _list(data, "triggers", "trigger", skipped)
    automations = _list(data, "automations", "automation", skipped)
    if not triggers and not automations:
        raise Invalid("The rules file has no triggers or automations.")
    if len(triggers) + len(automations) > MAX_RULES:
        raise Invalid(f"The rules file has more than {MAX_RULES} rules.")
    notes = []  # nothing in the file is left out silently (final pre-push review)
    if sum(skipped):
        notes.append(f"{sum(skipped)} entries in the file are not rules and were not read.")
    if data.get("sla_policies"):
        notes.append("SLA policies are not read from files; connect the Zendesk account.")
    return SourceRules(triggers, automations, [], {}, " ".join(notes) or None)


# Intercom workflows (Intercom plan I-7)


def parse_intercom(body: bytes) -> SourceRules:
    """Intercom workflows as `GET /export/workflows/{id}` returns them, saved by the customer
    with their own token (Intercom has no endpoint that lists workflows): one export, a list
    of them, or `{"workflows": [...], "teams": [...]}` where `teams` is a saved `GET /teams`
    (to name the teams an assignment points to). Converted by `rule_convert_intercom`; the
    file itself is not kept."""
    if len(body) > MAX_BYTES:
        raise Invalid(f"The workflows file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    try:
        data = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Invalid("The workflows file is not JSON.") from None
    teams: dict[str, str] = {}
    if isinstance(data, Mapping) and "workflows" in data:
        teams = rule_convert_intercom.teams_of(data.get("teams") or [])
        data = data.get("workflows")
    items = data if isinstance(data, list) else [data]
    kept = [w for w in items if isinstance(w, Mapping)
            and isinstance(rule_convert_intercom.workflow_of(w).get("id"), str | int)]  # fmt: skip
    if not kept:
        raise Invalid("The file has no Intercom workflow export (GET /export/workflows/{id}).")
    if len(kept) > MAX_RULES:
        raise Invalid(f"The workflows file has more than {MAX_RULES} workflows.")
    notes = []
    if len(items) - len(kept):
        notes.append(f"{len(items) - len(kept)} entries in the file are not workflow exports "
                     "and were not read.")  # fmt: skip
    return SourceRules([], [], [], teams, " ".join(notes) or None,
                       typed=[(rule_convert_intercom.KIND, w) for w in kept],
                       platform="Intercom")  # fmt: skip
