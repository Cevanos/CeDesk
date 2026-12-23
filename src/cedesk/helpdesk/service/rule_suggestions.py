"""Suggested rules from what people did after AI Triage (C32; `domain/rule_suggest.py`).

The worker mines each workspace once a week (only where AI Triage is on). Admins (the
rules right) list them with a ready rule to replay (POST /rules/replay), then accept one
(a rule is created, off unless they say on, audited) or dismiss it (never offered again).
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai_triage as triage_rules
from cedesk.helpdesk.domain import rule_suggest as rules
from cedesk.helpdesk.domain.ai_triage import Mode
from cedesk.helpdesk.domain.audit import Area
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import rule_suggestions as repo
from cedesk.helpdesk.repo import rules as rule_repo
from cedesk.helpdesk.service import audit
from cedesk.helpdesk.service import rules as rule_service
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, NotFound
from cedesk.helpdesk.service.members import require

logger = logging.getLogger(__name__)


def _existing(rows: Any) -> set[tuple[str, str, str]]:
    """(intent, field, value) an "AI Triage finished" rule already sets."""
    out: set[tuple[str, str, str]] = set()
    fields = {"set_team": ("team", "team_id"), "set_priority": ("priority", "priority"),
              "set_type": ("type", "type_id")}  # fmt: skip
    for r in rows:
        if r["event"] != "ai_triaged":
            continue
        intents = [i for c in r["conditions"] or () if c.get("kind") == "ai_intent_in"
                   for i in c.get("intents") or ()]  # fmt: skip
        for a in r["actions"] or ():
            if a.get("kind") in fields:
                name, key = fields[a["kind"]]
                out |= {(str(i), name, str(a.get(key))) for i in intents}
    return out


async def mine(sm: Sessionmaker, workspace_id: UUID, now: datetime | None = None) -> int:
    """This workspace's suggestions, mined again now: how many are open after."""
    now = now or datetime.now(UTC)
    async with workspace_session(sm, workspace_id) as s:
        found = rules.pick(await repo.counts(s, now - timedelta(days=rules.WINDOW_DAYS)))
        have = _existing(await rule_repo.list_rules(s))
        kept = [f for f in found if (f.intent, f.field, f.value) not in have]
        for suggestion in kept:
            await repo.save(s, workspace_id, suggestion, now)
        await repo.drop_unconfirmed(s, now)
        await repo.set_mined_at(s, now)
        return len(await repo.open_ones(s))


async def mine_everywhere(sm: Sessionmaker, now: datetime | None = None) -> int:
    """The worker: each workspace with AI Triage on, once every EVERY_DAYS."""
    now = now or datetime.now(UTC)
    async with sm() as s, s.begin():
        ids = await auth_repo.all_workspace_ids(s)
    mined = 0
    for ws in ids:
        try:
            async with workspace_session(sm, ws) as s:
                cfg = triage_rules.parse_settings(await triage_repo.settings(s))
                last = await repo.mined_at(s)
            if cfg.mode is Mode.off:
                continue
            if last is not None and now - last < timedelta(days=rules.EVERY_DAYS):
                continue
            await mine(sm, ws, now)
            mined += 1
        except Exception:
            logger.exception("Mining suggested rules failed", extra={"event": "ai_triage"})
    return mined


async def _labels(s: Any) -> dict[str, str]:
    return {str(k): v for table in ("hd_team", "hd_ticket_type")
            for k, v in (await rule_repo.names(s, table)).items()}  # fmt: skip


async def suggestions(sm: Sessionmaker, caller: Caller) -> list[dict[str, Any]]:
    """GET /rules/suggestions (the rules right): each with the draft rule to replay."""
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        rows = await repo.open_ones(s)
        labels = await _labels(s)
    return [
        {"id": str(r["id"]), "intent": r["intent"], "field": r["field"], "value": r["value"],
         "label": labels.get(str(r["value"]), str(r["value"])), "share": float(r["share"]),
         "tickets": int(r["tickets"]), "mined_at": r["mined_at"].isoformat(),
         "rule": rules.draft(r["intent"], r["field"], r["value"],
                             labels.get(str(r["value"])))}
        for r in rows
    ]  # fmt: skip


async def accept(
    sm: Sessionmaker, caller: Caller, suggestion_id: UUID, *, enabled: bool = False
) -> dict[str, Any]:
    """Creates the rule (off unless `enabled`) and marks the suggestion accepted, in one
    transaction: two clicks never make two rules."""
    require(caller, Action.settings)
    now = datetime.now(UTC)
    async with workspace_session(sm, caller.workspace_id) as s:
        found = await repo.lock(s, suggestion_id)
        if found is None:
            raise NotFound("Suggestion not found.")
        if found["state"] != "open":
            raise Conflict(f"This suggestion was already {found['state']}.")
        labels = await _labels(s)
        body = rules.draft(found["intent"], found["field"], found["value"],
                           labels.get(str(found["value"])))  # fmt: skip
        taken = {str(r["name"]) for r in await rule_repo.list_rules(s)}
        name, n = body["name"], 2
        while name in taken:
            name = f"{body['name'][:74]} ({n})"
            n += 1
        rule = rule_service.parse(name, body["event"], body["conditions"], body["actions"])
        row = await rule_service.create_in(s, caller, rule, enabled)
        await repo.decide(s, suggestion_id, state="accepted", rule_id=row["id"],
                          member_id=caller.member_id, now=now)  # fmt: skip
        return {"rule_id": str(row["id"]), "name": name, "enabled": bool(row["enabled"])}


async def dismiss(sm: Sessionmaker, caller: Caller, suggestion_id: UUID) -> None:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        found = await repo.lock(s, suggestion_id)
        if found is None:
            raise NotFound("Suggestion not found.")
        if found["state"] != "open":
            raise Conflict(f"This suggestion was already {found['state']}.")
        await repo.decide(s, suggestion_id, state="dismissed", rule_id=None,
                          member_id=caller.member_id, now=datetime.now(UTC))  # fmt: skip
        await audit.record(s, caller, Area.rules, "dismissed",
                           f"Suggested rule: AI intent {found['intent']} -> {found['field']}",
                           target_id=suggestion_id)  # fmt: skip
