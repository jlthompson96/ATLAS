"""The encrypted portfolio file (D21, PLAN.md §2.16). SECURITY-CRITICAL: reviewer agent before every merge.

Format (one JSON object, UTF-8)::

    {"format": "atlas-portfolio", "v": 1,
     "kdf": {"alg": "argon2id", "t": 3, "m": 65536, "p": 4, "salt": "<b64, 16 bytes>"},
     "nonce": "<b64, 12 bytes>", "ct": "<b64: AES-256-GCM ciphertext + tag>"}

* The key is Argon2id(passphrase, salt) with the parameters in ``kdf``; 32 bytes; held in RAM only.
* AES-256-GCM with a fresh random 96-bit nonce for every write. The associated data is the canonical JSON of
  ``{"format", "v", "kdf"}``, so the header can't be altered (e.g. weaker KDF parameters) without failing the tag.
* KDF parameters are bounds-checked **before** deriving (t <= 4, m <= 256 MiB, p <= 4), so a tampered file can make
  an unlock cost at most about a second and 256 MiB (review S1).
* Writes are atomic (temporary file, fsync, rename) and 0600.
* **Compare and swap** (review B1 of the holdings/history review): ``save`` writes only over the exact file this
  object last read or wrote (SHA-256 of its bytes). If something else changed it in between (a terminal ``passwd``,
  ``import`` or ``alerts`` while atlas-market holds the portfolio unlocked), ``save`` raises ``VaultChanged`` and
  locks, so a long-running process can never put back an old document or an old passphrase.
* Nothing here logs; the passphrase and key never appear in an exception message.

``lock()`` overwrites the key buffer this class holds. That is best effort: the ``bytes`` Argon2 returns, the
``bytes(key)`` copies handed to AESGCM (which keeps its own), and the passphrase ``str`` stay in the heap until
garbage collection, and Python can't wipe them. The defence that matters is that none of them is ever written to
disk, a log, or a message (review N1).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT: Final = "atlas-portfolio"
VERSION: Final = 1
KEY_BYTES: Final = 32
NONCE_BYTES: Final = 12
SALT_BYTES: Final = 16
MIN_PASSPHRASE: Final = 12  # for setting one; unlocking just tries
MAX_PASSPHRASE: Final = 1024
MAX_FILE: Final = 8 * 1024 * 1024


@dataclass(frozen=True)
class KdfParams:
    """Argon2id cost. Default: RFC 9106's second recommended option (t=3, 64 MiB, p=4), about 0.2 s on a Pi 5."""

    t: int = 3
    m: int = 64 * 1024  # KiB
    p: int = 4

    def check(self) -> None:
        if not (1 <= self.t <= 4 and 8 * 1024 <= self.m <= 256 * 1024 and 1 <= self.p <= 4):
            raise VaultError("the portfolio file's key parameters are out of range")


class VaultError(Exception):
    """The file is missing, unreadable, malformed or out of bounds. Never says anything about the passphrase."""


class VaultChanged(VaultError):
    """The file changed since this object read or wrote it; nothing was written, and the vault is now locked."""


class BadPassphrase(VaultError):
    """Wrong passphrase, or the file was altered (AES-GCM can't tell the two apart, and that's fine)."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: Any, size: int | None = None) -> bytes:
    if not isinstance(text, str):
        raise VaultError("malformed portfolio file")
    try:
        data = binascii.a2b_base64(text, strict_mode=True)
    except binascii.Error:
        raise VaultError("malformed portfolio file") from None
    if size is not None and len(data) != size:
        raise VaultError("malformed portfolio file")
    return data


def _aad(kdf: dict[str, Any]) -> bytes:
    return json.dumps({"format": FORMAT, "v": VERSION, "kdf": kdf}, sort_keys=True, separators=(",", ":")).encode()


def _derive(passphrase: str, salt: bytes, params: KdfParams) -> bytearray:
    params.check()
    if not 1 <= len(passphrase) <= MAX_PASSPHRASE:
        raise BadPassphrase("wrong passphrase")
    raw = hash_secret_raw(
        passphrase.encode("utf-8"),
        salt,
        time_cost=params.t,
        memory_cost=params.m,
        parallelism=params.p,
        hash_len=KEY_BYTES,
        type=Type.ID,
    )
    return bytearray(raw)


class Vault:
    """One encrypted portfolio file. ``unlock`` -> read/``save`` -> ``lock``."""

    def __init__(self, path: Path, *, params: KdfParams | None = None) -> None:
        self.path = path
        self._params = params or KdfParams()
        self._key: bytearray | None = None
        self._kdf: dict[str, Any] | None = None
        self._digest: bytes | None = None  # SHA-256 of the file as last read or written (None: no file yet)

    @property
    def exists(self) -> bool:
        return self.path.is_file()

    @property
    def unlocked(self) -> bool:
        return self._key is not None

    # --- lifecycle ---

    def create(self, passphrase: str, document: dict[str, Any]) -> None:
        """Start a new file with this passphrase. Refuses to replace an existing one."""
        if self.exists:
            raise VaultError("a portfolio file already exists")
        self._new_key(passphrase)
        self.save(document)

    def unlock(self, passphrase: str) -> dict[str, Any]:
        """Derive the key, decrypt, keep the key. Raises ``BadPassphrase`` or ``VaultError``."""
        header, nonce, ct, digest = self._read()
        kdf = header["kdf"]
        params = KdfParams(kdf["t"], kdf["m"], kdf["p"])
        params.check()
        salt = _unb64(kdf["salt"], SALT_BYTES)
        key = _derive(passphrase, salt, params)
        try:
            plain = AESGCM(bytes(key)).decrypt(nonce, ct, _aad(kdf))
        except InvalidTag:
            _wipe(key)
            raise BadPassphrase("wrong passphrase") from None
        self.lock()
        self._key, self._kdf, self._digest = key, kdf, digest
        return _document(plain)

    def save(self, document: dict[str, Any]) -> None:
        if self._key is None or self._kdf is None:
            raise VaultError("the portfolio is locked")
        nonce = secrets.token_bytes(NONCE_BYTES)
        plain = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ct = AESGCM(bytes(self._key)).encrypt(nonce, plain, _aad(self._kdf))
        body = {"format": FORMAT, "v": VERSION, "kdf": self._kdf, "nonce": _b64(nonce), "ct": _b64(ct)}
        data = json.dumps(body, sort_keys=True).encode("utf-8")
        if self._on_disk() != self._digest:
            self.lock()
            raise VaultChanged("the portfolio file changed since it was unlocked; unlock it again")
        _atomic_write(self.path, data)
        self._digest = hashlib.sha256(data).digest()

    def change_passphrase(self, new: str, document: dict[str, Any]) -> None:
        """Re-encrypt under a new passphrase and a new salt (needs the vault unlocked)."""
        if self._key is None:
            raise VaultError("the portfolio is locked")
        self._new_key(new)
        self.save(document)

    def lock(self) -> None:
        if self._key is not None:
            _wipe(self._key)
        self._key, self._kdf, self._digest = None, None, None

    def _on_disk(self) -> bytes | None:
        """SHA-256 of the file now (None: there is none). Unreadable counts as changed."""
        try:
            return hashlib.sha256(self.path.read_bytes()).digest()
        except FileNotFoundError:
            return None
        except OSError:
            return b"unreadable"

    # --- internals ---

    def _new_key(self, passphrase: str) -> None:
        if not MIN_PASSPHRASE <= len(passphrase) <= MAX_PASSPHRASE:
            raise VaultError(f"the passphrase must be {MIN_PASSPHRASE} to {MAX_PASSPHRASE} characters")
        salt = secrets.token_bytes(SALT_BYTES)
        key = _derive(passphrase, salt, self._params)
        digest = self._digest  # a new key for the same file: the compare-and-swap still applies
        self.lock()
        p = self._params
        self._digest = digest
        self._key, self._kdf = key, {"alg": "argon2id", "t": p.t, "m": p.m, "p": p.p, "salt": _b64(salt)}

    def _read(self) -> tuple[dict[str, Any], bytes, bytes, bytes]:
        try:
            if self.path.stat().st_size > MAX_FILE:
                raise VaultError("the portfolio file is too large")
            raw = self.path.read_bytes()
            doc = json.loads(raw)
        except FileNotFoundError:
            raise VaultError("no portfolio file yet") from None
        except (OSError, ValueError):
            raise VaultError("the portfolio file is unreadable") from None
        if not isinstance(doc, dict) or doc.get("format") != FORMAT or doc.get("v") != VERSION:
            raise VaultError("not an ATLAS portfolio file (or a newer version)")
        kdf = doc.get("kdf")
        if (
            not isinstance(kdf, dict)
            or set(kdf) != {"alg", "t", "m", "p", "salt"}
            or kdf["alg"] != "argon2id"
            or not all(isinstance(kdf[k], int) and not isinstance(kdf[k], bool) for k in ("t", "m", "p"))
        ):
            raise VaultError("malformed portfolio file")
        nonce = _unb64(doc.get("nonce"), NONCE_BYTES)
        ct = _unb64(doc.get("ct"))
        if len(ct) < 16:
            raise VaultError("malformed portfolio file")
        return doc, nonce, ct, hashlib.sha256(raw).digest()


def _document(plain: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(plain.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise VaultError("the portfolio decrypted but isn't valid") from None
    if not isinstance(doc, dict):
        raise VaultError("the portfolio decrypted but isn't valid")
    return doc


def _wipe(buf: bytearray) -> None:
    for i in range(len(buf)):
        buf[i] = 0


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        Path(tmp).chmod(0o600)
        Path(tmp).replace(path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
