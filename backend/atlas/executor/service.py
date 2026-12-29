"""atlas-executor's request handling: verify, claim, write-ahead, send, write-result (PLAN.md §2.12).

Order matters and every step fails closed:

1. ``ApprovalVerifier.verify``: signature, hash, approval, context, expiry (no side effects).
2. ``ApprovalVerifier.claim``: the nonce, approval ID and action ID become used, durably. A repeat is
   ``REPLAYED``. Claiming first means a crash later can never let the same approval send twice.
3. ``write_ahead`` audit record. It must be acknowledged *durable* (fsynced) or nothing is sent
   (``AUDIT_UNAVAILABLE``). A ``write_ahead`` without a ``write_result`` after a crash means
   "outcome unknown": atlas-audit surfaces it and nothing retries automatically (FI-3).
4. The sender acts.
5. ``write_result`` audit record with the outcome.

Payload content is never logged; logs carry action IDs, codes and hashes.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atlas.audit.client import AuditError
from atlas.core.auditing import AuditSink, action_record
from atlas.core.discord_channel import FIXED_NOTICES, reply_is_sensitive
from atlas.executor.senders import Sender
from atlas.executor.verify import ApprovalVerifier, Rejected, Verified
from atlas.policy.payloads import DISCORD_ID_RE
from atlas.policy.types import Context

log = logging.getLogger("atlas.executor")


@dataclass(frozen=True, slots=True)
class ExecResult:
    ok: bool
    code: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"ok": True, "status": "executed"} if self.ok else {"ok": False, "code": self.code}


class Executor:
    def __init__(
        self,
        verifier: ApprovalVerifier,
        audit: AuditSink,
        senders: Mapping[str, Sender],
        *,
        owner_id: str | None = None,
        owner_config: Path | None = None,
    ) -> None:
        for kind, sender in senders.items():
            if sender.kind != kind:
                raise ValueError("sender registered under the wrong kind")
        self._verifier = verifier
        self._audit = audit
        self._senders = dict(senders)
        self._owner_id = owner_id
        self._owner_config = owner_config
        self.executions = 0  # sends attempted after a durable write_ahead (UW-2 checks it stays 0)

    def set_owner_id(self, owner_id: str | None) -> None:
        self._owner_id = owner_id

    def _current_owner_id(self) -> str | None:
        if self._owner_config is not None:
            from atlas.core.discord_channel import load_owner_channel

            owner = load_owner_channel(self._owner_config)
            return None if owner is None else owner.user_id
        return self._owner_id

    async def execute(self, envelope: Any) -> ExecResult:
        if isinstance(envelope, dict) and envelope.get("op") == "owner.dm":
            return await self._owner_dm(envelope)
        try:
            verified = self._verifier.verify(envelope)
            sender = self._senders.get(verified.record.action_kind)
            if sender is None:
                raise Rejected("UNSUPPORTED_KIND")
            self._verifier.claim(verified)
        except Rejected as exc:
            log.warning("refused an execution request: %s", exc.code)
            return ExecResult(False, exc.code)

        try:
            reply = await self._audit.append(self._record("write_ahead", verified, sender))
        except AuditError:
            log.error("write_ahead not recorded for %s; not acting", verified.record.action_id)
            return ExecResult(False, "AUDIT_UNAVAILABLE")
        if not reply.durable:
            log.error("write_ahead for %s not durable; not acting", verified.record.action_id)
            return ExecResult(False, "AUDIT_UNAVAILABLE")

        self.executions += 1
        try:
            outcome = await sender.send(verified.payload)
        except Exception as exc:
            # Type only: a provider error message or traceback can quote the payload (review, executor logging).
            log.error("sender raised %s for %s", type(exc).__name__, verified.record.action_id)
            outcome = None
        ok = outcome is not None and outcome.ok
        code = None if ok else (outcome.code if outcome is not None and outcome.code else "SEND_FAILED")
        result: dict[str, Any] = {"status": "ok"} if ok else {"status": "error", "code": code}
        try:
            await self._audit.append(self._record("write_result", verified, sender, result=result))
        except AuditError:
            # The write_ahead without a write_result is surfaced as "outcome unknown"; never retried.
            log.error("write_result not recorded for %s", verified.record.action_id)
        return ExecResult(True) if ok else ExecResult(False, code)

    async def _owner_dm(self, envelope: dict[str, Any]) -> ExecResult:
        """Send a fixed notice or an auto-safe reply to the allowlisted owner DM. No HUD approval."""
        if set(envelope) != {"op", "recipient_id", "content", "notice"}:
            return ExecResult(False, "BAD_REQUEST")
        recipient = envelope.get("recipient_id")
        content = envelope.get("content")
        notice = envelope.get("notice")
        if (
            not isinstance(recipient, str)
            or DISCORD_ID_RE.fullmatch(recipient) is None
            or not isinstance(content, str)
            or not content.strip()
            or len(content) > 500
            or not isinstance(notice, bool)
        ):
            return ExecResult(False, "BAD_REQUEST")
        owner_id = self._current_owner_id()
        if owner_id is None or recipient != owner_id:
            return ExecResult(False, "FORBIDDEN")
        if notice:
            if content not in FIXED_NOTICES:
                return ExecResult(False, "BAD_REQUEST")
        elif reply_is_sensitive(content, tainted=False):
            return ExecResult(False, "SENSITIVE")
        sender = self._senders.get("discord.post")
        if sender is None:
            return ExecResult(False, "UNSUPPORTED_KIND")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        action_id = "owner-dm-" + digest[:16]
        approval_id = "owner-dm"
        try:
            reply = await self._audit.append(
                action_record(
                    "write_ahead",
                    context=Context.INTERACTIVE,
                    action_id=action_id,
                    action_kind="discord.post",
                    payload_sha256=digest,
                    tool=sender.audit_tool,
                    approval_id=approval_id,
                )
            )
        except AuditError:
            return ExecResult(False, "AUDIT_UNAVAILABLE")
        if not reply.durable:
            return ExecResult(False, "AUDIT_UNAVAILABLE")
        self.executions += 1
        try:
            outcome = await sender.send(
                {
                    "kind": "discord.post",
                    "channel_id": recipient,
                    "channel_label": "Owner DM",
                    "content": content,
                    "recipient_id": recipient,
                }
            )
        except Exception as exc:
            log.error("owner DM sender raised %s", type(exc).__name__)
            outcome = None
        ok = outcome is not None and outcome.ok
        code = None if ok else (outcome.code if outcome is not None and outcome.code else "SEND_FAILED")
        result: dict[str, Any] = {"status": "ok"} if ok else {"status": "error", "code": code}
        try:
            await self._audit.append(
                action_record(
                    "write_result",
                    context=Context.INTERACTIVE,
                    action_id=action_id,
                    action_kind="discord.post",
                    payload_sha256=digest,
                    tool=sender.audit_tool,
                    approval_id=approval_id,
                    result=result,
                )
            )
        except AuditError:
            log.error("write_result not recorded for owner DM")
        return ExecResult(True) if ok else ExecResult(False, code)

    @staticmethod
    def _record(kind: str, verified: Verified, sender: Sender, **extra: Any) -> dict[str, Any]:
        rec = verified.record
        return action_record(
            kind,
            context=Context.INTERACTIVE,  # every executed action was approved by a present human
            action_id=rec.action_id,
            action_kind=rec.action_kind,
            payload_sha256=rec.payload_sha256,
            tool=sender.audit_tool,
            approval_id=rec.approval_id,
            **extra,
        )
