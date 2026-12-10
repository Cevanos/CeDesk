"""Learning from edits (AI-native plan PR 12, Feature 12), against the fake Cevanos, with
RLS on: off by default, kept only for edited drafts, at most 12 sent, erased with the
customer."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service import ai_learning
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_ai_drafts import customer_writes, draft_of, ready, run, sent_to_cevanos
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

T = "/api/v1/tickets"
S = "/api/v1/ai/settings"
E = "/api/v1/ai/learning/examples"


async def edit_and_send(
    c: AsyncClient, sm: Sm, w: dict[str, Any], fake: FakeAi, body: str
) -> dict[str, Any]:
    await customer_writes(sm, w, "Where is my refund? 4111 1111 1111 1111")
    await run(sm, fake)
    draft = (await draft_of(c, w))["draft"]
    ok(await c.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json={
        "kind": "reply", "body": body, "ai_draft_id": draft["id"]}), 201)  # fmt: skip
    return dict(draft)


async def test_off_by_default_nothing_kept_or_sent(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    assert ok(await cv.get(S, headers=w["admin"]))["learning_enabled"] is False
    await edit_and_send(cv, sm, w, world, "Your refund reaches you in 5 days, Priya.")
    assert await sql(sm, w["ws"], "SELECT * FROM hd_ai_edit_example") == []
    await customer_writes(sm, w, "And?")
    await run(sm, world)
    assert all(b["examples"] == [] for b in sent_to_cevanos(world))
    assert (await draft_of(cv, w))["draft"]["examples_used"] == 0


async def test_on_keeps_edits_and_sends_at_most_twelve(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    on = {"daily_cap": 500, "learning_enabled": True}
    assert ok(await cv.put(S, headers=w["admin"], json=on))["learning_enabled"] is True
    assert (await cv.put(S, headers=w["asha"], json=on)).status_code == 403
    # A draft sent as it is: not an edit, nothing kept.
    await customer_writes(sm, w, "Hello?")
    await run(sm, world)
    draft = (await draft_of(cv, w))["draft"]
    ok(await cv.post(f"{T}/{w['ticket']}/messages", headers=w["asha"], json={
        "kind": "reply", "body": draft["body"], "ai_draft_id": draft["id"]}), 201)  # fmt: skip
    assert await sql(sm, w["ws"], "SELECT * FROM hd_ai_edit_example") == []
    # An edited one is kept, card number removed.
    await edit_and_send(cv, sm, w, world, "Refunds take 5 days; card 4111 1111 1111 1111.")
    [kept] = await sql(sm, w["ws"], "SELECT * FROM hd_ai_edit_example")
    assert "4111 1111" not in kept["after"] and kept["ticket_id"] == UUID(w["ticket"])
    # 14 more examples on the same topic and language: only the newest 12 go.
    for i in range(14):
        await sql(sm, w["ws"], "INSERT INTO hd_ai_edit_example (workspace_id, ticket_id, topic, "
                  "language, before, after, created_at) SELECT workspace_id, id, topic, language, "
                  "'b', :after, now() + make_interval(secs => :i) FROM hd_ticket WHERE id = :t",
                  after=f"after {i}", i=i, t=UUID(w["ticket"]))  # fmt: skip
    await customer_writes(sm, w, "Still waiting")
    await run(sm, world)
    examples = sent_to_cevanos(world)[-1]["examples"]
    assert len(examples) == 12 and examples[0]["after"] == "after 13"
    assert (await draft_of(cv, w))["draft"]["examples_used"] == 12
    # Admins list and delete them; audited.
    page = ok(await cv.get(E, headers=w["admin"], params={"limit": 10}))
    assert len(page["examples"]) == 10 and page["next_cursor"]
    more = ok(await cv.get(E, headers=w["admin"], params={"cursor": page["next_cursor"]}))
    assert len(more["examples"]) == 5  # the edit kept above and the 14 added
    assert (await cv.get(E, headers=w["asha"])).status_code == 403
    gone = page["examples"][0]["id"]
    assert (await cv.delete(f"{E}/{gone}", headers=w["admin"])).status_code == 204
    assert (await cv.delete(f"{E}/{gone}", headers=w["admin"])).status_code == 404
    logged = await sql(sm, w["ws"], "SELECT action FROM hd_audit WHERE action LIKE 'learning%'")
    assert {r["action"] for r in logged} == {"learning_on", "learning_example_deleted"}
    # Kept 180 days.
    assert await ai_learning.prune_everywhere(sm, datetime.now(UTC) + timedelta(days=181)) == 14


async def test_turning_it_on_needs_cevanos_and_erase_removes_examples(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    on = {"daily_cap": 500, "learning_enabled": True}
    assert error(await cv.put(S, headers=w["admin"], json=on), 409)["code"] == (
        "cevanos_not_connected"
    )
    off = ok(
        await cv.put(S, headers=w["admin"], json={"daily_cap": 500, "learning_enabled": False})
    )
    assert off["learning_enabled"] is False

    w = await ready(cv, sm, world)
    ok(await cv.put(S, headers=w["admin"], json=on))
    await edit_and_send(cv, sm, w, world, "Refund in 5 days.")
    contact = (await sql(sm, w["ws"], "SELECT contact_id FROM hd_ticket WHERE id = :t",
                         t=UUID(w["ticket"])))[0]["contact_id"]  # fmt: skip
    done = ok(await cv.post("/api/v1/privacy/erase", headers=w["admin"], json={
        "contact_id": str(contact), "confirm_email": "priya@example.org"}), 201)  # fmt: skip
    assert done["counts"]["learning_examples"] == 1
    assert await sql(sm, w["ws"], "SELECT * FROM hd_ai_edit_example") == []
