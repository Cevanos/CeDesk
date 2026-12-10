"""The resolved chats setting (migration 0127): Admin only, checked, audited. A chat from
a Cevanos connected with a key is never ended and gets no resolve message: only a help
desk built into Cevanos marks its widget chats `auto_end`."""

from typing import Any

from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from tests.db.helpers import Sm, ok
from tests.db.test_cevanos import FakeCevanos, T, cv, deliver, desk, hand_over, world

__all__ = ["cv", "world"]

S = "/api/v1/resolved-chats"


async def test_the_setting_is_admin_only_checked_and_saved(
    cv: AsyncClient, app_sessionmaker: Sm, world: FakeCevanos
) -> None:
    w = await desk(cv, app_sessionmaker, world)
    got = ok(await cv.get(S, headers=w["admin"]))
    assert (got["end_after_days"], got["message_on"], got["message"]) == (1, False, None)
    assert got["default_message"].endswith("within 24 hours.")
    assert (await cv.get(S, headers=w["asha"])).status_code == 403
    body = {"end_after_days": 1, "message_on": True}
    assert (await cv.put(S, headers=w["asha"], json=body)).status_code == 403
    for days in (29, -1):
        bad = {"end_after_days": days, "message_on": False}
        assert (await cv.put(S, headers=w["admin"], json=bad)).status_code == 422

    saved = ok(
        await cv.put(
            S,
            headers=w["admin"],
            json={"end_after_days": None, "message_on": True, "message": "  Thanks!  "},
        )
    )
    assert (saved["end_after_days"], saved["message_on"], saved["message"]) == (
        None,
        True,
        "Thanks!",
    )
    assert saved["updated_by_name"] is not None
    assert saved["default_message"].endswith("just reply here.")  # never ends
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        audited = await s.execute(
            text("SELECT count(*) FROM hd_audit WHERE target = 'Resolved chats'")
        )
    assert audited.scalar_one() == 1


async def test_a_key_connected_chat_gets_no_resolve_message_and_stays_open(
    cv: AsyncClient, app_sessionmaker: Sm, world: FakeCevanos
) -> None:
    sm = app_sessionmaker
    w = await desk(cv, sm, world)
    ok(await cv.put(S, headers=w["admin"], json={"end_after_days": 0, "message_on": True}))
    conversation = world.chat(("customer", "My order is broken"))
    t: dict[str, Any] = await hand_over(cv, w, conversation)
    ok(await cv.post(f"{T}/{t['id']}/accept", headers=w["asha"]))
    await deliver(cv, sm)
    ok(await cv.post(f"{T}/{t['id']}/resolve", headers=w["asha"]))
    await deliver(cv, sm)
    assert [a for a, _, _ in world.calls if a == "reply"] == []
    async with workspace_session(sm, w["ws"]) as s:
        chat = (
            await s.execute(
                text("SELECT auto_end, closed_at FROM hd_cevanos_chat WHERE ticket_id = :t"),
                {"t": t["id"]},
            )
        ).one()
    assert (chat.auto_end, chat.closed_at) == (False, None)
