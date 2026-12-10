"""Duplicates and merge across languages (AI-native plan PR 16, Feature 13), against the
fake Cevanos, with RLS on."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.cevanos_client import make_cevanos
from cedesk.helpdesk.service import ai_cross_language, ai_jobs, customer_replies
from cedesk.settings import Settings
from tests.db.helpers import Sm, ok
from tests.db.test_ai import FakeAi, T, cv, desk, error, world  # noqa: F401 (fixtures)
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

SAME = {"data": {"same_problem": True, "confidence": 0.88, "languages": ["hi", "en"],
                 "reason": "both ask for a refund on the broken mixer"}}  # fmt: skip
HINDI = "मेरा मिक्सर टूट गया है, मुझे पैसे वापस चाहिए"


async def run(sm: Sm, fake: FakeAi) -> dict[str, int]:
    cevanos = make_cevanos(Settings(), connect=fake.connect)
    return await ai_jobs.run_due(sm, cevanos, ai_cross_language.HANDLERS, now=datetime.now(UTC))


async def pair(c: AsyncClient, w: dict[str, Any]) -> tuple[str, str]:
    """A Hindi and an English email from one customer about the same mixer, with no order
    number: the keywords can't match them (the same topic alone is 2)."""
    contact = {"email": "ravi@example.org", "name": "Ravi"}
    hi = ok(await c.post(T, headers=w["admin"], json={
        "subject": "मिक्सर टूट गया", "description": HINDI, "channel": "email",
        "contact": contact}), 201)  # fmt: skip
    en = ok(await c.post(T, headers=w["admin"], json={
        "subject": "Broken mixer refund", "description": "My mixer broke, I want my money back.",
        "channel": "email", "contact": contact}), 201)  # fmt: skip
    return hi["id"], en["id"]


def compares(fake: FakeAi) -> list[dict[str, Any]]:
    return [b for a, b in fake.sent if a == "compare_duplicates"]


async def test_a_hindi_and_an_english_ticket_are_suggested_once_checked(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    hi, en = await pair(cv, w)
    langs = await sql(sm, w["ws"], "SELECT language FROM hd_ticket WHERE id = ANY(:ids) "
                      "ORDER BY created_at", ids=[UUID(hi), UUID(en)])  # fmt: skip
    assert [r["language"] for r in langs] == ["hi", "en"]
    path = f"{T}/{en}/possible-duplicates"
    first = ok(await cv.get(path, headers=w["admin"]))
    assert first["suggestions"] == [] and first["ai_pending"] is True  # never a wait
    assert first["ai_state"] == "available"
    assert compares(world) == []  # queued, not called
    world.answers["compare_duplicates"] = SAME
    assert (await run(sm, world)).get("done") == 1
    found = ok(await cv.get(path, headers=w["admin"]))
    assert found["ai_pending"] is False
    [s] = found["suggestions"]
    assert s["id"] == hi and s["by_ai"] is True and s["confidence"] == 0.88
    assert s["score"] >= 3 and s["languages"] == ["hi", "en"]
    assert s["reasons"][0].startswith("same problem (AI, Hindi → English), 88%")
    # Sent: subject and customer text of each, as data; nothing else about the customer.
    [sent] = compares(world)
    assert set(sent) == {"a", "b"} and set(sent["a"]) == {"subject", "text", "language"}
    wire = json.dumps(sent, ensure_ascii=False)
    assert HINDI in wire and "ravi@example.org" not in wire and "Ravi" not in wire
    # Opening it again, from either side, spends nothing.
    ok(await cv.get(path, headers=w["admin"]))
    other = ok(await cv.get(f"{T}/{hi}/possible-duplicates", headers=w["admin"]))
    assert [x["id"] for x in other["suggestions"]] == [en]
    assert await run(sm, world) == {} and len(compares(world)) == 1
    # What was sent isn't kept once answered; the hash is.
    rows = await sql(sm, w["ws"], "SELECT body, input_hash FROM hd_ai_duplicate_check")
    assert [dict(r["body"]) for r in rows] == [{}] and len(rows[0]["input_hash"]) == 64
    # A new customer message: one new check.
    await customer_replies.customer_reply(sm, w["ws"], UUID(hi), "अभी तक कोई जवाब नहीं")
    assert ok(await cv.get(path, headers=w["admin"]))["ai_pending"] is True
    await run(sm, world)
    assert len(compares(world)) == 2
    # "Not a duplicate" hides the AI suggestion too, and nothing is asked for that pair again.
    assert (await cv.post(f"{path}/{hi}/dismiss", headers=w["admin"])).status_code == 204
    await customer_replies.customer_reply(sm, w["ws"], UUID(hi), "Hello?")
    assert ok(await cv.get(path, headers=w["admin"]))["suggestions"] == []
    await run(sm, world)
    assert len(compares(world)) == 2


async def test_one_language_never_calls_the_ai_and_a_no_changes_nothing(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    contact = {"email": "ann@example.org", "name": "Ann"}
    a = ok(await cv.post(T, headers=w["admin"], json={"subject": "Mixer broken",
           "description": "It broke", "contact": contact}), 201)  # fmt: skip
    ok(await cv.post(T, headers=w["admin"], json={"subject": "Login fails",
       "description": "I cannot log in", "contact": contact, "channel": "chat"}), 201)  # fmt: skip
    assert ok(await cv.get(f"{T}/{a['id']}/possible-duplicates", headers=w["admin"]))[
        "ai_pending"] is False  # fmt: skip
    await run(sm, world)
    assert compares(world) == []
    _, en = await pair(cv, w)
    world.answers["compare_duplicates"] = {"data": {"same_problem": False, "confidence": 0.9}}
    ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))
    await run(sm, world)
    assert ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))[
        "suggestions"] == []  # fmt: skip


async def test_merge_translates_customer_messages_and_unmerge_takes_them_away(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    hi, en = await pair(cv, w)
    ok(await cv.post(f"{T}/{hi}/messages", headers=w["admin"],
                     json={"kind": "reply", "body": "देख रहे हैं"}), 201)  # fmt: skip
    await customer_replies.customer_reply(sm, w["ws"], UUID(hi), "जल्दी करें")
    world.answers["translate"] = {"data": {"text": "My mixer is broken", "from": "hi"}}
    merged = ok(await cv.post(f"{T}/{hi}/merge", headers=w["admin"], json={"into": en}))
    # Rule 8: the newest customer message is Hindi (the copies sort in by time).
    assert merged["language"] == "hi"
    bodies = [m["body"] for m in merged["messages"]]
    assert "Customer wrote in Hindi and English; replies in Hindi (newest)" in bodies
    assert world.sent == [] or all(a != "translate" for a, _ in world.sent)  # no AI in a merge
    # The translation job (and the check the customer's reply queued) ran.
    assert (await run(sm, world)).get("done") == 2
    page = ok(await cv.get(f"{T}/{en}/messages", headers=w["admin"]))["messages"]
    hindi = [m for m in page if m["kind"] == "customer" and m["body"] in (HINDI, "जल्दी करें")]
    assert len(hindi) == 2
    for m in hindi:  # originals unchanged, translation beside them
        assert m["translation"] == {"language": "en", "text": "My mixer is broken", "from": "hi"}
    agent = [m for m in page if m["body"] == "देख रहे हैं"]
    assert agent and agent[0]["translation"] is None  # agent replies only on request
    translated = [b for a, b in world.sent if a == "translate"]
    assert len(translated) == 2 and {t["to"] for t in translated} == {"en"}
    # One message on request, stored; asking again needs no call.
    world.answers["translate"] = {"data": {"text": "Looking into it", "from": "hi"}}
    one = ok(await cv.post(f"/api/v1/messages/{agent[0]['id']}/translate", headers=w["admin"],
                           json={}))  # fmt: skip
    assert one == {"language": "en", "text": "Looking into it", "from": "hi", "stored": True}
    ok(await cv.post(f"/api/v1/messages/{agent[0]['id']}/translate", headers=w["admin"], json={}))
    assert len([a for a, _ in world.sent if a == "translate"]) == 3
    # The agent sets the reply language by hand.
    changed = ok(await cv.patch(f"{T}/{en}", headers=w["admin"], json={"language": "en"}))
    assert changed["language"] == "en"
    assert (
        await cv.patch(f"{T}/{en}", headers=w["admin"], json={"language": "x"})
    ).status_code == 422
    # Unmerge: the copies go, and their translations with them.
    ok(await cv.post(f"{T}/{hi}/unmerge", headers=w["admin"]))
    left = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_message_translation")
    assert left[0]["n"] == 0


async def test_without_cevanos_it_is_locked_and_keywords_work(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world, connect=False)
    hi, en = await pair(cv, w)
    found = ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))
    assert found["ai_state"] == "locked" and found["ai_pending"] is False
    for path, body in ((f"{T}/{en}/possible-duplicates/ai-check", None),
                       (f"/api/v1/messages/{found and (await first_message(cv, w, hi))}/translate",
                        {"to": "en"})):  # fmt: skip
        assert error(await cv.post(path, headers=w["admin"], json=body), 409)["code"] == (
            "cevanos_not_connected"
        )
    jobs = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_ai_job")
    checks = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_ai_duplicate_check")
    assert jobs[0]["n"] == 0 and checks[0]["n"] == 0 and world.sent == []
    # Merge works as before, with no translation job.
    merged = ok(await cv.post(f"{T}/{hi}/merge", headers=w["admin"], json={"into": en}))
    assert merged["status"] == "open"
    assert (await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_ai_job"))[0]["n"] == 0


async def first_message(c: AsyncClient, w: dict[str, Any], ticket_id: str) -> str:
    page = ok(await c.get(f"{T}/{ticket_id}/messages", headers=w["admin"]))["messages"]
    return str(next(m["id"] for m in page if m["kind"] == "customer"))


async def test_cevanos_failing_keeps_keyword_suggestions_and_rights(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    _, en = await pair(cv, w)
    world.answers["compare_duplicates"] = {"data": {"same_problem": "maybe"}}  # unusable
    ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))
    assert (await run(sm, world)).get("failed") == 1
    found = ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))
    assert found["suggestions"] == [] and found["ai_pending"] is False  # asked once only
    # Ask again now: `reply` only, and it queues the stored pair again.
    assert (await cv.post(f"{T}/{en}/possible-duplicates/ai-check",
                          headers=w["lee"])).status_code == 403  # fmt: skip
    again = ok(await cv.post(f"{T}/{en}/possible-duplicates/ai-check", headers=w["admin"]), 202)
    assert again["ai_pending"] is True
    world.answers["compare_duplicates"] = SAME
    await run(sm, world)
    [s] = ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))["suggestions"]
    assert s["by_ai"] is True
    # The team's language: Admins (manage_ai) only.
    assert ok(await cv.get("/api/v1/ai/team-language", headers=w["asha"])) == {"language": "en"}
    assert (await cv.put("/api/v1/ai/team-language", headers=w["asha"],
                         json={"language": "hi"})).status_code == 403  # fmt: skip
    assert ok(await cv.put("/api/v1/ai/team-language", headers=w["admin"],
                           json={"language": "hi"})) == {"language": "hi"}  # fmt: skip


async def test_erasing_the_customer_removes_translations_and_checks(
    cv: AsyncClient,  # noqa: F811
    app_sessionmaker: Sm,
    world: FakeAi,  # noqa: F811
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    hi, en = await pair(cv, w)
    world.answers["compare_duplicates"] = SAME
    ok(await cv.get(f"{T}/{en}/possible-duplicates", headers=w["admin"]))
    await run(sm, world)
    world.answers["translate"] = {"data": {"text": "My mixer is broken", "from": "hi"}}
    ok(await cv.post(f"/api/v1/messages/{await first_message(cv, w, hi)}/translate",
                     headers=w["admin"], json={"to": "en"}))  # fmt: skip
    contact = (await sql(sm, w["ws"], "SELECT contact_id FROM hd_ticket WHERE id = :t",
                         t=UUID(hi)))[0]["contact_id"]  # fmt: skip
    done = ok(await cv.post("/api/v1/privacy/erase", headers=w["admin"], json={
        "contact_id": str(contact), "confirm_email": "ravi@example.org"}), 201)  # fmt: skip
    assert done["counts"]["translations"] == 1 and done["counts"]["duplicate_checks"] == 1
    left = await sql(sm, w["ws"], "SELECT (SELECT count(*) FROM hd_message_translation) "
                     "+ (SELECT count(*) FROM hd_ai_duplicate_check) AS n")  # fmt: skip
    assert left[0]["n"] == 0
