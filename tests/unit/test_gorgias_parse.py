"""The pure Gorgias mapping (Gorgias plan G-3), as `gorgias.py` used it before the move: the
same results for the same records. `test_import_gorgias.py` covers it through the connector;
these pin the functions themselves, which the export importer shares."""

from datetime import UTC, datetime

from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.service.imports import gorgias
from cedesk.helpdesk.service.imports import gorgias_parse as parse
from tests.unit.test_import_gorgias import fixture


def test_the_connector_uses_the_shared_functions() -> None:
    c = gorgias.GorgiasConnector
    assert c._contact is parse.contact and c._reply is parse.reply
    assert c._fields is parse.fields and c._csat is parse.csat
    assert gorgias.slug is parse.slug and gorgias.placeholder is parse.placeholder
    assert gorgias.STATUS_MAP is parse.STATUS_MAP


def test_contact_takes_phone_and_other_emails_from_channels() -> None:
    ann = fixture("customers_1")["data"][0]
    got = parse.contact(ann)
    assert (got.external_id, got.email, got.name) == ("1", "ann@example.com", "Ann Lee")
    assert got.phone == "+14155550123" and got.other_emails == ["ann.lee@work.example"]
    nobody = parse.contact({"id": 9, "channels": [{"type": "email", "address": "x@y.z"}]})
    assert nobody.email == "x@y.z" and nobody.other_emails == []


def test_reply_only_from_a_set_response_text_action() -> None:
    assert parse.reply({"id": 1, "name": "No text", "actions": [{"name": "addTags"}]}) is None
    got = parse.reply(
        {
            "id": 2,
            "name": "Refund policy",
            "actions": [
                {
                    "name": "setResponseText",
                    "arguments": {"body_html": "<p>Refunds take 5 days.</p>"},
                }
            ],
        }
    )
    assert got is not None and (got.shortcut, got.body) == ("refund-policy", "Refunds take 5 days.")


def test_message_kinds_are_note_agent_customer_and_dates_fall_back() -> None:
    failures = rules.RecordFailures()
    fallback = datetime(2025, 1, 1, tzinfo=UTC)
    base = {"id": 7, "body_text": "Hi", "sender": {"email": "a@b.c", "name": "A"}}
    note = parse.message(failures, "1", {**base, "public": False, "from_agent": True}, [], fallback)
    agent = parse.message(failures, "1", {**base, "public": True, "from_agent": True}, [], fallback)
    customer = parse.message(failures, "1", {**base, "public": True}, [], fallback)
    assert [m.kind for m in (note, agent, customer) if m] == ["note", "agent", "customer"]
    assert customer is not None and customer.created_at == fallback
    assert customer.external_id == "7"
    assert parse.message(failures, "1", {"id": 8}, [], fallback) is None  # no text, no file


def test_attachments_keep_links_and_count_missing_urls() -> None:
    files, missing = parse.attachments([
        {"name": "a.png", "url": "https://x/a.png", "size": 3, "content_type": "image/png"},
        {"name": "b", "url": ""}, "junk", {"url": "http://x/c"}])  # fmt: skip
    assert [(f.name, f.url) for f in files] == [
        ("a.png", "https://x/a.png"),
        ("file", "http://x/c"),
    ]
    assert missing == 1


def test_fields_csat_and_status() -> None:
    assert parse.fields({"5": {"name": "order_number", "value": "A-1"}, "7": "x"}) == {
        "order_number": "A-1", "field_7": "x"}  # fmt: skip
    assert parse.fields([{"id": 3, "value": True}]) == {"field_3": True}
    assert parse.csat({"score": 4, "body_text": " Good "}) is not None
    assert parse.csat({"score": 9}) is None and parse.csat({"score": True}) is None
    now = datetime(2025, 6, 1, tzinfo=UTC)
    ahead = {"status": "open", "snooze_datetime": "2025-06-02T00:00:00Z"}
    assert parse.status_of(ahead, now) == "snoozed"
    # A snooze already over: Gorgias reopened the ticket.
    assert parse.status_of({**ahead, "snooze_datetime": "2025-05-31T00:00:00Z"}, now) == "open"
    assert parse.status_of({**ahead, "snooze_datetime": "soon"}, now) == "snoozed"
    # Gorgias files a snoozed ticket as closed: a snooze still ahead is pending all the same.
    assert parse.status_of({**ahead, "status": "closed"}, now) == "snoozed"
    woken = {"status": "closed", "snooze_datetime": "2025-05-31T00:00:00Z"}
    assert parse.status_of(woken, now) == "closed"
    assert parse.status_of({**woken, "snooze_datetime": "soon"}, now) == "closed"
    assert parse.status_of({"status": "CLOSED"}, now) == "closed"
    assert parse.status_of({}, now) == "open"
