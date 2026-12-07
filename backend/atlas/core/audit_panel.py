"""The Egress / audit panel's publisher (events.v1 ``egress_audit``, PT-13).

atlas-core owns this panel: no peer publishes it over ``panel.publish``. ``check`` returns the current
``AuditStatus``. On the Mac dev server that is ``atlas.core.auditing.jsonl_status`` over the dev JSONL files.
On the Pi it is atlas-audit's read-only ``status`` operation on ``audit.sock`` (services.md 1.11.0).

When the chain turns broken, ``alert`` gets one critical ``AUDIT_CHAIN_BROKEN``. When the proxy turns from
up to down, one warn ``EGRESS_DOWN``. Neither repeats while the condition stays.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from atlas.audit.status import AuditStatus, Tally, panel_payload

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
        newly_down = status.proxy == "down" and self.last is not None and self.last.proxy == "up"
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
        if newly_down:
            log.warning("egress proxy heartbeat lost: the Egress / audit panel shows PROXY DOWN")
            if self._alert is not None:
                await self._alert(
                    {
                        "alert_id": f"egress-{now}",
                        "level": "warn",
                        "code": "EGRESS_DOWN",
                        "message": "The egress proxy has not heartbeated; outbound web access may be down.",
                    }
                )
        return status

    async def publish_failure(self) -> None:
        """audit.sock unreachable or a bad reply: keep the last payload with ``stale_since``, or a zeroed one."""
        now = self._clock()
        if self.last is not None:
            await self._publish(panel_payload(self.last, now, stale_since=now))
            return
        empty = AuditStatus("unverified", "down", Tally())
        await self._publish(panel_payload(empty, now))

    async def run(self) -> None:
        while True:
            try:
                await self.refresh()
            except Exception:  # a bug here must not end the loop; the panel keeps its last copy
                log.exception("could not refresh the Egress / audit panel")
                try:
                    await self.publish_failure()
                except Exception:
                    log.exception("could not publish a stale Egress / audit panel")
            await asyncio.sleep(self._refresh_s)
