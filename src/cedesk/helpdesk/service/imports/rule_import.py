"""Bring a source's convertible rules over as disabled sandbox drafts (whitespace item 05,
import plan Phase 7).

Sources: a connection whose connector reads rules (`RuleSource`: Zendesk API, Freshdesk
API), or a Zendesk rules JSON file (`rule_files`). Each source rule is converted by its
platform's converter and ends in exactly one bucket: draft (full or needing review),
refused with every reason, or report only. Drafts are only ever saved DISABLED in the
Sandbox (`sandbox.add_drafts`); publishing stays the Sandbox's deploy, by an Admin.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import imports as source_rules
from cedesk.helpdesk.domain import (
    rule_convert,
    rule_convert_freshdesk,
    rule_convert_intercom,
    rule_model,
)
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.imports import RateLimited, RuleSource, SourceError, SourceRules
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.domain.sandbox import Candidate, Placement
from cedesk.helpdesk.repo import catalog
from cedesk.helpdesk.repo import contact_fields as field_repo
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service import audit, sandbox
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound
from cedesk.helpdesk.service.imports import framework
from cedesk.helpdesk.service.members import require

RuleKind = Literal[
    "trigger", "automation", "sla_policy", "ticket_creation", "hourly", "ticket_update",
    "workflow",
]  # fmt: skip
RuleOutcome = Literal[
    "would_create",
    "draft_created",
    "already_exists",
    "cannot_convert",
    "no_room",
    "report_only",
]
OUTCOMES: tuple[RuleOutcome, ...] = (
    "would_create",
    "draft_created",
    "already_exists",
    "cannot_convert",
    "no_room",
    "report_only",
)


@dataclass(frozen=True)
class RuleImportItem:
    kind: RuleKind
    source_id: str
    title: str
    outcome: RuleOutcome
    name: str | None
    active: bool
    reasons: list[str]
    notes: list[str]
    lines: list[str]
    hint: str | None
    can_replay: bool
    compatibility: rule_model.Compatibility = "unsupported"
    original: dict[str, Any] | None = None  # the source rule's conditions and actions


@dataclass(frozen=True)
class RuleImport:
    items: list[RuleImportItem]
    totals: dict[str, int]
    sla_note: str | None
    preview: bool
    source_total: int = 0  # every source rule read; equals the sum of `totals`


@dataclass(frozen=True)
class _Entry:
    kind: RuleKind
    raw: Mapping[str, Any]
    item: rule_model.Converted


async def import_rules(
    sm: Sessionmaker,
    importers: framework.Importers,
    caller: Caller,
    connection_id: UUID,
    *,
    preview: bool,
) -> RuleImport:
    require(caller, Action.settings)
    workspace_id = caller.workspace_id
    async with workspace_session(sm, workspace_id) as s:
        row = await repo.connection(s, connection_id)
        if row is None:
            raise NotFound("No such connection.")
    if row["state"] == "closed":
        raise Conflict("This connection was closed. Connect again.")

    connector = await framework.open_connector(importers, workspace_id, row, sm)
    if not isinstance(connector, RuleSource):
        raise Invalid("This source can't bring rules over.")
    try:
        source = await connector.rules()
    except RateLimited as exc:
        label = source_rules.label(str(row["source"]))
        wait = f" Try again in {exc.retry_after} seconds." if exc.retry_after is not None else ""
        raise Invalid(f"{label} is rate limiting this request.{wait}") from None
    except SourceError as exc:
        label = source_rules.label(str(row["source"]))
        raise Invalid(f"{label} couldn't list its rules: {exc}") from None
    return await convert_and_place(sm, caller, source, preview=preview, target_id=connection_id)


async def convert_and_place(
    sm: Sessionmaker,
    caller: Caller,
    source: SourceRules,
    *,
    preview: bool,
    target_id: UUID | None,
) -> RuleImport:
    """Convert every rule of `source` and place the drafts (disabled) in the Sandbox, or
    only preview the placement."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        teams = {str(r["name"]).lower(): r["id"] for r in await catalog.list_teams(s)}
        types = {str(r["name"]).lower(): r["id"] for r in await catalog.list_types(s)}
        fields = frozenset(str(r["key"]) for r in await field_repo.all_fields(s))
    targets = rule_convert.Targets(source.groups, teams, types, fields)
    # In a thread: a file may hold 2,000 rules, and the server answers others meanwhile.
    entries = await asyncio.to_thread(_convert, source, targets)
    candidates = [
        Candidate(i, e.item.title, e.item.event, e.item.conditions, e.item.actions, e.item.timer)
        for i, e in enumerate(entries)
        if isinstance(e.item, rule_model.Draft)
    ]

    async def audit_saved(s: AsyncSession, placement: Placement) -> None:
        await audit.record(
            s,
            caller,
            Area.imports,
            "rules_converted",
            "Rules from an import",
            target_id=target_id,
            detail=_result(entries, source, placement, preview=False).totals,
        )

    placement = await sandbox.add_drafts(
        sm,
        caller,
        candidates,
        write=not preview,
        on_saved=None if preview else audit_saved,
    )
    return _result(entries, source, placement, preview=preview)


def _convert(source: SourceRules, targets: rule_convert.Targets) -> list[_Entry]:
    out: list[_Entry] = []
    out += [_Entry("trigger", r, rule_convert.convert_trigger(r, targets)) for r in source.triggers]
    out += [
        _Entry("automation", r, rule_convert.convert_automation(r, targets))
        for r in source.automations
    ]
    for kind, raw in source.typed:
        if kind in rule_convert_freshdesk.TYPE_IDS:
            typed: Any = kind
            out.append(_Entry(typed, raw, rule_convert_freshdesk.convert(typed, raw, targets)))
        elif kind == rule_convert_intercom.KIND:  # Intercom workflows (Intercom plan I-7)
            out.append(_Entry("workflow", raw, rule_convert_intercom.convert(raw, targets)))
    out += [_Entry("sla_policy", r, rule_convert.summarize_sla(r)) for r in source.sla_policies]
    return out


def _original(raw: Mapping[str, Any]) -> dict[str, Any]:
    keep = ("conditions", "actions", "events", "performer", "operator", "filter",
            "policy_metrics", "trigger_type", "state", "target_channels", "targeting",
            "snapshot", "embedded_rules")  # fmt: skip
    raw = rule_convert_intercom.workflow_of(raw) if "workflow" in raw else raw
    return {k: rule_model.redacted(raw[k]) for k in keep if k in raw}


def _result(
    entries: Sequence[_Entry],
    source: SourceRules,
    placement: Placement,
    *,
    preview: bool,
) -> RuleImport:
    placed = {item.index: item for item in placement.items}
    items: list[RuleImportItem] = []
    for i, entry in enumerate(entries):
        item = entry.item
        original = _original(entry.raw)
        if isinstance(item, rule_model.Refused):
            items.append(
                RuleImportItem(
                    entry.kind,
                    item.source_id,
                    item.title,
                    "cannot_convert",
                    None,
                    item.active,
                    item.reasons,
                    [],
                    [],
                    None,
                    False,
                    "unsupported",
                    original,
                )
            )
            continue
        if isinstance(item, rule_model.ReportOnly):
            items.append(
                RuleImportItem(
                    entry.kind,
                    item.source_id,
                    item.title,
                    "report_only",
                    None,
                    item.active,
                    [],
                    [],
                    item.lines,
                    item.hint,
                    False,
                    "unsupported",
                    original,
                )
            )
            continue
        found = placed[i]
        outcome: RuleOutcome
        if found.outcome == "placed":
            outcome = "would_create" if preview else "draft_created"
        else:
            outcome = found.outcome
        items.append(
            RuleImportItem(
                entry.kind,
                item.source_id,
                item.title,
                outcome,
                found.name,
                item.active,
                [found.reason] if found.reason else [],
                item.notes,
                [],
                None,
                outcome in ("would_create", "draft_created") and item.event == "created",
                "unsupported" if outcome == "cannot_convert" else rule_model.compatibility(item),
                original,
            )
        )
    totals: dict[str, int] = {
        outcome: sum(item.outcome == outcome for item in items) for outcome in OUTCOMES
    }
    return RuleImport(items, totals, source.sla_note, preview, len(entries))
