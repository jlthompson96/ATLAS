"""Reconnect Google from the HUD: the weekly re-authorization of the read grant (PLAN §2.10; proposal
2026-11-30-google-reauth; events.v1 1.8.0, services.md 1.8.0 ``google.sock``).

* One flow at a time, 10 minutes long. ``start`` makes a PKCE verifier, ``state`` and a loopback redirect address
  and returns Google's consent URL. After consent the browser lands on ``http://127.0.0.1:<port>/?state=…&code=…``.
* **Paste** (any device): ``finish`` takes that address. atlas-ui has already checked the device and spent a
  step-up token; it never sends the token here.
* **Same machine** (the Mac dev server only, ``listen=True``): a listener on that loopback port catches the
  redirect and finishes on its own. On the Pi there is no listener (services.md 1.8.0): paste only.
* The new grant must have exactly the two read scopes (``oauth.exchange`` revokes anything else) and be for the
  same Google account as the current grant (account pinning by SHA-256 of the mailbox address; a grant from before
  pinning records it on first renewal). A different account is revoked: ``ACCOUNT_CHANGED``.
* The verifier, the code, the pasted address and the tokens live in memory only. Logs carry the step, the code
  and timings, never a URL, code, state, token or address.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import stat
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from atlas.audit.peercred import PeerCredentialError
from atlas.integrations.google import api, oauth
from atlas.integrations.google.keychain import CLIENT_ITEM, GRANT_ITEM, SecretStore, StoreError
from atlas.uipeer import UI_PEER, PeerAuthenticator

log = logging.getLogger("atlas.google.reauth")
Json = dict[str, Any]
OnGranted = Callable[[oauth.Grant], Awaitable[None]]

FLOW_TTL_MS: Final = 10 * 60 * 1000
MAX_STARTS: Final = 10  # per 10 minutes, all devices together (atlas-ui allows 5 per device)
START_WINDOW_MS: Final = 10 * 60 * 1000
MAX_REDIRECT: Final = 2048
MAX_LINE: Final = 8 * 1024
CALL_TIMEOUT_S: Final = 10.0
FLOW_ID_PREFIX: Final = "gr-"


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


@dataclass
class Flow:
    flow_id: str
    state: str = field(repr=False)
    verifier: str = field(repr=False)
    redirect_uri: str
    expires_at: int
    status: str = "consent"  # consent | working | done | failed
    code: str | None = None  # failure code
    grant_expires_at: int | None = None
    receiver: oauth.LoopbackReceiver | None = field(default=None, repr=False)
    waiter: asyncio.Future[None] | None = field(default=None, repr=False)


class Refused(Exception):
    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(code)
        self.code, self.message = code, message


class ReauthFlows:
    def __init__(
        self,
        store: SecretStore,
        *,
        on_granted: OnGranted | None = None,
        listen: bool = False,
        clock: Callable[[], int] = _now_ms,
    ) -> None:
        self._store = store
        self._on_granted = on_granted
        self._listen = listen
        self._clock = clock
        self._flow: Flow | None = None
        self._starts: list[int] = []
        self._lock = asyncio.Lock()
        self._refresh: asyncio.Future[None] | None = None  # the panels being read after the last reconnect

    # --- operations ------------------------------------------------------------------------------------------

    async def start(self) -> Json:
        now = self._clock()
        self._starts = [t for t in self._starts if now - t < START_WINDOW_MS]
        if len(self._starts) >= MAX_STARTS:
            raise Refused("RATE_LIMITED", "Too many reconnects; try again in a few minutes")
        client = self._client()
        self._starts.append(now)
        self._end_flow()
        state = secrets.token_urlsafe(24)
        verifier, challenge = oauth.pkce()
        receiver: oauth.LoopbackReceiver | None = None
        if self._listen:
            receiver = oauth.LoopbackReceiver(state, done_page=oauth.REAUTH_DONE_PAGE, fail_page=oauth.REAUTH_FAIL_PAGE)
            redirect_uri = receiver.redirect_uri
        else:  # paste only: the port only has to be one Google accepts; nothing listens on it
            redirect_uri = f"http://127.0.0.1:{49152 + secrets.randbelow(16000)}/"
        flow = Flow(
            flow_id=FLOW_ID_PREFIX + secrets.token_hex(8),
            state=state,
            verifier=verifier,
            redirect_uri=redirect_uri,
            expires_at=now + FLOW_TTL_MS,
            receiver=receiver,
        )
        self._flow = flow
        if receiver is not None:
            flow.waiter = asyncio.ensure_future(self._wait_for_browser(flow, receiver))
        log.info("google reauth: flow started (auto finish %s)", "on" if receiver else "off")
        return {
            "flow_id": flow.flow_id,
            "consent_url": oauth.consent_url(client, redirect_uri, state, challenge),
            "expires_at": flow.expires_at,
            "auto": receiver is not None,
        }

    async def finish(self, flow_id: str, redirect_url: str) -> Json:
        flow = self._open(flow_id)
        code = self._code_from(flow, redirect_url)
        return await self._complete(flow, code)

    def cancel(self, flow_id: str) -> None:
        self._open(flow_id)
        self._end_flow()
        log.info("google reauth: flow cancelled")

    def status(self, flow_id: str) -> Json:
        flow = self._flow
        if flow is None or flow.flow_id != flow_id:
            return {"state": "failed", "code": "UNKNOWN_FLOW"}
        if flow.status in ("consent", "working") and self._clock() >= flow.expires_at:
            self._fail(flow, "EXPIRED")
        if flow.status == "done":
            return {"state": "done", "expires_at": flow.grant_expires_at}
        if flow.status == "failed":
            return {"state": "failed", "code": flow.code}
        return {"state": "consent", "expires_at": flow.expires_at}

    # --- inside --------------------------------------------------------------------------------------------

    def _client(self) -> oauth.Client:
        try:
            doc = self._store.get(CLIENT_ITEM)
            if doc is None:
                raise Refused("NOT_AVAILABLE", "Google isn't set up yet (run setup in a terminal)")
            return oauth.Client.from_json(doc)
        except (StoreError, oauth.OAuthError):
            raise Refused("NOT_AVAILABLE", "Google's client settings can't be read") from None

    def _open(self, flow_id: str) -> Flow:
        flow = self._flow
        if flow is None or flow.flow_id != flow_id or flow.status in ("done", "failed"):
            raise Refused("UNKNOWN_FLOW", "That reconnect has ended; start again")
        if flow.status == "working":
            raise Refused("UNKNOWN_FLOW", "That reconnect is already finishing")
        if self._clock() >= flow.expires_at:
            self._fail(flow, "EXPIRED")
            raise Refused("EXPIRED", "The reconnect took longer than 10 minutes; start again")
        return flow

    def _code_from(self, flow: Flow, redirect_url: str) -> str:
        if not isinstance(redirect_url, str) or not 1 <= len(redirect_url) <= MAX_REDIRECT:
            raise Refused("REAUTH_INVALID", "That isn't the address from the browser")
        try:
            parts = urllib.parse.urlsplit(redirect_url.strip())
            port = parts.port
        except ValueError:
            raise Refused("REAUTH_INVALID", "That isn't the address from the browser") from None
        want = urllib.parse.urlsplit(flow.redirect_uri)
        if parts.scheme != "http" or parts.hostname != "127.0.0.1" or port != want.port or parts.path not in ("", "/"):
            raise Refused("REAUTH_INVALID", "That isn't the address this reconnect sent you to")
        query = urllib.parse.parse_qs(parts.query, max_num_fields=10)
        got_state = (query.get("state") or [""])[0]
        if not secrets.compare_digest(got_state.encode(), flow.state.encode()):
            raise Refused("REAUTH_INVALID", "That address is from a different reconnect")
        if "error" in query:
            self._fail(flow, "REAUTH_INVALID")
            raise Refused("REAUTH_INVALID", "Google didn't grant access")
        code = (query.get("code") or [""])[0]
        if not 10 <= len(code) <= 512:
            raise Refused("REAUTH_INVALID", "The address has no sign-in code")
        return code

    async def _wait_for_browser(self, flow: Flow, receiver: oauth.LoopbackReceiver) -> None:
        """Same machine: the browser's redirect arrives at the listener (dev only)."""
        try:
            remaining = max(1.0, (flow.expires_at - self._clock()) / 1000)
            code = await asyncio.to_thread(receiver.wait, remaining)
        except oauth.OAuthError:
            declined = (receiver.error or "").startswith("Google says")
            if declined and self._flow is flow and flow.status == "consent":
                self._fail(flow, "REAUTH_INVALID")  # declined in the browser
            return  # stopped, a foreign redirect or the deadline: pasting still works until the flow ends
        if self._flow is not flow or flow.status != "consent":
            return
        with contextlib.suppress(Refused):
            await self._complete(flow, code)

    async def _complete(self, flow: Flow, code: str) -> Json:
        async with self._lock:
            if self._flow is not flow or flow.status != "consent":
                raise Refused("UNKNOWN_FLOW", "That reconnect has ended; start again")
            flow.status = "working"
        if flow.receiver is not None:
            flow.receiver.stop()
        started = time.monotonic()
        try:
            grant = await self._exchange(flow, code)
        except Refused as refused:
            self._fail(flow, refused.code)
            log.warning("google reauth: refused (%s) after %.1f s", refused.code, time.monotonic() - started)
            raise
        flow.status, flow.grant_expires_at = "done", grant.expires_at
        log.info("google reauth: renewed in %.1f s", time.monotonic() - started)
        if self._on_granted is not None:
            # Not awaited: a first mail sync is paced and takes about a minute, and the HUD waits for this answer.
            self._refresh = asyncio.ensure_future(self._refresh_panels(self._on_granted, grant))
        return {"expires_at": grant.expires_at}

    @staticmethod
    async def _refresh_panels(on_granted: OnGranted, grant: oauth.Grant) -> None:
        try:
            await on_granted(grant)
        except Exception as exc:  # the grant is stored; the panels catch up at the next poll
            log.error("google reauth: panels not refreshed: %s", type(exc).__name__)

    async def _exchange(self, flow: Flow, code: str) -> oauth.Grant:
        client = self._client()
        now = self._clock()
        try:
            new = await asyncio.to_thread(oauth.exchange, client, code, flow.verifier, flow.redirect_uri, now)
        except oauth.OAuthError as exc:
            raise Refused("GOOGLE_REFUSED", f"Google refused the sign-in ({str(exc)[:80]})") from None
        try:
            token, _ = await asyncio.to_thread(oauth.refresh, client, new, now)
            account = oauth.account_hash(await asyncio.to_thread(api.mailbox_address, token))
        except (oauth.OAuthError, api.ApiError):
            await self._revoke(new)
            raise Refused("GOOGLE_REFUSED", "Google didn't confirm which account this is") from None
        current = self._current()
        if current is not None and current.account is not None and current.account != account:
            await self._revoke(new)
            raise Refused("ACCOUNT_CHANGED", "That's a different Google account; switching is done in a terminal")
        grant = oauth.Grant(new.refresh_token, new.consented_at, account)
        try:
            self._store.put(GRANT_ITEM, grant.to_json())
        except StoreError:
            await self._revoke(new)
            raise Refused("NOT_AVAILABLE", "The new sign-in couldn't be saved") from None
        return grant

    def _current(self) -> oauth.Grant | None:
        try:
            doc = self._store.get(GRANT_ITEM)
            return oauth.Grant.from_json(doc) if doc else None
        except (StoreError, oauth.OAuthError):
            return None

    async def _revoke(self, grant: oauth.Grant) -> None:
        try:
            await asyncio.to_thread(oauth.revoke, grant.refresh_token)
        except oauth.OAuthError:
            log.warning("google reauth: revoking the refused grant failed; remove ATLAS at myaccount.google.com")

    def _fail(self, flow: Flow, code: str) -> None:
        flow.status, flow.code = "failed", code
        if flow.receiver is not None:
            flow.receiver.stop()

    def _end_flow(self) -> None:
        flow, self._flow = self._flow, None
        if flow is not None and flow.receiver is not None:
            flow.receiver.stop()


# --- google.sock ----------------------------------------------------------------------------------------------


class GoogleServer:
    """``/run/atlas/google.sock`` (services.md 1.8.0): one request per connection, ``{"op": ..., ...}``."""

    def __init__(self, flows: ReauthFlows, peers: PeerAuthenticator) -> None:
        self._flows = flows
        self._peers = peers
        self._server: asyncio.Server | None = None

    async def start(self, path: Path | None = None, *, sock: socket.socket | None = None) -> None:
        if (path is None) == (sock is None):
            raise ValueError("give exactly one of path and sock")
        if sock is not None:
            self._server = await asyncio.start_unix_server(
                self._client, sock=sock, limit=MAX_LINE, cleanup_socket=False
            )
        elif path is not None:
            _remove_stale_socket(path)
            old = os.umask(0o117)  # 0660: the socket's group is the access control
            try:
                self._server = await asyncio.start_unix_server(self._client, path=str(path), limit=MAX_LINE)
            finally:
                os.umask(old)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if self._peers.identify(writer.get_extra_info("socket")) != UI_PEER:
                raise PeerCredentialError("not atlas-ui")
        except PeerCredentialError as exc:
            log.warning("refused google connection: %s", exc)
            writer.close()
            return
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), CALL_TIMEOUT_S)
            except (ValueError, asyncio.LimitOverrunError, TimeoutError):
                line = b""
            try:
                reply = await self.handle(line)
            except Exception as exc:  # never a traceback (it could carry locals); never the request
                log.error("google request failed: %s", type(exc).__name__)
                reply = {"ok": False, "code": "NOT_AVAILABLE"}
            writer.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def handle(self, line: bytes) -> Json:
        try:
            req = json.loads(line) if line else None
        except ValueError:
            req = None
        if not isinstance(req, dict):
            return {"ok": False, "code": "INVALID_MESSAGE"}
        op = req.get("op")
        flow_id = req.get("flow_id")
        needs_flow = op in ("reauth.finish", "reauth.cancel", "reauth.status")
        if needs_flow and (not isinstance(flow_id, str) or not 1 <= len(flow_id) <= 64):
            return {"ok": False, "code": "INVALID_MESSAGE"}
        try:
            if op == "ping":
                return {"ok": True}
            if op == "reauth.start":
                return {"ok": True, **(await self._flows.start())}
            if op == "reauth.finish":
                url = req.get("redirect_url")
                if not isinstance(url, str) or not 1 <= len(url) <= MAX_REDIRECT:
                    return {"ok": False, "code": "INVALID_MESSAGE"}
                return {"ok": True, **(await self._flows.finish(str(flow_id), url))}
            if op == "reauth.cancel":
                self._flows.cancel(str(flow_id))
                return {"ok": True}
            if op == "reauth.status":
                return {"ok": True, **self._flows.status(str(flow_id))}
        except Refused as refused:
            return (
                {"ok": False, "code": refused.code, "message": refused.message}
                if refused.message
                else {"ok": False, "code": refused.code}
            )
        return {"ok": False, "code": "INVALID_MESSAGE"}


def _remove_stale_socket(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"{path} exists and is not a socket")
        path.unlink()
