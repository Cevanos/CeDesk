"""{{ticket.link}} through the real API and worker with RLS on: an agent's reply and a
timer rule's reminder email carry the customer's portal page for that ticket."""

from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.portal import ticket_link
from cedesk.settings import get_settings
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import desk, sql
from tests.db.test_automation_rules import new_ticket
from tests.db.test_time_passed_rules import OPEN, answer, ours, reminder, tick

pytestmark = pytest.mark.db


def expected(w: dict[str, Any], ticket_id: str) -> str:
    settings = get_settings()
    return ticket_link(settings.portal_url or settings.app_url, w["slug"], ticket_id)


async def test_a_reply_carries_the_portal_link(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    t = (await new_ticket(client, w))["id"]
    await answer(client, w, t, "Reply here: {{ticket.link}}")
    assert await ours(client, w, t) == [f"Reply here: {expected(w, t)}"]


async def test_a_timer_reminder_email_carries_the_link(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await desk(client, sm)
    address = {"address": f"support@{w['slug']}.test", "name": "Support"}
    ok(await client.post("/api/v1/email-addresses", headers=w["h"], json=address), 201)
    body = "Any news, {{customer.first_name}}? Answer here: {{ticket.link}}"
    await reminder(client, w, conditions=OPEN, actions=[{"kind": "send_email", "body": body}])
    t = (await new_ticket(client, w, channel="email"))["id"]
    await answer(client, w, t)
    assert await tick(sm, w, 4) == 1
    link = expected(w, t)
    assert (await ours(client, w, t))[-1].endswith(f"Answer here: {link}")
    [[text]] = await sql(sm, w["ws"], "SELECT body_text FROM hd_email_out WHERE ticket_id = :t "
                         "ORDER BY created_at DESC LIMIT 1", t=t)  # fmt: skip
    assert link in text
