"""`cedesk.lanes`: each workspace's slow work runs beside the others'."""

import asyncio
from collections import Counter
from uuid import UUID, uuid4

import pytest

from cedesk.lanes import WorkspaceLane

SLOW, FAST, BROKEN = uuid4(), uuid4(), uuid4()


async def everyone() -> list[UUID]:
    return [SLOW, BROKEN, FAST]


async def test_a_slow_or_broken_workspace_holds_up_only_itself() -> None:
    runs: Counter[UUID] = Counter()
    release = asyncio.Event()

    async def work(workspace_id: UUID) -> None:
        runs[workspace_id] += 1
        if workspace_id == SLOW:
            await release.wait()
        if workspace_id == BROKEN:
            raise RuntimeError("no")

    lane = asyncio.create_task(WorkspaceLane("t", everyone, work, every=0.01).run())
    await asyncio.sleep(0.2)
    assert runs[FAST] > 2 and runs[BROKEN] > 2
    assert runs[SLOW] == 1  # never two of one workspace at a time
    release.set()
    await asyncio.sleep(0.05)
    assert runs[SLOW] > 1
    lane.cancel()
    with pytest.raises(asyncio.CancelledError):
        await lane


async def test_only_so_many_at_once_and_stopping_stops_them_all() -> None:
    now, most, stopped = 0, 0, 0

    async def many() -> list[UUID]:
        return [uuid4() for _ in range(5)]

    async def work(_: UUID) -> None:
        nonlocal now, most, stopped
        now += 1
        most = max(most, now)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped += 1
            raise

    lane = asyncio.create_task(WorkspaceLane("t", many, work, every=60, at_once=2).run())
    await asyncio.sleep(0.05)
    lane.cancel()
    with pytest.raises(asyncio.CancelledError):
        await lane
    assert most == 2 and stopped == 2
