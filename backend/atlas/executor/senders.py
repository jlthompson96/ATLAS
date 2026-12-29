"""Write tools: the only code in ATLAS tagged ``write`` (PLAN.md §2.9 rules 3 and 4).

A ``Sender`` acts on the outside world. Senders exist only inside atlas-executor and run only after
``atlas.executor.verify`` accepted a signed human approval. No atlas-core module imports this one,
so no planner registry (interactive or unattended) can ever contain a sender (UW-1; checked by
``tests/test_core_registry.py``).

Phase 1 ships ``FakeSender`` only. Phase 6 Mac adds:

* ``LocalDraftSender`` (E3: drafts on disk under ``.atlas-dev/drafts/``, never Gmail).
* ``GmailSender`` (E4: ``gmail.send`` via the separate send grant in the Keychain on the Mac; on the Pi,
  through CONNECT port 3133 with ``google-send-refresh-token``).

* ``DiscordPoster`` (Send Messages via the separate poster bot; channel must match the Keychain allowlist).

Senders must never log payload content. Local draft files intentionally hold the approved payload
(gitignored under ``.atlas-dev/``); that is the E3 artifact, not a log line.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Protocol

from atlas.policy.types import ToolTag

log = logging.getLogger("atlas.executor.senders")


class _GrantStore(Protocol):
    def get(self, item: str) -> dict[str, Any] | None: ...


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


class GmailSender(Sender):
    """E4: send an approved ``email.send`` through Gmail with the **send** grant only.

    On the Mac the refresh token lives in the Keychain (``atlas.google.send``), separate from the read grant.
    Never logs recipients, subjects or bodies — only action outcome codes.
    """

    kind: ClassVar[str] = "email.send"
    audit_tool: ClassVar[str] = "gmail.send"

    def __init__(self, store: _GrantStore, *, clock_ms: Callable[[], int] | None = None) -> None:
        self._store = store
        self._clock = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self.sent_ids: list[str] = []

    async def send(self, payload: dict[str, Any]) -> SendOutcome:
        from atlas.integrations.google import api, oauth
        from atlas.integrations.google.keychain import CLIENT_ITEM, SEND_GRANT_ITEM

        try:
            client_doc = self._store.get(CLIENT_ITEM)
            grant_doc = self._store.get(SEND_GRANT_ITEM)
            if client_doc is None or grant_doc is None:
                return SendOutcome(False, "GRANT_MISSING")
            client = oauth.Client.from_json(client_doc)
            grant = oauth.Grant.from_json(grant_doc)
            if frozenset(grant.scopes) != frozenset(oauth.SEND_SCOPES):
                return SendOutcome(False, "GRANT_WRONG_SCOPES")
            token, _ = await asyncio.to_thread(oauth.refresh, client, grant, self._clock())
            try:
                remote_id = await asyncio.to_thread(api.send_message, token, payload)
            except api.AccessExpired:
                token, _ = await asyncio.to_thread(oauth.refresh, client, grant, self._clock())
                remote_id = await asyncio.to_thread(api.send_message, token, payload)
        except oauth.GrantExpired:
            log.warning("gmail send refused: grant expired")
            return SendOutcome(False, "GRANT_EXPIRED")
        except (oauth.OAuthError, api.ApiError) as exc:
            log.warning("gmail send failed (%s)", type(exc).__name__)
            return SendOutcome(False, "SEND_FAILED")
        except Exception as exc:
            # Broad catch: provider libraries must not leak payload via traceback into our caller.
            log.error("gmail send raised %s", type(exc).__name__)
            return SendOutcome(False, "SEND_FAILED")
        self.sent_ids.append(remote_id)
        log.info("gmail send ok")
        return SendOutcome(True, None, remote_id)


class DiscordPoster(Sender):
    """Post an approved ``discord.post`` with the **poster** bot only (never the reader token).

    On the Mac the token + single notify/post channel live in Keychain ``atlas.discord.poster``.
    Defense in depth: refuses any ``channel_id`` that is not that channel (policy also allowlists it).
    Never logs message content or channel names — only outcome codes.
    """

    kind: ClassVar[str] = "discord.post"
    audit_tool: ClassVar[str] = "discord.post"

    def __init__(self, store: _GrantStore) -> None:
        self._store = store
        self.sent_ids: list[str] = []

    async def send(self, payload: dict[str, Any]) -> SendOutcome:
        from atlas.integrations.discord import api
        from atlas.integrations.discord.keychain import POSTER_ITEM, StoreError
        from atlas.integrations.discord.notify import parse_poster

        channel_id = payload.get("channel_id")
        content = payload.get("content")
        if not isinstance(channel_id, str) or not isinstance(content, str) or not content.strip():
            return SendOutcome(False, "INVALID_PAYLOAD")
        try:
            cfg = parse_poster(self._store.get(POSTER_ITEM))
        except StoreError:
            log.warning("discord post refused: poster credentials unreadable")
            return SendOutcome(False, "GRANT_MISSING")
        if cfg is None:
            return SendOutcome(False, "GRANT_MISSING")
        token, allowed_cid, _label = cfg
        recipient = payload.get("recipient_id")
        if isinstance(recipient, str) and recipient:
            try:
                channel_id = await asyncio.to_thread(api.open_dm, token, recipient)
            except api.ApiError:
                log.warning("discord dm refused: could not open the owner DM")
                return SendOutcome(False, "SEND_FAILED")
        elif channel_id != allowed_cid:
            log.warning("discord post refused: channel not in poster allowlist")
            return SendOutcome(False, "CHANNEL_NOT_ALLOWLISTED")
        if not isinstance(channel_id, str) or len(content) > api.MAX_POST_CONTENT:
            return SendOutcome(False, "INVALID_PAYLOAD")  # never cut: the approval covers this exact text
        try:
            remote_id = await asyncio.to_thread(api.create_message, token, channel_id, content)
        except api.AccessExpired:
            log.warning("discord post refused: poster token rejected")
            return SendOutcome(False, "GRANT_EXPIRED")
        except api.Forbidden:
            log.warning("discord post refused: channel forbidden")
            return SendOutcome(False, "SEND_FORBIDDEN")
        except api.ApiError:
            log.warning("discord post failed (ApiError)")
            return SendOutcome(False, "SEND_FAILED")
        except Exception as exc:
            log.error("discord post raised %s", type(exc).__name__)
            return SendOutcome(False, "SEND_FAILED")
        self.sent_ids.append(remote_id)
        log.info("discord post ok")
        return SendOutcome(True, None, remote_id)
