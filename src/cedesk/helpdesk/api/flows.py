"""Workflows (feature-gap plan 5.2, 5.3): the visual builder's flows, its palette, test
mode and the automation run log. Settings > Automation, for the people who manage rules
(the `settings` right); a workflow that calls a webhook is an Admin's."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field, model_validator

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep, require_settings
from cedesk.helpdesk.api.replays import ReplayBody, ReplayOut, replay_out
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.api.workflow_schemas import PerDay, PerHour, RuleName
from cedesk.helpdesk.domain import paging
from cedesk.helpdesk.service import flows, replay, run_log
from cedesk.helpdesk.service.errors import Invalid
from cedesk.helpdesk.service.flows import FlowTest, FlowView

router = APIRouter(tags=["automation"], dependencies=[Depends(require_settings)])

GRAPH_HELP = (
    'The builder\'s graph: {"nodes": [...], "edges": [...]}. Node types: trigger '
    '({"id", "type": "trigger", "event"}), condition ({"conditions": [...]}, leaves by yes or '
    'no), action ({"action": {...}}, one rule action), wait ({"minutes": 1-43200, "until": '
    '"customer_replied"?}: next; with until: replied or timeout). Edges: {"from", "to", '
    '"when"}. One trigger, every node reachable, at most one edge per way out, no loop '
    "without a wait, at most 50 nodes and 100 edges. A node may carry position and label "
    "for the canvas. GET /automation/catalog lists every kind with its parameters."
)
Graph = Annotated[dict[str, Any], Field(description=GRAPH_HELP)]


class FlowIn(Body):
    name: RuleName
    graph: Graph
    enabled: bool = Field(default=False, description="Workflows start turned off.")
    max_runs_per_hour: PerHour = 1000
    max_runs_per_day: PerDay = 10000


class FlowPatch(Body):
    """Send only what changes. A new graph is a new version; turning it off cancels its
    waiting runs."""

    name: RuleName | None = None
    graph: Graph | None = None
    enabled: bool | None = None
    max_runs_per_hour: PerHour | None = None
    max_runs_per_day: PerDay | None = None

    @model_validator(mode="after")
    def no_nulls(self) -> Self:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        return self


class FlowOut(BaseModel):
    id: UUID
    name: str
    enabled: bool
    trigger: str = Field(description="The trigger node's event.")
    version: int = Field(description="Goes up by one each time the graph changes.")
    graph: dict[str, Any] = Field(description="As stored: checked, edges always with `when`.")
    max_runs_per_hour: int
    max_runs_per_day: int
    waiting_runs: int = Field(description="Runs of this workflow waiting on a wait step now.")
    problems: list[str] = Field(description="What to fix, e.g. its team was deleted.")
    created_by: UUID | None
    created_by_name: str | None
    created_at: datetime
    updated_at: datetime


class FlowVersionOut(BaseModel):
    version: int
    graph: dict[str, Any]
    created_at: datetime
    created_by_name: str | None


class ValidateBody(Body):
    graph: Graph


class ValidateOut(BaseModel):
    valid: bool
    trigger: str | None
    error: str | None = Field(description="The first problem found, for the canvas to show.")


class FlowTestBody(Body):
    ticket_id: UUID = Field(description="The ticket to try it on. Nothing on it changes.")
    graph: Graph | None = Field(
        default=None, description="An unsaved graph (POST /flows/test only)."
    )


class StepOut(BaseModel):
    node: str
    type: str
    outcome: str = Field(
        description="condition: yes or no; action: done or no change; wait: waiting (in the "
        "run log also next, replied or timeout when it went on)."
    )
    said: str | None = None
    reason: str | None = Field(
        default=None,
        description="Test mode, a condition that said no: what the ticket has instead (for "
        'example "the ticket is not snoozed").',
    )


class WaitOut(BaseModel):
    node: str
    minutes: int
    until_reply: bool
    resume_at: datetime


class FlowTestOut(BaseModel):
    trigger: str
    steps: list[StepOut] = Field(description="The path it would take, until its first wait.")
    would_wait: WaitOut | None
    stopped: str | None = Field(description="Too many steps or waits; null when fine.")
    blocked: str | None = Field(description="A saved workflow only: the safeguard that would "
                                "stop it now, else null.")  # fmt: skip
    ticket_after: dict[str, Any]


def _out(view: FlowView) -> FlowOut:
    return FlowOut.model_validate({**dict(view.row), "problems": view.problems})


def _test_out(t: FlowTest) -> FlowTestOut:
    return FlowTestOut.model_validate(t.__dict__)


@router.get(
    "/automation/catalog",
    summary="The builder's palette: triggers, conditions, actions, node types (Admin)",
)
async def catalog(caller: CallerDep) -> dict[str, Any]:
    return flows.catalog(caller)


@router.get("/flows", response_model=list[FlowOut], summary="Every workflow, by name (Admin)")
async def list_flows(caller: CallerDep, sm: SessionmakerDep) -> list[FlowOut]:
    return [_out(v) for v in await flows.list_flows(sm, caller)]


@router.post(
    "/flows",
    response_model=FlowOut,
    status_code=status.HTTP_201_CREATED,
    summary="Save a new workflow; it starts turned off unless enabled is sent (Admin)",
)
async def create_flow(body: FlowIn, caller: CallerDep, sm: SessionmakerDep) -> FlowOut:
    view = await flows.create_flow(
        sm, caller, name=body.name, graph=body.graph, enabled=body.enabled,
        max_runs_per_hour=body.max_runs_per_hour, max_runs_per_day=body.max_runs_per_day,
    )  # fmt: skip
    return _out(view)


@router.post(
    "/flows/validate",
    response_model=ValidateOut,
    summary="Check a graph while it is drawn (shape only; nothing saved) (Admin)",
)
async def validate(body: ValidateBody, caller: CallerDep) -> ValidateOut:
    trigger, error = flows.validate(caller, body.graph)
    return ValidateOut(valid=error is None, trigger=trigger, error=error)


@router.post(
    "/flows/test",
    response_model=FlowTestOut,
    summary="Test mode: try an unsaved graph on a ticket; changes and sends nothing (Admin)",
)
async def test_draft(body: FlowTestBody, caller: CallerDep, sm: SessionmakerDep) -> FlowTestOut:
    if body.graph is None:
        raise Invalid("Send the graph to test (or use POST /flows/{id}/test).")
    return _test_out(await flows.test_flow(sm, caller, body.ticket_id, graph=body.graph))


@router.get("/flows/{flow_id}", response_model=FlowOut, summary="One workflow (Admin)")
async def get_flow(flow_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> FlowOut:
    return _out(await flows.get_flow(sm, caller, flow_id))


@router.patch(
    "/flows/{flow_id}",
    response_model=FlowOut,
    summary="Rename, turn on or off, change the graph (a new version) or the limits (Admin)",
)
async def change_flow(
    flow_id: UUID, body: FlowPatch, caller: CallerDep, sm: SessionmakerDep
) -> FlowOut:
    view = await flows.change_flow(
        sm, caller, flow_id, name=body.name, graph=body.graph, enabled=body.enabled,
        max_runs_per_hour=body.max_runs_per_hour, max_runs_per_day=body.max_runs_per_day,
    )  # fmt: skip
    return _out(view)


@router.delete(
    "/flows/{flow_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a workflow; its waiting runs are cancelled (Admin)",
)
async def delete_flow(flow_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> None:
    await flows.delete_flow(sm, caller, flow_id)


@router.get(
    "/flows/{flow_id}/versions",
    response_model=list[FlowVersionOut],
    summary="Every graph the workflow has had, newest first (Admin)",
)
async def versions(flow_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> list[FlowVersionOut]:
    return [
        FlowVersionOut.model_validate(dict(r)) for r in await flows.versions(sm, caller, flow_id)
    ]


@router.post(
    "/flows/{flow_id}/versions/{version}/restore",
    response_model=FlowOut,
    summary="Go back to an older graph: saved as a new version (Admin; audited)",
    description="History is never rewritten: the older graph becomes the next version. Runs "
    "waiting on a wait step carry on with the version they started on. 404 for a version "
    "the workflow never had; 409 when it is the current graph already.",
)
async def restore_version(
    flow_id: UUID, version: int, caller: CallerDep, sm: SessionmakerDep
) -> FlowOut:
    return _out(await flows.restore(sm, caller, flow_id, version))


class FlowReplayBody(ReplayBody):
    version: int | None = Field(
        default=None, ge=1, description="A version to try (GET /flows/{id}/versions); "
        "null: the current one.",
    )  # fmt: skip


@router.post(
    "/flows/{flow_id}/replay",
    response_model=ReplayOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Replay: try a workflow version on past tickets; changes and sends nothing (Admin)",
    description="Each ticket is walked up to the workflow's first wait (counted as "
    "would_wait). Follow it with GET /replays/{id}. 409 while another replay is queued or "
    "running.",
)
async def replay_flow(
    flow_id: UUID, body: FlowReplayBody, caller: CallerDep, sm: SessionmakerDep
) -> ReplayOut:
    return replay_out(
        await replay.start_flow(
            sm, caller, flow_id, ticket_limit=body.ticket_limit, version=body.version
        )
    )


@router.post(
    "/flows/{flow_id}/test",
    response_model=FlowTestOut,
    summary="Test mode: try a saved workflow on a ticket; changes and sends nothing (Admin)",
)
async def test_saved(
    flow_id: UUID, body: FlowTestBody, caller: CallerDep, sm: SessionmakerDep
) -> FlowTestOut:
    return _test_out(await flows.test_flow(sm, caller, body.ticket_id, flow_id=flow_id))


# The run log


RunState = Literal["done", "waiting", "cancelled", "blocked", "failed"]


class RunEmailOut(BaseModel):
    message_id: UUID = Field(description="The reply on the ticket.")
    status: str = Field(description="pending (queued or retrying), sent, failed or bounced.")
    attempts: int
    error: str | None = Field(default=None, description="The last sending error.")
    sent_at: datetime | None = None
    bounced_at: datetime | None = None
    bounce_status: str | None = Field(default=None, description="E.g. 5.1.1.")
    bounce_reason: str | None = Field(default=None, description="The mail server's reason.")


class RunOut(BaseModel):
    id: UUID
    kind: str = Field(description="rule or flow.")
    rule_id: UUID | None = Field(description="Null for a flow, or once the rule was deleted.")
    flow_id: UUID | None
    flow_version: int | None
    name: str = Field(description="The rule's or workflow's name when it ran.")
    ticket_id: UUID
    ticket_number: int
    trigger: str
    state: str = Field(description="done, waiting, cancelled, blocked or failed.")
    result: str = Field(description="What it did, why it was blocked or stopped.")
    steps: list[StepOut]
    error: str | None
    depth: int = Field(description="Loop depth: 1, or more when an automation's email or "
                       "snooze led to this event.")  # fmt: skip
    node_id: str | None = Field(description="Waiting runs: the wait node.")
    until_reply: bool
    resume_at: datetime | None = Field(description="Waiting runs: when it goes on at the latest.")
    anchor_at: datetime | None = Field(
        default=None,
        description="A time_passed rule's run: the moment its timer counted from (our last "
        "reply, the customer's unanswered message, or the ticket's creation).",
    )
    emails: list[RunEmailOut] = Field(
        default_factory=list,
        description="A rule run: the replies it queued and how each was delivered.",
    )
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class RunPageOut(BaseModel):
    runs: list[RunOut]
    next_cursor: str | None


def _run(row: Any) -> RunOut:
    data = dict(row)
    data["kind"] = "flow" if data["flow_version"] is not None else "rule"
    data["steps"] = [
        {"node": x.get("node", ""), "type": x.get("type", "action"),
         "outcome": x.get("outcome", ""), "said": x.get("said")}
        for x in data["steps"]
    ]  # fmt: skip
    return RunOut.model_validate(data)


@router.get(
    "/automation/runs",
    response_model=RunPageOut,
    summary="The run log, newest first; kept 30 days (Admin)",
)
async def list_runs(
    caller: CallerDep,
    sm: SessionmakerDep,
    rule_id: UUID | None = None,
    flow_id: UUID | None = None,
    ticket_id: UUID | None = None,
    state: RunState | None = None,
    trigger: Annotated[str | None, Query(max_length=40)] = None,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
    limit: Annotated[int, Query(ge=1, le=paging.MAX_LIMIT)] = paging.DEFAULT_LIMIT,
) -> RunPageOut:
    page = await run_log.list_runs(
        sm, caller, rule_id=rule_id, flow_id=flow_id, ticket_id=ticket_id, state=state,
        trigger=trigger, cursor=cursor, limit=limit,
    )  # fmt: skip
    return RunPageOut(runs=[_run(r) for r in page.runs], next_cursor=page.next_cursor)


class FailedConditionOut(BaseModel):
    condition: str = Field(description="The condition's kind, e.g. contact_field or status_in.")
    why: str = Field(description='What the ticket had, in plain words ("the ticket is pending"). '
                     "Never message text.")  # fmt: skip


class RuleCheckEntryOut(BaseModel):
    rule_id: UUID
    name: str = Field(description="The rule's name when it was checked.")
    current_name: str | None = Field(description="Its name now; null once it was deleted.")
    order: int = Field(description="Its place among the enabled rules for the event (from 1).")
    outcome: Literal["ran", "no_change", "blocked", "no_match"]
    reason: str | None = Field(description="blocked: the safeguard that stopped it.")
    failed: list[FailedConditionOut] = Field(description="no_match: the conditions that failed.")


class RuleCheckOut(BaseModel):
    id: UUID
    event: str
    checked_at: datetime
    entries: list[RuleCheckEntryOut]


@router.get(
    "/tickets/{ticket_id}/rule-checks",
    response_model=list[RuleCheckOut],
    summary="Why each rule ran or didn't on a ticket, per event; kept 30 days (Admin)",
    description="Newest first, the last 20 events that had enabled rules. Every enabled rule "
    "is listed in run order: ran, no_change (it matched, nothing to change), blocked (with "
    "the reason) or no_match (with each failed condition and what the ticket had). "
    "Workflows are in the run log, not here. 404 when the ticket doesn't exist.",
)
async def rule_checks(
    ticket_id: UUID, caller: CallerDep, sm: SessionmakerDep
) -> list[RuleCheckOut]:
    rows = await run_log.rule_checks(sm, caller, ticket_id)
    return [RuleCheckOut.model_validate(r) for r in rows]


@router.get("/automation/runs/{run_id}", response_model=RunOut, summary="One run (Admin)")
async def get_run(run_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> RunOut:
    return _run(await run_log.get_run(sm, caller, run_id))


@router.post(
    "/automation/runs/{run_id}/cancel",
    response_model=RunOut,
    summary="Stop a waiting workflow run (Admin)",
)
async def cancel_run(run_id: UUID, caller: CallerDep, sm: SessionmakerDep) -> RunOut:
    return _run(await run_log.cancel_run(sm, caller, run_id))
