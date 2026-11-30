"""Portfolio setup and import, in your own terminal (never paste its output into a chat or an issue).

    python -m atlas.integrations.market.portfolio init      [--dir DIR]          # choose a passphrase
    python -m atlas.integrations.market.portfolio import CSV [--dir DIR] [--dry-run]
    python -m atlas.integrations.market.portfolio show      [--dir DIR]
    python -m atlas.integrations.market.portfolio passwd    [--dir DIR]
    python -m atlas.integrations.market.portfolio alerts    [--dir DIR]                      # list the rules
    python -m atlas.integrations.market.portfolio alerts add SYMBOL (--move PCT | --above PRICE | --below PRICE)
    python -m atlas.integrations.market.portfolio alerts remove r3
    python -m atlas.integrations.market.portfolio alerts default (PCT | off)              # every holding, default 5

``DIR`` is atlas-market's state directory (default ``/var/lib/atlas/market``; on the Mac ``backend/.atlas-dev``).
The CSV is read where it is and never copied; only the encrypted portfolio file is written. Passphrases are read
from the terminal (``getpass``), never from arguments or the environment.

``import`` also adds the stocks and ETFs you hold to the market request set (``market.json``, ``extra``), mixed
with this install's randomly drawn decoys in one unlabelled list (``atlas.integrations.market.requestset``, D22).
Symbols only, never quantities; they are never removed, so selling something doesn't change what is requested.
``alerts add`` does the same for a symbol you don't hold. Alert rules are kept inside the encrypted file, and a
re-import keeps them. A running atlas-market that has the portfolio unlocked never writes over a file changed here: its
next save finds the change, locks, and the next unlock reads the new file (``passwd`` included; review B1).

On the Pi (review S3): run it as the service user (``sudo -u atlas-market ...``) so the files stay readable by
atlas-market, and put the CSV on tmpfs (``/run/user/...`` or ``/dev/shm``), never on the card: the raw export is
unencrypted. The command refuses the first and warns about the second.
"""

from __future__ import annotations

import argparse
import dataclasses
import getpass
import os
import sys
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from atlas.integrations.market import requestset
from atlas.integrations.market.portfolio.fidelity import ImportError_, changes, parse_positions
from atlas.integrations.market.portfolio.model import AlertRules, Portfolio, RuleKind, mask, valuation
from atlas.integrations.market.portfolio.vault import MIN_PASSPHRASE, BadPassphrase, Vault, VaultError
from atlas.integrations.market.twelvedata import SYMBOL_RE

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
        doc = vault.unlock(getpass.getpass("Portfolio passphrase: "))
    except BadPassphrase:
        raise SystemExit("Wrong passphrase.") from None
    try:
        return Portfolio.from_json(doc)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:  # no traceback: it could carry values
        raise SystemExit(f"The portfolio file decrypted but its contents are invalid ({type(exc).__name__}).") from None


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


def _show_alerts(rules: AlertRules) -> None:
    default = "off" if rules.move_pct is None else f"±{rules.move_pct}% in a day"
    print(f"Default (every stock and ETF you hold): {default}")
    for r in rules.rules:
        what = f"moves ±{r.value}% in a day" if r.kind == "move" else f"price {r.kind} {r.value}"
        print(f"  {r.id}  {r.symbol}  {what}")
    if not rules.rules:
        print("  no rules of your own")


def _number(text: str, what: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise SystemExit(f"{what}: not a number: {text!r}") from None
    return value


def _alerts(args: argparse.Namespace, vault: Vault) -> int:
    portfolio = _unlock(vault)
    rules = portfolio.alerts
    added: tuple[str, ...] = ()
    done = ""
    try:
        if args.action == "add":
            symbol = args.symbol.upper()
            if not SYMBOL_RE.fullmatch(symbol):
                raise SystemExit(f"Not a ticker symbol: {args.symbol!r}")
            kind: RuleKind = "move" if args.move is not None else "above" if args.above is not None else "below"
            text = args.move if args.move is not None else args.above if args.above is not None else args.below
            rules, rule = rules.add(symbol, kind, _number(text, f"--{kind}"))
            added = (symbol,)
            done = f"Added {rule.id}."
        elif args.action == "remove":
            changed = rules.remove(args.rule_id)
            if changed is None:
                raise SystemExit(f"No rule {args.rule_id}; see `alerts`.")
            rules = changed
            done = f"Removed {args.rule_id}."
        elif args.action == "default":
            move = None if args.pct.lower() == "off" else _number(args.pct, "default")
            rules = AlertRules(move, rules.rules)
            done = "Default changed."
        else:
            _show_alerts(rules)
            return 0
        doc = dataclasses.replace(portfolio, alerts=rules).to_json()
        Portfolio.from_json(doc)  # review B1: never save a document that wouldn't load again
    except ValueError as exc:  # out of range, too many rules (messages name the field, never a value)
        raise SystemExit(f"Can't change the alerts: {exc}") from None
    if added:  # review S2: the request set first, so a rule is never saved for a symbol that isn't requested
        try:
            new = requestset.add_extra(args.dir, added)
        except requestset.RequestSetError as exc:
            raise SystemExit(f"Nothing changed: the market request set refused the symbol ({exc}).") from None
        if new:
            print(f"{new} new symbol added to the market request set.")
    vault.save(doc)
    print(done)
    _show_alerts(rules)
    print("A running ATLAS locks the portfolio at its next save; unlock it again to pick this up.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.market.portfolio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("init", "import", "show", "passwd", "alerts"):
        p = sub.add_parser(name)
        p.add_argument("--dir", type=Path, default=Path("/var/lib/atlas/market"))
        if name == "import":
            p.add_argument("csv", type=Path)
            p.add_argument("--dry-run", action="store_true", help="parse and show what would change; write nothing")
        if name == "alerts":
            acts = p.add_subparsers(dest="action")
            add = acts.add_parser("add", help="alert on a symbol (held or not)")
            add.add_argument("symbol")
            how = add.add_mutually_exclusive_group(required=True)
            how.add_argument("--move", metavar="PCT", help="moves at least PCT %% in a day, either way")
            how.add_argument("--above", metavar="PRICE", help="price reaches PRICE or more")
            how.add_argument("--below", metavar="PRICE", help="price reaches PRICE or less")
            rm = acts.add_parser("remove", help="remove one of your rules (ids from `alerts`)")
            rm.add_argument("rule_id")
            df = acts.add_parser("default", help="the rule for every holding: a %% move in a day, or off")
            df.add_argument("pct", metavar="PCT|off")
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
            # A re-import keeps your alert rules and value history.
            imported = dataclasses.replace(result.portfolio, alerts=old.alerts, history=old.history)
            diff = changes(old, imported)
            print("\n".join(diff) if diff else "No changes in quantities.")
            if input("Save this as your portfolio? [y/N] ").strip().lower() != "y":
                print("Nothing changed.")
                return 1
            try:  # the request set first (D22): never a saved holding that isn't requested (review of the HUD import)
                new = requestset.add_extra(args.dir, imported.priced_symbols)
            except requestset.RequestSetError as exc:
                raise SystemExit(f"Nothing changed: the market request set refused the new symbols ({exc}).") from None
            vault.save(imported.to_json())
            print(f"Saved. {new} new symbol(s) added to the market request set.")
            _show(imported)
            return 0
        if args.cmd == "alerts":
            return _alerts(args, vault)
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
