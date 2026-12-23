"""AI Triage Phase 2 end to end, against the fake Cevanos, with RLS on. The answers are
made up to drive CeDesk's code paths; they say nothing about real model accuracy."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import CevanosError, make_cevanos
from cedesk.helpdesk.service import (
    ai_cross_language,
    ai_drafts,
    ai_jobs,
    ai_triage,
    customer_replies,
    incidents,
    sla_risk,
)
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import C, FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_ai_triage import I, S, answer, get, jobs, new_ticket, p, ready, run, triage
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

LATER = timedelta(minutes=3)


async def notifications(sm: Sm, w: dict[str, Any], ticket: str) -> list[Any]:
    return await sql(sm, w["ws"], "SELECT member_id, kind, text FROM hd_notification "
                                  "WHERE ticket_id = :t AND kind = 'escalation'",
                     t=UUID(ticket))  # fmt: skip


async def lines(sm: Sm, w: dict[str, Any], ticket: str) -> list[str]:
    rows = await sql(sm, w["ws"], "SELECT body FROM hd_message WHERE ticket_id = :t "
                                  "AND kind = 'system' ORDER BY created_at",
                     t=UUID(ticket))  # fmt: skip
    return [str(r["body"]) for r in rows]


async def customer_message(sm: Sm, w: dict[str, Any], ticket: str) -> str:
    rows = await sql(sm, w["ws"], "SELECT id FROM hd_message WHERE ticket_id = :t "
                                  "AND kind = 'customer' ORDER BY created_at",
                     t=UUID(ticket))  # fmt: skip
    return str(rows[-1]["id"])


async def runs(sm: Sm, w: dict[str, Any], ticket: str) -> list[Any]:
    return await sql(sm, w["ws"], "SELECT * FROM hd_ai_triage WHERE ticket_id = :t "
                                  "ORDER BY seq", t=UUID(ticket))  # fmt: skip


async def reply(sm: Sm, w: dict[str, Any], ticket: str, text: str) -> None:
    await customer_replies.customer_reply(sm, w["ws"], UUID(ticket), text)


# C15, C17, C19, C24: one run stores the signals; escalation tells someone once.


async def test_signals_are_stored_and_escalation_tells_admins_once(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    intents = ok(await cv.get(I, headers=w["admin"]))["items"]
    refund = next(i for i in intents if i["key"] == "refund_request")
    ok(await cv.patch(f"{I}/{refund['id']}", headers=w["admin"],
                      json={"required_info": ["order_id", "invoice_number"]}))  # fmt: skip
    ticket = await new_ticket(
        cv, w, "Charged twice for order 1042. My lawyer is involved. My password is hunter22."
    )
    message = await customer_message(sm, w, ticket)
    base = answer(w["team"])
    base["data"].update({
        "escalation": {"value": True, "reasons": ["legal"], "confidence": 0.92,
                       "evidence": ["My lawyer is involved"]},
        "complexity": p("complex", 0.8),
        "missing_info": [{"item": "photo", "why": "to see the damage", "confidence": 0.9}],
        "sensitive": [{"kind": "health", "message_id": message, "confidence": 0.9,
                       "value": "should never be stored"}],
    })  # fmt: skip
    world.answers["triage_ticket"] = base
    await run(sm, world)
    sent = next(s for a, s in reversed(world.sent) if a == "triage_ticket")
    assert sent["contract_version"] == "1.2"  # Phase 3 moved it on (additive to 1.1)
    assert "legal" in sent["offer"]["escalation_reasons"]
    assert "hunter22" not in str(sent["offer"])  # only lists; the text is the messages
    t = await get(cv, w, ticket)
    assert t["escalation_reasons"] == ["legal"] and t["escalated_at"]
    assert t["complexity"] == "complex"
    run_row = (await runs(sm, w, ticket))[-1]
    assert [m["item"] for m in run_row["missing_info"]] == ["invoice_number", "photo"]
    kinds = {(x["kind"], x["source"]) for x in run_row["sensitive"]}
    assert kinds == {("password", "pattern"), ("health", "ai")}
    assert "should never" not in str(run_row["sensitive"]) and "hunter22" not in str(run_row)
    told = await notifications(sm, w, ticket)
    assert len(told) == 1 and "legal threat" in told[0]["text"]  # no supervisor: the Admin
    assert any(x.startswith("Escalated by AI Triage") for x in await lines(sm, w, ticket))
    # The card shows the latest run's checklist and the escalation.
    card = await triage(cv, w, ticket)
    assert card["latest"]["missing_info"][0]["item"] == "invoice_number"
    assert card["latest"]["escalation"]["reasons"] == ["legal"]
    # Another run with the same answer: nothing new, nobody told again.
    await reply(sm, w, ticket, "Any news? My lawyer is waiting.")
    await run(sm, world, datetime.now(UTC) + LATER)
    assert len(await notifications(sm, w, ticket)) == 1
    assert sum(x.startswith("Escalated") for x in await lines(sm, w, ticket)) == 1
    found = ok(await cv.get(T, headers=w["admin"], params={"escalated": "true"}))["tickets"]
    assert [x["id"] for x in found] == [ticket]


async def test_clearing_an_escalation_is_kept(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"]["data"]["escalation"] = {
        "value": True, "reasons": ["churn"], "confidence": 0.9}  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    assert (await get(cv, w, ticket))["escalation_reasons"] == ["churn"]
    path = f"{T}/{ticket}/escalation/clear"
    assert (await cv.post(path, headers=w["lee"])).status_code in (403, 404)
    assert (await cv.post(path, headers=w["admin"])).status_code == 204
    assert (await get(cv, w, ticket))["escalated_at"] is None
    assert error(await cv.post(path, headers=w["admin"]), 409)
    await reply(sm, w, ticket, "Still waiting, I will cancel.")
    await run(sm, world, datetime.now(UTC) + LATER)
    t = await get(cv, w, ticket)
    assert t["escalated_at"] is None  # a person's decision: AI doesn't raise churn again
    audit = await sql(sm, w["ws"], "SELECT action FROM hd_audit WHERE action = "
                                   "'ai_triage_escalation_cleared'")  # fmt: skip
    assert len(audit) == 1


async def test_the_floor_escalates_even_when_the_ai_fails(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    await sql(sm, w["ws"], "UPDATE hd_ticket SET reopen_count = 3 WHERE id = :t", t=UUID(ticket))
    world.fail["triage_ticket"] = CevanosError("broken", permanent=True, status=500)
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert t["triage_state"] == "failed"
    assert t["escalation_reasons"] == ["repeated_failure"]


# C16: spam is only suspected; a person decides; "Not spam" puts it back exactly.


async def test_spam_suspect_mark_and_restore(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"]["data"]["spam"] = {
        "value": True, "kind": "phishing", "confidence": 0.95}  # fmt: skip
    ticket = await new_ticket(cv, w)
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"team_id": w["team"]}))
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert t["spam_state"] == "suspected" and t["status"] == "open"  # never closed by AI
    assert (await cv.post(f"{T}/{ticket}/spam", headers=w["admin"])).status_code == 204
    t = await get(cv, w, ticket)
    assert t["spam_state"] == "confirmed" and t["status"] == "resolved"
    default = ok(await cv.get(T, headers=w["admin"], params={"status": "resolved"}))["tickets"]
    assert ticket not in [x["id"] for x in default]  # hidden from the usual lists
    spam = ok(await cv.get(T, headers=w["admin"], params={"spam_state": "confirmed"}))
    assert [x["id"] for x in spam["tickets"]] == [ticket]
    csat = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_csat_link WHERE ticket_id = :t",
                     t=UUID(ticket))  # fmt: skip
    assert csat[0]["n"] == 0  # resolved silently
    assert (await cv.delete(f"{T}/{ticket}/spam", headers=w["admin"])).status_code == 204
    t = await get(cv, w, ticket)
    assert (t["spam_state"], t["status"], t["team_id"]) == ("cleared", "open", w["team"])
    await reply(sm, w, ticket, "Hello again")
    await run(sm, world, datetime.now(UTC) + LATER)
    assert (await get(cv, w, ticket))["spam_state"] == "cleared"  # never flagged again
    assert await sql(sm, w["ws"], "SELECT 1 FROM hd_ticket WHERE id = :t", t=UUID(ticket))


async def test_vip_is_never_suspected_of_spam(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"]["data"]["spam"] = {
        "value": True, "kind": "marketing", "confidence": 0.99}  # fmt: skip
    ticket = await new_ticket(cv, w)
    await sql(sm, w["ws"], "UPDATE hd_contact SET vip = true WHERE id = "
                           "(SELECT contact_id FROM hd_ticket WHERE id = :t)",
              t=UUID(ticket))  # fmt: skip
    await run(sm, world)
    assert (await get(cv, w, ticket))["spam_state"] == "none"


# C18: re-triage on reopen; intent changes need a clear margin; the history is kept.


async def test_reopen_and_intent_change(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"]["data"]["intent"] = p("refund_request", 0.88)
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"status": "resolved"}))
    # A close new guess (0.90 < 0.88 + 0.05) leaves the intent alone.
    world.answers["triage_ticket"]["data"]["intent"] = p("delivery_status", 0.90)
    await reply(sm, w, ticket, "It is about the delivery now, it never came.")
    found = [j for j in await jobs(sm, w) if str(j["target_id"]) == ticket]
    assert "reopen" in str(found[-1]["payload"])
    await run(sm, world, datetime.now(UTC) + LATER)
    t = await get(cv, w, ticket)
    assert t["status"] == "open" and t["ai_intent"] == "refund_request"
    assert (await runs(sm, w, ticket))[-1]["trigger"] == "reopen"
    # A clearly better one changes it, with a line on the timeline.
    world.answers["triage_ticket"]["data"]["intent"] = p("delivery_status", 0.97)
    await reply(sm, w, ticket, "Where is my parcel?")
    await run(sm, world, datetime.now(UTC) + 2 * LATER)
    assert (await get(cv, w, ticket))["ai_intent"] == "delivery_status"
    assert "Intent changed: Refund request → Delivery" in await lines(sm, w, ticket)
    history = (await triage(cv, w, ticket))["runs"]
    # Run 2 already answered delivery_status (kept off the ticket); run 3 repeats it.
    assert len(history) == 3 and "intent" in history[1]["changed"]
    assert "intent" not in history[0]["changed"]


async def test_reopen_trigger_can_be_turned_off(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, retriage_on_reopen=False)
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"status": "resolved"}))
    before = len(await jobs(sm, w))
    await reply(sm, w, ticket, "It broke again")
    assert len(await jobs(sm, w)) == before


# C14: custom fields are only suggested in Suggest, and never overwritten.


async def test_fields_are_suggested_for_empty_opted_in_fields(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    kind = ok(await cv.post("/api/v1/ticket-types", headers=w["admin"], json={
        "name": "Billing problem",
        "fields": [{"key": "order_id", "label": "Order", "kind": "text", "ai_fill": True},
                   {"key": "note", "label": "Note", "kind": "text"}],
    }), 201)  # fmt: skip
    assert kind["fields"][0]["ai_fill"] is True and kind["fields"][1]["ai_fill"] is False
    ticket = await new_ticket(cv, w, type_id=kind["id"])
    world.answers["triage_ticket"]["data"]["fields"] = {
        "order_id": p("1042", evidence=["order 1042"]), "note": p("charged twice")}  # fmt: skip
    await run(sm, world)
    sent = next(s for a, s in reversed(world.sent) if a == "triage_ticket")
    assert [f["key"] for f in sent["offer"]["fields"]] == ["order_id"]  # only the opted-in one
    card = await triage(cv, w, ticket)
    fields = [x for x in card["proposals"] if x["kind"] == "fields"]
    assert fields and fields[0]["proposed"]["changes"] == {"fields": {"order_id": "1042"}}
    assert (await get(cv, w, ticket))["fields"].get("order_id") in (None, "")  # waits


# C24: redaction on request only; the value is never logged.


async def test_redact_a_message(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w, "Login fails. My password is hunter22 please fix.")
    message = await customer_message(sm, w, ticket)
    path = f"/api/v1/messages/{message}/redact"
    assert (await cv.post(path, headers=w["lee"], json={"kind": "password"})).status_code in (
        403, 404)  # fmt: skip
    assert error(await cv.post(path, headers=w["admin"], json={"kind": "bank_account"}), 409)
    assert ok(await cv.post(path, headers=w["admin"], json={"kind": "password"}))["replaced"] == 1
    body = (await sql(sm, w["ws"], "SELECT body FROM hd_message WHERE id = :m",
                      m=UUID(message)))[0]["body"]  # fmt: skip
    assert "hunter22" not in body and "[password removed]" in body
    logged = await sql(sm, w["ws"], "SELECT detail::text AS d FROM hd_audit "
                                    "WHERE action = 'ai_triage_redacted'")  # fmt: skip
    assert len(logged) == 1 and "hunter22" not in logged[0]["d"]
    # The exact words, when CeDesk's patterns don't know them.
    assert (
        ok(await cv.post(path, headers=w["admin"], json={"kind": "other", "text": "Login fails"}))[
            "replaced"
        ]
        == 1
    )
    assert error(
        await cv.post(path, headers=w["admin"], json={"kind": "other", "text": "not there"}), 422
    )


# C25 and BE-21: accuracy, and the bulk Undo built on the action log's own Undo.


async def test_accuracy_learning_and_bulk_undo_skips_peoples_changes(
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
    world.answers["triage_ticket"] = answer(w["team"], sentiment=p("neutral"), emotion=p("calm"))
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert t["priority"] == "high" and t["set_by"]["priority"]["src"] == "ai"
    ok(await cv.post(f"{T}/{ticket}/triage/feedback", headers=w["admin"], json={
        "field": "intent", "verdict": "correct", "value": "delivery_status"}))  # fmt: skip
    # A person changes what AI set, within the day: learned as a correction.
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"priority": "low"}))
    fb = await sql(sm, w["ws"], "SELECT verdict, ai_value, correct_value FROM "
                                "hd_triage_feedback WHERE field = 'priority'")  # fmt: skip
    assert [(f["verdict"], f["ai_value"], f["correct_value"]) for f in fb] == [
        ("edited_after", "high", "low")]  # fmt: skip
    found = ok(await cv.get("/api/v1/ai/triage/accuracy", headers=w["admin"]))
    by = {f["field"]: f for f in found["fields"]}
    assert by["intent"]["corrected"] == 1 and by["priority"]["edited_after"] == 1
    assert found["runs_applied"] >= 1
    assert (await cv.get("/api/v1/ai/triage/accuracy", headers=w["lee"])).status_code == 403
    # The next request for this workspace carries the corrections as examples.
    await reply(sm, w, ticket, "Any news?")
    await run(sm, world, datetime.now(UTC) + LATER)
    sent = next(s for a, s in reversed(world.sent) if a == "triage_ticket")
    assert {e["field"] for e in sent["examples"]} >= {"intent", "priority"}
    window = {"since": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
              "until": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
              "kinds": ["priority"]}  # fmt: skip
    path = "/api/v1/ai/triage/undo-bulk"
    preview = ok(await cv.post(path, headers=w["admin"], json=window))
    assert preview["confirmed"] is False and len(preview["found"]) == 1
    assert (await get(cv, w, ticket))["priority"] == "low"  # a preview changes nothing
    done = ok(await cv.post(path, headers=w["admin"], json={**window, "confirm": True}))
    # A person changed the priority since: skipped, with the reason; nothing overwritten.
    assert done["undone"] == [] and len(done["skipped"]) == 1
    assert (await get(cv, w, ticket))["priority"] == "low"
    assert (await cv.post(path, headers=w["lee"], json=window)).status_code == 403
    too_long = {"since": (datetime.now(UTC) - timedelta(days=9)).isoformat(),
                "until": datetime.now(UTC).isoformat()}  # fmt: skip
    assert error(await cv.post(path, headers=w["admin"], json=too_long), 422)


async def test_bulk_undo_undoes(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    card = await triage(cv, w, ticket)
    prio = next(x for x in card["proposals"] if x["kind"] == "priority")
    ok(await cv.post(f"/api/v1/ai/actions/{prio['id']}/approve", headers=w["admin"], json={}))
    assert (await get(cv, w, ticket))["priority"] == "high"
    window = {"since": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
              "until": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
              "kinds": ["priority"], "confirm": True}  # fmt: skip
    done = ok(await cv.post("/api/v1/ai/triage/undo-bulk", headers=w["admin"], json=window))
    assert len(done["undone"]) == 1 and done["skipped"] == []
    assert (await get(cv, w, ticket))["priority"] == "medium"
    again = ok(await cv.post("/api/v1/ai/triage/undo-bulk", headers=w["admin"], json=window))
    assert again["found"] == []  # undone once only


# C20: SLA risk, without AI.


async def test_sla_risk_pass(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)  # no Cevanos at all
    ticket = await new_ticket(cv, w)
    await sql(sm, w["ws"], "UPDATE hd_ticket SET sla_due_at = now() + interval '20 minutes' "
                           "WHERE id = :t", t=UUID(ticket))  # fmt: skip
    assert await sla_risk.score_workspace(sm, w["ws"]) >= 1  # the fixture ticket too
    t = await get(cv, w, ticket)
    assert t["sla_risk"] == "high"  # no history: 4 hours estimated, 20 minutes left
    assert "no history yet" in t["sla_risk_factors"]["factors"]
    found = ok(await cv.get(T, headers=w["admin"], params={"sla_risk": "high"}))["tickets"]
    assert [x["id"] for x in found] == [ticket]
    ok(await cv.patch(f"{T}/{ticket}", headers=w["admin"], json={"status": "resolved"}))
    await sla_risk.score_workspace(sm, w["ws"])
    assert (await get(cv, w, ticket))["sla_risk"] is None


# Rules: the Phase 2 conditions and notify_supervisors (once a day).


async def test_rule_notifies_supervisors_once(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, rules_in_suggest=True)
    world.answers["triage_ticket"]["data"]["complexity"] = p("complex", 0.9)
    ok(await cv.post("/api/v1/rules", headers=w["admin"], json={
        "name": "Hard ones", "event": "ai_triaged",
        "conditions": [{"kind": "ai_complexity_in", "values": ["complex"]}],
        "actions": [{"kind": "notify_supervisors", "note": "complex case"}]}), 201)  # fmt: skip
    bad = {"name": "Too soon", "event": "created", "conditions": [{"kind": "ai_spam"}],
           "actions": [{"kind": "notify_supervisors"}]}  # fmt: skip
    assert (await cv.post("/api/v1/rules", headers=w["admin"], json=bad)).status_code == 422
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    told = await notifications(sm, w, ticket)
    assert len(told) == 1 and "complex case" in told[0]["text"]
    await reply(sm, w, ticket, "Hello?")
    await run(sm, world, datetime.now(UTC) + LATER)
    assert len(await notifications(sm, w, ticket)) == 1  # at most once a day


async def test_a_rule_marks_escalated_once_and_keeps_a_persons_clear(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, rules_in_suggest=True)
    ok(await cv.post("/api/v1/rules", headers=w["admin"], json={
        "name": "Refunds are sensitive", "event": "ai_triaged",
        "conditions": [{"kind": "ai_intent_in", "intents": ["refund_request"]}],
        "actions": [{"kind": "mark_escalated", "reason": "chargeback"}]}), 201)  # fmt: skip
    bad = {"name": "Bad", "event": "ai_triaged", "conditions": [],
           "actions": [{"kind": "mark_escalated", "reason": "vibes"}]}  # fmt: skip
    assert (await cv.post("/api/v1/rules", headers=w["admin"], json=bad)).status_code == 422
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert t["escalation_reasons"] == ["chargeback"]
    assert any(x.startswith("Escalated by a rule") for x in await lines(sm, w, ticket))
    assert len(await notifications(sm, w, ticket)) == 1
    await reply(sm, w, ticket, "Hello?")
    await run(sm, world, datetime.now(UTC) + LATER)
    assert len(await notifications(sm, w, ticket)) == 1  # the same reason: nobody told again
    # A person clears it: the rule matching again does not raise it.
    assert (await cv.post(f"{T}/{ticket}/escalation/clear", headers=w["admin"])).status_code == 204
    await reply(sm, w, ticket, "Still nothing")
    await run(sm, world, datetime.now(UTC) + 2 * LATER)
    assert (await get(cv, w, ticket))["escalated_at"] is None


async def test_rules_see_this_runs_escalation_and_spam(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, rules_in_suggest=True)
    for name, condition, tag in (
        ("Legal", {"kind": "ai_escalation", "reasons": ["legal"]}, "legal-case"),
        ("Spam", {"kind": "ai_spam"}, "check-spam"),
    ):
        ok(await cv.post("/api/v1/rules", headers=w["admin"], json={
            "name": name, "event": "ai_triaged", "conditions": [condition],
            "actions": [{"kind": "add_tag", "tag": tag}]}), 201)  # fmt: skip
    data = world.answers["triage_ticket"]["data"]
    data["escalation"] = {"value": True, "reasons": ["legal"], "confidence": 0.9}
    data["spam"] = {"value": True, "kind": "phishing", "confidence": 0.9}
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    t = await get(cv, w, ticket)
    assert {"legal-case", "check-spam"} <= set(t["tags"])  # the first run, not the next
    assert t["spam_state"] == "suspected" and t["status"] == "open"


async def test_the_reply_draft_asks_for_what_is_missing(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world, debounce_seconds=0)  # triage before the draft is due
    ok(await cv.put("/api/v1/ai/guardrails", headers=w["admin"],
                    json={"never_first_contact": False}))  # fmt: skip
    intents = ok(await cv.get(I, headers=w["admin"]))["items"]
    refund = next(i for i in intents if i["key"] == "refund_request")
    ok(await cv.patch(f"{I}/{refund['id']}", headers=w["admin"],
                      json={"required_info": ["invoice_number"]}))  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    await reply(sm, w, ticket, "Any news on the refund?")
    await run(sm, world, datetime.now(UTC) + timedelta(seconds=5))  # the reply's triage
    cevanos = make_cevanos(Settings(), connect=world.connect)
    await ai_jobs.run_due(sm, cevanos, ai_drafts.HANDLERS,
                          now=datetime.now(UTC) + 2 * LATER)  # fmt: skip
    drafts = [b for a, b in world.sent if a == "draft_ahead"]
    assert drafts and drafts[-1]["ask_for"] == ["invoice_number"]


async def test_incidents_by_ai_intent(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)  # no AI needed: the intent is already on the tickets
    made = [await new_ticket(cv, w, f"Hello, question number {i}") for i in range(12)]
    await sql(sm, w["ws"], "UPDATE hd_ticket SET ai_intent = 'login_problem', topic = NULL, "
                           "tags = '{}' WHERE id = ANY(:ids)",
              ids=[UUID(x) for x in made])  # fmt: skip
    assert await incidents.detect_workspace(sm, w["ws"]) == 1
    found = await sql(sm, w["ws"], "SELECT kind, value FROM hd_incident")
    assert [(f["kind"], f["value"]) for f in found] == [("intent", "login_problem")]
    assert await incidents.detect_workspace(sm, w["ws"]) == 0  # never twice


# C23: automatic translation, off by default.


async def test_auto_translate_is_queued_only_when_on(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"]["data"]["language"] = p("de", 0.97)
    first = await new_ticket(cv, w, "Ich wurde doppelt belastet für Bestellung 1042.")
    await run(sm, world)
    queued = await sql(sm, w["ws"], "SELECT 1 FROM hd_ai_job WHERE kind = 'translate_triaged'")
    assert queued == []
    ok(await cv.put(S, headers=w["admin"], json={"auto_translate": True}))
    second = await new_ticket(cv, w, "Ich wurde doppelt belastet für Bestellung 1043.")
    await run(sm, world)
    queued = await sql(sm, w["ws"], "SELECT target_id FROM hd_ai_job "
                                    "WHERE kind = 'translate_triaged'")  # fmt: skip
    assert [str(q["target_id"]) for q in queued] == [await customer_message(sm, w, second)]
    cevanos = make_cevanos(Settings(), connect=world.connect)
    await ai_jobs.run_due(sm, cevanos, ai_cross_language.HANDLERS,
                          now=datetime.now(UTC) + timedelta(seconds=5))  # fmt: skip
    stored = await sql(sm, w["ws"], "SELECT language FROM hd_message_translation "
                                    "WHERE message_id = :m",
                       m=UUID(await customer_message(sm, w, second)))  # fmt: skip
    assert [s["language"] for s in stored] == ["en"]
    assert first != second


# Isolation and roles.


async def test_other_workspaces_and_roles_are_refused(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    other = await desk(cv, sm, world)
    ticket = await new_ticket(cv, w)
    message = await customer_message(sm, w, ticket)
    for method, path, body in (
        ("POST", f"{T}/{ticket}/escalation/clear", None),
        ("POST", f"{T}/{ticket}/spam", None),
        ("DELETE", f"{T}/{ticket}/spam", None),
        ("POST", f"/api/v1/messages/{message}/redact", {"kind": "password"}),
    ):
        found = await cv.request(method, path, headers=other["admin"], json=body)
        assert found.status_code == 404, (path, found.text)
    # Settings keep the Phase 2 keys; agents can't change them.
    found = ok(await cv.get(S, headers=w["admin"]))["settings"]
    assert found["auto_translate"] is False and found["retriage_on_reopen"] is True
    assert (await cv.put(S, headers=w["asha"], json={"auto_translate": True})).status_code == 403


# Concurrency and a lost connection.


async def test_two_people_marking_spam_at_once(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    ticket = await new_ticket(cv, w)
    path = f"{T}/{ticket}/spam"
    found = await asyncio.gather(cv.post(path, headers=w["admin"]),
                                 cv.post(path, headers=w["asha"]))  # fmt: skip
    assert sorted(r.status_code for r in found) == [204, 409]
    rows = await sql(sm, w["ws"], "SELECT spam_previous FROM hd_ticket WHERE id = :t",
                     t=UUID(ticket))  # fmt: skip
    assert rows[0]["spam_previous"]["status"] == "open"  # not the resolved state of the first
    assert (await cv.delete(path, headers=w["admin"])).status_code == 204
    assert (await get(cv, w, ticket))["status"] == "open"


async def test_people_keep_their_controls_when_cevanos_is_gone(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await ready(cv, sm, world)
    world.answers["triage_ticket"]["data"]["escalation"] = {
        "value": True, "reasons": ["legal"], "confidence": 0.9}  # fmt: skip
    ticket = await new_ticket(cv, w)
    await run(sm, world)
    assert (await cv.delete(C, headers=w["admin"])).status_code in (200, 204)  # disconnect
    calls = len(world.sent)
    await reply(sm, w, ticket, "Still waiting")
    await run(sm, world, datetime.now(UTC) + LATER)
    assert len(world.sent) == calls  # no AI call without a connection
    assert (await cv.post(f"{T}/{ticket}/escalation/clear", headers=w["admin"])).status_code == 204
    assert (await cv.post(f"{T}/{ticket}/spam", headers=w["admin"])).status_code == 204
    assert ok(await cv.get("/api/v1/ai/triage/accuracy", headers=w["admin"]))["fields"] is not None
    # AI Triage can't be turned on again without it.
    ok(await cv.put(S, headers=w["admin"], json={"mode": "off"}))
    assert error(await cv.put(S, headers=w["admin"], json={"mode": "suggest"}), 409)
