"""Scheduled replies stay private until due, obey their hold rules and rights, and a
bad row cannot stop the worker from handling the rest of its queue."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.service import archive, customer_replies
from cedesk.helpdesk.service import scheduled_replies as service
from cedesk.helpdesk.service.email import send_due
from cedesk.mail import OutgoingEmail
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, as_, bell, desk, soon, sql, ticket
from tests.db.test_archive import resolved_ago

pytestmark = pytest.mark.db


class FakeMailer:
    def __init__(self, domain: str) -> None:
        self.domain = domain
        self.sent: list[OutgoingEmail] = []

    async def send(self, email: OutgoingEmail) -> None:
        if email.from_address.endswith("@" + self.domain):
            self.sent.append(email)


def path(ticket_id: str, scheduled_id: str | None = None) -> str:
    base = f"{T}/{ticket_id}/messages/scheduled"
    return f"{base}/{scheduled_id}" if scheduled_id else base


async def schedule(
    client: AsyncClient,
    headers: dict[str, str],
    ticket_id: str,
    *,
    body: str = "I will follow up, {{customer.first_name}}.",
    send_at: str | None = None,
    hold_if_replied: bool = False,
    attachment_ids: list[str] | None = None,
) -> Any:
    return await client.post(
        path(ticket_id),
        headers=headers,
        json={
            "body": body,
            "send_at": send_at or soon(hours=1),
            "hold_if_replied": hold_if_replied,
            "attachment_ids": attachment_ids or [],
        },
    )


async def status(sm: Sm, ws: UUID, scheduled_id: str) -> tuple[str, str | None]:
    [row] = await sql(
        sm,
        ws,
        "SELECT status, reason FROM hd_scheduled_reply WHERE id = :id",
        id=scheduled_id,
    )
    return row[0], row[1]


async def messages(sm: Sm, ws: UUID, ticket_id: str) -> list[Any]:
    return await sql(
        sm,
        ws,
        "SELECT id, body FROM hd_message WHERE ticket_id = :ticket AND kind = 'agent'",
        ticket=ticket_id,
    )


async def test_create_validation_list_edit_and_cancel(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Refund", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    upload = await client.post(
        f"{T}/{t}/attachments",
        params={"name": "receipt.txt"},
        content=b"receipt",
        headers={**neha, "Content-Type": "text/plain"},
    )
    file_id = ok(upload, 201)["id"]

    made = ok(await schedule(client, neha, t, attachment_ids=[file_id]), 201)
    assert made["status"] == "scheduled" and made["author_name"] == "Neha"
    assert await messages(app_sessionmaker, w["ws"], t) == []
    listed = ok(await client.get(path(t), headers=neha))["items"]
    assert [item["id"] for item in listed] == [made["id"]]

    [before] = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT armed_at FROM hd_scheduled_reply WHERE id = :id",
        id=made["id"],
    )
    changed = ok(await client.patch(path(t, made["id"]), headers=neha, json={"body": "Updated"}))
    [after] = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT armed_at FROM hd_scheduled_reply WHERE id = :id",
        id=made["id"],
    )
    assert changed["body"] == "Updated" and after[0] > before[0]

    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_scheduled_reply SET status = 'returned', reason = 'held' WHERE id = :id",
        id=made["id"],
    )
    returned = ok(
        await client.patch(path(t, made["id"]), headers=neha, json={"send_at": soon(hours=2)})
    )
    assert returned["status"] == "scheduled" and returned["reason"] is None
    assert (await client.delete(path(t, made["id"]), headers=neha)).status_code == 204
    assert await status(app_sessionmaker, w["ws"], made["id"]) == (
        "cancelled",
        "Cancelled by a member.",
    )


async def test_create_refuses_bad_input_attachments_and_limits(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Refund", "Billing", "Neha")
    other = await ticket(client, w, "Other", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    for sent in (
        {"body": "too soon", "send_at": soon(seconds=30)},
        {"body": "too late", "send_at": soon(days=31)},
        {"body": "{{customer.unknown}}", "send_at": soon(hours=1)},
        {"body": "", "send_at": soon(hours=1)},
        {"body": "x" * 50_001, "send_at": soon(hours=1)},
    ):
        assert (await client.post(path(t), headers=neha, json=sent)).status_code == 422

    uploaded = ok(
        await client.post(
            f"{T}/{t}/attachments",
            params={"name": "one.txt"},
            content=b"one",
            headers={**neha, "Content-Type": "text/plain"},
        ),
        201,
    )
    ok(await schedule(client, neha, t, attachment_ids=[uploaded["id"]]), 201)
    assert (
        await schedule(client, neha, t, body="again", attachment_ids=[uploaded["id"]])
    ).status_code == 409
    wrong_ticket = await schedule(
        client, neha, other, body="wrong ticket", attachment_ids=[uploaded["id"]]
    )
    assert wrong_ticket.status_code == 422 and "isn't on this ticket" in wrong_ticket.text

    await sql(app_sessionmaker, w["ws"], "DELETE FROM hd_scheduled_reply")
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_scheduled_reply (workspace_id, ticket_id, member_id, body, send_at) "
        "SELECT :workspace, :ticket, :member, 'limit', now() + interval '1 hour' "
        "FROM generate_series(1, 10)",
        workspace=w["ws"],
        ticket=t,
        member=w["ids"]["Neha"],
    )
    refused = await schedule(client, neha, t)
    assert refused.status_code == 422 and "at most 10" in refused.text

    await sql(app_sessionmaker, w["ws"], "DELETE FROM hd_scheduled_reply")
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_scheduled_reply (workspace_id, ticket_id, member_id, body, send_at) "
        "SELECT :workspace, :ticket, :member, 'limit', now() + interval '1 hour' "
        "FROM generate_series(1, 100)",
        workspace=w["ws"],
        ticket=t,
        member=w["ids"]["Neha"],
    )
    refused = await schedule(client, neha, other)
    assert refused.status_code == 422 and "at most 100" in refused.text


async def test_send_now_and_changed_status_conflict(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Refund", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    made = ok(await schedule(client, neha, t), 201)
    sent = ok(await client.post(path(t, made["id"]) + "/send-now", headers=neha), 202)
    assert sent["status"] == "sent" and len(await messages(app_sessionmaker, w["ws"], t)) == 1
    for method in ("patch", "delete", "post"):
        url = path(t, made["id"]) + ("/send-now" if method == "post" else "")
        response = await client.request(
            method.upper(),
            url,
            headers=neha,
            json={"body": "changed"} if method == "patch" else None,
        )
        assert response.status_code == 409


async def test_worker_sends_due_once_and_email_worker_delivers_it(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    domain = f"{w['slug']}.test"
    ok(
        await client.post(
            "/api/v1/email-addresses",
            headers=w["h"],
            json={"address": f"support@{domain}", "name": "Support"},
        ),
        201,
    )
    t = str(
        ok(
            await client.post(
                T,
                headers=w["h"],
                json={
                    "subject": "Email question",
                    "contact": {"email": "priya@example.org", "name": "Priya"},
                    "channel": "email",
                    "team_id": w["teams"]["Billing"],
                    "assignee_id": w["ids"]["Neha"],
                },
            ),
            201,
        )["id"]
    )
    neha = await as_(client, w, "Neha")
    due = datetime.now(UTC) + timedelta(minutes=2)
    made = ok(await schedule(client, neha, t, body="Due once", send_at=due.isoformat()), 201)
    assert await messages(app_sessionmaker, w["ws"], t) == []
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=1))
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=2))
    assert await status(app_sessionmaker, w["ws"], made["id"]) == ("sent", None)
    assert [row[1] for row in await messages(app_sessionmaker, w["ws"], t)] == ["Due once"]
    mailer = FakeMailer(domain)
    await send_due(app_sessionmaker, mailer)
    assert len(mailer.sent) == 1 and "Due once" in mailer.sent[0].text


async def test_customer_reply_hold_and_normal_send(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    held_ticket = await ticket(client, w, "Held", "Billing", "Neha")
    sent_ticket = await ticket(client, w, "Sent", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    due = datetime.now(UTC) + timedelta(minutes=2)
    held = ok(
        await schedule(client, neha, held_ticket, send_at=due.isoformat(), hold_if_replied=True),
        201,
    )
    sent = ok(
        await schedule(client, neha, sent_ticket, send_at=due.isoformat(), hold_if_replied=True),
        201,
    )
    await customer_replies.customer_reply(app_sessionmaker, w["ws"], UUID(held_ticket), "Any news?")
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=1))
    assert await status(app_sessionmaker, w["ws"], held["id"]) == (
        "returned",
        service.CUSTOMER_REPLIED,
    )
    assert (await status(app_sessionmaker, w["ws"], sent["id"]))[0] == "sent"
    assert await bell(client, w, "Neha", "customer_reply")


async def test_resolved_after_scheduling_holds_but_scheduled_while_resolved_sends(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    before = await ticket(client, w, "Before", "Billing", "Neha")
    already = await ticket(client, w, "Already", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    due = datetime.now(UTC) + timedelta(minutes=2)
    held = ok(await schedule(client, neha, before, send_at=due.isoformat()), 201)
    ok(await client.post(f"{T}/{before}/resolve", headers=neha))
    ok(await client.post(f"{T}/{already}/resolve", headers=neha))
    sent = ok(await schedule(client, neha, already, send_at=due.isoformat()), 201)
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=1))
    assert await status(app_sessionmaker, w["ws"], held["id"]) == (
        "returned",
        service.RESOLVED,
    )
    assert (await status(app_sessionmaker, w["ws"], sent["id"]))[0] == "sent"


async def test_merge_cancels_and_merged_ticket_refuses_schedule_or_edit(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    source = await ticket(client, w, "Duplicate", "Billing", "Neha")
    target = await ticket(client, w, "Keep", "Billing", "Neha")
    made = ok(await schedule(client, w["h"], source), 201)
    ok(await client.post(f"{T}/{source}/merge", headers=w["h"], json={"into": target}))
    assert await status(app_sessionmaker, w["ws"], made["id"]) == (
        "cancelled",
        service.MERGED,
    )
    assert (await schedule(client, w["h"], source)).status_code == 409
    assert (
        await client.patch(path(source, made["id"]), headers=w["h"], json={"body": "No"})
    ).status_code == 409


@pytest.mark.parametrize("change", [{"is_active": False}, {"role": "light_agent"}])
async def test_unavailable_author_fails_and_is_notified(
    client: AsyncClient, app_sessionmaker: Sm, change: dict[str, Any]
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Refund", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    due = datetime.now(UTC) + timedelta(minutes=2)
    made = ok(await schedule(client, neha, t, send_at=due.isoformat()), 201)
    ok(await client.patch(f"/api/v1/members/{w['ids']['Neha']}", headers=w["h"], json=change))
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=1))
    assert await status(app_sessionmaker, w["ws"], made["id"]) == (
        "failed",
        service.AUTHOR_UNAVAILABLE,
    )
    notes = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT kind FROM hd_notification WHERE member_id = :member AND ticket_id = :ticket",
        member=w["ids"]["Neha"],
        ticket=t,
    )
    assert "scheduled_reply" in [row[0] for row in notes]


async def test_poison_row_does_not_stop_or_repeat(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    bad_ticket = await ticket(client, w, "Bad", "Billing", "Neha")
    good_ticket = await ticket(client, w, "Good", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    due = datetime.now(UTC) + timedelta(minutes=2)
    bad = ok(await schedule(client, neha, bad_ticket, send_at=due.isoformat()), 201)
    good = ok(await schedule(client, neha, good_ticket, send_at=due.isoformat()), 201)
    original = service._process_locked
    calls = 0

    async def poison(s: Any, workspace_id: UUID, row: Any) -> Any:
        nonlocal calls
        if str(row["id"]) == bad["id"]:
            calls += 1
            raise RuntimeError("poison")
        return await original(s, workspace_id, row)

    monkeypatch.setattr(service, "_process_locked", poison)
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=1))
    await service.run_everywhere(app_sessionmaker, now=due + timedelta(minutes=2))
    assert calls == 1
    assert (await status(app_sessionmaker, w["ws"], bad["id"]))[0] == "failed"
    assert (await status(app_sessionmaker, w["ws"], good["id"]))[0] == "sent"


async def test_management_rights_and_workspace_isolation(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    them = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "Refund", "Billing", "Neha")
    neha, ravi = await as_(client, w, "Neha"), await as_(client, w, "Ravi")
    meena = await as_(client, w, "Meena")
    made = ok(await schedule(client, neha, t), 201)
    assert (await schedule(client, meena, t)).status_code == 403
    assert (
        await client.patch(path(t, made["id"]), headers=ravi, json={"body": "No"})
    ).status_code == 403
    ok(await client.patch(path(t, made["id"]), headers=w["h"], json={"body": "Admin"}))
    assert (await client.get(path(t), headers=them["h"])).status_code == 404
    assert (
        await client.patch(path(t, made["id"]), headers=them["h"], json={"body": "No"})
    ).status_code == 404
    assert (await client.delete(path(t, made["id"]), headers=w["h"])).status_code == 204


async def test_archive_privacy_and_retention(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    scheduled_ticket = await ticket(client, w, "Scheduled", "Billing", "Neha")
    returned_ticket = await ticket(client, w, "Returned", "Billing", "Neha")
    privacy_ticket = await ticket(client, w, "Private", "Billing", "Neha")
    scheduled = ok(await schedule(client, w["h"], scheduled_ticket), 201)
    returned = ok(await schedule(client, w["h"], returned_ticket), 201)
    private = ok(await schedule(client, w["h"], privacy_ticket, body="Personal words"), 201)
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_scheduled_reply SET status = 'returned' WHERE id = :id",
        id=returned["id"],
    )
    await resolved_ago(app_sessionmaker, w["ws"], scheduled_ticket, 200)
    await resolved_ago(app_sessionmaker, w["ws"], returned_ticket, 200)
    assert await archive.archive_workspace(app_sessionmaker, w["ws"], datetime.now(UTC)) == 1
    assert (await status(app_sessionmaker, w["ws"], scheduled["id"]))[0] == "scheduled"
    assert (
        await sql(
            app_sessionmaker,
            w["ws"],
            "SELECT id FROM hd_scheduled_reply WHERE id = :id",
            id=returned["id"],
        )
        == []
    )

    detail = ok(await client.get(f"{T}/{privacy_ticket}", headers=w["h"]))
    ok(
        await client.post(
            "/api/v1/privacy/erase",
            headers=w["h"],
            json={
                "contact_id": detail["contact"]["id"],
                "confirm_email": detail["contact"]["email"],
            },
        ),
        201,
    )
    assert (
        await sql(
            app_sessionmaker,
            w["ws"],
            "SELECT body FROM hd_scheduled_reply WHERE id = :id",
            id=private["id"],
        )
        == []
    )

    # Four explicit terminal/returned rows make the retention assertion independent of
    # whatever the archive and privacy steps removed above.
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_scheduled_reply (workspace_id, ticket_id, member_id, body, send_at, "
        "status, armed_at) SELECT :workspace, :ticket, :member, state.status, now(), state.status, "
        "now() - interval '31 days' "
        "FROM unnest(CAST(:statuses AS text[])) AS state(status)",
        workspace=w["ws"],
        ticket=scheduled_ticket,
        member=w["ids"]["Neha"],
        statuses=["sent", "cancelled", "failed", "returned"],
    )
    await service.prune_everywhere(app_sessionmaker)
    rows = await sql(
        app_sessionmaker,
        w["ws"],
        "SELECT status FROM hd_scheduled_reply WHERE armed_at < now() - interval '30 days'",
    )
    assert rows == []


async def due_reply(
    client: AsyncClient, headers: dict[str, str], ticket_id: str
) -> tuple[dict[str, Any], datetime]:
    """A scheduled reply and a `now` for the job at which it is due."""
    due = datetime.now(UTC) + timedelta(minutes=2)
    made = ok(await schedule(client, headers, ticket_id, send_at=due.isoformat()), 201)
    return made, due + timedelta(minutes=1)


async def test_send_now_and_the_job_send_exactly_once(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "RaceSend", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    made, later = await due_reply(client, neha, t)
    sent, _ = await asyncio.wait_for(
        asyncio.gather(
            client.post(f"{path(t, made['id'])}/send-now", headers=neha),
            service.run_everywhere(app_sessionmaker, now=later),
        ),
        timeout=60,
    )
    assert sent.status_code in (200, 202, 409)  # 409: the job got there first
    assert (await status(app_sessionmaker, w["ws"], made["id"]))[0] == "sent"
    assert len(await messages(app_sessionmaker, w["ws"], t)) == 1


async def test_cancel_and_the_job_never_both_win(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    t = await ticket(client, w, "RaceCancel", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    made, later = await due_reply(client, neha, t)
    cancelled, _ = await asyncio.wait_for(
        asyncio.gather(
            client.delete(path(t, made["id"]), headers=neha),
            service.run_everywhere(app_sessionmaker, now=later),
        ),
        timeout=60,
    )
    outcome = (
        cancelled.status_code,
        (await status(app_sessionmaker, w["ws"], made["id"]))[0],
        len(await messages(app_sessionmaker, w["ws"], t)),
    )
    # Either the cancel won (nothing was sent) or the job did (the cancel is refused).
    assert outcome in {(204, "cancelled", 0), (409, "sent", 1)}


async def test_merge_and_the_job_do_not_deadlock_and_stay_consistent(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    source = await ticket(client, w, "RaceMergeA", "Billing", "Neha")
    target = await ticket(client, w, "RaceMergeB", "Billing", "Neha")
    neha = await as_(client, w, "Neha")
    made, later = await due_reply(client, neha, source)
    merged, _ = await asyncio.wait_for(  # a lock-order deadlock would time out here
        asyncio.gather(
            client.post(f"{T}/{source}/merge", headers=w["h"], json={"into": target}),
            service.run_everywhere(app_sessionmaker, now=later),
        ),
        timeout=60,
    )
    assert merged.status_code == 200
    outcome = (
        (await status(app_sessionmaker, w["ws"], made["id"]))[0],
        len(await messages(app_sessionmaker, w["ws"], source)),
    )
    # The job sent it before the merge, or the merge cancelled it first: never both.
    assert outcome in {("sent", 1), ("cancelled", 0)}
