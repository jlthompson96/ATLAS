"""Portfolio setup and import, in your own terminal (never paste its output into a chat or an issue).

    python -m atlas.integrations.market.portfolio init      [--dir DIR]          # choose a passphrase
    python -m atlas.integrations.market.portfolio import CSV [--dir DIR] [--dry-run]
    python -m atlas.integrations.market.portfolio show      [--dir DIR]
    python -m atlas.integrations.market.portfolio passwd    [--dir DIR]

``DIR`` is atlas-market's state directory (default ``/var/lib/atlas/market``; on the Mac ``backend/.atlas-dev``).
The CSV is read where it is and never copied; only the encrypted portfolio file is written. Passphrases are read
from the terminal (``getpass``), never from arguments or the environment.

``import`` also adds the stocks and ETFs you hold to the market request set (``market.json``, ``extra``), mixed
with this install's randomly drawn decoys in one unlabelled list (``atlas.integrations.market.requestset``, D22).
Symbols only, never quantities; they are never removed, so selling something doesn't change what is requested.

On the Pi (review S3): run it as the service user (``sudo -u atlas-market ...``) so the files stay readable by
atlas-market, and put the CSV on tmpfs (``/run/user/...`` or ``/dev/shm``), never on the card: the raw export is
unencrypted. The command refuses the first and warns about the second.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from datetime import date
from pathlib import Path

from atlas.integrations.market import requestset
from atlas.integrations.market.portfolio.fidelity import ImportError_, changes, parse_positions
from atlas.integrations.market.portfolio.model import Portfolio, mask, valuation
from atlas.integrations.market.portfolio.vault import MIN_PASSPHRASE, BadPassphrase, Vault, VaultError

VAULT_FILE = "portfolio.atlas"
TMPFS_PREFIXES = ("/run/", "/dev/shm/")  # noqa: S108 - a path check, nothing is written there


def vault_path(directory: Path) -> Path:
    return directory / VAULT_FILE


def _ask_new() -> str:
    first = getpass.getpass(f"New portfolio passphrase ({MIN_PASSPHRASE}+ characters): ")
    if getpass.getpass("Again: ") != first:
        raise SystemExit("The two passphrases differ; nothing changed.")
    return first


def _unlock(vault: Vault) -> Portfolio:
    try:
        return Portfolio.from_json(vault.unlock(getpass.getpass("Portfolio passphrase: ")))
    except BadPassphrase:
        raise SystemExit("Wrong passphrase.") from None


def _owner_check(directory: Path) -> None:
    """The state directory must belong to whoever runs this (the service user on the Pi): a file created by root
    would be unreadable to atlas-market, and the HUD would say there's no portfolio."""
    if directory.exists() and directory.stat().st_uid != os.geteuid():
        raise SystemExit(f"{directory} belongs to another user; run this as that user (sudo -u atlas-market ...).")


def _tmpfs_warning(csv: Path) -> None:
    if sys.platform.startswith("linux") and not str(csv.resolve()).startswith(TMPFS_PREFIXES):
        print("warning: the CSV isn't on tmpfs; delete it after the import (it's unencrypted).", file=sys.stderr)


def _show(p: Portfolio) -> None:
    data = valuation(p, {}, int(time.time() * 1000))
    print(f"Total {data['total_value']} USD at export prices; {len(p.accounts)} account(s), export {p.export_date}")
    for a in p.accounts:
        print(f"  {mask(a.number)} {a.name}: {len(a.positions)} positions")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.market.portfolio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("init", "import", "show", "passwd"):
        p = sub.add_parser(name)
        p.add_argument("--dir", type=Path, default=Path("/var/lib/atlas/market"))
        if name == "import":
            p.add_argument("csv", type=Path)
            p.add_argument("--dry-run", action="store_true", help="parse and show what would change; write nothing")
    args = ap.parse_args(argv)
    _owner_check(args.dir)
    vault = Vault(vault_path(args.dir))
    try:
        if args.cmd == "init":
            if vault.exists:
                raise SystemExit(f"{vault.path} already exists; use passwd to change the passphrase.")
            vault.create(_ask_new(), Portfolio().to_json())
            print(f"Created {vault.path}. Next: import a Fidelity Positions CSV.")
            return 0
        if args.cmd == "import":
            _tmpfs_warning(args.csv)
            try:
                result = parse_positions(
                    args.csv.read_bytes(), export_date=date.today().isoformat(), imported_at=int(time.time() * 1000)
                )
            except (OSError, ImportError_) as exc:
                raise SystemExit(f"Can't import {args.csv.name}: {exc}") from None
            for what, why in result.skipped:
                print(f"skipped {what}: {why}")
            if args.dry_run:
                _show(result.portfolio)
                print("Dry run: nothing written.")
                return 0
            old = _unlock(vault)
            diff = changes(old, result.portfolio)
            print("\n".join(diff) if diff else "No changes in quantities.")
            if input("Save this as your portfolio? [y/N] ").strip().lower() != "y":
                print("Nothing changed.")
                return 1
            vault.save(result.portfolio.to_json())
            new = requestset.add_extra(args.dir, result.portfolio.priced_symbols)
            print(f"Saved. {new} new symbol(s) added to the market request set.")
            _show(result.portfolio)
            return 0
        if args.cmd == "show":
            _show(_unlock(vault))
            return 0
        portfolio = _unlock(vault)  # passwd
        vault.change_passphrase(_ask_new(), portfolio.to_json())
        print("Passphrase changed.")
        return 0
    except VaultError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        vault.lock()


if __name__ == "__main__":
    sys.exit(main())
