"""AI Triage Phase 1 end to end, against the fake Cevanos, with RLS on. The answers here
are made up to drive CeDesk's code paths; they say nothing about real model accuracy."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import CevanosError, make_cevanos
from cedesk.helpdesk.service import ai_jobs, ai_triage, customer_replies, privacy
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

S = "/api/v1/ai/triage/settings"
I = "/api/v1/triage/intents"  # noqa: E741
TEXT = "I was charged twice for order 1042 and I still have no refund."


def p(value: Any, confidence: float = 0.95, **extra: Any) -> dict[str, Any]:
    return {"value": value, "confidence": confidence, **extra}


def answer(team: str | None = None, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "intent": p("refund_request", evidence=["charged twice"]),
        "category": p("General question"),
        "urgency": p("high", reason="Charged twice"),
        "sentiment": p("negative"),
        "emotion": p("frustrated", intensity=0.7),
        "language": p("en"),
        "tags": [p("refund")],
        "summary": p("Charged twice for order 1042; wants a refund."),
        "entities": [{"kind": "order_id", "value": "1042", "confidence": 0.99}],
        "no_reply_needed": p(False),
    }
    if team is not None:
        data["team"] = p(team)
    data.update(over)
    return {"data": data, "meta": {"credits_used": 1.0, "credits_remaining": 99.0,
                                   "request_id": "req_1"}}  # fmt: skip


async def run(sm: Sm, fake: FakeAi, at: datetime | None = None) -> dict[str, int]:
    cevanos = make_cevanos(Settings(), connect=fake.connect)
    return await ai_jobs.run_due(sm, cevanos, ai_triage.HANDLERS,
                                 now=at or datetime.now(UTC) + timedelta(seconds=1))  # fmt: skip


async def ready(c: AsyncClient, sm: Sm, fake: FakeAi, mode: str = "suggest",
                **settings: Any) -> dict[str, Any]:  # fmt: skip
    """A connected desk with AI Triage on, two intents, a team and a tag in use."""
    w = await desk(c, sm, fake)
    ok(await c.put(S, headers=w["admin"], json={"mode": mode, **settings}))
    for key, label in (("refund_request", "Refund request"), ("delivery_status", "Delivery")):
        ok(await c.post(I, headers=w["admin"], json={"key": key, "label": label}), 201)
    team = ok(await c.post("/api/v1/teams", headers=w["admin"], json={"name": "Billing"}), 201)
    w["team"] = team["id"]
    ok(await c.patch(f"{T}/{w['ticket']}", headers=w["admin"], json={"add_tags": ["refund"]}))
    fake.answers["triage_ticket"] = answer(team["id"])
    return w


async def new_ticket(c: AsyncClient, w: dict[str, Any], text: str = TEXT,
                     **extra: Any) -> str:  # fmt: skip
    made = ok(await c.post(T, headers=w["admin"], json={
        "subject": "Charged twice", "description": text,
        "contact": {"email": "ravi@example.org", "name": "Ravi"}, **extra}), 201)  # fmt: skip
    return str(made["id"])


async def triage(c: AsyncClient, w: dict[str, Any], ticket: str, who: str = "admin") -> Any:
    return ok(await c.get(f"{T}/{ticket}/triage", headers=w[who]))


async def get(c: AsyncClient, w: dict[str, Any], ticket: str) -> Any:
    return ok(await c.get(f"{T}/{ticket}", headers=w["admin"]))


async def jobs(sm: Sm, w: dict[str, Any]) -> list[Any]:
    return await sql(sm, w["ws"], "SELECT * FROM hd_ai_job WHERE feature = 'triage' "
                                  "ORDER BY created_at")  # fmt: skip


# 1-3. Off by default; turning on needs a connection; Automatic is gated.


async def test_off_by_default_and_tickets_never_wait(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    found = ok(await cv.get(S, headers=w["admin"]))
    assert found["settings"]["mode"] == "off" and found["automatic_allowed"] is False
    ticket = await new_ticket(cv, w)
    assert await jobs(sm, w) == []
    assert (await get(cv, w, ticket))["triage_state"] == "none"
    # Automatic is refused on this server (release gate); a bad value too.
    assert error(await cv.put(S, headers=w["admin"], json={"mode": "automatic"}), 422)
    assert error(await cv.put(S, headers=w["admin"], json={"thresholds": {"intent": 3}}), 422)
    # An agent can't change it.
    assert (await cv.put(S, headers=w["asha"], json={"mode": "suggest"})).status_code == 403


async def test_turning_on_needs_cevanos_and_cedesk_works_without_it(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    assert error(await cv.put(S, headers=w["admin"], json={"mode": "suggest"}), 409)
    ticket = await new_ticket(cv, w)  # tickets are made as always
    assert (await get(cv, w, ticket))["status"] == "open"
    assert await jobs(sm, w) == []


# 4-6. Suggest: one call, closed lists, nothing private sent, values stored, actions wait.


async def test_suggest_stores_data_and_proposes_actions(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    ok(await cv.post(f"{T}/{ticket}/messages", headers=w["admin"],
                     json={"kind": "note", "body": "Secret note about Ravi"}), 201)  # fmt: skip
    assert (await get(cv, w, ticket))["triage_state"] == "pending"
    assert (await run(sm, world)).get("done") == 1
    sent = [b for a, b in world.sent if a == "triage_ticket"]
    assert len(sent) == 1  # one structured call per run
    wire = json.dumps(sent[0])
    for private in ("Secret note", "admin@example.com", "Asha", "Lee"):
        assert private not in wire  # no notes, no agent names or emails
    assert {i["key"] for i in sent[0]["offer"]["intents"]} == {"refund_request",
                                                               "delivery_status"}  # fmt: skip
    t = await get(cv, w, ticket)
    assert t["triage_state"] == "done" and t["ai_intent"] == "refund_request"
    assert t["ai_urgency"] == "high" and t["emotion"] == "frustrated"
    assert t["set_by"]["topic"]["src"] == "ai"
    assert t["priority"] != "high"  # Suggest: nothing done by itself
    card = await triage(cv, w, ticket)
    assert card["visible"] and card["latest"]["status"] == "applied"
    assert card["latest"]["entities"][0]["value"] == "1042"
    assert card["latest"]["credits"] == 1.0
    kinds = {x["kind"]: x for x in card["proposals"]}
    assert {"priority", "route", "tag"} <= set(kinds)
    assert all(x["state"] in ("suggested", "awaiting_approval") for x in kinds.values())
    # Inbox filters.
    found = ok(await cv.get(T, headers=w["admin"], params={"ai_intent": "refund_request"}))
    assert [x["id"] for x in found["tickets"]] == [ticket]
    none = ok(await cv.get(T, headers=w["admin"], params={"ai_intent": "delivery_status"}))
    assert none["tickets"] == []
    stats = ok(await cv.get("/api/v1/ai/triage/stats", headers=w["admin"]))
    assert stats["runs"] >= 1


async def test_observe_stores_only_and_agents_do_not_see_it(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, mode="observe")
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert t["ai_intent"] is None and t["triage_state"] == "done"
    assert (await triage(cv, w, ticket))["latest"]["status"] == "stored_only"
    assert (await triage(cv, w, ticket))["proposals"] == []
    hidden = await triage(cv, w, ticket, "asha")
    assert hidden["visible"] is False and hidden["latest"] is None


# 7-8. Invalid answers; invented ids never stored.


async def test_invented_values_are_dropped_and_junk_is_invalid(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"] = answer(
        "99999999-9999-9999-9999-999999999999", intent=p("made_up"),
        entities=[{"kind": "order_id", "value": "7777", "confidence": 0.9}],
    )  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    latest = (await triage(cv, w, ticket))["latest"]
    assert latest["intent"] is None and latest["suggested_team_id"] is None
    assert latest["entities"] is None
    assert {"intent", "team", "entities"} <= set(latest["dropped"])
    world.answers["triage_ticket"] = {"data": "nonsense"}
    other = await new_ticket(cv, w)
    await run(sm, world)
    assert (await get(cv, w, other))["triage_state"] == "failed"
    runs = await sql(sm, w["ws"], "SELECT status FROM hd_ai_triage WHERE ticket_id = :t",
                     t=UUID(other))  # fmt: skip
    assert [r["status"] for r in runs] == ["invalid"]


# 9. Credits and retries: 402 is recorded, never charged twice.


async def test_out_of_credits_and_retries_reuse_the_key(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.fail["triage_ticket"] = CevanosError("Cevanos answered 503", permanent=False,
                                               status=503)  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    world.fail["triage_ticket"] = CevanosError("Cevanos answered 402 credits_exhausted",
                                               permanent=True, status=402)  # fmt: skip
    await run(sm, world, datetime.now(UTC) + timedelta(minutes=2))
    # Only this ticket's job: `run_due` also picks up due jobs other tests left behind.
    job = await sql(sm, w["ws"], "SELECT ai_action_id FROM hd_ai_job WHERE feature = 'triage' "
                                 "AND target_id = :t", t=UUID(ticket))  # fmt: skip
    assert len(job) == 1
    keys = [k for k in world.keys if k == f"ai:{job[0]['ai_action_id']}"]
    assert len(keys) == 2  # two calls, the same Idempotency-Key on the retry
    runs = await sql(sm, w["ws"], "SELECT status FROM hd_ai_triage WHERE ticket_id = :t",
                     t=UUID(ticket))  # fmt: skip
    assert [r["status"] for r in runs] == ["skipped_credits"]
    assert (await get(cv, w, ticket))["triage_state"] == "failed"
    assert (await get(cv, w, ticket))["status"] == "open"  # the ticket itself is untouched


# 10. C13: "Thanks, but ..." still needs a reply.


async def test_no_reply_needed_never_hides_a_problem(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"] = answer(
        no_reply_needed=p(True, 0.97, kind="thanks"))  # fmt: skip
    ticket = await new_ticket(cv, w, "Thanks, but my refund is still missing")
    await run(sm, world)
    latest = (await triage(cv, w, ticket))["latest"]
    assert latest["no_reply_needed"] is False
    assert "CeDesk check" in latest["reasons"]["no_reply_needed"]
    assert (await get(cv, w, ticket))["status"] == "open"  # never closed by AI Triage
    thanks = await new_ticket(cv, w, "Thank you!")
    await run(sm, world)
    assert (await triage(cv, w, thanks))["latest"]["no_reply_needed"] is True
    assert (await get(cv, w, thanks))["status"] == "open"


# 11-13. Precedence: a person's value, removed tags, rules.


async def test_people_win_over_ai(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"priority": "low"}))
    t = await get(cv, w, ticket)
    assert t["set_by"]["priority"]["src"] == "person"
    await run(sm, world)
    card = await triage(cv, w, ticket)
    kinds = {x["kind"] for x in card["proposals"]}
    assert "priority" not in kinds  # set by a person: AI leaves it
    assert card["latest"]["applied"]["kept"]["priority"] == "set by a person"
    # Correct the intent: the person's value stays through the next run.
    ok(await cv.post(f"{T}/{ticket}/triage/feedback", headers=w["admin"], json={
        "field": "intent", "verdict": "correct", "value": "delivery_status"}))  # fmt: skip
    assert (await get(cv, w, ticket))["ai_intent"] == "delivery_status"
    ok(await cv.post(f"{T}/{ticket}/triage", headers=w["admin"]), 202)
    await run(sm, world)
    assert (await get(cv, w, ticket))["ai_intent"] == "delivery_status"
    fb = (await triage(cv, w, ticket))["feedback"]
    assert fb[0]["verdict"] == "corrected"


async def test_removed_tags_never_come_back(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w, tags=["refund"])
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"remove_tags": ["refund"]}))
    assert "refund" in (await get(cv, w, ticket))["set_by"]["tags_removed"]
    await run(sm, world)
    card = await triage(cv, w, ticket)
    assert "tag" not in {x["kind"] for x in card["proposals"]}
    assert (await get(cv, w, ticket))["tags"] == []


async def test_ai_triaged_rules_and_their_place(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, rules_in_suggest=True)
    rule = {"name": "Refunds are urgent", "event": "ai_triaged",
            "conditions": [{"kind": "ai_intent_in", "intents": ["refund_request"]}],
            "actions": [{"kind": "set_priority", "priority": "urgent"},
                        {"kind": "add_tag", "tag": "money"}]}  # fmt: skip
    ok(await cv.post("/api/v1/rules", headers=w["admin"], json=rule), 201)
    # AI conditions are refused on new tickets.
    bad = {**rule, "name": "Too soon", "event": "created"}
    assert (await cv.post("/api/v1/rules", headers=w["admin"], json=bad)).status_code == 422
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert t["priority"] == "urgent" and "money" in t["tags"]
    assert t["set_by"]["priority"]["src"] == "rule"
    card = await triage(cv, w, ticket)
    assert "priority" not in {x["kind"] for x in card["proposals"]}  # rules > AI
    assert card["latest"]["applied"]["rules"] == ["priority", "tags"]
    # A person's priority wins over the rule on the next run.
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"priority": "low"}))
    ok(await cv.post(f"{T}/{ticket}/triage", headers=w["admin"]), 202)
    await run(sm, world)
    assert (await get(cv, w, ticket))["priority"] == "low"


async def test_rules_do_not_run_in_suggest_by_default(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ok(await cv.post("/api/v1/rules", headers=w["admin"], json={
        "name": "Tag it", "event": "ai_triaged",
        "conditions": [{"kind": "ai_intent_in", "intents": ["refund_request"]}],
        "actions": [{"kind": "add_tag", "tag": "money"}]}), 201)  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    assert "money" not in (await get(cv, w, ticket))["tags"]


# 14. Automatic (server flag on) with autonomy: raise yes, lower never by itself.


async def test_automatic_raises_but_never_lowers(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = app_sessionmaker
    monkeypatch.setattr(ai_triage, "automatic_allowed", lambda: True)
    w = await ready(cv, sm, world, mode="automatic")
    ok(await cv.put("/api/v1/ai/guardrails", headers=w["admin"],
                    json={"never_first_contact": False}))  # fmt: skip
    ok(await cv.put("/api/v1/ai/autonomy/priority", headers=w["admin"],
                    json={"level": "automatic", "limits": {}}))  # fmt: skip
    # A calm customer: autonomy's own guardrail asks first for upset ones (kept as is).
    world.answers["triage_ticket"] = answer(w["team"], sentiment=p("neutral"), emotion=p("calm"))
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    assert (await get(cv, w, ticket))["priority"] == "high"
    assert (await get(cv, w, ticket))["set_by"]["priority"]["src"] == "ai"
    world.answers["triage_ticket"] = answer(urgency=p("low"), sentiment=p("neutral"),
                                            emotion=p("calm"))  # fmt: skip
    urgent = await new_ticket(cv, w, priority="urgent")
    await run(sm, world)
    assert (await get(cv, w, urgent))["priority"] == "urgent"
    (prio,) = [x for x in (await triage(cv, w, urgent))["proposals"] if x["kind"] == "priority"]
    assert prio["state"] == "suggested"


# 15-17. Replies: debounce, dedupe, stale runs.


async def test_replies_are_debounced_and_stale_runs_are_not_applied(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    for text in ("Any news?", "Hello??"):
        await customer_replies.customer_reply(sm, w["ws"], UUID(ticket), text)
    waiting = [j for j in await jobs(sm, w) if j["state"] == "queued"]
    assert len(waiting) == 1  # two replies, one run
    assert waiting[0]["run_after"] > datetime.now(UTC) + timedelta(seconds=30)
    assert (await run(sm, world)).get("done") is None  # not before the debounce
    await run(sm, world, datetime.now(UTC) + timedelta(minutes=2))
    runs = await sql(sm, w["ws"], "SELECT trigger, status FROM hd_ai_triage "
                                  "WHERE ticket_id = :t ORDER BY seq", t=UUID(ticket))  # fmt: skip
    assert [(r["trigger"], r["status"]) for r in runs] == [("created", "applied"),
                                                           ("reply", "applied")]  # fmt: skip


async def test_a_newer_message_makes_the_run_stale(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    real = ai_triage._apply

    async def late(*args: Any, **kwargs: Any) -> None:  # the customer writes meanwhile
        await customer_replies.customer_reply(sm, w["ws"], UUID(ticket), "Also order 1043")
        await real(*args, **kwargs)

    monkeypatch.setattr(ai_triage, "_apply", late)
    await run(sm, world)
    monkeypatch.setattr(ai_triage, "_apply", real)
    runs = await sql(sm, w["ws"], "SELECT status FROM hd_ai_triage WHERE ticket_id = :t",
                     t=UUID(ticket))  # fmt: skip
    assert [r["status"] for r in runs] == ["stale"]
    assert (await get(cv, w, ticket))["ai_intent"] is None  # not applied
    assert (await get(cv, w, ticket))["triage_state"] == "pending"
    await run(sm, world, datetime.now(UTC) + timedelta(minutes=2))
    assert (await get(cv, w, ticket))["ai_intent"] == "refund_request"


# 18. Manual re-triage limits.


async def test_manual_retriage_once_a_minute(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    assert error(await cv.post(f"{T}/{ticket}/triage", headers=w["admin"]), 409)  # one waits
    await run(sm, world)
    ok(await cv.post(f"{T}/{ticket}/triage", headers=w["admin"]), 202)
    await run(sm, world)
    assert error(await cv.post(f"{T}/{ticket}/triage", headers=w["admin"]), 429)
    assert (await cv.post(f"{T}/{ticket}/triage", headers=w["lee"])).status_code == 403


# 19. Workspaces are kept apart.


async def test_another_workspace_sees_nothing(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    other = await desk(cv, sm, world)
    assert (await cv.get(f"{T}/{ticket}/triage", headers=other["admin"])).status_code == 404
    assert ok(await cv.get(I, headers=other["admin"]))["items"] == []
    assert await sql(sm, other["ws"], "SELECT 1 FROM hd_ai_triage") == []


# 20. Privacy erase blanks the AI's words.


async def test_privacy_erase_blanks_triage_text(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    contact = (await get(cv, w, ticket))["contact"]["id"]
    ok(await cv.post("/api/v1/privacy/erase", headers=w["admin"],
                     json={"contact_id": contact, "confirm_email": "ravi@example.org"}),
       201)  # fmt: skip
    runs = await sql(sm, w["ws"], "SELECT summary, entities FROM hd_ai_triage")
    assert runs and all(r["summary"] is None and r["entities"] is None for r in runs)
    assert privacy  # imported for the erase route's module


# Intents: the list Cevanos answers from.


async def test_intents_crud_and_soft_delete(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    assert error(await cv.post(I, headers=w["admin"],
                               json={"key": "refund_request", "label": "Again"}), 409)  # fmt: skip
    assert error(await cv.post(I, headers=w["admin"], json={"key": "Bad Key!", "label": "x"}), 422)
    assert (
        await cv.post(I, headers=w["asha"], json={"key": "abc", "label": "x"})
    ).status_code == 403
    intents = ok(await cv.get(I, headers=w["asha"]))["items"]  # agents may read the list
    refund = next(i for i in intents if i["key"] == "refund_request")
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    ok(await cv.delete(f"{I}/{refund['id']}", headers=w["admin"]))
    after = ok(await cv.get(I, headers=w["admin"]))["items"]
    kept = next(i for i in after if i["key"] == "refund_request")
    assert kept["active"] is False  # used on a ticket: kept, switched off
    assert (await get(cv, w, ticket))["ai_intent"] == "refund_request"
