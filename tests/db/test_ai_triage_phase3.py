"""AI Triage Phase 3 end to end, against the fake Cevanos, with RLS on. The answers are
made up to drive CeDesk's code paths; they say nothing about real model accuracy."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import CevanosError, make_cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.repo import ai_summary as summary_repo
from cedesk.helpdesk.repo import ai_triage as triage_repo
from cedesk.helpdesk.repo import briefing as briefing_repo
from cedesk.helpdesk.service import ai_jobs, rule_suggestions, similar_tickets, triage_backfill
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_ai_triage import I, S, answer, get, new_ticket, ready, run
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

B = "/api/v1/ai/triage/backfill"
RS = "/api/v1/rules/suggestions"


def cevanos(fake: FakeAi) -> Any:
    return make_cevanos(Settings(), connect=fake.connect)


async def runs(sm: Sm, w: dict[str, Any], ticket: str) -> list[Any]:
    return await sql(sm, w["ws"], "SELECT * FROM hd_ai_triage WHERE ticket_id = :t "
                                  "ORDER BY seq", t=UUID(ticket))  # fmt: skip


async def queued(sm: Sm, w: dict[str, Any], kind: str = "triage_ticket") -> list[Any]:
    return await sql(sm, w["ws"], "SELECT * FROM hd_ai_job WHERE kind = :k AND state = 'queued'",
                     k=kind)  # fmt: skip


async def similar_jobs(sm: Sm, fake: FakeAi) -> dict[str, int]:
    return await ai_jobs.run_due(sm, cevanos(fake), similar_tickets.HANDLERS,
                                 now=datetime.now(UTC) + timedelta(seconds=1))  # fmt: skip


def sent(fake: FakeAi, action: str) -> list[dict[str, Any]]:
    return [s for a, s in fake.sent if a == action]


async def old_desk(c: AsyncClient, sm: Sm, fake: FakeAi, n: int = 2) -> dict[str, Any]:
    """A connected desk whose tickets were made while AI Triage was off; then it is on."""
    w = await desk(c, sm, fake)
    for key, label in (("refund_request", "Refund request"), ("delivery_status", "Delivery")):
        ok(await c.post(I, headers=w["admin"], json={"key": key, "label": label}), 201)
    w["old"] = [w["ticket"]] + [await new_ticket(c, w) for _ in range(n)]
    ok(await c.put(S, headers=w["admin"], json={"mode": "suggest"}))
    fake.answers["triage_ticket"] = answer()
    fake.answers["triage_ticket"]["data"]["urgency"] = {"value": "urgent", "confidence": 0.99}
    return w


def window(days: int = 1) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {"start": (now - timedelta(days=days)).isoformat(), "end": now.isoformat()}


# C33: backfill


async def test_backfill_estimates_then_runs_observe_only_and_fires_no_rules(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await old_desk(cv, sm, world)
    ok(await cv.post("/api/v1/rules", headers=w["admin"], json={
        "name": "Refunds urgent", "event": "ai_triaged",
        "conditions": [{"kind": "ai_intent_in", "intents": ["refund_request"]}],
        "actions": [{"kind": "add_tag", "tag": "from-rule"}]}), 201)  # fmt: skip
    before = {t: (await get(cv, w, t))["priority"] for t in w["old"]}
    # Agents can't; the estimate queues nothing and says it is an estimate.
    assert (await cv.post(f"{B}/estimate", headers=w["asha"], json=window())).status_code == 403
    est = ok(await cv.post(f"{B}/estimate", headers=w["admin"], json=window()))
    assert est["tickets"] == 3 and est["is_estimate"] is True and est["credits"] is None
    assert not await queued(sm, w)
    assert error(await cv.post(B, headers=w["admin"], json=window()), 422)  # no confirm
    assert error(await cv.post(B, headers=w["admin"], json={**window(), "start": "x",
                                                             "confirm": True}), 422)  # fmt: skip
    made = ok(await cv.post(B, headers=w["admin"], json={**window(), "confirm": True}), 201)
    assert made["state"] == "running" and made["total"] == 3
    assert error(await cv.post(B, headers=w["admin"], json={**window(), "confirm": True}), 409)
    # The worker queues within the cap, then the runs are stored only.
    assert await triage_backfill.run_everywhere(sm, cevanos(world)) == 3
    await run(sm, world)
    for t in w["old"]:
        [r] = await runs(sm, w, t)
        assert r["status"] == "stored_only" and str(r["backfill_id"]) == made["id"]
        assert r["intent"] == "refund_request"
        now = await get(cv, w, t)
        assert now["priority"] == before[t]  # nothing applied
        assert "from-rule" not in now["tags"]  # no rule ran
        assert now.get("ai_intent") in (None, "")  # observe-only: the ticket is untouched
    assert {x["ticket"]["trigger"] for x in sent(world, "triage_ticket")} == {"backfill"}
    # Nothing left: the next pass ends it, and it is never triaged twice.
    assert await triage_backfill.run_everywhere(sm, cevanos(world)) == 0
    [done] = ok(await cv.get(B, headers=w["admin"]))
    assert done["state"] == "done" and done["queued"] == 3
    est = ok(await cv.post(f"{B}/estimate", headers=w["admin"], json=window()))
    assert est["tickets"] == 0
    audit = await sql(sm, w["ws"], "SELECT action FROM hd_audit "
                                   "WHERE action LIKE 'triage_backfill%'")  # fmt: skip
    assert [a["action"] for a in audit] == ["triage_backfill_started"]
    # C33 report: the AI intent of backfilled tickets counts.
    out = ok(await cv.post("/api/v1/reports/run", headers=w["admin"], json={
        "definition": {"metric": "created", "group_by": "ai_intent",
                       "range": {"preset": "last_7d"}}}))  # fmt: skip
    found = {g["label"]: g["value"] for g in out["groups"]}
    assert found.get("refund_request") == 3


async def test_backfill_waits_for_live_work_stops_and_resumes(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await old_desk(cv, sm, world)
    made = ok(await cv.post(B, headers=w["admin"], json={**window(), "confirm": True}), 201)
    await new_ticket(cv, w)  # live: AI Triage is on now
    assert len(await queued(sm, w)) == 1
    assert await triage_backfill.run_everywhere(sm, cevanos(world)) == 0  # live work first
    await run(sm, world)
    assert await triage_backfill.run_everywhere(sm, cevanos(world)) == 3
    stopped = ok(await cv.delete(f"{B}/{made['id']}", headers=w["admin"]))
    assert stopped["state"] == "stopped"
    assert not await queued(sm, w)  # what waited is cancelled
    assert error(await cv.delete(f"{B}/{made['id']}", headers=w["admin"]), 409)
    assert await triage_backfill.run_everywhere(sm, cevanos(world)) == 0
    # Another workspace can't see or touch it.
    other = await desk(cv, sm, world)
    assert (await cv.post(f"{B}/{made['id']}/resume", headers=other["admin"])).status_code == 404
    assert ok(await cv.get(B, headers=other["admin"])) == []
    resumed = ok(await cv.post(f"{B}/{made['id']}/resume", headers=w["admin"]))
    assert resumed["state"] == "running"
    actions = await sql(sm, w["ws"], "SELECT action FROM hd_audit WHERE action LIKE "
                                     "'triage_backfill%' ORDER BY at")  # fmt: skip
    assert [a["action"] for a in actions] == [
        "triage_backfill_started",
        "triage_backfill_stopped",
        "triage_backfill_resumed",
    ]


async def test_imported_tickets_need_the_tick(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await old_desk(cv, sm, world, n=1)
    await sql(sm, w["ws"], "UPDATE hd_ticket SET source = 'zendesk' WHERE id = :t",
              t=UUID(w["old"][1]))  # fmt: skip
    plain = ok(await cv.post(f"{B}/estimate", headers=w["admin"], json=window()))
    ticked = ok(await cv.post(f"{B}/estimate", headers=w["admin"],
                              json={**window(), "include_imported": True}))  # fmt: skip
    assert (plain["tickets"], ticked["tickets"]) == (1, 2)


# C26: similar tickets


async def resolved_and_triaged(c: AsyncClient, sm: Sm, w: dict[str, Any], fake: FakeAi,
                               text: str = "Charged twice for order 1042") -> str:  # fmt: skip
    ticket = await new_ticket(c, w, text)
    await run(sm, fake)
    ok(await c.patch(f"{T}/{ticket}", headers=w["admin"], json={"status": "resolved"}))
    return ticket


async def test_the_index_gets_summaries_and_answers_are_checked(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    old = await resolved_and_triaged(cv, sm, w, world, "Card 4111 1111 1111 1111, order 1042")
    # Off by default: nothing goes to the index.
    await similar_tickets.plan_everywhere(sm)
    assert not await queued(sm, w, similar_tickets.KIND_SYNC)
    ok(await cv.put(S, headers=w["admin"], json={"mode": "suggest", "similar_index": True}))
    await similar_tickets.plan_everywhere(sm)
    await similar_jobs(sm, world)
    [body] = sent(world, "similar_index")
    [item] = body["index"]
    assert item["ref"] == old and item["intent"] == "refund_request"
    assert item["summary"].startswith("Charged twice")  # the AI summary, not the messages
    assert "4111" not in json.dumps(body)
    # Asked again: nothing new waits.
    await similar_tickets.plan_everywhere(sm)
    await similar_jobs(sm, world)
    assert len(sent(world, "similar_index")) == 1
    # The answer: only tickets that exist, never the ticket itself, at least 0.7.
    now = await new_ticket(cv, w)
    await run(sm, world)
    world.answers["similar_tickets"] = {"data": {"similar": [
        {"ref": str(uuid4()), "score": 0.99}, {"ref": now, "score": 0.98},
        {"ref": old, "score": 0.91}]}}  # fmt: skip
    found = ok(await cv.get(f"{T}/{now}/similar", headers=w["admin"]))
    assert found["source"] == "index"
    assert [(x["ticket_id"], x["score"]) for x in found["tickets"]] == [(old, 0.91)]
    asked = sent(world, "similar_tickets")[-1]
    assert "Ravi" not in json.dumps(asked) and "ravi@" not in json.dumps(asked)
    # The search is on record, but is no AI action to list or undo.
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_ai_action WHERE kind = 'similar'")
    listed = ok(await cv.get(f"/api/v1/ai/actions?ticket_id={now}", headers=w["admin"]))
    assert "similar" not in {a["kind"] for a in listed["actions"]}
    window = {"since": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
              "until": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()}  # fmt: skip
    undo = ok(await cv.post("/api/v1/ai/triage/undo-bulk", headers=w["admin"], json=window))
    assert "similar" not in {a["kind"] for a in undo["found"]}
    since, until = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(minutes=5)
    async with workspace_session(sm, w["ws"]) as session:
        proposed = await triage_repo.proposals(session, UUID(now), since)
        counted = await summary_repo.ai_counts(session, since, until)
        handled = (await briefing_repo.numbers(session, since))["handled"]
    assert "similar" not in {p["kind"] for p in proposed}
    [other_rows] = await sql(
        sm,
        w["ws"],
        "SELECT count(*) AS n, count(DISTINCT ticket_id) FILTER "
        "(WHERE state IN ('done', 'undone')) AS t FROM hd_ai_action WHERE kind <> 'similar'",
    )
    assert (sum(counted.values()), handled) == (other_rows["n"], other_rows["t"])
    # Cevanos down: CeDesk's own fallback (same intent, shared order id, 30 days).
    world.fail["similar_tickets"] = CevanosError("down", permanent=False)
    found = ok(await cv.get(f"{T}/{now}/similar", headers=w["admin"]))
    assert found["source"] == "fallback" and [x["ticket_id"] for x in found["tickets"]] == [old]
    # Another workspace's ticket is a 404.
    other = await desk(cv, sm, world)
    assert (await cv.get(f"{T}/{now}/similar", headers=other["admin"])).status_code == 404


async def test_erasing_a_contact_and_turning_the_index_off_remove_entries(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, similar_index=True)
    old = await resolved_and_triaged(cv, sm, w, world)
    await similar_tickets.plan_everywhere(sm)
    await similar_jobs(sm, world)
    assert sent(world, "similar_index")[-1]["index"][0]["ref"] == old
    contact = (await sql(sm, w["ws"], "SELECT contact_id FROM hd_ticket WHERE id = :t",
                         t=UUID(old)))[0]["contact_id"]  # fmt: skip
    ok(await cv.post("/api/v1/privacy/erase", headers=w["admin"], json={
        "contact_id": str(contact), "confirm_email": "ravi@example.org"}), 201)  # fmt: skip
    assert await queued(sm, w, similar_tickets.KIND_SYNC)  # the erase queued the removal
    await similar_jobs(sm, world)
    last = sent(world, "similar_index")[-1]
    assert last["delete"] == [old] and last["index"] == []
    # Turning the index off removes everything that is left.
    other = await resolved_and_triaged(cv, sm, w, world)
    await similar_tickets.plan_everywhere(sm)
    await similar_jobs(sm, world)
    assert sent(world, "similar_index")[-1]["index"][0]["ref"] == other
    ok(await cv.put(S, headers=w["admin"], json={"mode": "suggest", "similar_index": False}))
    await similar_tickets.plan_everywhere(sm)
    await similar_jobs(sm, world)
    assert sent(world, "similar_index")[-1]["delete"] == [other]


async def test_the_daily_check_deletes_what_cedesk_no_longer_has(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, similar_index=True)
    old = await resolved_and_triaged(cv, sm, w, world)
    gone = str(uuid4())
    world.answers["similar_refs"] = {"data": {"refs": [old, gone], "next": None}}
    await similar_tickets.plan_everywhere(sm)
    await similar_jobs(sm, world)
    deletes = [s["delete"] for s in sent(world, "similar_index") if s["delete"]]
    assert deletes == [[gone]]
    assert len(sent(world, "similar_refs")) == 1
    await similar_tickets.plan_everywhere(sm)  # checked today: not again
    await similar_jobs(sm, world)
    assert len(sent(world, "similar_refs")) == 1


# C28/C30: macros, C27: agents


async def test_macro_suggestions_come_from_what_people_ran(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    macro = ok(await cv.post("/api/v1/macros", headers=w["admin"], json={
        "name": "Refund approved",
        "steps": [{"kind": "add_tag", "tag": "refunded"}]}), 201)  # fmt: skip
    for _ in range(3):
        ticket = await new_ticket(cv, w)
        await run(sm, world)
        await sql(sm, w["ws"], "UPDATE hd_ticket SET ai_intent = 'refund_request' WHERE id = :t",
                  t=UUID(ticket))  # fmt: skip
        ok(await cv.post(f"{T}/{ticket}/macros/{macro['id']}", headers=w["admin"]))
    uses = await sql(sm, w["ws"], "SELECT intent FROM hd_macro_use")
    assert [u["intent"] for u in uses] == ["refund_request"] * 3
    now = await new_ticket(cv, w)
    await run(sm, world)
    await sql(sm, w["ws"], "UPDATE hd_ticket SET ai_intent = 'refund_request' WHERE id = :t",
              t=UUID(now))  # fmt: skip
    found = ok(await cv.get(f"{T}/{now}/macro-suggestions", headers=w["admin"]))["macros"]
    assert [(m["macro_id"], m["source"], m["uses"]) for m in found] == [(macro["id"], "history", 3)]
    # The macro is deleted: never suggested.
    assert (await cv.delete(f"/api/v1/macros/{macro['id']}", headers=w["admin"])).status_code == 204
    assert ok(await cv.get(f"{T}/{now}/macro-suggestions", headers=w["admin"]))["macros"] == []


async def test_next_action_and_ai_macro_picks_are_checked_on_the_card(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    macro = ok(await cv.post("/api/v1/macros", headers=w["admin"], json={
        "name": "Ask for order",
        "steps": [{"kind": "reply", "text": "Hi Priya, which order?"}]}), 201)  # fmt: skip
    article = ok(await cv.post("/api/v1/articles", headers=w["admin"], json={
        "title": "Charged twice refund", "body": "Refunds for a double charge take 5 days.",
        "status": "published"}), 201)  # fmt: skip
    draft = ok(await cv.post("/api/v1/articles", headers=w["admin"], json={
        "title": "Charged twice draft", "body": "Not ready.", "status": "draft"}), 201)  # fmt: skip
    world.answers["triage_ticket"]["data"].update({
        "article_suggestions": [{"value": article["id"], "confidence": 0.8},
                                {"value": draft["id"], "confidence": 0.99}],
        "next_action": {"kind": "apply_macro", "macro_id": macro["id"], "confidence": 0.9,
                        "steps": ["Ask for the order id"], "reason": "no order id"},
        "macro_suggestions": [{"value": macro["id"], "confidence": 0.8},
                              {"value": str(uuid4()), "confidence": 0.99}],
        "ai_resolvable": {"value": True, "blockers": [], "confidence": 0.95},
    })  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    asked = sent(world, "triage_ticket")[-1]
    assert asked["contract_version"] == "1.2"
    assert [m["id"] for m in asked["offer"]["macros"]] == [macro["id"]]
    assert "Priya" not in json.dumps(asked["offer"])  # names and what it does, no words
    card = ok(await cv.get(f"{T}/{ticket}/triage", headers=w["admin"]))
    assist = card["assist"]
    assert assist["next_action"]["macro_name"] == "Ask for order"
    assert [m["macro_id"] for m in assist["macros"]] == [macro["id"]]
    assert assist["ai_resolvable"]["eligible"] is True
    offered = [x["id"] for x in asked["offer"].get("articles", [])]
    assert article["id"] in offered and draft["id"] not in offered  # never a draft
    assert [x["article_id"] for x in assist["articles"]] == [article["id"]]
    # Unpublished since: no longer shown.
    ok(await cv.patch(f"/api/v1/articles/{article['id']}", headers=w["admin"],
                      json={"status": "draft"}))  # fmt: skip
    card = ok(await cv.get(f"{T}/{ticket}/triage", headers=w["admin"]))
    assert card["assist"]["articles"] == []


async def test_agent_suggestions_are_opt_in_and_never_suggest_the_ineligible(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    path = f"{T}/{ticket}/agent-suggestions"
    off = ok(await cv.get(path, headers=w["admin"]))
    assert off == {"enabled": False, "recommended": []}
    ok(await cv.put(S, headers=w["admin"], json={"mode": "suggest", "agent_suggestions": True}))
    found = ok(await cv.get(path, headers=w["admin"]))
    names = [r["name"] for r in found["recommended"]]
    assert found["enabled"] and "Asha" in names and "Lee" not in names  # Lee: light agent
    assert (await cv.get(path, headers=w["lee"])).status_code in (403, 404)
    assert not sent(world, "agent")  # nothing about agents goes to Cevanos


# C32: suggested rules


async def test_rules_are_mined_from_what_people_set_then_accepted_disabled(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    tickets = [await new_ticket(cv, w) for _ in range(20)]
    for _ in range(5):
        await run(sm, world)
    run_id = (await runs(sm, w, tickets[0]))[-1]["id"]
    person = json.dumps({"priority": {"src": "person", "at": datetime.now(UTC).isoformat()}})
    for i, t in enumerate(tickets):  # 16 of 20 (80 %) got "urgent" from a person
        await sql(sm, w["ws"], "UPDATE hd_ticket SET ai_intent = 'refund_request', "
                               "ai_triage_id = COALESCE(ai_triage_id, :r) WHERE id = :t",
                  t=UUID(t), r=run_id)  # fmt: skip
        if i < 16:
            await sql(sm, w["ws"], "UPDATE hd_ticket SET priority = 'urgent', "
                                   "set_by = set_by || CAST(:p AS jsonb) WHERE id = :t",
                      t=UUID(t), p=person)  # fmt: skip
    assert (await cv.get(RS, headers=w["asha"])).status_code == 403
    assert await rule_suggestions.mine(sm, w["ws"]) >= 1
    found = ok(await cv.get(RS, headers=w["admin"]))
    pick = next(x for x in found if x["field"] == "priority")
    assert pick["value"] == "urgent" and pick["intent"] == "refund_request"
    assert pick["rule"]["event"] == "ai_triaged"
    # Another workspace can't take it.
    other = await desk(cv, sm, world)
    assert (await cv.post(f"{RS}/{pick['id']}/accept", headers=other["admin"])).status_code == 404
    made = ok(await cv.post(f"{RS}/{pick['id']}/accept", headers=w["admin"]), 201)
    assert made["enabled"] is False
    [rule] = [r for r in ok(await cv.get("/api/v1/rules", headers=w["admin"]))
              if r["id"] == made["rule_id"]]  # fmt: skip
    assert rule["enabled"] is False and rule["event"] == "ai_triaged"
    assert error(await cv.post(f"{RS}/{pick['id']}/accept", headers=w["admin"]), 409)
    assert error(await cv.post(f"{RS}/{pick['id']}/dismiss", headers=w["admin"]), 409)
    # Mined again: an accepted pattern is not offered again.
    await rule_suggestions.mine(sm, w["ws"])
    assert all(x["id"] != pick["id"] for x in ok(await cv.get(RS, headers=w["admin"])))


async def test_suggestions_follow_the_skill_threshold_and_put_a_break_last(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, agent_suggestions=True)
    agents = {a["name"]: a for a in ok(await cv.get("/api/v1/agents", headers=w["admin"]))}
    ok(await cv.patch(f"/api/v1/agents/{agents['Asha']['id']}/routing", headers=w["admin"],
                      json={"skills": ["billing"]}))  # fmt: skip
    world.answers["triage_ticket"] = answer(
        required_skills=[{"value": "billing", "confidence": 0.8}]
    )
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    for who in ("admin", "asha"):  # new agents start offline
        ok(await cv.put("/api/v1/me/status", headers=w[who], json={"status": "available"}))

    async def asha() -> tuple[list[str], list[str]]:
        found = ok(await cv.get(f"{T}/{ticket}/agent-suggestions", headers=w["admin"]))
        picks = found["recommended"]
        return [r["name"] for r in picks], next(r["reasons"] for r in picks if r["name"] == "Asha")

    names, reasons = await asha()
    assert names[0] == "Asha" and "has the skill billing" in reasons
    ok(await cv.put("/api/v1/me/status", headers=w["asha"], json={"status": "on_break"}))
    names, reasons = await asha()
    assert names[-1] == "Asha" and reasons[0] == "on a break now"
    ok(await cv.put(S, headers=w["admin"], json={"thresholds": {"required_skills": 0.9}}))
    _, reasons = await asha()
    assert not any("billing" in r for r in reasons)
