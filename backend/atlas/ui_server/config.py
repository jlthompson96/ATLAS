"""atlas-ui configuration. Secrets come from systemd credentials (contracts/services.md section 4):
``tls-key``, ``device-token-key`` and ``stepup-pin-hash`` are files in ``$CREDENTIALS_DIRECTORY``."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path

from atlas.ui_server.security import default_origins

TLS_KEY_CRED = "tls-key"
DEVICE_KEY_CRED = "device-token-key"
PIN_HASH_CRED = "stepup-pin-hash"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class UiConfig:
    port: int
    tls_cert: Path
    tls_key: Path
    device_key: bytes = field(repr=False)
    pin_hash: str = field(repr=False)
    state_dir: Path = Path("/var/lib/atlas/ui")  # the unit's StateDirectory=atlas/ui
    static_dir: Path = Path("/var/lib/atlas/current/hud")
    core_socket: Path = Path("/run/atlas/core.sock")
    #: atlas-voice (``/run/atlas/voice.sock``, services.md section 2). ``None``: no voice, ptt.start is refused.
    voice_socket: Path | None = None
    #: atlas-market (``/run/atlas/market.sock``, services.md 1.7.0). ``None``: portfolio.unlock answers NOT_AVAILABLE.
    market_socket: Path | None = None
    #: atlas-google (``/run/atlas/google.sock``, services.md 1.8.0). ``None``: google.reauth answers NOT_AVAILABLE.
    google_socket: Path | None = None
    #: atlas-health (``/run/atlas/health.sock``, services.md 1.13.0). ``None``: health.reauth answers NOT_AVAILABLE.
    health_socket: Path | None = None
    #: Addresses to bind: the Pi's LAN IP and loopback (services.md section 2). Never 0.0.0.0 by default.
    hosts: tuple[str, ...] = ("127.0.0.1",)
    #: Extra Origins (``https://atlas.lan``) besides the loopback names.
    extra_origins: tuple[str, ...] = ()
    max_connections: int = 16

    @property
    def allowed_origins(self) -> frozenset[str]:
        return default_origins(self.port, self.extra_origins)


def read_credential(directory: Path, name: str) -> bytes:
    path = directory / name
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"credential {name!r} not readable in {directory}: {exc.strerror}") from None
    if not data.strip():
        raise ConfigError(f"credential {name!r} is empty")
    return data


def credentials_dir(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    env = os.environ.get("CREDENTIALS_DIRECTORY")
    if not env:
        raise ConfigError("no credentials directory: pass --credentials-dir or run under systemd (LoadCredential=)")
    return Path(env)


def load_config(
    *,
    credentials: Path,
    tls_cert: Path,
    port: int = 443,
    state_dir: Path | None = None,
    static_dir: Path | None = None,
    core_socket: Path | None = None,
    voice_socket: Path | None = None,
    market_socket: Path | None = None,
    google_socket: Path | None = None,
    health_socket: Path | None = None,
    hosts: tuple[str, ...] = ("127.0.0.1",),
    extra_origins: tuple[str, ...] = (),
) -> UiConfig:
    for host in hosts:
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            raise ConfigError(f"--host must be an IP address, got {host!r}") from None
        if addr.is_unspecified:  # services.md section 2: the LAN address and loopback, never every address
            raise ConfigError(f"--host {host} would listen on every address; give the Pi's LAN address")
    defaults = UiConfig(port, tls_cert, credentials / TLS_KEY_CRED, b"", "")
    return UiConfig(
        port=port,
        tls_cert=tls_cert,
        tls_key=credentials / TLS_KEY_CRED,
        device_key=read_credential(credentials, DEVICE_KEY_CRED),
        pin_hash=read_credential(credentials, PIN_HASH_CRED).decode().strip(),
        state_dir=state_dir or defaults.state_dir,
        static_dir=static_dir or defaults.static_dir,
        core_socket=core_socket or defaults.core_socket,
        voice_socket=voice_socket,
        market_socket=market_socket,
        google_socket=google_socket,
        health_socket=health_socket,
        hosts=hosts,
        extra_origins=extra_origins,
    )
