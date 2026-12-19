"""Intercom workflows -> disabled rule drafts (Intercom plan I-7). The workflow export's inner
format is undocumented: these tests pin which shapes are converted and that everything else
is refused with its reasons, never approximated."""

import json
from typing import Any
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import rule_convert_intercom as conv
from cedesk.helpdesk.domain.rule_convert import Targets
from cedesk.helpdesk.domain.rule_model import Draft, Refused, compatibility
from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.imports import rule_files

BILLING = uuid4()
TARGETS = Targets({"700": "Billing"}, {"billing": BILLING}, {}, frozenset({"plan"}))


def export(**workflow: Any) -> dict[str, Any]:
    wf = {"id": "9001", "title": "Route refunds", "trigger_type": "inbound_conversation",
          "state": "live", "target_channels": ["chat"], "targeting": {}, "snapshot": {},
          "attributes": [], "embedded_rules": []}  # fmt: skip
    wf.update(workflow)
    return {"export_version": "1.0", "app_id": 12345, "workflow": wf}


RULE = {
    "predicates": [
        {"attribute": "conversation.source.body", "comparison": "contains", "value": "refund"},
        {"attribute": "contact.custom_attributes.plan", "comparison": "eq", "value": "pro"},
    ],
    "actions": [
        {"type": "add_tag", "tag_name": "refund"},
        {"type": "assign_conversation", "assignee_type": "team", "assignee_id": "700"},
        {"type": "set_priority", "priority": True},
    ],
}


def test_a_workflow_of_known_parts_becomes_a_draft_needing_review() -> None:
    found = conv.convert(export(embedded_rules=[RULE]), TARGETS)
    assert isinstance(found, Draft), found
    assert found.event == "created" and found.active is True
    assert found.conditions == [
        {"kind": "text_contains_any", "words": ["refund"]},
        {"kind": "contact_field", "key": "plan", "op": "equals", "value": "pro"},
        {"kind": "channel_in", "channels": ["chat"]},
    ]
    assert found.actions == [
        {"kind": "add_tag", "tag": "refund"},
        {"kind": "set_team", "team_id": str(BILLING)},
        {"kind": "set_priority", "priority": "high", "keep_urgent": False},
    ]
    assert conv.REVIEW in found.notes and compatibility(found) == "review"  # never "full"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"trigger_type": "user_replied"}, "Its trigger 'user_replied'"),
        ({"snapshot": {"paths": [{"x": 1}]}}, "parts the converter can't read: paths"),
        ({"embedded_rules": [{"actions": [{"type": "fin_answer"}]}]}, "Fin (AI agent)"),
        ({"embedded_rules": [{"actions": [{"type": "custom_action_webhook"}]}]}, "custom actions"),
        (
            {
                "embedded_rules": [
                    {"actions": [{"type": "assign", "assignee_type": "admin", "assignee_id": "9"}]}
                ]
            },
            "teams only",
        ),
        (
            {
                "embedded_rules": [
                    {
                        "predicates": [
                            {"attribute": "conversation.tag_ids", "comparison": "in", "value": [1]}
                        ],
                        "actions": [{"type": "close"}],
                    }
                ]
            },
            "conversation.tag_ids",
        ),
        (
            {"target_channels": ["sms"], "embedded_rules": [{"actions": [{"type": "close"}]}]},
            "channels CeDesk has no channel for",
        ),
        ({"embedded_rules": []}, "no action the converter can read"),
        (
            {
                "embedded_rules": [
                    {
                        "actions": [
                            {
                                "type": "custom_action",
                                "url": "https://x.test",
                                "api_key": "sk_live_1",
                            }
                        ]
                    }
                ]
            },
            "credential",
        ),
    ],
)
def test_unsupported_parts_are_refused_with_their_reasons(change: dict[str, Any],
                                                          reason: str) -> None:  # fmt: skip
    found = conv.convert(export(**change), TARGETS)
    assert isinstance(found, Refused), found
    assert any(reason in r for r in found.reasons), found.reasons


def test_a_partly_supported_workflow_is_refused_whole_naming_each_part() -> None:
    rule = {**RULE, "actions": [*RULE["actions"], {"type": "wait_for_reply"},
                                {"type": "send_message"}]}  # fmt: skip
    found = conv.convert(export(embedded_rules=[rule], state="paused"), TARGETS)
    assert isinstance(found, Refused) and found.active is False
    assert any("waits" in r for r in found.reasons)
    assert any("messages sent by the workflow" in r for r in found.reasons)


def test_or_groups_merge_only_the_same_test() -> None:
    same = {"type": "or", "predicates": [
        {"attribute": "conversation.state", "comparison": "eq", "value": "open"},
        {"attribute": "conversation.state", "comparison": "eq", "value": "snoozed"}]}  # fmt: skip
    found = conv.convert(
        export(
            targeting=same, target_channels=[], embedded_rules=[{"actions": [{"type": "close"}]}]
        ),
        TARGETS,
    )
    assert isinstance(found, Draft)
    assert found.conditions == [{"kind": "status_in", "statuses": ["open", "pending"]}]
    mixed = {"type": "or", "predicates": [same["predicates"][0], RULE["predicates"][0]]}
    refused = conv.convert(export(targeting=mixed, embedded_rules=[{"actions": [
        {"type": "close"}]}]), TARGETS)  # fmt: skip
    assert isinstance(refused, Refused) and "mixes" in refused.reasons[0]


def test_the_file_is_one_export_a_list_or_workflows_with_teams() -> None:
    one = rule_files.parse_intercom(json.dumps(export()).encode())
    assert one.platform == "Intercom" and [k for k, _ in one.typed] == ["workflow"]
    many = rule_files.parse_intercom(
        json.dumps(
            {
                "workflows": [export(), export(), {"nope": 1}],
                "teams": {"type": "team.list", "teams": [{"id": "700", "name": "Billing"}]},
            }
        ).encode()
    )
    assert len(many.typed) == 2 and many.groups == {"700": "Billing"}
    assert many.sla_note and "1 entries" in many.sla_note
    for bad in (b"not json", b'{"triggers": []}', b"[]"):
        with pytest.raises(Invalid):
            rule_files.parse_intercom(bad)
