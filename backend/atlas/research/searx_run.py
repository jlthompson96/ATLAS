"""Pi launcher for SearXNG (``atlas-search.service``, ADR 0005).

Ensures a per-install secret key exists in ``StateDirectory`` (never committed to git), disables
GREASE Encrypted ClientHello on proxied requests so ``atlas-egress`` can inspect the real SNI, and
runs ``searx.webapp``.
"""

from __future__ import annotations

import importlib
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Final

DEFAULT_SECRET_PATH: Final = Path("/var/lib/atlas/search/secret_key")


def ensure_secret(path: Path = DEFAULT_SECRET_PATH) -> str:
    """Return the persisted secret key, creating it once with mode 0600 if missing or empty."""
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return value


def disable_ech_when_proxied() -> None:
    """Keep Chrome TLS impersonation in curl_cffi while disabling GREASE ECH (0xfe0d).

    ``atlas-egress`` refuses any ClientHello carrying an ECH extension (``tls.py`` ``ECH_REFUSED``)
    because ECH hides the real SNI. Disabling ECH on the SearXNG client keeps the proxy's ECH
    refusal strict without rejecting brave/google cse/bing.
    """
    client_mod: Any = importlib.import_module("searx.network.client")
    network_mod: Any = importlib.import_module("searx.network.network")
    curl_opt: Any = importlib.import_module("curl_cffi").CurlOpt
    orig_new_client = client_mod.new_client

    def patched_new_client(*args: Any, **kwargs: Any) -> Any:
        proxies = kwargs.get("proxies") if "proxies" in kwargs else (args[5] if len(args) > 5 else None)
        if proxies or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
            opts = dict(kwargs.get("curl_options") or {})
            opts.setdefault(curl_opt.ECH, "false")
            kwargs["curl_options"] = opts
        return orig_new_client(*args, **kwargs)

    client_mod.new_client = patched_new_client
    network_mod.new_client = patched_new_client


def main() -> int:
    secret_path = Path(os.environ.get("ATLAS_SEARX_SECRET_FILE", str(DEFAULT_SECRET_PATH)))
    if not os.environ.get("SEARXNG_SECRET"):
        os.environ["SEARXNG_SECRET"] = ensure_secret(secret_path)
    disable_ech_when_proxied()
    webapp = importlib.import_module("searx.webapp")
    webapp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
