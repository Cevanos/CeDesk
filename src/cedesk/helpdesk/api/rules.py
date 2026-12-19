"""Automation rules (md W15, W16; feature-gap plan 5.1, 5.5): Settings > Rules, Admin only
(the `settings` right), with test mode."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep, require_settings
from cedesk.helpdesk.api.replays import ReplayOut, TicketReplayBody, replay_out
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.api.workflow_schemas import (
    Actions,
    Conditions,
    RuleEvent,
    RuleIn,
    RuleName,
    RuleOrderBody,
    RuleOut,
    RulePatch,
    RuleTimer,
)
from cedesk.helpdesk.service import replay, rules
from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.rules import RuleTest, RuleView

router = APIRouter(tags=["rules"], dependencies=[Depends(require_settings)])


def _out(view: RuleView) -> RuleOut:
    return RuleOut.model_validate({**dict(view.row), "problems": view.problems})


@router.get("/rules", response_model=list[RuleOut], summary="All rules in run order (Admin)")
async def list_rules(caller: CallerDep, sm: SessionmakerDep) -> list[RuleOut]:
    return [_out(v) for v in await rules.list_rules(sm, caller)]


@router.post(
    "/rules",
    response_model=RuleOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add a rule; it runs after the others (Admin)",
)
async def create_rule(body: RuleIn, caller: CallerDep, sm: SessionmakerDep) -> RuleOut:
    view = await rules.create_rule(
        sm,
        caller,
        name=body.name,
        enabled=body.enabled,
        event=body.event,
        conditions=body.conditions,
        actions=body.actions,
        max_runs_per_hour=body.max_runs_per_hour,
        max_runs_per_day=body.max_runs_per_day,
        timer=body.timer.model_dump() if body.timer else None,
    )
    return _out(view)


class RuleDraft(Body):
    name: RuleName = "Test"
    event: RuleEvent
    conditions: Conditions
    actions: Actions
    timer: RuleTimer | None = None


class RuleTestBody(Body):
    ticket_id: UUID = Field(description="The ticket to try it on. Nothing on it changes.")
    rule: RuleDraft | None = Field(
        default=None,
        description="An unsaved rule (POST /rules/test only): what the editor holds now.",
    )


class ConditionCheck(BaseModel):
    condition: dict[str, Any]
    matched: bool
    reason: str = Field(
        description='What the ticket has, in plain words (for example "the ticket is not '
        'snoozed"): the fact behind the verdict.',
    )


class ActionCheck(BaseModel):
    action: dict[str, Any]
    would: str | None = Field(
        description='What it would write, e.g. "Tag vip"; null: it would change nothing.'
    )


class TimerCheckOut(BaseModel):
    state: str = Field(
        description="ineligible (resolved, merged or imported), no_moment (nothing to count "
        "from), before_active (the moment is older than the rule's active_since, or the rule "
        "is off), not_due, ran (already ran or was given up for this moment), or due."
    )
    reason: str = Field(description="The same, in plain words.")
    timer: str = Field(description="The timer in words, e.g. 3 minutes after our last reply.")
    anchor_at: datetime | None = Field(description="The moment it counts from.")
    due_at: datetime | None = Field(description="When it is due (on or after).")


class RuleTestOut(BaseModel):
    rule_name: str
    event: str
    matched: bool = Field(description="Every condition matched, so the actions would run.")
    conditions: list[ConditionCheck]
    actions: list[ActionCheck] = Field(description="Empty when it did not match.")
    blocked: str | None = Field(
        description="A saved rule only: the safeguard that would stop it now (loop, per "
        "ticket, hourly or daily limit), else null."
    )
    ticket_after: dict[str, Any] = Field(
        description="The ticket as the actions would leave it: status, priority, type_id, "
        "team_id, tags, snoozed, followers."
    )
    timer: TimerCheckOut | None = Field(
        default=None,
        description="A time_passed rule only: where its timer stands on this ticket now, "
        "e.g. not due yet, the customer wrote after our last reply, or it already ran for "
        "this moment. The rule runs once its state is `due` and `matched` is true.",
    )


def _test_out(t: RuleTest) -> RuleTestOut:
    return RuleTestOut.model_validate(t.__dict__)


@router.post(
    "/rules/test",
    response_model=RuleTestOut,
    summary="Test mode: try an unsaved rule on a ticket; changes and sends nothing (Admin)",
)
async def test_draft(body: RuleTestBody, caller: CallerDep, sm: SessionmakerDep) -> RuleTestOut:
    if body.rule is None:
        raise Invalid("Send the rule to test (or use POST /rules/{id}/test).")
    return _test_out(
        await rules.test_rule(sm, caller, body.ticket_id, draft=body.rule.model_dump())
    )


@router.post(
    "/rules/{rule_id}/test",
    response_model=RuleTestOut,
    summary="Test mode: try a saved rule on a ticket; changes and sends nothing (Admin)",
)
async def test_saved(
    rule_id: UUID, body: RuleTestBody, caller: CallerDep, sm: SessionmakerDep
) -> RuleTestOut:
    return _test_out(await rules.test_rule(sm, caller, body.ticket_id, rule_id=rule_id))


class RuleReplayBody(TicketReplayBody):
    rule: RuleDraft | None = Field(
        default=None,
        description="An unsaved rule (POST /rules/replay only): what the editor holds now.",
    )


@router.post(
    "/rules/replay",
    response_model=ReplayOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Replay: try an unsaved rule on past tickets; changes and sends nothing (Admin)",
    description="The worker tries it on the newest `ticket_limit` tickets; follow it with "
    "GET /replays/{id}. 409 while another replay is queued or running.",
)
async def replay_draft(body: RuleReplayBody, caller: CallerDep, sm: SessionmakerDep) -> ReplayOut:
    if body.rule is None:
        raise Invalid("Send the rule to replay (or use POST /rules/{id}/replay).")
    return replay_out(
        await replay.start_rule(
            sm,
            caller,
            ticket_limit=body.ticket_limit,
            draft=body.rule.model_dump(),
            include_resolved=body.include_resolved,
        )
    )


@router.post(
    "/rules/{rule_id}/replay",
    response_model=ReplayOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Replay: try a saved rule on past tickets; changes and sends nothing (Admin)",
    description="As saved now, on or off. Follow it with GET /replays/{id}. 409 while "
    "another replay is queued or running.",
)
async def replay_saved(
    rule_id: UUID, body: TicketReplayBody, caller: CallerDep, sm: SessionmakerDep
) -> ReplayOut:
    return replay_out(
        await replay.start_rule(
            sm,
            caller,
            ticket_limit=body.ticket_limit,
            rule_id=rule_id,
            include_resolved=body.include_resolved,
        )
    )


@router.put(
    "/rules/order",
    response_model=list[RuleOut],
    summary="Set the run order: every rule id once (Admin)",
)
async def reorder_rules(
    body: RuleOrderBody, caller: CallerDep, sm: SessionmakerDep
) -> list[RuleOut]:
    return [_out(v) for v in await rules.reorder_rules(sm, caller, body.ids)]


@router.patch(
    "/rules/{rule_id}",
    response_model=RuleOut,
    summary="Rename, switch on or off, or change what it checks and does (Admin)",
)
async def change_rule(
    rule_id: UUID, body: RulePatch, caller: CallerDep, sm: SessionmakerDep
) -> RuleOut:
    view = await rules.change_rule(
        sm,
        caller,
        rule_id,
        name=body.name,
        enabled=body.enabled,
        event=body.event,
        conditions=body.conditions,
        actions=body.actions,
        max_runs_per_hour=body.max_runs_per_hour,
        max_runs_per_day=body.max_runs_per_day,
        timer=(
            (body.timer.model_dump() if body.timer else None)
            if "timer" in body.model_fields_set
            else rules.KEEP
        ),
    )
    return _out(view)


@router.delete(
    "/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a rule (Admin)"
)
async def delete_rule(rule_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await rules.delete_rule(sm, caller, rule_id)
