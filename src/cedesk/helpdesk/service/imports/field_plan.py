"""The field plan of an import (import plan Phase 5): which source custom fields become which
CeDesk fields, decided by the Admin before the run writes anything.

- `outcomes(s, connector)`: every field the connector defines, with its outcome
  (`domain/import_fields.py`) against the workspace's contact and company fields. None when
  the connector knows no definitions (then nothing changes: values are kept as before).
- The dry run and discovery keep the refs that need a choice on the connection
  (`settings.field_plan_open`) so `start_run` can refuse without asking the source.
- The run's first slice asks the source again, decides (`import_fields.decide`: refused when
  anything is still open), creates the approved contact and company fields (a field with
  the key and kind already there is reused; a field is never changed), and keeps the
  decisions in the run's cursor (`field_plan`), so later slices and a resume use the same.
- Ticket values stay on the ticket (`hd_ticket.fields`, text, D-10): their decisions convert
  or drop them; no ticket-type definitions are made (imported tickets have no type).
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import import_fields as plan_rules
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_fields import Decision, Existing, Outcome
from cedesk.helpdesk.domain.tickets import TEXT_MAX
from cedesk.helpdesk.repo import companies as company_repo
from cedesk.helpdesk.repo import contact_fields as contact_field_repo

OPEN_KEY = "field_plan_open"  # connection settings: refs needing a choice, with what's allowed
CURSOR_KEY = "field_plan"  # run cursor: the decisions, by ref


async def existing(s: AsyncSession) -> dict[str, dict[str, Existing]]:
    contact = {
        str(r["key"]): Existing(str(r["kind"]), tuple(r["options"] or []))
        for r in await contact_field_repo.all_fields(s)
    }
    company = {
        str(r["key"]): Existing(str(r["kind"]), tuple(r["options"] or []))
        for r in await company_repo.fields(s)
    }
    return {"contact": contact, "company": company}


async def definitions(connector: Any) -> list[rules.SourceField] | None:
    if not isinstance(connector, rules.FieldSource):
        return None
    return list(await connector.field_definitions())


def check(
    defs: Sequence[rules.SourceField],
    have: Mapping[str, Mapping[str, Existing]],
    names: int = rules.NAMES_NOW,
) -> list[Outcome]:
    return plan_rules.check(defs, have, names)


def open_refs(outcomes: Sequence[Outcome]) -> list[dict[str, Any]]:
    """What `start_run` checks: the fields that need the Admin's answer."""
    return [
        {"ref": o.ref, "label": o.label, "allowed": list(o.allowed)}
        for o in outcomes
        if o.status in ("needs_choice", "unsupported", "over_limit")
    ]


def check_stored(found: object, choices: Mapping[str, str]) -> None:
    """Raises PlanError when a field kept by the last discovery or dry run is unanswered or
    answered with a choice it doesn't allow."""
    missing: list[str] = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, Mapping):
            continue
        choice = choices.get(str(item.get("ref")))
        if choice is None or choice not in (item.get("allowed") or []):
            missing.append(f"{item.get('label')} ({item.get('ref')})")
    if missing:
        raise plan_rules.PlanError(
            "Decide what happens to these fields (field_plan): " + ", ".join(missing[:10]) + "."
        )


async def ensure(
    s: AsyncSession, workspace_id: UUID, decisions: Mapping[str, Decision]
) -> dict[str, Decision]:
    """Creates the approved contact and company fields that aren't there yet. Run inside the
    first slice's transaction; idempotent (a field with the key and kind is reused). A field
    with the key and another kind (made between the dry run and now) is never changed:
    raises PlanError so the run fails before writing anything. Returns the decisions with a
    reused select field's OWN options, so a value it doesn't have is rejected (and counted),
    never stored."""
    have = await existing(s)
    out = dict(decisions)
    for ref, d in decisions.items():
        entity = ref.split(":", 1)[0]
        if d.action != "store" or entity == "ticket":
            continue
        found = have[entity].get(d.target_key)
        if found is not None:
            if found.kind != d.kind:
                raise plan_rules.PlanError(
                    f"The {entity} field '{d.target_key}' now has another kind. Run the dry run "
                    "again."
                )
            if d.kind == "select":
                out[ref] = replace(d, options=tuple(found.options))
            continue
        if not d.create:
            continue
        insert = contact_field_repo.insert if entity == "contact" else company_repo.insert_field
        await insert(
            s, workspace_id, key=d.target_key, label=d.label or d.target_key, kind=d.kind,
            options=d.options, position=len(have[entity]),
        )  # fmt: skip
        have[entity][d.target_key] = Existing(d.kind, d.options)
    return out


def to_json(decisions: Mapping[str, Decision]) -> dict[str, Any]:
    return {
        ref: {"action": d.action, "target_key": d.target_key, "kind": d.kind,
              "options": list(d.options), "yes_no": d.yes_no, "text_max": d.text_max}
        for ref, d in decisions.items()
    }  # fmt: skip


def from_json(raw: object) -> dict[str, Decision]:
    out: dict[str, Decision] = {}
    for ref, d in raw.items() if isinstance(raw, Mapping) else []:
        if isinstance(d, Mapping):
            out[str(ref)] = Decision(
                str(d["action"]), str(d["target_key"]), str(d["kind"]),
                tuple(d.get("options") or ()), yes_no=bool(d.get("yes_no")),
                text_max=int(d.get("text_max") or TEXT_MAX),
            )  # fmt: skip
    return out
