"""Bring a source's convertible rules over as disabled sandbox drafts."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import imports as source_rules
from cedesk.helpdesk.domain import rule_convert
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

RuleKind = Literal["trigger", "automation", "sla_policy"]
RuleOutcome = Literal[
    "would_create",
    "draft_created",
    "already_exists",
    "cannot_convert",
    "no_room",
    "report_only",
]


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


@dataclass(frozen=True)
class RuleImport:
    items: list[RuleImportItem]
    totals: dict[str, int]
    sla_note: str | None
    preview: bool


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

    connector = await framework.open_connector(importers, workspace_id, row)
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

    async with workspace_session(sm, workspace_id) as s:
        teams = {str(r["name"]).lower(): r["id"] for r in await catalog.list_teams(s)}
        types = {str(r["name"]).lower(): r["id"] for r in await catalog.list_types(s)}
        fields = frozenset(str(r["key"]) for r in await field_repo.all_fields(s))
    targets = rule_convert.Targets(source.groups, teams, types, fields)
    converted = [rule_convert.convert_trigger(raw, targets) for raw in source.triggers]
    candidates = [
        Candidate(i, item.title, item.event, item.conditions, item.actions)
        for i, item in enumerate(converted)
        if isinstance(item, rule_convert.Draft)
    ]

    async def audit_saved(s: AsyncSession, placement: Placement) -> None:
        await audit.record(
            s,
            caller,
            Area.imports,
            "rules_converted",
            "Rules from an import",
            target_id=connection_id,
            detail=_result(converted, source, placement, preview=False).totals,
        )

    placement = await sandbox.add_drafts(
        sm,
        caller,
        candidates,
        write=not preview,
        on_saved=None if preview else audit_saved,
    )
    return _result(converted, source, placement, preview=preview)


def _result(
    converted: Sequence[rule_convert.Draft | rule_convert.Refused],
    source: SourceRules,
    placement: Placement,
    *,
    preview: bool,
) -> RuleImport:
    placed = {item.index: item for item in placement.items}

    items: list[RuleImportItem] = []
    for i, item in enumerate(converted):
        if isinstance(item, rule_convert.Refused):
            items.append(
                RuleImportItem(
                    "trigger",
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
                "trigger",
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
            )
        )

    report_only = [
        *(rule_convert.summarize_automation(raw) for raw in source.automations),
        *(rule_convert.summarize_sla(raw) for raw in source.sla_policies),
    ]
    items.extend(
        RuleImportItem(
            item.kind,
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
        )
        for item in report_only
    )
    totals = {
        outcome: sum(item.outcome == outcome for item in items)
        for outcome in (
            "would_create",
            "draft_created",
            "already_exists",
            "cannot_convert",
            "no_room",
            "report_only",
        )
    }
    return RuleImport(items, totals, source.sla_note, preview)
