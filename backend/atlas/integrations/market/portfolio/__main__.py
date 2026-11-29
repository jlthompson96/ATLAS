"""Portfolio setup and import, in your own terminal (never paste its output into a chat or an issue).

    python -m atlas.integrations.market.portfolio init      [--dir DIR]          # choose a passphrase
    python -m atlas.integrations.market.portfolio import CSV [--dir DIR] [--dry-run]
    python -m atlas.integrations.market.portfolio show      [--dir DIR]
    python -m atlas.integrations.market.portfolio passwd    [--dir DIR]

``DIR`` is atlas-market's state directory (default ``/var/lib/atlas/market``; on the Mac ``backend/.atlas-dev``).
The CSV is read where it is and never copied; only the encrypted portfolio file is written. Passphrases are read
from the terminal (``getpass``), never from arguments or the environment.

``import`` also adds the stocks and ETFs you hold to the market request list (``market.json``, ``hidden``) so the
provider sees them in every poll alongside the decoys (D22). Symbols only, never quantities; they are never
removed automatically, so selling something doesn't change what is requested.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

from atlas.integrations.market.portfolio.fidelity import ImportError_, changes, parse_positions
from atlas.integrations.market.portfolio.model import Portfolio, mask, valuation
from atlas.integrations.market.portfolio.vault import MIN_PASSPHRASE, BadPassphrase, Vault, VaultError

VAULT_FILE = "portfolio.atlas"
MARKET_FILE = "market.json"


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


def add_hidden(directory: Path, symbols: tuple[str, ...]) -> int:
    """Union ``symbols`` into ``market.json``'s ``hidden`` list. Returns how many were new."""
    path = directory / MARKET_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            doc = {}
    except (FileNotFoundError, ValueError):
        doc = {}
    old = {str(s) for s in doc.get("hidden", [])}
    doc["hidden"] = sorted(old | set(symbols))
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    return len(set(symbols) - old)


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
    vault = Vault(vault_path(args.dir))
    try:
        if args.cmd == "init":
            if vault.exists:
                raise SystemExit(f"{vault.path} already exists; use passwd to change the passphrase.")
            vault.create(_ask_new(), Portfolio().to_json())
            print(f"Created {vault.path}. Next: import a Fidelity Positions CSV.")
            return 0
        if args.cmd == "import":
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
            new = add_hidden(args.dir, result.portfolio.priced_symbols)
            print(f"Saved. {new} new symbol(s) added to the market request list.")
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
