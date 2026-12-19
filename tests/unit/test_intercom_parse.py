"""Intercom's record mapping (`intercom_parse.py`, Intercom plan Phase I-1): pure functions
over Intercom's own JSON, called with no connector and no network. The API importer's behaviour
through them is covered by `test_import_intercom.py` and `tests/db/test_import_intercom.py`."""

from datetime import UTC, datetime

from cedesk.helpdesk.domain.imports import Attachment, Contact, Group, Link
from cedesk.helpdesk.service.imports import intercom_parse as parse
from tests.unit.test_import_intercom import fx

AT = datetime(2025, 3, 1, 10, 0, tzinfo=UTC)
ADMINS = {"9": ("Sam Agent", "sam@example.com"), "10": ("Kim Note", "kim@example.com")}
ANN = Contact("c1", "ann@example.org", "Ann Customer")


def part(part_type: str, author: dict[str, object], body: str = "<p>Hi</p>") -> dict[str, object]:
    return {"id": "p", "part_type": part_type, "body": body, "author": author, "attachments": []}


def test_message_kinds_by_author_and_part_type() -> None:
    admin, user = {"type": "admin", "id": "9"}, {"type": "user", "name": "Ann"}
    kinds = {
        "admin comment": parse.message(part("comment", admin), "comment", AT, ADMINS, "p"),
        "admin close": parse.message(part("close", admin), "close", AT, ADMINS, "p"),
        "admin note": parse.message(part("note", admin), "note", AT, ADMINS, "p"),
        "admin assignment with text": parse.message(
            part("assignment", admin), "assignment", AT, ADMINS, "p"),
        "away-mode assignment with text": parse.message(
            part("away_mode_assignment", admin), "away_mode_assignment", AT, ADMINS, "p"),
        "admin snoozed with text": parse.message(
            part("snoozed", admin), "snoozed", AT, ADMINS, "p"),
        "team assignment with text": parse.message(
            part("assignment", {"type": "team", "id": "700"}), "assignment", AT, ADMINS, "p"),
        "admin unknown": parse.message(part("unknown", admin), "unknown", AT, ADMINS, "p"),
        "customer comment": parse.message(part("comment", user), "comment", AT, ADMINS, "p"),
        "bot comment": parse.message(
            part("comment", {"type": "bot", "from_ai_agent": True}), "comment", AT, ADMINS, "p"),
        "internal ticket": parse.message(
            part("comment", user), "comment", AT, ADMINS, "p", internal=True),
    }  # fmt: skip
    assert {k: m.kind if m else None for k, m in kinds.items()} == {
        "admin comment": "agent",
        "admin close": "agent",
        "admin note": "note",
        "admin assignment with text": "note",  # a reply or a note: kept internal, labelled
        "away-mode assignment with text": "note",  # unsure text stays internal
        "admin snoozed with text": "note",
        "team assignment with text": "note",
        "admin unknown": "note",
        "customer comment": "customer",
        "bot comment": "agent",
        "internal ticket": "note",
    }
    agent = kinds["admin comment"]
    assert agent is not None and (agent.author_name, agent.author_email) == (
        "Sam Agent", "sam@example.com")  # fmt: skip
    bot = kinds["bot comment"]
    assert bot is not None and (bot.author_name, bot.author_email) == ("Fin", None)
    assigned = kinds["admin assignment with text"]
    assert assigned is not None and assigned.body == parse.ASSIGNMENT_LABEL + "Hi"
    away = kinds["away-mode assignment with text"]
    assert away is not None and away.body == "Hi"  # only an `assignment` is labelled


def test_an_event_without_text_or_file_is_no_message() -> None:
    event = part("assignment", {"type": "admin", "id": "9"}, body="")
    assert parse.message(event, "assignment", AT, ADMINS, "p") is None
    with_file = {**event, "attachments": [{"name": "a.png", "url": "https://x.example/a.png"}]}
    found = parse.message(with_file, "assignment", AT, ADMINS, "p")
    assert found is not None and found.body == parse.ASSIGNMENT_LABEL + "(attachment)"


def test_attachments_need_https_and_keep_size_and_type() -> None:
    files = parse.attachments([
        {"name": "a.png", "url": "https://x.example/a.png", "content_type": "image/png",
         "filesize": 10},
        {"name": "b.png", "url": "http://x.example/b.png"},
        {"url": "https://x.example/c/d.txt?sig=1", "filesize": True},
        "not a mapping",
    ])  # fmt: skip
    assert files == [
        Attachment("a.png", "https://x.example/a.png", 10, "image/png"),
        Attachment("d.txt", "https://x.example/c/d.txt?sig=1", None, None),
    ]


def test_conversation_messages_keep_where_they_are_and_the_source_order() -> None:
    conv = fx("conversation_501")
    parts = conv["conversation_parts"]["conversation_parts"]
    found = parse.conversation_messages(conv, parts, AT, ADMINS)
    assert found[0][0] == "source" and found[0][1].external_id == "s1"
    assert [where for where, _ in found[1:]] == [m.external_id for _, m in found[1:]]
    # p1 and p6 (assignment, close) carry no text: no message. Not sorted here (p5 is listed
    # before p2 in the fixture); the importer sorts by date.
    assert [m.external_id for _, m in found] == ["s1", "p5", "p2", "p3", "p4", "p7", "p8", "p9"]


def test_a_conversation_becomes_a_ticket() -> None:
    conv = fx("conversation_501")
    parts = conv["conversation_parts"]["conversation_parts"]
    messages = sorted(
        (m for _, m in parse.conversation_messages(conv, parts, AT, ADMINS)),
        key=lambda m: m.created_at,
    )
    t = parse.conversation_ticket(conv, messages, AT, ADMINS, ANN, ["bob@example.org"])
    assert (t.external_id, t.subject, t.status, t.priority, t.channel) == (
        "501", "Refund & returns", "closed", "high", "email")  # fmt: skip
    assert t.group_id == "700" and t.assignee_email == "sam@example.com"
    assert t.tags == ["VIP", "refund"] and dict(t.fields) == {"order_id": "1042"}
    assert t.csat is not None and (t.csat.score, t.csat.comment) == (5, "Thanks!")
    assert list(t.cc) == ["bob@example.org"] and list(t.links) == [Link("related", "601")]
    assert t.sla_breached is True and t.requester is ANN
    assert t.resolved_at == datetime.fromtimestamp(1740830300, tz=UTC)


def test_a_ticket_without_subject_takes_its_first_line() -> None:
    conv = fx("conversation_502")
    messages = [m for _, m in parse.conversation_messages(conv, [], AT, ADMINS)]
    t = parse.conversation_ticket(conv, messages, AT, ADMINS, ANN, [])
    assert t.subject == "Hi there" and t.assignee_email is None and t.group_id is None
    assert t.priority is None and t.channel == "chat" and t.resolved_at is None


def test_ticket_objects() -> None:
    raw = fx("ticket_601")
    found, resolved_at = parse.ticket_messages(raw, AT, ADMINS)
    assert found[0][0] is None and found[0][1].external_id == "601-description"
    assert all(where is not None for where, _ in found[1:])
    assert resolved_at == datetime.fromtimestamp(1741100400, tz=UTC)
    assert not parse.ticket_is_internal(raw) and parse.ticket_is_internal(fx("ticket_602"))
    t = parse.ticket_object(raw, [m for _, m in found], AT, resolved_at, ADMINS, ANN, [])
    assert (t.external_id, t.subject, t.status, t.ticket_type) == (
        "601", "App crashes on login", "resolved", "Bug report")  # fmt: skip
    assert dict(t.fields) == {"order_number": "A-77"} and t.resolved_at == resolved_at
    assert t.assignee_email == "sam@example.com" and t.group_id == "701"
    chat = parse.ticket_object({**raw, "channel": "conversation"}, [], AT, None, ADMINS, ANN, [])
    assert t.channel == "email" and chat.channel == "chat"  # the conversations' channel words
    back, _ = parse.ticket_messages(fx("ticket_602"), AT, ADMINS)
    assert {m.kind for _, m in back} == {"note"}


def test_directories_contacts_and_fallbacks() -> None:
    assert parse.admin_directory(fx("admins")) == ADMINS
    assert parse.admin_directory({"admins": [{"name": "no id"}]}) == {}
    assert parse.groups(fx("teams")) == [Group("700", "Billing"), Group("701", "Support")]
    c1 = parse.contact(fx("contacts_1")["data"][0])
    assert c1 is not None and (c1.email, c1.phone) == ("ann@example.org", "+15551234567")
    assert dict(c1.attributes) == {"plan": "pro", "seats": 12, "intercom_role": "user"}
    c2 = parse.contact(fx("contacts_1")["data"][1])
    assert c2 is not None and (c2.email, c2.name) == (None, "Contact c2")
    assert parse.contact({"email": "x@example.org"}) is None
    assert parse.fallback_requester("501", {"email": "a@example.org"}, "") == Contact(
        "501", "a@example.org", "a@example.org")  # fmt: skip
    assert parse.fallback_requester("501", {}, "c9") == Contact("c9", None, "Unknown")
    # An outbound conversation's opening author is a teammate (or a bot), not the customer.
    admin = {"type": "admin", "id": "9", "name": "Sam Agent", "email": "sam@example.com"}
    assert parse.fallback_requester("501", admin, "c9") == Contact("c9", None, "Unknown")
    assert parse.fallback_requester("501", admin, "9") == Contact("501", None, "Unknown")
    bot = {"type": "bot", "id": "b1", "name": "Operator"}
    assert parse.fallback_requester("501", bot, "") == Contact("501", None, "Unknown")
    lead = {"type": "lead", "id": "c9", "name": "Lee"}
    assert parse.fallback_requester("501", lead, "c9") == Contact("c9", None, "Lee")


def test_small_values() -> None:
    assert [parse.priority(x) for x in ("priority", "not_priority", "none", None, "Urgent")] == [
        "high", "medium", None, None, "urgent"]  # fmt: skip
    assert [parse.source_id(x) for x in (None, 0, "0", "", 9, "x")] == [
        None, None, None, None, "9", "x"]  # fmt: skip
    assert parse.csat({"rating": True}) is None and parse.csat(None) is None
    assert parse.STATUS_MAP["snoozed"] == "pending" and parse.STATUS_MAP["resolved"] == "resolved"


def test_articles_and_macros() -> None:
    a1, a2 = (parse.article(raw, {"55": "Account & billing"}) for raw in fx("articles")["data"])
    assert a1 is not None and a1.category is not None and a1.category.name == "Account & billing"
    assert a1.published and a2 is not None and not a2.published and a2.category is None
    unnamed = parse.article({"id": "a3", "parent_ids": [1, 2]}, {})
    assert unnamed is not None and unnamed.category is not None
    assert (unnamed.title, unnamed.category.name) == ("(untitled)", "Collection 2")
    m1, m2 = (parse.macro(raw) for raw in fx("macros")["data"])
    assert m1 is not None and m1.shortcut == "refund-how-long"
    assert m2 is not None and (m2.shortcut, m2.body) == ("macro-m2", "Closing this now.")
    assert parse.macro({"id": "m3", "name": "x", "body": ""}) is None


# Phase I-2 / I-4: contacts, data attributes, companies, historical assignees


def test_a_contact_keeps_its_role_ids_dates_place_and_company() -> None:
    raw = {"id": "c7", "role": "lead", "email": "lee@example.org", "name": "Lee",
           "external_id": "u-77", "created_at": 1700000000, "signed_up_at": None,
           "last_seen_at": 1735689600, "location": {"city": "Pune", "country": "India"},
           "companies": {"data": [{"id": "co9"}, {"id": "co1"}]},
           "custom_attributes": {"renewal": 1735689600, "vip": True, "meta": {"a": 1}}}  # fmt: skip
    losses = parse.rules.Losses()
    with parse.rules.collecting(losses):
        c = parse.contact(raw, {"co1": "Acme"}, frozenset({"renewal"}))
    assert c is not None and c.organization == "Acme"  # the first company it can name
    assert dict(c.attributes) == {
        "renewal": "2025-01-01",
        "vip": True,
        "intercom_role": "lead",
        "intercom_external_id": "u-77",
        "intercom_created_at": "2023-11-14",
        "intercom_last_seen_at": "2025-01-01",
        "intercom_location": "Pune, India",
    }
    assert losses.counts == {"field_value_unsupported": 1}  # meta: counted, not coerced


def test_data_attributes_become_field_definitions() -> None:
    payload = {"data": [
        {"name": "email", "custom": False, "data_type": "string", "model": "contact"},
        {"id": 1, "name": "plan", "label": "Plan", "custom": True, "data_type": "string",
         "options": ["free", "pro"], "model": "contact"},
        {"id": 2, "name": "mrr", "custom": True, "data_type": "float", "model": "contact"},
        {"id": 3, "name": "owner", "custom": True, "data_type": "relationship",
         "model": "contact"},
        {"id": 4, "name": "gone", "custom": True, "archived": True, "data_type": "string",
         "model": "contact"},
        {"id": 5, "name": "tier", "custom": True, "data_type": "string", "model": "company"},
    ]}  # fmt: skip
    found = {f.key: (f.kind, f.choices) for f in parse.data_attributes(payload, "contact")}
    assert found == {
        "plan": ("dropdown", (("free", "free"), ("pro", "pro"))),
        "mrr": ("decimal", ()),
        "owner": ("relationship", ()),
    }
    assert [f.key for f in parse.data_attributes(payload, "company")] == ["tier"]
    builtins = [f.key for f in parse.contact_fields([])]
    assert builtins[0] == "intercom_role" and len(builtins) == len(parse.CONTACT_BUILTINS)


def test_a_company_with_its_metadata() -> None:
    found = parse.company(fx("companies_scroll")["data"][0])
    assert found is not None and (found.external_id, found.name) == ("co1", "Acme & Co")
    assert found.domains == ("acme.example",) and dict(found.fields) == {"tier": "A"}
    assert found.description is not None and "Plan: Gold" in found.description
    assert parse.company({"name": "x"}) is None


def test_an_assignee_keeps_a_name_for_history() -> None:
    assert parse.assignee_name("9", ADMINS) == "Sam Agent"
    assert parse.assignee_name("77", ADMINS) == "Intercom teammate 77"  # not in the directory
    assert parse.assignee_name("8", {"8": (None, "x@example.com")}) is None  # email is enough
    assert parse.assignee_name(None, ADMINS) is None
