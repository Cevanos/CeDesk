"""A customer answering an email the old help desk sent before the switch: the answer has
no '[T-1001]' label and no reply headers CeDesk knows, so it is matched to the customer's
imported ticket by its subject (step 4 of `email_in`), for every import source."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain.imports import LABELS
from cedesk.helpdesk.domain.reports import IMPORT_SOURCES
from cedesk.helpdesk.service.email_in import Outcome, receive
from tests.db.helpers import Sm, ok
from tests.db.test_email_in import desk, email, ticket
from tests.db.test_import_gorgias_custom import a_custom_import
from tests.db.test_import_gorgias_export import (
    ON,
    _index_in_tmp,  # noqa: F401 (an autouse fixture)
    make_client,
    workspace,
)
from tests.db.test_imports import sql

pytestmark = pytest.mark.db

PRIYA = "Priya Sharma <priya@example.com>"


async def imported(sm: Sm, w: dict[str, Any], source: str, subject: str,
                   sender: str = PRIYA) -> UUID:  # fmt: skip
    """A ticket as an importer leaves it: source and source id set, and its messages carry
    no email headers (the old help desk's Message-IDs were never known)."""
    got = await receive(sm, email(to=w["support"], sender=sender, subject=subject))
    assert got.ticket_id is not None
    async with workspace_session(sm, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ticket SET source = :src, source_id = :sid WHERE id = :t"),
                        {"src": source, "sid": uuid4().hex, "t": got.ticket_id})  # fmt: skip
        await s.execute(text("UPDATE hd_message SET email = NULL WHERE ticket_id = :t"),
                        {"t": got.ticket_id})  # fmt: skip
    return got.ticket_id


def answer(w: dict[str, Any], subject: str, *, sender: str = PRIYA,
           in_reply_to: str | None = "<a1b2_old@helpdesk.example>",
           message_id: str | None = None) -> bytes:  # fmt: skip
    return email(to=w["support"], sender=sender, subject=subject, body="Any news?",
                 in_reply_to=in_reply_to, message_id=message_id)  # fmt: skip


def lines(t: dict[str, Any]) -> list[str]:
    return [m["body"] for m in t["messages"] if m["kind"] == "system"]


@pytest.mark.parametrize("source", IMPORT_SOURCES)
async def test_an_answer_to_the_old_help_desk_finds_the_imported_ticket(
    client: AsyncClient, app_sessionmaker: Sm, source: str
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, source, "Where is my order")
    got = await receive(app_sessionmaker, answer(w, "[Acme] Re: Where is my order [#4821]"))
    assert (got.outcome, got.ticket_id) == (Outcome.added, old)
    t = await ticket(client, w["h"], old)
    assert [m["body"] for m in t["messages"] if m["kind"] == "customer"][-1] == "Any news?"
    linked = [x for x in lines(t) if x.startswith("Reply to an email sent from")]
    assert linked == [f"Reply to an email sent from {LABELS[source]} before the switch: "
                      "linked by the sender and the subject."]  # fmt: skip


async def test_a_re_subject_alone_is_enough(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zendesk", "Refund for order 1042")
    got = await receive(app_sessionmaker, answer(w, "RE: Refund for order 1042", in_reply_to=None))
    assert got.ticket_id == old


async def test_then_the_conversation_threads_by_its_headers(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "freshdesk", "Where is my order")
    await receive(app_sessionmaker, answer(w, "Re: Where is my order", message_id="<n1@gmail.com>"))
    sent = ok(await client.post(f"/api/v1/tickets/{old}/messages", headers=w["agent"],
                                json={"kind": "reply", "body": "Shipped today."}), 201)  # fmt: skip
    assert sent["email"]["in_reply_to"] == "<n1@gmail.com>"  # our reply answers theirs
    again = await receive(app_sessionmaker, answer(
        w, f"Re: {sent['email']['subject']}", in_reply_to=sent["email"]["message_id"]))  # fmt: skip
    assert again.ticket_id == old
    linked = [x for x in lines(await ticket(client, w["h"], old))
              if x.startswith("Reply to an email sent from")]  # fmt: skip
    assert len(linked) == 1  # only the first answer needed the subject


async def test_a_new_email_with_the_same_subject_is_a_new_ticket(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zendesk", "Where is my order")
    got = await receive(app_sessionmaker, answer(w, "Where is my order", in_reply_to=None))
    assert got.outcome is Outcome.created and got.ticket_id != old


async def test_someone_else_with_the_same_subject_gets_a_new_ticket(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zendesk", "Where is my order")
    got = await receive(app_sessionmaker, answer(w, "Re: Where is my order",
                                                 sender="Eve <eve@evil.example>"))  # fmt: skip
    assert got.outcome is Outcome.created and got.ticket_id != old


async def test_a_ticket_made_in_cedesk_is_never_matched_by_subject(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    native = await receive(app_sessionmaker, email(to=w["support"], subject="Where is my order"))
    got = await receive(app_sessionmaker, answer(w, "Re: Where is my order"))
    assert got.outcome is Outcome.created and got.ticket_id != native.ticket_id


async def test_another_subject_is_a_new_ticket(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "helpscout", "Where is my order")
    got = await receive(app_sessionmaker, answer(w, "Re: Change my address"))
    assert got.outcome is Outcome.created and got.ticket_id != old


async def test_two_imported_tickets_with_one_subject_take_the_latest(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    first = await imported(app_sessionmaker, w, "zendesk", "Question")
    second = await imported(app_sessionmaker, w, "zendesk", "Question")
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ticket SET updated_at = now() - interval '30 days' "
                             "WHERE id = :t"), {"t": second})  # fmt: skip
    got = await receive(app_sessionmaker, answer(w, "Re: Question"))
    assert got.ticket_id == first


async def test_the_old_ticket_number_picks_between_equal_subjects(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    older = await imported(app_sessionmaker, w, "zendesk", "Question")
    await imported(app_sessionmaker, w, "zendesk", "Question")
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ticket SET source_id = '2222', "
                             "updated_at = now() - interval '30 days' WHERE id = :t"),
                        {"t": older})  # fmt: skip
    got = await receive(app_sessionmaker, answer(w, "[Acme #2222] Re: Question"))
    assert got.ticket_id == older


async def test_a_merged_imported_ticket_passes_the_answer_on(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "gorgias", "Where is my order")
    target = await receive(app_sessionmaker, email(to=w["support"], subject="Other"))
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(text("UPDATE hd_ticket SET merged_into_id = :n WHERE id = :o"),
                        {"n": target.ticket_id, "o": old})  # fmt: skip
    got = await receive(app_sessionmaker, answer(w, "Re: Where is my order"))
    assert got.ticket_id == target.ticket_id


async def test_the_same_email_twice_is_saved_and_noted_once(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    old = await imported(app_sessionmaker, w, "zoho", "Where is my order")
    raw = answer(w, "Re: Where is my order", message_id="<twice@gmail.com>")
    assert (await receive(app_sessionmaker, raw)).ticket_id == old
    assert (await receive(app_sessionmaker, raw)).outcome is Outcome.duplicate
    linked = [x for x in lines(await ticket(client, w["h"], old))
              if x.startswith("Reply to an email sent from")]  # fmt: skip
    assert len(linked) == 1


# End to end: a real import, then the customer's answer to the old thread.


@pytest.fixture
async def gx(app_sessionmaker: Sm) -> AsyncIterator[AsyncClient]:
    async with make_client(app_sessionmaker, ON) as c:
        yield c


async def test_after_a_real_import_the_old_thread_continues_on_its_ticket(
    gx: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w = await workspace(gx, sm)
    await a_custom_import(gx, sm, w)  # Gorgias ticket 100 "Where is my order", Ann Lee
    support = f"support@{uuid4().hex[:8]}.test"
    ok(await gx.post("/api/v1/email-addresses", headers=w["admin"],
                     json={"address": support, "name": "Acme"}), 201)  # fmt: skip
    [row] = await sql(sm, w["ws"], "SELECT id FROM hd_ticket "
                      "WHERE source = 'gorgias' AND source_id = '100'")  # fmt: skip
    got = await receive(sm, email(to=support, sender="Ann Lee <ann@example.com>",
                                  subject="Re: Where is my order", body="Any update?",
                                  in_reply_to="<ABC123_5f2e@acme.gorgias.com>"))  # fmt: skip
    assert got.ticket_id == row["id"]
    [n] = await sql(sm, w["ws"], "SELECT count(*) AS n FROM hd_ticket t JOIN hd_contact c "
                    "ON c.id = t.contact_id WHERE c.email = 'ann@example.com'")  # fmt: skip
    assert n["n"] == 1  # no second ticket for her
