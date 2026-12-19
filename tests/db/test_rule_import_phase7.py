"""Import plan Phase 7: Freshdesk automation rules, Zendesk automations as timers, the
Zendesk rules file, through the real API with RLS on. Every path saves DISABLED drafts in
the Sandbox only; counts add up to the source total; no credential is copied."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.imports import SourceRules
from tests.db import test_rule_import as base
from tests.db.helpers import Sm, ok

pytestmark = pytest.mark.db

im = base.im
FIXTURES = Path(__file__).parents[1] / "fixtures" / "imports" / "freshdesk"
SECRET = "sk_live_abcdef123456"
DAY_OLD = {
    "id": 70,
    "title": "Tag day-old tickets",
    "active": True,
    "conditions": {"all": [{"field": "NEW", "operator": "greater_than", "value": "24"}],
                   "any": []},
    "actions": [{"field": "current_tags", "value": "day_old"}],
}  # fmt: skip
OLD_SOLVED = {
    "id": 71,
    "title": "Close solved",
    "active": True,
    "conditions": {"all": [{"field": "SOLVED", "operator": "greater_than", "value": 96}]},
    "actions": [{"field": "status", "value": "closed"}],
}


def typed() -> list[tuple[str, Mapping[str, Any]]]:
    out: list[tuple[str, Mapping[str, Any]]] = []
    for kind, name in (
        ("ticket_creation", "automations_1.json"),
        ("hourly", "automations_3.json"),
        ("ticket_update", "automations_4.json"),
    ):
        data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
        out += [(kind, r) for r in (data["rules"] if isinstance(data, dict) else data)]
    return out


class FreshRules(base.Fake):
    source = "freshdesk"

    async def rules(self) -> SourceRules:
        return SourceRules([], [], [], {"5": "Billing"}, None, typed=typed(),
                           platform="Freshdesk")  # fmt: skip


class ZendeskRules(base.Fake):
    def __init__(self, triggers: Sequence[Mapping[str, Any]],
                 automations: Sequence[Mapping[str, Any]]) -> None:  # fmt: skip
        super().__init__()
        self.t, self.a = list(triggers), list(automations)

    async def rules(self) -> SourceRules:
        return SourceRules(self.t, self.a, [], {"g1": "Billing"})


async def sandbox_rules(sm: Sm, ws: Any) -> list[dict[str, Any]]:
    rows = await base.sql(sm, ws, "SELECT config FROM hd_sandbox")
    return list(rows[0]["config"]["rules"]) if rows else []


def adds_up(report: Mapping[str, Any], total: int) -> None:
    assert report["source_total"] == total == len(report["items"])
    assert sum(report["totals"].values()) == total


async def test_freshdesk_rules_preview_then_disabled_drafts(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, conn = await base.setup(im, app_sessionmaker, FreshRules())
    preview = await base.import_rules(im, w, conn, preview=True)
    adds_up(preview, 8)
    assert await sandbox_rules(app_sessionmaker, w["ws"]) == []
    by_id = {i["source_id"]: i for i in preview["items"]}
    assert by_id["101"]["outcome"] == "would_create" and by_id["101"]["kind"] == "ticket_creation"
    assert by_id["301"]["kind"] == "hourly" and by_id["301"]["compatibility"] == "review"
    assert by_id["401"]["kind"] == "ticket_update" and by_id["401"]["outcome"] == "would_create"
    for refused in ("103", "104", "302", "402"):
        assert by_id[refused]["outcome"] == "cannot_convert", refused
        assert by_id[refused]["compatibility"] == "unsupported" and by_id[refused]["reasons"]
    # The source rule is shown as it was, with the credential removed.
    assert by_id["103"]["original"]["actions"][0]["auth_header"] == "[removed]"
    assert by_id["103"]["original"]["actions"][0]["url"] == "[removed]"

    saved = await base.import_rules(im, w, conn, preview=False)
    adds_up(saved, 8)
    assert saved["totals"]["draft_created"] == 4 and saved["totals"]["cannot_convert"] == 4
    drafts = await sandbox_rules(app_sessionmaker, w["ws"])
    assert len(drafts) == 4
    assert not any(d["enabled"] for d in drafts)  # zero enabled, ever
    timer = next(d for d in drafts if d["event"] == "time_passed")
    assert timer["timer"] == {"since": "created", "minutes": 2880, "unit": "hours"}
    assert await base.live_rules(im, w) == []  # nothing live
    stored = json.dumps(await base.sql(app_sessionmaker, w["ws"], "SELECT config FROM hd_sandbox"),
                        default=str)  # fmt: skip
    assert SECRET not in stored and SECRET not in json.dumps(saved)

    again = await base.import_rules(im, w, conn, preview=False)
    adds_up(again, 8)
    assert again["totals"]["already_exists"] == 4 and again["totals"]["draft_created"] == 0
    assert len(await sandbox_rules(app_sessionmaker, w["ws"])) == 4


async def test_zendesk_automation_timer_draft_and_report_only(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    w, conn = await base.setup(
        im, app_sessionmaker, ZendeskRules([base.trigger(1)], [DAY_OLD, OLD_SOLVED])
    )
    report = await base.import_rules(im, w, conn, preview=False)
    adds_up(report, 3)
    kinds = {i["source_id"]: (i["kind"], i["outcome"]) for i in report["items"]}
    assert kinds == {
        "1": ("trigger", "draft_created"),
        "70": ("automation", "draft_created"),
        "71": ("automation", "report_only"),
    }
    drafts = await sandbox_rules(app_sessionmaker, w["ws"])
    assert [d["enabled"] for d in drafts] == [False, False]
    assert drafts[1]["event"] == "time_passed" and drafts[1]["timer"]["minutes"] == 1440


async def test_zendesk_file_matches_the_api_path(im: AsyncClient, app_sessionmaker: Sm) -> None:
    triggers = [base.trigger(1), base.trigger(2, "Second")]
    w, conn = await base.setup(im, app_sessionmaker, ZendeskRules(triggers, [DAY_OLD]))
    api = await base.import_rules(im, w, conn, preview=True)
    body = json.dumps({"triggers": triggers, "automations": [DAY_OLD]})
    file = ok(
        await im.post(
            f"{base.I}/rule-files/zendesk", headers={**w["admin"], "content-type":
            "application/json"}, params={"preview": "true"}, content=body,
        )
    )  # fmt: skip
    strip = lambda r: [(i["kind"], i["source_id"], i["outcome"], i["name"]) for i in r["items"]]  # noqa: E731
    assert strip(file) == strip(api)
    adds_up(file, 3)
    assert await sandbox_rules(app_sessionmaker, w["ws"]) == []

    saved = ok(
        await im.post(
            f"{base.I}/rule-files/zendesk", headers={**w["admin"], "content-type":
            "application/json"}, params={"preview": "false"}, content=body,
        )
    )  # fmt: skip
    assert saved["totals"]["draft_created"] == 3
    assert not any(d["enabled"] for d in await sandbox_rules(app_sessionmaker, w["ws"]))


async def test_zendesk_file_refusals(im: AsyncClient, app_sessionmaker: Sm) -> None:
    w, _ = await base.setup(im, app_sessionmaker)
    url = f"{base.I}/rule-files/zendesk"
    head = {**w["admin"], "content-type": "application/json"}
    assert (await im.post(url, headers=head, content=b"not json")).status_code == 422
    assert (await im.post(url, headers=head, content=b'{"views": []}')).status_code == 422
    agent = await im.post(url, headers={**w["asha"], "content-type": "application/json"},
                          content=b'{"triggers": []}')  # fmt: skip
    assert agent.status_code == 403
    big = b'{"triggers": [' + b" " * (5 * 1024 * 1024) + b"]}"
    assert (await im.post(url, headers=head, content=big)).status_code == 413
