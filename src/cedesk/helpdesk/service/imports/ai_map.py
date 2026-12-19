"""AI import mapping (AI-native plan Feature 8). Rules in domain/import_map.py.

- `suggest` (`settings`, locked without Cevanos): the source's group, tag and field names
  (from its groups and its first page of tickets) and CeDesk's team names, most used tags
  and ticket fields go to Cevanos; never ticket content. Its suggestions are checked and
  kept on the connection. Nothing is applied: the Admin sends the mapping they want with
  the run's options (`team_map`, `tag_map`, `field_map`).
- `view`: for discover: the feature's state for this person, and the last suggestions.
  Discover itself, the keyword team guess, manual mapping, dry run and import work without
  Cevanos, as before.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import ai as ai_text
from cedesk.helpdesk.domain import guardrails
from cedesk.helpdesk.domain import import_map as rules
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action
from cedesk.helpdesk.repo import imports as repo
from cedesk.helpdesk.service import ai, ai_gate
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import NotFound
from cedesk.helpdesk.service.imports import framework
from cedesk.helpdesk.service.members import require


def _read(raw: Any) -> guardrails.ImportMapAnswer:
    try:
        return guardrails.read(guardrails.ImportMapAnswer, raw)
    except guardrails.BadAnswer as exc:
        raise ai_text.BadAnswer(str(exc)) from None


async def suggest(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    importers: framework.Importers,
    caller: Caller,
    connection_id: UUID,
) -> dict[str, Any]:
    require(caller, Action.settings)
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.connection(s, connection_id) is None:
            raise NotFound("No such connection.")
        link = await ai_gate.require(s, cevanos, caller, Feature.import_mapping)
    names = await framework.source_names(sm, importers, caller, connection_id)
    async with workspace_session(sm, caller.workspace_id) as s:
        teams = await repo.team_names(s)
        tags = await repo.cedesk_tags(s, rules.TAGS_MAX)
        fields = await repo.cedesk_fields(s)
    # Cevanos refuses a request past its limits; a source or workspace over them gets
    # suggestions for the first ones, and the rest are mapped by hand.
    groups = list(names.groups)[: rules.GROUPS_MAX]
    teams = dict(sorted(teams.items(), key=lambda kv: (kv[1], str(kv[0])))[: rules.TEAMS_MAX])
    body = {
        "source": names.source,
        "groups": [{"id": g.external_id, "name": g.name} for g in groups],
        "tags": names.tags,
        "fields": [{"key": k, "type": kind} for k, kind in names.fields],
        "cedesk": {
            "teams": [{"id": str(k), "name": v} for k, v in teams.items()],
            "tags": tags,
            "fields": fields[: rules.CEDESK_FIELDS_MAX],
        },
    }
    answer = await ai.run(
        sm, caller, Feature.import_mapping, lambda key: link.api.import_map(body, key=key),
        _read, ai_text.AI_ASSIST,
    )  # fmt: skip
    offered = rules.Offered(
        groups=frozenset(g.external_id for g in groups), tags=frozenset(names.tags),
        fields=frozenset(k for k, _ in names.fields), teams=frozenset(str(t) for t in teams),
    )  # fmt: skip
    found = {"made_at": datetime.now(UTC).isoformat(), **rules.check(answer.model_dump(), offered)}
    async with workspace_session(sm, caller.workspace_id) as s:
        await repo.set_ai_suggestions(s, connection_id, found)
    return found


@dataclass(frozen=True)
class AiView:
    state: str  # available, locked, off, paused, no_access, not_built
    reason: str | None
    suggestions: dict[str, Any] | None  # the last ones: {made_at, groups, tags, fields}


async def view(
    sm: Sessionmaker, cevanos: Cevanos | None, caller: Caller, connection_id: UUID
) -> AiView:
    async with workspace_session(sm, caller.workspace_id) as s:
        _, views = await ai_gate.views(s, cevanos, caller)
        stored = await repo.ai_suggestions(s, connection_id)
    shown = views[Feature.import_mapping]
    return AiView(shown.state.value, shown.reason, stored)
