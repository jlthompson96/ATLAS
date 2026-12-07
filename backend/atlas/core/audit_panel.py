"""The Egress / audit panel's publisher (events.v1 ``egress_audit``, PT-13).

atlas-core owns this panel: no peer publishes it over ``panel.publish``. ``check`` returns the current
``AuditStatus``. On the Mac dev server that is ``atlas.core.auditing.jsonl_status`` over the dev JSONL files.
On the Pi it will be atlas-audit's read-only ``status`` operation on ``audit.sock`` (services.md 1.11.0,
contracts/proposals/2026-12-07-audit-status-for-the-hud.md), which is not built yet.

When the chain turns broken, ``alert`` (if given) gets one critical ``AUDIT_CHAIN_BROKEN`` alert, the code
contracts/README.md already lists; it is not repeated while the chain stays broken.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from atlas.audit.status import AuditStatus, panel_payload

log = logging.getLogger("atlas.core.audit_panel")

REFRESH_S: Final = 60.0


class AuditPanelPoller:
    def __init__(
        self,
        check: Callable[[], Awaitable[AuditStatus]],
        publish: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        clock_ms: Callable[[], int],
        alert: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        refresh_s: float = REFRESH_S,
    ) -> None:
        self._check = check
        self._publish = publish
        self._alert = alert
        self._clock = clock_ms
        self._refresh_s = refresh_s
        self.last: AuditStatus | None = None

    async def refresh(self) -> AuditStatus:
        status = await self._check()
        newly_broken = status.chain == "broken" and (self.last is None or self.last.chain != "broken")
        self.last = status
        now = self._clock()
        await self._publish(panel_payload(status, now))
        if newly_broken:
            log.error("audit chain check failed: the Egress / audit panel shows CHAIN BROKEN")
            if self._alert is not None:
                await self._alert(
                    {
                        "alert_id": f"audit-{now}",
                        "level": "critical",
                        "code": "AUDIT_CHAIN_BROKEN",
                        "message": "Audit chain verification failed. Records may have been altered.",
                    }
                )
        return status

    async def run(self) -> None:
        while True:
            try:
                await self.refresh()
            except Exception:  # a bug here must not end the loop; the panel keeps its last copy
                log.exception("could not refresh the Egress / audit panel")
            await asyncio.sleep(self._refresh_s)
