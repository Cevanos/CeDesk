"""Pure tests for converting Zendesk rules to CeDesk drafts and reports."""

from typing import Any
from uuid import UUID

import pytest

from cedesk.helpdesk.domain.rule_convert import (
    Draft,
    Refused,
    Targets,
    convert_trigger,
    fit_name,
    summarize_automation,
    summarize_sla,
)

TEAM_ID = UUID("11111111-1111-1111-1111-111111111111")
TYPE_ID = UUID("22222222-2222-2222-2222-222222222222")
TARGETS = Targets(
    groups={"71": "Billing"},
    teams={"billing": TEAM_ID},
    types={"incident": TYPE_ID},
    contact_fields=frozenset({"plan"}),
)


def trigger(
    *,
    all_: list[dict[str, Any]] | None = None,
    any_: list[dict[str, Any]] | None = None,
    actions: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": 42,
        "title": "Route billing",
        "active": True,
        "position": 1,
        "conditions": {
            "all": ([{"field": "update_type", "value": "Create"}] if all_ is None else all_),
            "any": [] if any_ is None else any_,
        },
        "actions": ([{"field": "status", "value": "pending"}] if actions is None else actions),
        **extra,
    }


def draft(raw: dict[str, Any]) -> Draft:
    result = convert_trigger(raw, TARGETS)
    assert isinstance(result, Draft), result
    return result


def refused(raw: dict[str, Any], text: str) -> Refused:
    result = convert_trigger(raw, TARGETS)
    assert isinstance(result, Refused), result
    assert any(text in reason for reason in result.reasons), result.reasons
    return result


def test_created_and_customer_replied_events() -> None:
    assert draft(trigger()).event == "created"
    replied = draft(
        trigger(
            all_=[
                {"field": "update_type", "value": "Change"},
                {"field": "comment_is_public", "value": True},
                {"field": "requester_id", "operator": "is", "value": "current_user"},
            ]
        )
    )
    assert replied.event == "customer_replied"


def test_missing_or_incomplete_update_event_is_refused() -> None:
    refused(trigger(all_=[]), "fires on every update")
    refused(
        trigger(all_=[{"field": "update_type", "value": "Change"}]),
        "fires on every update",
    )


def test_event_conditions_with_unsupported_operators_are_refused() -> None:
    refused(
        trigger(
            all_=[
                {"field": "update_type", "value": "Change"},
                {"field": "comment_is_public", "operator": "is_not", "value": True},
                {"field": "requester_id", "operator": "is", "value": "current_user"},
            ]
        ),
        "comment-visibility test uses 'is_not'",
    )
    refused(
        trigger(all_=[{"field": "update_type", "operator": "not_includes", "value": "Create"}]),
        "update-type test uses 'not_includes'",
    )


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (
            {"field": "subject_includes_word", "operator": "includes", "value": "Refund NOW"},
            {"kind": "text_contains_any", "words": ["refund", "now"]},
        ),
        (
            {"field": "comment_includes_word", "operator": "includes", "value": "Help"},
            {"kind": "text_contains_any", "words": ["help"]},
        ),
        (
            {"field": "via_id", "operator": "is", "value": 4},
            {"kind": "channel_in", "channels": ["email"]},
        ),
        (
            {"field": "status", "operator": "is", "value": "new"},
            {"kind": "status_in", "statuses": ["open"]},
        ),
        (
            {"field": "status", "operator": "is", "value": "solved"},
            {"kind": "status_in", "statuses": ["resolved"]},
        ),
        (
            {"field": "user.custom_fields.plan", "operator": "is", "value": "Gold"},
            {"kind": "contact_field", "key": "plan", "op": "equals", "value": "Gold"},
        ),
        (
            {"field": "user.custom_fields.plan", "operator": "is_not", "value": "Free"},
            {"kind": "contact_field", "key": "plan", "op": "not_equals", "value": "Free"},
        ),
        (
            {"field": "user.custom_fields.plan", "operator": "present"},
            {"kind": "contact_field", "key": "plan", "op": "is_set"},
        ),
        (
            {"field": "user.custom_fields.plan", "operator": "not_present"},
            {"kind": "contact_field", "key": "plan", "op": "not_set"},
        ),
        (
            {"field": "user.custom_fields.plan", "operator": "includes", "value": "old"},
            {"kind": "contact_field", "key": "plan", "op": "contains", "value": "old"},
        ),
    ],
)
def test_mapped_conditions(condition: dict[str, Any], expected: dict[str, Any]) -> None:
    result = draft(trigger(all_=[{"field": "update_type", "value": "Create"}, condition]))
    assert result.conditions == [expected]


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ({"field": "status", "value": "closed"}, [{"kind": "set_status", "status": "resolved"}]),
        (
            {"field": "priority", "value": "normal"},
            [{"kind": "set_priority", "priority": "medium", "keep_urgent": False}],
        ),
        (
            {"field": "current_tags", "value": "VIP refund vip"},
            [{"kind": "add_tag", "tag": "vip"}, {"kind": "add_tag", "tag": "refund"}],
        ),
        ({"field": "group_id", "value": 71}, [{"kind": "set_team", "team_id": str(TEAM_ID)}]),
        (
            {"field": "type", "value": "Incident"},
            [{"kind": "set_type", "type_id": str(TYPE_ID), "only_if_empty": False}],
        ),
        (
            {
                "field": "notification_user",
                "value": ["requester_id", "Update", "Hello {{ticket.requester.name}}"],
            },
            [{"kind": "send_email", "body": "Hello {{customer.name}}"}],
        ),
    ],
)
def test_mapped_actions(action: dict[str, Any], expected: list[dict[str, Any]]) -> None:
    assert draft(trigger(actions=[action])).actions == expected


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ({"field": "priority", "operator": "is", "value": "high"}, "priority"),
        ({"field": "current_tags", "operator": "includes", "value": "vip"}, "tags"),
        ({"field": "group_id", "operator": "is", "value": 71}, "group"),
        ({"field": "assignee_id", "operator": "is", "value": 9}, "assignee"),
        ({"field": "via_id", "operator": "is", "value": 57}, "no CeDesk channel"),
        ({"field": "status", "operator": "is", "value": "hold"}, "no CeDesk equivalent"),
        (
            {"field": "subject_includes_word", "operator": "not_includes", "value": "x"},
            "only 'includes'",
        ),
        (
            {"field": "user.custom_fields.unknown", "operator": "is", "value": "x"},
            "can't be matched",
        ),
        ({"field": "mystery", "operator": "is", "value": "x"}, "condition 'mystery'"),
    ],
)
def test_refused_conditions(condition: dict[str, Any], reason: str) -> None:
    refused(trigger(all_=[{"field": "update_type", "value": "Create"}, condition]), reason)


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ({"field": "set_tags", "value": "vip"}, "only add"),
        ({"field": "remove_tags", "value": "vip"}, "only add"),
        ({"field": "status", "value": "hold"}, "no CeDesk equivalent"),
        ({"field": "group_id", "value": 999}, "No CeDesk team"),
        ({"field": "type", "value": "problem"}, "No CeDesk ticket type"),
        (
            {"field": "notification_user", "value": ["agent_id", "Hi", "Body"]},
            "someone other than the requester",
        ),
        (
            {
                "field": "notification_user",
                "value": ["requester_id", "Hi", "{{ticket.id}}"],
            },
            "placeholders CeDesk doesn't have",
        ),
        (
            {
                "field": "notification_user",
                "value": ["requester_id", "Hi", "{% if ticket.id %}x{% endif %}"],
            },
            "template logic",
        ),
        ({"field": "assign_to_agent", "value": 9}, "action 'assign_to_agent'"),
        ({"field": "current_tags", "value": "bad/tag"}, "isn't a valid CeDesk tag"),
    ],
)
def test_refused_actions(action: dict[str, Any], reason: str) -> None:
    refused(trigger(actions=[action]), reason)


def test_all_and_any_real_conditions_are_refused() -> None:
    refused(
        trigger(
            all_=[
                {"field": "update_type", "value": "Create"},
                {"field": "status", "operator": "is", "value": "open"},
            ],
            any_=[{"field": "via_id", "operator": "is", "value": 4}],
        ),
        "both 'all' and 'any'",
    )


@pytest.mark.parametrize(
    ("conditions", "expected"),
    [
        (
            [
                {"field": "subject_includes_word", "operator": "includes", "value": "Refund"},
                {"field": "subject_includes_word", "operator": "includes", "value": "Late refund"},
            ],
            {"kind": "text_contains_any", "words": ["refund", "late"]},
        ),
        (
            [
                {"field": "status", "operator": "is", "value": "new"},
                {"field": "status", "operator": "is", "value": "pending"},
            ],
            {"kind": "status_in", "statuses": ["open", "pending"]},
        ),
        (
            [
                {"field": "via_id", "operator": "is", "value": 0},
                {"field": "via_id", "operator": "is", "value": 48},
                {"field": "via_id", "operator": "is", "value": 4},
            ],
            {"kind": "channel_in", "channels": ["web", "email"]},
        ),
    ],
)
def test_any_of_one_field_is_merged(
    conditions: list[dict[str, Any]], expected: dict[str, Any]
) -> None:
    assert draft(trigger(any_=conditions)).conditions == [expected]


def test_any_of_mixed_fields_is_refused() -> None:
    refused(
        trigger(
            any_=[
                {"field": "status", "operator": "is", "value": "open"},
                {"field": "via_id", "operator": "is", "value": 4},
            ]
        ),
        "mixes different conditions",
    )


def test_no_condition_gets_any_status_and_note() -> None:
    result = draft(trigger())
    assert result.conditions == [{"kind": "status_in", "statuses": ["open", "pending", "resolved"]}]
    assert result.notes == ["It has no condition, so the draft matches a ticket in any status."]


def test_email_html_is_stripped_and_subject_is_noted() -> None:
    result = draft(
        trigger(
            all_=[
                {"field": "update_type", "value": "Create"},
                {"field": "status", "operator": "is", "value": "open"},
            ],
            actions=[
                {
                    "field": "notification_user",
                    "value": [
                        "requester_id",
                        "A subject",
                        "<p>Hello {{ticket.requester.first_name}}</p><br><b>Update</b>",
                    ],
                }
            ],
        )
    )
    assert result.actions == [
        {"kind": "send_email", "body": "Hello {{customer.first_name}}\n\nUpdate"}
    ]
    assert result.notes == [
        "The email's HTML formatting was removed.",
        "The email's subject is not kept (CeDesk replies keep the ticket's subject).",
    ]


def test_email_cleanup_keeps_addresses_links_entities_and_lines() -> None:
    result = draft(
        trigger(
            actions=[
                {
                    "field": "notification_user",
                    "value": [
                        "requester_id",
                        "Update",
                        (
                            "Write <support@acme.com>&nbsp;&amp; wait"
                            '<div>Read <a href="https://acme.test/help?a=1&amp;b=2">help</a>'
                            "</div><ul><li>First</li><li>Second</li></ul>"
                        ),
                    ],
                }
            ]
        )
    )
    assert result.actions == [
        {
            "kind": "send_email",
            "body": (
                "Write <support@acme.com>\xa0& waitRead help "
                "(https://acme.test/help?a=1&b=2)\n\n- First\n\n- Second"
            ),
        }
    ]
    assert any("links are written as text (address)" in note for note in result.notes)


def test_email_link_whose_text_is_the_url_is_not_repeated() -> None:
    result = draft(
        trigger(
            actions=[
                {
                    "field": "notification_user",
                    "value": [
                        "requester_id",
                        "Update",
                        '<a href="https://acme.test">https://acme.test</a>',
                    ],
                }
            ]
        )
    )
    assert result.actions[0]["body"] == "https://acme.test"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<table><tr><td>Order</td><td>#1234</td></tr></table>", "Order\t#1234"),
        ("Before<hr>After", "Before\nAfter"),
        ("<ul><li>First</li></ul><ol><li>Second</li></ol>", "- First\n\n- Second"),
    ],
)
def test_email_cleanup_keeps_structural_separators(body: str, expected: str) -> None:
    result = draft(
        trigger(actions=[{"field": "notification_user", "value": ["requester_id", "", body]}])
    )
    assert result.actions[0]["body"] == expected


def test_email_cleanup_keeps_image_alt_or_notes_removal() -> None:
    result = draft(
        trigger(
            actions=[
                {
                    "field": "notification_user",
                    "value": [
                        "requester_id",
                        "",
                        '<img src="chart.png" alt="Sales chart"><img src="photo.png">',
                    ],
                }
            ]
        )
    )
    assert result.actions[0]["body"] == "Sales chart"
    assert "An image was removed." in result.notes


def test_quoted_phrase_is_one_word_and_noted() -> None:
    result = draft(
        trigger(
            all_=[
                {"field": "update_type", "value": "Create"},
                {
                    "field": "subject_includes_word",
                    "operator": "includes",
                    "value": 'Refund "Order Status" refund "order status"',
                },
            ]
        )
    )
    assert result.conditions == [{"kind": "text_contains_any", "words": ["refund", "order status"]}]
    assert "A quoted phrase is matched as written." in result.notes


def test_stray_quote_is_removed_and_noted() -> None:
    result = draft(
        trigger(
            all_=[
                {"field": "update_type", "value": "Create"},
                {
                    "field": "subject_includes_word",
                    "operator": "includes",
                    "value": 'refund "urgent',
                },
            ]
        )
    )
    assert result.conditions == [{"kind": "text_contains_any", "words": ["refund", "urgent"]}]
    assert "A stray quote mark was ignored." in result.notes


def test_lossy_status_mappings_are_noted_for_conditions_and_actions() -> None:
    result = draft(
        trigger(
            all_=[
                {"field": "update_type", "value": "Create"},
                {"field": "status", "operator": "is", "value": "new"},
            ],
            actions=[{"field": "status", "value": "closed"}],
        )
    )
    assert "Zendesk 'new' is treated as open." in result.notes
    assert "Zendesk 'closed' is treated as resolved." in result.notes


def test_fit_name_trims_cuts_and_suffixes_within_80_characters() -> None:
    taken: set[str] = set()
    assert fit_name(" X ", taken) == "X"
    assert fit_name("X", taken) == "X (2)"
    long = "a" * 80
    first = fit_name(long, taken)
    second = fit_name(long, taken)
    assert first == long
    assert second.endswith(" (2)") and len(second) == 80


def test_blank_title_and_inactive_trigger() -> None:
    result = draft(trigger(title="   ", active=False))
    assert result.title == "Zendesk trigger 42"
    assert not result.active


def test_summarize_automation_lines() -> None:
    result = summarize_automation(
        {
            "id": 7,
            "title": "Close old tickets",
            "active": False,
            "conditions": {
                "all": [{"field": "SOLVED", "operator": "greater_than", "value": 96}],
                "any": [{"field": "priority", "operator": "is", "value": "low"}],
            },
            "actions": [{"field": "status", "value": "closed"}],
        }
    )
    assert not result.active
    assert result.lines == [
        "when more than 96 hours since the ticket was solved",
        "or priority is low",
        "then status: closed",
    ]
    assert "Workflow wait step" in result.hint


def test_summarize_sla_supported_unsupported_and_seconds_fallback() -> None:
    result = summarize_sla(
        {
            "id": 8,
            "title": "Standard",
            "filter": {"all": [{"field": "type", "operator": "is", "value": "incident"}]},
            "policy_metrics": [
                {
                    "metric": "first_reply_time",
                    "priority": "high",
                    "target": 30,
                    "business_hours": True,
                },
                {
                    "metric": "total_resolution_time",
                    "priority": "normal",
                    "target_in_seconds": 7200,
                },
                {"metric": "next_reply_time", "priority": "low", "target": 60},
            ],
        }
    )
    assert result.lines == [
        "applies when type is incident",
        "first_reply_time for high: 30 minutes (business hours) -> CeDesk first reply target",
        "total_resolution_time for normal: 120 minutes -> CeDesk resolve target",
        "next_reply_time for low: 60 minutes -> no CeDesk equivalent",
    ]
    assert "SLA page" in result.hint


# Import plan Phase 7: automations as time_passed drafts where the timer maps exactly.


def _automation(timer: dict[str, Any], *rest: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": 70,
        "title": "Tag day-old tickets",
        "active": True,
        "conditions": {"all": [timer, *rest], "any": []},
        "actions": [{"field": "current_tags", "value": "day_old"}],
    }


def test_automation_hours_since_created_becomes_a_reviewed_draft() -> None:
    from cedesk.helpdesk.domain.rule_convert import convert_automation
    from cedesk.helpdesk.domain.rule_model import Draft, compatibility

    raw = _automation(
        {"field": "NEW", "operator": "greater_than", "value": "24"},
        {"field": "status", "operator": "is", "value": "open"},
    )
    item = convert_automation(raw, TARGETS)
    assert isinstance(item, Draft)
    assert item.event == "time_passed"
    assert item.timer == {"since": "created", "minutes": 1440, "unit": "hours"}
    assert item.conditions == [{"kind": "status_in", "statuses": ["open"]}]
    assert item.actions == [{"kind": "add_tag", "tag": "day_old"}]
    assert compatibility(item) == "review"


def test_automation_other_timers_stay_report_only_with_reasons() -> None:
    from cedesk.helpdesk.domain.rule_convert import convert_automation
    from cedesk.helpdesk.domain.rule_model import ReportOnly

    for timer, why in (
        ({"field": "SOLVED", "operator": "greater_than", "value": 96}, "was solved"),
        ({"field": "NEW", "operator": "less_than", "value": 5}, "uses 'less_than'"),
        ({"field": "NEW", "operator": "greater_than_business_hours", "value": 5}, "business"),
        ({"field": "NEW", "operator": "is", "value": "abc"}, "whole number"),
    ):
        item = convert_automation(_automation(timer), TARGETS)
        assert isinstance(item, ReportOnly), timer
        assert any(line.startswith("not converted:") and why in line for line in item.lines), (
            item.lines
        )


def test_trigger_webhook_with_credential_is_refused() -> None:
    raw = {
        "id": 5, "title": "Hook", "active": True,
        "conditions": {"all": [{"field": "update_type", "value": "Create"}], "any": []},
        "actions": [{"field": "notification_webhook",
                     "value": ["https://u:p@hooks.example.com/x", "{}"]}],
    }  # fmt: skip
    item = convert_trigger(raw, TARGETS)
    assert isinstance(item, Refused)
    assert "contains a credential" in item.reasons[0]


# Final pre-push review


def test_a_customer_replied_draft_notes_the_statuses_it_runs_in() -> None:
    replied = draft(trigger(all_=[{"field": "update_type", "value": "Change"},
                                  {"field": "comment_is_public", "value": True},
                                  {"field": "requester_id", "operator": "is",
                                   "value": "current_user"}]))  # fmt: skip
    assert replied.event == "customer_replied"
    assert any("Open or Pending" in n for n in replied.notes)


def test_an_automation_report_never_shows_a_webhook_target_or_secret() -> None:
    secret = "https://user:pw@hooks.example.com/services/T0/B0/XyZsecret123"
    raw = {"id": 7, "title": "Ping", "active": True,
           "conditions": {"all": [{"field": "status", "operator": "is", "value": "open"}]},
           "actions": [{"field": "notification_target", "value": ["5", secret]},
                       {"field": "notification_webhook",
                        "value": ["01H", '{"api_token":"abc","password":"hunter2"}']}]}  # fmt: skip
    text = repr(summarize_automation(raw))
    for leaked in ("pw@", "XyZsecret123", "hunter2", "abc"):
        assert leaked not in text, leaked
