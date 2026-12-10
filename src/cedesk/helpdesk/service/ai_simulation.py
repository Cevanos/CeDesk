"""Test autonomy before switching it on (AI-native plan Feature W2). Rules in
domain/simulation.py.

- `start` (`manage_ai`, locked without Cevanos like the rest of the AI layer, D10): the
  proposed settings for one or more kinds, over the last 1 to 30 days. Kinds not given are
  tested at their saved level. The settings are stored whole when the test starts, so a
  change on the autonomy page meanwhile doesn't change the result. One test queued or
  running per workspace (409).
- The worker (`run_due`, every tick) goes through the stored AI actions in pages of 500,
  saving the counts and samples after each page. No Cevanos call and no credits: it
  doesn't go through the AI job queue, and it changes nothing.
- `get` / `cancel`: never locked (reading a result needs no Cevanos).
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.cevanos_client import Cevanos
from cedesk.db import workspace_session
from cedesk.helpdesk.domain import autonomy as autonomy_rules
from cedesk.helpdesk.domain import guardrails as rails_rules
from cedesk.helpdesk.domain import simulation as rules
from cedesk.helpdesk.domain.ai_features import Feature
from cedesk.helpdesk.domain.ai_log import Kind
from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.repo import ai as ai_repo
from cedesk.helpdesk.repo import auth as auth_repo
from cedesk.helpdesk.repo import simulation as repo
from cedesk.helpdesk.service import ai_admin, ai_gate
from cedesk.helpdesk.service.auth import Sessionmaker
from cedesk.helpdesk.service.errors import Conflict, Invalid, NotFound

logger = logging.getLogger("cedesk.ai")

BUSY = "An autonomy test is already running in this workspace. Wait for it, or cancel it."
NOT_FOUND = "Autonomy test not found."
FINISHED = "This autonomy test has already finished."
PAGES_PER_PASS = 10  # 5,000 actions per worker tick


async def start(
    sm: Sessionmaker,
    cevanos: Cevanos | None,
    caller: Caller,
    *,
    settings: dict[str, Any],
    days: int = rules.DAYS_DEFAULT,
) -> RowMapping:
    ai_admin.can_manage(caller)
    try:
        days = rules.check_days(days)
        proposed = rules.parse_proposed(settings)
    except rules.BadSimulation as exc:
        raise Invalid(str(exc)) from None
    end = datetime.now(UTC)
    try:
        async with workspace_session(sm, caller.workspace_id) as s:
            await ai_gate.require(s, cevanos, caller, Feature.simulation)
            if await repo.active(s) is not None:
                raise Conflict(BUSY)
            whole: rules.Settings = {}
            stored = {r["kind"]: r for r in await ai_repo.autonomy_rows(s)}
            for kind in Kind:
                row = stored.get(kind.value)
                whole[kind] = rules.KindSetting(
                    autonomy_rules.Level[row["level"]] if row else autonomy_rules.DEFAULT,
                    autonomy_rules.parse_limits(row["limits"] if row else None),
                )
            whole.update(proposed)
            simulation_id = await repo.insert(
                s, caller.workspace_id, settings=rules.dump(whole),
                period_start=end - timedelta(days=days), period_end=end,
                created_by=caller.member_id,
            )  # fmt: skip
            found = await repo.get(s, simulation_id)
    except IntegrityError as exc:  # two Admins at the same moment: the unique index
        raise Conflict(BUSY) from exc
    assert found is not None
    return found


async def get(sm: Sessionmaker, caller: Caller, simulation_id: UUID) -> RowMapping:
    ai_admin.can_manage(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        found = await repo.get(s, simulation_id)
    if found is None:
        raise NotFound(NOT_FOUND)
    return found


async def cancel(sm: Sessionmaker, caller: Caller, simulation_id: UUID) -> RowMapping:
    ai_admin.can_manage(caller)
    async with workspace_session(sm, caller.workspace_id) as s:
        if await repo.get(s, simulation_id) is None:
            raise NotFound(NOT_FOUND)
        if not await repo.cancel(s, simulation_id):
            raise Conflict(FINISHED)
        found = await repo.get(s, simulation_id)
    assert found is not None
    return found


# The worker


def _stored(row: RowMapping) -> rules.Stored:
    facts = None
    if row["t_id"] is not None:
        facts = autonomy_rules.Facts(
            vip=bool(row["vip"]), sentiment=row["sentiment"],
            first_contact=bool(row["first_contact"]),
            reopen_count=int(row["reopen_count"] or 0), team_id=row["team_id"],
        )  # fmt: skip
    return rules.Stored(
        id=row["id"], kind=str(row["kind"]), state=str(row["state"]), autonomy=row["autonomy"],
        confidence=float(row["confidence"]) if row["confidence"] is not None else None,
        proposed=row["proposed"], outcome=row["outcome"], created_at=row["created_at"],
        ticket_id=row["ticket_id"], number=row["number"], facts=facts,
    )  # fmt: skip


async def _page(s: AsyncSession, simulation_id: UUID) -> bool:
    """One page, in the caller's transaction. True when the test is over."""
    row = await repo.lock_running(s, simulation_id)
    if row is None:  # cancelled
        return True
    settings = rules.load(row["settings"])
    rails = rails_rules.parse(await ai_repo.guardrails(s))
    tally = rules.Tally.of(row["counters"], list(row["samples"]))
    actions = await repo.action_page(
        s, start=row["period_start"], end=row["period_end"], cursor_at=row["cursor_at"],
        cursor_id=row["cursor_id"], limit=rules.PAGE,
    )  # fmt: skip
    for action in actions:
        rules.try_one(_stored(action), settings, rails, tally)
    last = actions[-1] if actions else None
    done = len(actions) < rules.PAGE
    await repo.save_page(
        s, simulation_id, counters=tally.counters, samples=tally.samples,
        cursor_at=last["created_at"] if last else row["cursor_at"],
        cursor_id=last["id"] if last else row["cursor_id"],
        lease_seconds=rules.LEASE_SECONDS, done=done,
    )  # fmt: skip
    return done


async def run_workspace(sm: Sessionmaker, workspace_id: UUID) -> int:
    async with workspace_session(sm, workspace_id) as s:
        claimed = await repo.claim(s, rules.LEASE_SECONDS)
    if claimed is None:
        return 0
    simulation_id = claimed["id"]
    pages = 0
    try:
        for _ in range(PAGES_PER_PASS):
            async with workspace_session(sm, workspace_id) as s:
                over = await _page(s, simulation_id)
            pages += 1
            if over:
                return pages
    except Exception as exc:
        logger.exception("an autonomy test failed", extra={"workspace_id": workspace_id})
        async with workspace_session(sm, workspace_id) as s:
            await repo.fail(s, simulation_id, f"Failed: {type(exc).__name__}")
        return pages
    async with workspace_session(sm, workspace_id) as s:
        await repo.release(s, simulation_id)
    return pages


async def run_due(sm: Sessionmaker) -> int:
    """Every workspace (the worker, every tick). Returns the pages done."""
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    pages = 0
    for workspace_id in workspace_ids:
        try:
            pages += await run_workspace(sm, workspace_id)
        except Exception:
            logger.exception("autonomy tests failed", extra={"workspace_id": workspace_id})
    return pages


async def prune_everywhere(sm: Sessionmaker) -> int:
    async with sm() as s, s.begin():
        workspace_ids = await auth_repo.all_workspace_ids(s)
    gone = 0
    for workspace_id in workspace_ids:
        async with workspace_session(sm, workspace_id) as s:
            gone += await repo.prune(s, rules.KEEP_DAYS)
    return gone
