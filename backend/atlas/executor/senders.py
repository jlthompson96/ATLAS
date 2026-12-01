"""Write tools: the only code in ATLAS tagged ``write`` (PLAN.md §2.9 rules 3 and 4).

A ``Sender`` acts on the outside world. Senders exist only inside atlas-executor and run only after
``atlas.executor.verify`` accepted a signed human approval. No atlas-core module imports this one,
so no planner registry (interactive or unattended) can ever contain a sender (UW-1; checked by
``tests/test_core_registry.py``).

Phase 1 ships ``FakeSender`` only. Phase 6 Mac adds ``LocalDraftSender`` (E3: drafts on disk under
``.atlas-dev/drafts/``, never Gmail). Later Phase 6:

* ``GmailSender``: ``gmail.send`` through the ``atlas-executor`` CONNECT proxy port (3133), with the
  ``google-send-refresh-token`` credential attached at the transport layer.
* ``DiscordPoster``: the poster bot (Send Messages only, allowlisted channels).

Senders must never log payload content. Local draft files intentionally hold the approved payload
(gitignored under ``.atlas-dev/``); that is the E3 artifact, not a log line.
"""

from __future__ import annotations

import json
import logging
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from atlas.policy.types import ToolTag

log = logging.getLogger("atlas.executor.senders")


@dataclass(frozen=True, slots=True)
class SendOutcome:
    ok: bool
    code: str | None = None  # UPPER_SNAKE on failure, e.g. SEND_FAILED, GRANT_EXPIRED
    remote_id: str | None = None  # provider message ID, for the audit trail


class Sender(ABC):
    tag: ClassVar[ToolTag] = ToolTag.WRITE
    kind: ClassVar[str]  # the ActionKind this sender performs
    audit_tool: ClassVar[str]  # audit-record.v1 ``tool`` for write_ahead / write_result

    @abstractmethod
    async def send(self, payload: dict[str, Any]) -> SendOutcome: ...


class FakeSender(Sender):
    """Records what it would have sent. Used by tests and as the base for local drafts."""

    def __init__(self, kind: str, *, fail_with: str | None = None) -> None:
        self.kind = kind  # type: ignore[misc]
        self.audit_tool = kind  # type: ignore[misc]
        self.sent: list[dict[str, Any]] = []
        self._fail_with = fail_with

    async def send(self, payload: dict[str, Any]) -> SendOutcome:
        if self._fail_with is not None:
            return SendOutcome(False, self._fail_with)
        self.sent.append(payload)
        return SendOutcome(True, None, f"fake-{len(self.sent)}")


class LocalDraftSender(FakeSender):
    """E3: persist the approved payload under ``directory`` (ATLAS-local; never the mailbox)."""

    def __init__(
        self,
        kind: str,
        directory: Path,
        *,
        fail_with: str | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        super().__init__(kind, fail_with=fail_with)
        self.directory = directory
        self.paths: list[Path] = []
        self._clock = clock_ms or (lambda: time.time_ns() // 1_000_000)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    async def send(self, payload: dict[str, Any]) -> SendOutcome:
        if self._fail_with is not None:
            return SendOutcome(False, self._fail_with)
        self.sent.append(payload)
        saved_at = self._clock()
        stem = f"{saved_at}-{self.kind.replace('.', '_')}-{len(self.sent):04d}"
        path = self.directory / f"{stem}.json"
        tmp = self.directory / f".{stem}.tmp"
        body = {"saved_at_ms": saved_at, "kind": self.kind, "payload": payload}
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(body, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(path)
        except OSError:
            tmp.unlink(missing_ok=True)
            log.error("local draft write failed for %s (path withheld)", self.kind)
            return SendOutcome(False, "DRAFT_STORE_FAILED")
        self.paths.append(path)
        log.info("local draft saved for %s as %s (nothing left the machine)", self.kind, path.name)
        return SendOutcome(True, None, f"local-draft:{path.name}")
