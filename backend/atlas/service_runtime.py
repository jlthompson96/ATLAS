"""Shared Pi service plumbing: systemd socket activation, ``systemd-creds`` store, and ``core.sock`` bridge.

All Pi services follow ``contracts/services.md``: secrets come from ``$CREDENTIALS_DIRECTORY`` (never logged),
non-secret site config lives under ``/etc/atlas`` (read-only to services), mutable state lives in each unit's
``StateDirectory=``, and ``core.sock`` clients reconnect cleanly across ``atlas-core`` restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import tempfile
import traceback
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Final

from atlas.core.control_client import CALL_TIMEOUT_S, ControlClient, ControlError

log = logging.getLogger("atlas.service_runtime")

DEFAULT_CORE_SOCKET: Final = Path("/run/atlas/core.sock")
DEFAULT_CONFIG_DIR: Final = Path("/etc/atlas")
SD_LISTEN_FDS_START: Final = 3
MAX_SECRET_BYTES: Final = 32 * 1024
Json = dict[str, Any]


def log_crash(logger: logging.Logger, what: str, exc: BaseException) -> None:
    """Log an unexpected error in a service loop by type and innermost source line only.

    Never the message: an exception from a fetch or a reader can carry a URL, a response, an item or figures.
    """
    frames = traceback.extract_tb(exc.__traceback__)
    where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "unknown"
    logger.error("%s crashed: %s at %s; the loop goes on", what, type(exc).__name__, where)


def task_end_reason(task: asyncio.Task[Any]) -> str:
    """How a finished background task ended, for a log line: the exception type, ``cancelled`` or ``returned``."""
    if task.cancelled():
        return "cancelled"
    exc = task.exception()
    return type(exc).__name__ if exc is not None else "returned"


async def until_stopped(stop: asyncio.Event, task: asyncio.Task[Any], *, service: str, logger: logging.Logger) -> int:
    """Wait for a stop signal; if ``task`` ends first, return 1 so systemd (``Restart=on-failure``) restarts us.

    A service's background loop is meant to run forever and to survive its own errors, so the task ending means
    something escaped it. Carrying on would leave a live process that no longer reads or publishes anything.
    Either way ``task`` is cancelled and awaited before this returns.
    """
    stopper = asyncio.create_task(stop.wait(), name=f"{service}-stop")
    try:
        await asyncio.wait({stopper, task}, return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            return 0
        logger.error("%s: background task ended (%s); exiting so systemd restarts it", service, task_end_reason(task))
        return 1
    finally:
        for t in (stopper, task):
            t.cancel()
        await asyncio.gather(stopper, task, return_exceptions=True)


class ServiceError(Exception):
    """Configuration or credential failure (service exits with status 2; never carries secrets)."""


def systemd_socket(environ: Mapping[str, str] | None = None, pid: int | None = None) -> socket.socket | None:
    """Return the one Unix stream socket passed by systemd socket activation, or ``None``."""
    env = os.environ if environ is None else environ
    if env.get("LISTEN_PID") != str(os.getpid() if pid is None else pid):
        return None
    count = env.get("LISTEN_FDS", "")
    if count != "1":
        raise ServiceError(f"expected exactly one socket from systemd (LISTEN_FDS={count or 'unset'})")
    if environ is None:
        for key in ("LISTEN_PID", "LISTEN_FDNAMES", "LISTEN_FDS"):
            os.environ.pop(key, None)
    sock = socket.socket(fileno=SD_LISTEN_FDS_START)
    if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM:
        sock.detach()
        raise ServiceError("the socket from systemd is not a Unix stream socket")
    sock.setblocking(False)
    return sock


def credentials_dir(explicit: Path | None = None) -> Path:
    """Resolve ``--credentials-dir`` or ``$CREDENTIALS_DIRECTORY`` (systemd ``LoadCredentialEncrypted=``)."""
    if explicit is not None:
        return explicit
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        raise ServiceError("no $CREDENTIALS_DIRECTORY: run under systemd (LoadCredentialEncrypted=)")
    return Path(directory)


def read_secret_text(directory: Path, name: str) -> str:
    """Read a non-empty UTF-8 secret file from ``directory`` without ever quoting its contents."""
    path = directory / name
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ServiceError(f"credential {name!r} unreadable: {exc.strerror or type(exc).__name__}") from None
    if len(raw) > MAX_SECRET_BYTES:
        raise ServiceError(f"credential {name!r} exceeds {MAX_SECRET_BYTES} bytes")
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ServiceError(f"credential {name!r} is not UTF-8") from None
    if not text:
        raise ServiceError(f"credential {name!r} is empty")
    return text


def _read_json_file(path: Path, label: str) -> Json | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ServiceError(f"{label} unreadable: {exc.strerror or type(exc).__name__}") from None
    if len(raw) > MAX_SECRET_BYTES:
        raise ServiceError(f"{label} too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ServiceError(f"{label} is not valid JSON") from None
    if not isinstance(data, dict):
        raise ServiceError(f"{label} must be a JSON object")
    return data


def _atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(value), fh, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _parse_google_client(text: str) -> Json:
    try:
        doc = json.loads(text)
    except ValueError:
        raise ServiceError("google-oauth-client is not valid JSON") from None
    if not isinstance(doc, dict):
        raise ServiceError("google-oauth-client must be a JSON object")
    inner = doc.get("installed")
    if isinstance(inner, dict):
        doc = inner
    cid, secret = doc.get("client_id"), doc.get("client_secret")
    if not isinstance(cid, str) or not cid or not isinstance(secret, str) or not secret:
        raise ServiceError("google-oauth-client missing client_id or client_secret")
    return {"client_id": cid, "client_secret": secret}


def _parse_json_or_token(text: str, label: str) -> Json:
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            doc = json.loads(stripped)
        except ValueError:
            raise ServiceError(f"{label} is not valid JSON") from None
        if not isinstance(doc, dict):
            raise ServiceError(f"{label} must be a JSON object")
        return doc
    return {"token": stripped}


class SystemdCredsStore:
    """``SecretStore`` backed by ``$CREDENTIALS_DIRECTORY``, ``/etc/atlas`` config, and ``StateDirectory``.

    Implements the ``SecretStore`` protocol used by ``GoogleReader``, ``ReauthFlows``, ``DiscordReader``,
    ``GmailSender``, and ``DiscordPoster`` without touching macOS Keychain.
    """

    def __init__(
        self,
        creds_dir: Path,
        *,
        state_dir: Path | None = None,
        config_dir: Path = DEFAULT_CONFIG_DIR,
        error_cls: type[Exception] = ServiceError,
    ) -> None:
        self._creds = creds_dir
        self._state = state_dir
        self._config = config_dir
        self._error_cls = error_cls

    def get(self, item: str) -> Json | None:
        try:
            return self._get_inner(item)
        except ServiceError as exc:
            if self._error_cls is ServiceError:
                raise
            raise self._error_cls(str(exc)) from None

    def _get_inner(self, item: str) -> Json | None:
        if item == "atlas.google.client":
            if not (self._creds / "google-oauth-client").is_file():
                return None
            return _parse_google_client(read_secret_text(self._creds, "google-oauth-client"))

        if item == "atlas.google.read":
            seed = self._read_cred_json("google-read-refresh-token")
            mutable = (
                _read_json_file(self._state / "google-read-grant.json", "google-read-grant.json")
                if self._state is not None
                else None
            )
            if seed is not None and mutable is not None:
                seed_ts = seed.get("consented_at", 0)
                mut_ts = mutable.get("consented_at", 0)
                if isinstance(mut_ts, int) and isinstance(seed_ts, int) and mut_ts >= seed_ts:
                    return mutable
                return seed
            return mutable if mutable is not None else seed

        if item == "atlas.google.send":
            return self._read_cred_json("google-send-refresh-token")

        if item == "atlas.discord.reader":
            if not (self._creds / "discord-reader-bot-token").is_file():
                return None
            return _parse_json_or_token(
                read_secret_text(self._creds, "discord-reader-bot-token"),
                "discord-reader-bot-token",
            )

        if item == "atlas.discord.channels":
            cfg = _read_json_file(self._config / "discord-channels.json", "discord-channels.json")
            if cfg is not None:
                return cfg
            if self._state is not None:
                return _read_json_file(self._state / "discord-channels.json", "discord-channels.json")
            return None

        if item == "atlas.discord.poster":
            if not (self._creds / "discord-poster-bot-token").is_file():
                return None
            doc = _parse_json_or_token(
                read_secret_text(self._creds, "discord-poster-bot-token"),
                "discord-poster-bot-token",
            )
            if "notify_channel_id" not in doc:
                meta = _read_json_file(self._config / "discord-poster.json", "discord-poster.json")
                if meta is not None:
                    doc = {**meta, **doc}
            return doc

        raise ServiceError(f"unsupported credential item: {item}")

    def put(self, item: str, value: Mapping[str, Any]) -> None:
        if item != "atlas.google.read" or self._state is None:
            raise ServiceError(f"cannot write {item} at runtime on the Pi (store via store-credential.sh)")
        _atomic_write_json(self._state / "google-read-grant.json", value)

    def delete(self, item: str) -> None:
        if item == "atlas.google.read" and self._state is not None:
            with contextlib.suppress(OSError):
                (self._state / "google-read-grant.json").unlink()
            return
        raise ServiceError(f"cannot delete {item} at runtime on the Pi")

    def _read_cred_json(self, name: str) -> Json | None:
        if not (self._creds / name).is_file():
            return None
        doc = _parse_json_or_token(read_secret_text(self._creds, name), name)
        return doc


class CoreBridge:
    """Maintains a resilient ``ControlClient`` connection to ``/run/atlas/core.sock``."""

    def __init__(
        self,
        core_socket: Path = DEFAULT_CORE_SOCKET,
        *,
        on_reconnect: Callable[[], Awaitable[None]] | None = None,
        on_connect: Callable[[], Awaitable[None]] | None = None,
        on_event: Callable[[str, Json], None] | None = None,
    ) -> None:
        self._path = core_socket
        self._on_reconnect = on_reconnect
        self._on_connect = on_connect
        self._on_event = on_event
        self._client: ControlClient | None = None
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None and not self._client.closed.is_set()

    async def start(self) -> None:
        self._stop.clear()
        await self._ensure_connected(initial=True)
        self._task = asyncio.create_task(self._maintain(), name="core-bridge")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def _maintain(self) -> None:
        backoff = 0.5
        while not self._stop.is_set():
            client = self._client
            if client is None or client.closed.is_set():
                if await self._ensure_connected(initial=False):
                    backoff = 0.5
                else:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 5.0)
                    continue
            assert self._client is not None  # noqa: S101
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._client.closed.wait(), timeout=5.0)

    async def _ensure_connected(self, *, initial: bool = False) -> bool:
        connected_now = False
        reconnected = False
        async with self._lock:
            if self._client is not None and not self._client.closed.is_set():
                return True
            if self._client is not None:
                await self._client.close()
                self._client = None
            client = ControlClient(self._path, self._on_event or (lambda _ev, _pl: None))
            try:
                await client.connect()
            except OSError as exc:
                log.debug("core.sock connect failed (%s)", type(exc).__name__)
                return False
            self._client = client
            connected_now = True
            reconnected = not initial
        if connected_now and self._on_connect is not None:
            with contextlib.suppress(Exception):
                await self._on_connect()
        if reconnected and self._on_reconnect is not None:
            with contextlib.suppress(Exception):
                await self._on_reconnect()
        return True

    async def call(
        self, op: str, *, raise_on_error: bool = False, timeout_s: float = CALL_TIMEOUT_S, **fields: Any
    ) -> Json | None:
        if not await self._ensure_connected():
            if raise_on_error:
                raise ControlError("core.sock unavailable")
            return None
        client = self._client
        if client is None:
            if raise_on_error:
                raise ControlError("core.sock unavailable")
            return None
        try:
            reply = await client.call(op, timeout_s=timeout_s, **fields)
        except ControlError as exc:
            log.warning("core.sock %s failed (%s)", op, exc)
            if raise_on_error:
                raise
            return None
        if not reply.get("ok"):
            code = str(reply.get("code", "UNKNOWN"))
            log.warning("core.sock %s refused (%s)", op, code)
            if raise_on_error:
                raise ControlError(code)
        return reply

    async def publish_panel(self, payload: Json) -> None:
        await self.call("panel.publish", payload=payload)

    async def publish_items(self, items: list[Json]) -> None:
        await self.call("items.publish", raise_on_error=True, items=items)

    async def publish_alert(self, payload: Json) -> None:
        await self.call("alert.publish", payload=payload)

    async def publish_portfolio_figures(self, figures: Json | None) -> None:
        await self.call("portfolio.figures", figures=figures)

    async def publish_health_figures(self, figures: Json | None) -> None:
        await self.call("health.figures", figures=figures)
