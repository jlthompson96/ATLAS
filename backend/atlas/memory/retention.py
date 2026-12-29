"""The memory retention job (PLAN §2.12, PT-12): ``MemoryStore.purge_expired`` at start and then every hour.

Rows expire 30 days after they were written unless pinned (``DEFAULT_TTL_MS``); an expired row is already
hidden from ``search``, and this job deletes it from the file. Logs the count only, never row text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Final

from atlas.memory.history import HistoryStore
from atlas.memory.learning import LearningLog
from atlas.memory.store import MemoryStore

log = logging.getLogger("atlas.memory")
PURGE_EVERY_S: Final = 3600.0


async def run_retention(
    memory: MemoryStore,
    stop: asyncio.Event,
    *,
    every_s: float = PURGE_EVERY_S,
    history: HistoryStore | None = None,
    learning: LearningLog | None = None,
) -> None:
    while not stop.is_set():
        try:
            purged = memory.purge_expired()
            if purged:
                log.info("memory: purged %d expired rows", purged)
            if learning is not None:
                for row_id in memory._last_expired:
                    learning.record(kind="memory", action="expired", resource_id=f"memory:row/{row_id}")
        except Exception as exc:  # a locked or broken database: say so, try again next time
            log.error("memory: retention purge failed: %s", type(exc).__name__)
        if history is not None:
            try:
                dropped = history.purge_expired()
                if dropped:
                    log.info("history: purged %d expired turns", dropped)
            except Exception as exc:
                log.error("history: retention purge failed: %s", type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=every_s)
