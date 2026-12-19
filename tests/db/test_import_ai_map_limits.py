"""AI import mapping for a source past what Cevanos' mapping request takes: the suggestion
still works for the first ones, and the rest stay for manual mapping."""

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain import import_map as map_rules
from cedesk.helpdesk.domain.imports import Group
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, world  # noqa: F401 (fixtures)
from tests.db.test_import_ai_map import I, connected, im  # noqa: F401 (fixtures)
from tests.db.test_imports import end_runs

pytestmark = pytest.mark.db


async def test_a_source_with_over_1000_groups_gets_suggestions_for_the_first_1000(
    im: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    w, conn, src = await connected(im, app_sessionmaker, world, "zendesk")
    src.group_list = [Group(f"g{i}", f"Group {i}") for i in range(1, 1006)]
    world.answers["import_map"] = {"data": {"groups": [
        {"source_id": "g1", "team_id": w["team"], "confidence": 0.9},
        {"source_id": "g1005", "team_id": w["team"], "confidence": 0.9},  # not sent
    ], "tags": [], "fields": []}}  # fmt: skip
    found = ok(await im.post(f"{I}/connections/{conn['id']}/ai-suggest", headers=w["admin"]))
    sent = next(b for a, b in world.sent if a == "import_map")
    assert len(sent["groups"]) == map_rules.GROUPS_MAX == 1000
    assert sent["groups"][0]["id"] == "g1" and sent["groups"][-1]["id"] == "g1000"
    assert len(sent["cedesk"]["teams"]) <= map_rules.TEAMS_MAX
    assert len(sent["cedesk"]["fields"]) <= map_rules.CEDESK_FIELDS_MAX
    assert [g["source_id"] for g in found["groups"]] == ["g1"]
    await end_runs(app_sessionmaker, w["ws"])
