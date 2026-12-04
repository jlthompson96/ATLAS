"""Task Scheduler launcher for atlas-hostd and atlas-hostd-helper with rotating log files.

Intended to be invoked directly by Windows Task Scheduler so python.exe is the tracked task PID.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3 or args[0] not in ("service", "helper"):
        print("usage: run_task.py <service|helper> <config.toml> <log_file>", file=sys.stderr)
        return 2

    mode, config_path, log_path = args
    hostd_root = Path(__file__).resolve().parents[1]
    if str(hostd_root) not in sys.path:
        sys.path.insert(0, str(hostd_root))

    log_file = Path(log_path)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)

    if mode == "service":
        from atlas_hostd.__main__ import main as hostd_main

        return hostd_main([config_path])

    from atlas_hostd.helper import main as helper_main

    return helper_main([config_path])


if __name__ == "__main__":
    raise SystemExit(main())
