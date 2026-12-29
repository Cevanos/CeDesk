"""Work that waits on somebody else's server (a workspace's mail server, a webhook's
receiver), beside the worker's main loop.

Each workspace's part runs on its own: at most `at_once` at a time, and never two of one
workspace. So a server that answers slowly, by accident or on purpose, holds up its own
workspace and nobody else: not the other workspaces, not SLA, not the ticket emails."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from uuid import UUID

logger = logging.getLogger("cedesk.worker")

AT_ONCE = 8

Work = Callable[[UUID], Awaitable[None]]
Workspaces = Callable[[], Awaitable[Iterable[UUID]]]


class WorkspaceLane:
    def __init__(
        self, name: str, workspaces: Workspaces, work: Work, *, every: float, at_once: int = AT_ONCE
    ) -> None:
        self.name = name
        self._workspaces = workspaces
        self._work = work
        self._every = every
        self._slots = asyncio.Semaphore(at_once)
        self._running: dict[UUID, asyncio.Task[None]] = {}

    async def _one(self, workspace_id: UUID) -> None:
        try:
            async with self._slots:
                await self._work(workspace_id)
        except Exception:
            logger.exception(f"{self.name} failed", extra={"workspace_id": workspace_id})
        finally:
            self._running.pop(workspace_id, None)

    async def start(self) -> None:
        """Starts every workspace's work that isn't still running from before."""
        for workspace_id in await self._workspaces():
            if workspace_id not in self._running:
                self._running[workspace_id] = asyncio.create_task(
                    self._one(workspace_id), name=f"{self.name}:{workspace_id}"
                )

    async def once(self) -> None:
        """One pass, waited for (`cedesk worker --once`)."""
        await self.start()
        await asyncio.gather(*self._running.values())

    async def run(self) -> None:
        """Until cancelled. Any error is logged and the lane carries on."""
        try:
            while True:
                try:
                    await self.start()
                except Exception:
                    logger.exception(f"{self.name} pass failed")
                await asyncio.sleep(self._every)
        finally:
            tasks = list(self._running.values())
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
