"""In-memory state behind ``audit.sock`` ``status`` and ``heartbeat`` (services.md 1.11.0).

Counts are 1440 one-minute buckets (rolling 24 h). Verification and heartbeats never write the chain
except when the chain state changes (``chain_broken`` / ``chain_verified`` system records).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from atlas.audit.segments import list_segments, parse_record_line
from atlas.audit.status import DAY_MS, ChainState, Tally, tally_one
from atlas.audit.verify import VerifyReport, verify_dir

log = logging.getLogger("atlas.audit.status")

BUCKETS: Final = 1440
MINUTE_MS: Final = 60_000
HEARTBEAT_MIN_GAP_S: Final = 5.0
DEFAULT_VERIFY_EVERY_S: Final = 3600.0


def stream_records(data_dir: Path) -> Iterator[dict[str, Any]]:
    """Every complete record line in every segment, oldest first. A torn last line is skipped."""
    for _, path in list_segments(data_dir):
        with path.open("rb") as handle:
            for raw in handle:
                if not raw.endswith(b"\n"):
                    continue
                try:
                    yield parse_record_line(raw.rstrip(b"\n"))
                except ValueError:
                    continue


@dataclass(slots=True)
class MinuteBuckets:
    """Rolling 24 h of per-minute tallies. ``note`` must use the record's server ``ts``."""

    _start_minute: int
    _slots: list[Tally]

    @classmethod
    def empty(cls, now_ms: int) -> MinuteBuckets:
        newest = now_ms // MINUTE_MS
        return cls(newest - (BUCKETS - 1), [Tally() for _ in range(BUCKETS)])

    def note(self, ts: int, piece: Tally) -> None:
        if piece == Tally():
            return
        self._rotate(ts)
        idx = (ts // MINUTE_MS) - self._start_minute
        if 0 <= idx < BUCKETS:
            self._slots[idx] = self._slots[idx] + piece

    def total(self, now_ms: int) -> Tally:
        self._rotate(now_ms)
        out = Tally()
        for slot in self._slots:
            out = out + slot
        return out

    def _rotate(self, now_ms: int) -> None:
        newest = now_ms // MINUTE_MS
        want_start = newest - (BUCKETS - 1)
        if want_start <= self._start_minute:
            return
        shift = want_start - self._start_minute
        if shift >= BUCKETS:
            self._slots = [Tally() for _ in range(BUCKETS)]
        else:
            self._slots = self._slots[shift:] + [Tally() for _ in range(shift)]
        self._start_minute = want_start


class StatusStore:
    """What ``status`` returns. Thread-safe only under the caller's lock (the audit server's append lock
    for ``note`` / heartbeat / reply; verify updates chain fields after the verify thread finishes)."""

    def __init__(
        self,
        data_dir: Path,
        *,
        public_key: Ed25519PublicKey | None,
        wall_clock_ms: Callable[[], int] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._data_dir = data_dir
        self._public_key = public_key
        self._now_ms = wall_clock_ms or (lambda: time.time_ns() // 1_000_000)
        self._monotonic = monotonic
        now = self._now_ms()
        self._buckets = MinuteBuckets.empty(now)
        self._chain: ChainState = "unverified"
        self._last_verified_at: int | None = None
        self._last_checkpoint_at: int | None = None
        self._egress_seen_at: int | None = None
        self._last_heartbeat_mono: float = -1e18
        self._verify_running = False
        self.seed(now)

    def seed(self, now_ms: int | None = None) -> None:
        """Fill buckets and ``last_checkpoint_at`` from segments that overlap the last 24 h."""
        now = self._now_ms() if now_ms is None else now_ms
        since = now - DAY_MS
        self._buckets = MinuteBuckets.empty(now)
        last_cp: int | None = None
        for record in stream_records(self._data_dir):
            ts = record.get("ts")
            if not isinstance(ts, int) or isinstance(ts, bool):
                continue
            if record.get("kind") == "checkpoint" and (last_cp is None or ts > last_cp):
                last_cp = ts
            if ts >= since:
                self._buckets.note(ts, tally_one(record, since))
        self._last_checkpoint_at = last_cp

    def note(self, record: Mapping[str, Any]) -> None:
        """One committed record: update the 24 h tallies and checkpoint time."""
        ts = record.get("ts")
        if not isinstance(ts, int) or isinstance(ts, bool):
            return
        if record.get("kind") == "checkpoint" and (self._last_checkpoint_at is None or ts > self._last_checkpoint_at):
            self._last_checkpoint_at = ts
        since = self._now_ms() - DAY_MS
        self._buckets.note(ts, tally_one(record, since))

    def heartbeat(self) -> None:
        """``atlas-egress`` is alive. Raises ``SubmissionRejected``-style via return code in the server."""
        now_mono = self._monotonic()
        if now_mono - self._last_heartbeat_mono < HEARTBEAT_MIN_GAP_S:
            raise HeartbeatRateLimited
        self._last_heartbeat_mono = now_mono
        self._egress_seen_at = self._now_ms()

    def reply(self) -> dict[str, Any]:
        now = self._now_ms()
        tally = self._buckets.total(now)
        out: dict[str, Any] = {
            "ok": True,
            "chain": self._chain,
            "records_24h": tally.records,
            "egress_allowed_24h": tally.allowed,
            "egress_blocked_24h": tally.blocked,
        }
        if self._last_verified_at is not None:
            out["last_verified_at"] = self._last_verified_at
        if self._last_checkpoint_at is not None:
            out["last_checkpoint_at"] = self._last_checkpoint_at
        if self._egress_seen_at is not None:
            out["egress_seen_at"] = self._egress_seen_at
        return out

    @property
    def chain(self) -> ChainState:
        return self._chain

    def begin_verify(self) -> bool:
        """True if this caller should run verify (only one at a time)."""
        if self._verify_running:
            return False
        self._verify_running = True
        return True

    def end_verify(self) -> None:
        self._verify_running = False

    def apply_verify(self, report: VerifyReport, *, io_error: bool = False) -> str | None:
        """Update chain from a finished ``verify_dir``. Returns the system event to append, or None."""
        now = self._now_ms()
        if io_error:
            # Could not read the data: leave counts alone, mark unverified, no chain event.
            self._chain = "unverified"
            self._last_verified_at = None
            return None
        new: ChainState = "ok" if report.ok else "broken"
        previous = self._chain
        self._chain = new
        self._last_verified_at = now
        if previous == new:
            return None
        if new == "broken":
            return "chain_broken"
        if previous == "broken" and new == "ok":
            return "chain_verified"
        return None

    def run_verify(self) -> tuple[VerifyReport | None, str | None, bool]:
        """Blocking ``verify_dir``. Returns (report_or_None, event_or_None, io_error)."""
        try:
            report = verify_dir(self._data_dir, self._public_key)
        except OSError:
            log.exception("audit status verify could not read the chain")
            return None, self.apply_verify(VerifyReport(), io_error=True), True
        return report, self.apply_verify(report), False


class HeartbeatRateLimited(Exception):
    """More than one heartbeat within ``HEARTBEAT_MIN_GAP_S``."""
