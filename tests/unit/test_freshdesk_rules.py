"""Freshdesk automation rules -> CeDesk drafts (import plan Phase 7). The fixtures are
shaped like Freshdesk's API documentation (synthetic; Cannot verify live)."""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from cedesk.helpdesk.domain import rule_model
from cedesk.helpdesk.domain.imports import RuleSource
from cedesk.helpdesk.domain.rule_convert import Targets
from cedesk.helpdesk.domain.rule_convert_freshdesk import convert
from cedesk.helpdesk.domain.rule_model import Draft, Refused
from cedesk.helpdesk.service.imports import freshdesk as fd

FIXTURES = Path(__file__).parents[1] / "fixtures" / "imports" / "freshdesk"
TEAM = uuid4()
TARGETS = Targets({"5": "Billing"}, {"billing": TEAM}, {}, frozenset({"plan"}))


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def rules(name: str) -> list[dict[str, Any]]:
    data = fixture(name)
    return list(data["rules"] if isinstance(data, dict) else data)


def test_ticket_creation_full_draft() -> None:
    item = convert("ticket_creation", rules("automations_1.json")[0], TARGETS)
    assert isinstance(item, Draft)
    assert item.event == "created" and item.timer is None
    assert item.conditions == [
        {"kind": "text_contains_any", "words": ["refund"]},
        {"kind": "channel_in", "channels": ["email"]},
    ]
    assert item.actions == [
        {"kind": "set_priority", "priority": "high", "keep_urgent": False},
        {"kind": "add_tag", "tag": "refund"},
    ]
    assert item.source_id == "101" and item.title == "Refunds are high" and item.active
    # The text note makes it one to review, never silently "full".
    assert rule_model.compatibility(item) == "review"


def test_match_any_becomes_one_condition_and_group_maps_to_team() -> None:
    item = convert("ticket_creation", rules("automations_1.json")[1], TARGETS)
    assert isinstance(item, Draft)
    assert item.conditions == [{"kind": "text_contains_any", "words": ["invoice", "billing"]}]
    assert item.actions == [
        {"kind": "set_team", "team_id": str(TEAM)},
        {"kind": "set_status", "status": "resolved"},
    ]
    assert "Freshdesk 'Closed' is treated as resolved." in item.notes
    assert not item.active  # the source's own flag is reported; drafts are disabled anyway


def test_webhook_with_credential_and_unknown_parts_are_all_listed() -> None:
    item = convert("ticket_creation", rules("automations_1.json")[2], TARGETS)
    assert isinstance(item, Refused)
    text = " | ".join(item.reasons)
    assert "can't test the ticket's 'priority'" in text
    assert "'trigger_webhook' contains a credential" in text
    assert "'responder_id' has no CeDesk equivalent" in text
    assert "sk_live" not in text


def test_two_condition_sets_are_refused() -> None:
    item = convert("ticket_creation", rules("automations_1.json")[3], TARGETS)
    assert isinstance(item, Refused)
    assert "2 condition sets" in item.reasons[0]


def test_hourly_hours_since_created_becomes_a_reviewed_timer() -> None:
    item = convert("hourly", rules("automations_3.json")[0], TARGETS)
    assert isinstance(item, Draft)
    assert item.event == "time_passed"
    assert item.timer == {"since": "created", "minutes": 48 * 60, "unit": "hours"}
    assert item.conditions == [{"kind": "status_in", "statuses": ["open"]}]
    assert rule_model.compatibility(item) == "review"
    assert any("once an hour" in n for n in item.notes)


def test_hourly_other_timers_are_refused_not_guessed() -> None:
    item = convert("hourly", rules("automations_3.json")[1], TARGETS)
    assert isinstance(item, Refused)
    assert any("exactly one 'hours since created'" in r for r in item.reasons)
    assert any("hours_since_pending" in r for r in item.reasons)


def test_update_reply_by_requester_is_customer_replied() -> None:
    item = convert("ticket_update", rules("automations_4.json")[0], TARGETS)
    assert isinstance(item, Draft) and item.event == "customer_replied"
    assert item.actions == [{"kind": "set_status", "status": "open"}]


def test_other_update_events_are_refused() -> None:
    item = convert("ticket_update", rules("automations_4.json")[1], TARGETS)
    assert isinstance(item, Refused)
    assert "update events (priority)" in item.reasons[0]


def test_email_to_requester_with_known_placeholder() -> None:
    raw = {
        "id": 9, "name": "Thanks", "active": True,
        "conditions": [], "actions": [{
            "field_name": "send_email_to_requester", "email_subject": "Hi",
            "email_body": "<p>Hi {{ticket.requester.name}}</p>",
        }],
    }  # fmt: skip
    item = convert("ticket_creation", raw, TARGETS)
    assert isinstance(item, Draft)
    assert item.actions == [{"kind": "send_email", "body": "Hi {{customer.name}}"}]
    unknown = {**raw, "actions": [{**raw["actions"][0], "email_body": "{{ticket.id}}"}]}
    assert isinstance(convert("ticket_creation", unknown, TARGETS), Refused)


def test_contact_field_condition_only_for_an_existing_field() -> None:
    def rule(key: str) -> dict[str, Any]:
        return {
            "id": 1, "name": "VIP", "active": True,
            "conditions": [{"name": "s", "match_type": "all", "properties": [
                {"resource_type": "contact", "field_name": key, "operator": "is",
                 "value": "gold"}]}],
            "actions": [{"field_name": "priority", "value": 4}],
        }  # fmt: skip

    item = convert("ticket_creation", rule("cf_plan"), TARGETS)
    assert isinstance(item, Draft)
    assert item.conditions == [
        {"kind": "contact_field", "key": "plan", "op": "equals", "value": "gold"}
    ]
    assert isinstance(convert("ticket_creation", rule("cf_unknown"), TARGETS), Refused)


def test_secret_detection_and_redaction() -> None:
    hook = {"url": "https://user:pw@x.example.com/a", "auth_header": {"api_key": "k"}}
    assert rule_model.has_credential(hook)
    assert rule_model.has_credential({"url": "https://x.example.com/?token=abc"})
    assert rule_model.has_credential({"headers": "Bearer abcdefgh12345"})
    assert not rule_model.has_credential({"field_name": "priority", "value": 3})
    assert not rule_model.has_credential({"auth_header": None, "url": "https://x.example.com"})
    clean = rule_model.redacted([hook, {"value": 3}])
    assert clean == [{"url": "[removed]", "auth_header": "[removed]"}, {"value": 3}]


async def no_guard(host: str) -> None:
    return None


async def test_connector_reads_three_types_with_gets_only() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        body = {
            "/api/v2/automations/1/rules": fixture("automations_1.json"),
            "/api/v2/automations/3/rules": fixture("automations_3.json"),
            "/api/v2/groups": fixture("groups.json"),
        }.get(path)
        if path == "/api/v2/automations/4/rules":
            return httpx.Response(403, json={"code": "access_denied"})
        return httpx.Response(200, json=body if body is not None else [])

    connector = fd.make(
        {"domain": "acme"}, {"api_key": "key"},
        transport=httpx.MockTransport(handle), guard=no_guard,
    )  # fmt: skip
    assert isinstance(connector, RuleSource)
    found = await connector.rules()
    assert [k for k, _ in found.typed] == ["ticket_creation"] * 4 + ["hourly"] * 2
    assert found.groups == {"5": "Billing", "6": "Support"}
    assert found.platform == "Freshdesk"
    assert found.sla_note is not None and "ticket update rules" in found.sla_note
    assert {r.method for r in seen} == {"GET"}


def test_hourly_match_any_with_the_timer_is_refused() -> None:
    """Review finding (1.F2): 'older than 24h OR open' must not become 'older AND open'."""
    raw = rules("automations_3.json")[0]
    raw = {**raw, "conditions": [{**raw["conditions"][0], "match_type": "any"}]}
    item = convert("hourly", raw, TARGETS)
    assert isinstance(item, Refused)
    assert any("match-any" in r for r in item.reasons)


async def test_admin_check_reads_every_role() -> None:
    """Review finding (1.F2): the admin role need not be the first one listed."""
    roles = [{"id": 1, "name": "Agent"}, {"id": 2, "name": "Account Administrator"}]
    me = {"id": 9, "type": "support_agent", "role_ids": [2], "contact": {"email": "a@x.example"}}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/roles":
            per_page = request.url.params.get("per_page")
            return httpx.Response(200, json=roles[:1] if per_page == "1" else roles)
        if request.url.path == "/api/v2/agents/me":
            return httpx.Response(200, json=me)
        return httpx.Response(200, json=[])

    connector = fd.make(
        {"domain": "acme"}, {"api_key": "key"},
        transport=httpx.MockTransport(handle), guard=no_guard,
    )  # fmt: skip
    assert isinstance(connector, fd.FreshdeskConnector)
    assert await connector._is_admin(me) is True


# Final pre-push review


def test_an_exact_subject_test_is_refused_not_broadened() -> None:
    raw = rules("automations_1.json")[0]
    props = [{"resource_type": "ticket", "field_name": "subject", "operator": "is",
              "value": ["Refund"]}]  # fmt: skip
    raw = {**raw, "conditions": [{"name": "condition_set_1", "match_type": "all",
                                  "properties": props}]}  # fmt: skip
    item = convert("ticket_creation", raw, TARGETS)
    assert isinstance(item, Refused)
    assert any("exact match" in r for r in item.reasons)


def test_webhook_targets_headers_and_bodies_are_removed_from_the_original() -> None:
    action = {"name": "trigger_webhook", "request_type": "POST",
              "url": "https://hooks.slack.com/services/T0/B0/XyZsecret123",
              "custom_headers": {"X-Shopify-Access": "shpat_123"},
              "content": '{"api_token": "abc"}'}  # fmt: skip
    shown = rule_model.redacted([action, {"name": "add_tag", "value": "vip"}])
    text = json.dumps(shown)
    for leaked in ("XyZsecret123", "shpat_123", "abc"):
        assert leaked not in text, leaked
    assert shown[0]["name"] == "trigger_webhook"
    assert shown[1] == {"name": "add_tag", "value": "vip"}
