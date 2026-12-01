"""Where the Discord reader bot token and channel allowlist live on the Mac: the macOS Keychain.

Same threat notes as the Google PoC (docs/runbooks/google-dev.md / discord-dev.md): PLAN §7.0 keeps real
tokens off the Mac; for the PoC they live here, encrypted at rest by the Keychain (tied to the login), never
in a plain file. On the Pi the token comes from systemd-creds (``discord-reader-bot-token``); the allowlist
is config.

* Values are stored base64-encoded JSON, so they are plain ``[A-Za-z0-9+/=]`` for ``security``'s parser.
* Secrets never go on a command line (other processes can read argv): ``security -i`` reads the add command
  from stdin. Reading uses ``find-generic-password -w``, whose output is captured by the pipe, never printed.
* Errors name the item, never its value.
"""

from __future__ import annotations

import base64
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Protocol

SECURITY: Final = "/usr/bin/security"
ACCOUNT: Final = "atlas"
TOKEN_ITEM: Final = "atlas.discord.reader"  # noqa: S105  {"token": "..."}
CHANNELS_ITEM: Final = "atlas.discord.channels"  # {"channels": [{"id": "...", "label": "#builds"}, ...]}
# Separate poster bot (Send Messages); used for pending-approval notices and later discord.post.
POSTER_ITEM: Final = "atlas.discord.poster"  # noqa: S105  {"token", "notify_channel_id", "notify_label"}
TIMEOUT_S: Final = 15.0
MAX_VALUE: Final = 16 * 1024
Json = dict[str, Any]


class StoreError(Exception):
    pass


class SecretStore(Protocol):
    def get(self, item: str) -> Json | None: ...
    def put(self, item: str, value: Mapping[str, Any]) -> None: ...
    def delete(self, item: str) -> None: ...


def _encode(value: Mapping[str, Any]) -> str:
    text = base64.b64encode(json.dumps(dict(value), separators=(",", ":")).encode()).decode()
    if len(text) > MAX_VALUE:
        raise StoreError("value too large")
    return text


def _decode(text: str, item: str) -> Json:
    try:
        value = json.loads(base64.b64decode(text.strip(), validate=True))
    except (ValueError, TypeError):
        raise StoreError(f"{item} is not readable; run setup again") from None
    if not isinstance(value, dict):
        raise StoreError(f"{item} is not readable; run setup again")
    return value


class KeychainStore:
    """The login Keychain (or ``keychain``, a keychain file, in tests)."""

    def __init__(self, keychain: Path | None = None) -> None:
        self._keychain = [str(keychain)] if keychain is not None else []

    def _run(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(  # noqa: S603 (fixed binary; no secret in args)
                [SECURITY, *args], input=stdin, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise StoreError(f"the Keychain isn't reachable ({type(exc).__name__})") from None

    def get(self, item: str) -> Json | None:
        done = self._run(["find-generic-password", "-a", ACCOUNT, "-s", item, "-w", *self._keychain])
        if done.returncode == 44:  # errSecItemNotFound
            return None
        if done.returncode != 0:
            raise StoreError(f"can't read {item} from the Keychain (status {done.returncode})")
        return _decode(done.stdout, item)

    def put(self, item: str, value: Mapping[str, Any]) -> None:
        target = " ".join(f'"{k}"' for k in self._keychain)  # a temp-file path in tests; never user input
        command = f'add-generic-password -a {ACCOUNT} -s {item} -w "{_encode(value)}" -U {target}\n'
        done = self._run(["-i"], stdin=command)
        if done.returncode != 0 or "error" in done.stderr.lower() or self.get(item) != dict(value):
            raise StoreError(f"can't write {item} to the Keychain")  # read back: a cut-off line is caught

    def delete(self, item: str) -> None:
        done = self._run(["delete-generic-password", "-a", ACCOUNT, "-s", item, *self._keychain])
        if done.returncode not in (0, 44):
            raise StoreError(f"can't delete {item} from the Keychain (status {done.returncode})")


class MemoryStore:
    """Tests only."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, item: str) -> Json | None:
        return _decode(self.items[item], item) if item in self.items else None

    def put(self, item: str, value: Mapping[str, Any]) -> None:
        self.items[item] = _encode(value)

    def delete(self, item: str) -> None:
        self.items.pop(item, None)
