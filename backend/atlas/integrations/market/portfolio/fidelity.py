"""Fidelity "Positions" CSV import (D20, PLAN.md §2.16).

Rules from the plan:

* Columns are mapped **by header name, never by position** (Fidelity has swapped Price and Shares before).
* Non-data rows (blank lines, totals, the disclaimer block at the end, "Pending Activity") are skipped.
* The core money-market position (``SPAXX**``, ``FDRXX**``…) is cash at $1.00.
* Stocks and ETFs are priced live later; mutual funds keep the export's price as their NAV ("NAV as of").
* Anything else (options, bonds/CDs, crypto) is listed as skipped, never imported.
* Each account stays separate; its number goes only into the encrypted file.

The header names below are Fidelity's usual ones as of 2026 (not yet checked against the owner's own export;
check with ``python -m atlas.integrations.market.portfolio import --dry-run`` on the Mac, never in a session).

**A simple holdings list** is accepted too (the owner's own file, 2026-11-30): ``Symbol``, ``Quantity`` and
``Average Cost`` (per share), ``Description`` optional, no account columns. It becomes one account, "Holdings".
Cost basis is quantity x average cost; several rows of one symbol (lots) are merged. Stocks and ETFs are valued at
the average cost until the first market round prices them; mutual funds are skipped (the list has no NAV for them).
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Final

from atlas.integrations.market.portfolio.model import Account, Kind, Portfolio, Position

#: field -> accepted header names (compared case- and space-insensitively).
COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "account_number": ("Account Number",),
    "account_name": ("Account Name",),
    "symbol": ("Symbol",),
    "description": ("Description",),
    "quantity": ("Quantity",),
    "last_price": ("Last Price",),
    "current_value": ("Current Value",),
    "cost_basis": ("Cost Basis Total", "Cost Basis"),
    "average_cost": ("Average Cost", "Average Cost Basis", "Avg Cost", "Cost Per Share"),
}
REQUIRED: Final = ("account_number", "symbol", "quantity", "last_price", "current_value")
SIMPLE_REQUIRED: Final = ("symbol", "quantity", "average_cost")
SIMPLE_ACCOUNT: Final = ("0000", "Holdings")  # masked as "…" everywhere
MAX_BYTES: Final = 5 * 1024 * 1024
MAX_ROWS: Final = 2000
_TICKER = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
_FUND = re.compile(r"^[A-Z]{4}X$")  # US mutual funds: five letters ending in X
_DOWNLOADED = re.compile(r"Date downloaded\s+([A-Za-z]{3})-(\d{1,2})-(\d{4})")


class ImportError_(ValueError):  # trailing underscore: not the builtin
    """The file can't be read as a Fidelity Positions export. Messages name columns, never values."""


@dataclass
class ImportResult:
    portfolio: Portfolio
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (symbol or "row N", why)


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().strip("﻿")).lower()


def _money(text: str | None) -> Decimal | None:
    """``$1,234.56``, ``+$12.34``, ``-1.5``, ``(12.00)``; ``--`` or blank is None."""
    if text is None:
        return None
    t = text.strip()
    if t in ("", "--", "n/a", "N/A"):
        return None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").replace("$", "").replace(",", "").replace("+", "").strip()
    try:
        value = Decimal(t)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    return -value if neg else value


def _export_date(text: str, fallback: str | None) -> str | None:
    m = _DOWNLOADED.search(text)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "%b-%d-%Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return fallback


def _simple(
    body: list[list[str]], header_at: int, cell: Callable[[list[str], str], str | None], skipped: list[tuple[str, str]]
) -> list[Position]:
    """Rows of a Symbol / Quantity / Average Cost list, lots of one symbol merged."""
    lots: dict[str, tuple[Decimal, Decimal, str]] = {}  # symbol -> (quantity, cost basis, description)
    cash = Decimal(0)
    for n, row in enumerate(body, start=header_at + 2):
        raw_symbol = (cell(row, "symbol") or "").upper()
        if not raw_symbol:
            continue  # blank lines, totals, notes
        desc = (cell(row, "description") or "")[:80]
        qty, avg = _money(cell(row, "quantity")), _money(cell(row, "average_cost"))
        if raw_symbol.endswith("**") or raw_symbol in ("CASH", "USD"):
            if qty is None or qty <= 0:
                skipped.append((f"row {n}", "cash without a usable amount"))
            else:
                cash += qty
            continue
        if not _TICKER.fullmatch(raw_symbol):
            skipped.append((raw_symbol[:16], "not a stock, ETF or mutual fund (options, bonds and CDs aren't tracked)"))
        elif _FUND.fullmatch(raw_symbol):
            skipped.append((raw_symbol, "a mutual fund: this list has no price for it (Fidelity's export does)"))
        elif qty is None or qty <= 0:
            skipped.append((raw_symbol, "no quantity"))
        elif avg is None or avg <= 0:
            skipped.append((raw_symbol, "no average cost (needed until live prices arrive)"))
        else:
            q0, b0, d0 = lots.get(raw_symbol, (Decimal(0), Decimal(0), desc))
            try:  # review N1: 9e999999 x 9e999999 overflows before Position can bound it
                lots[raw_symbol] = (q0 + qty, b0 + qty * avg, d0 or desc)
            except ArithmeticError:
                skipped.append((raw_symbol, "a value is out of range"))
    out = []
    for sym, (qty, basis, desc) in lots.items():
        try:
            out.append(Position(sym, desc, "equity", qty, basis / qty, basis, "cost"))
        except (ValueError, ArithmeticError):
            skipped.append((sym, "a value is out of range"))
    if cash > 0:
        try:
            out.append(Position("CASH", "Cash", "cash", cash, Decimal(1), None))
        except ValueError:
            skipped.append(("CASH", "a value is out of range"))
    return out


def parse_positions(data: bytes, *, export_date: str | None = None, imported_at: int | None = None) -> ImportResult:
    if len(data) > MAX_BYTES:
        raise ImportError_("the file is larger than a positions export should be")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportError_("the file isn't UTF-8 text") from None
    rows: list[list[str]] = []
    try:
        for row in csv.reader(io.StringIO(text)):  # bounded while reading, not after (review N9)
            rows.append(row)
            if len(rows) > MAX_ROWS + 20:
                raise ImportError_("more rows than a positions export should have")
    except csv.Error:
        raise ImportError_("the file isn't a readable CSV") from None
    header_at = next((i for i, row in enumerate(rows[:20]) if {"symbol", "quantity"} <= {_norm(c) for c in row}), None)
    if header_at is None:
        raise ImportError_("no header row with Symbol and Quantity in the first 20 lines")
    header = [_norm(c) for c in rows[header_at]]
    index: dict[str, int] = {}
    for key, names in COLUMNS.items():
        for name in names:
            if _norm(name) in header:
                index[key] = header.index(_norm(name))
                break
    missing = [COLUMNS[k][0] for k in REQUIRED if k not in index]
    simple_missing = [COLUMNS[k][0] for k in SIMPLE_REQUIRED if k not in index]
    if missing and simple_missing:
        raise ImportError_(
            "missing column(s): "
            + ", ".join(missing)
            + " (a Fidelity Positions export), or "
            + ", ".join(simple_missing)
            + " (a simple Symbol / Quantity / Average Cost list)"
        )

    def cell(row: list[str], key: str) -> str | None:
        i = index.get(key)
        return row[i].strip() if i is not None and i < len(row) else None

    accounts: dict[str, tuple[str, list[Position]]] = {}
    skipped: list[tuple[str, str]] = []
    body = rows[header_at + 1 :]
    if len(body) > MAX_ROWS:
        raise ImportError_("more rows than a positions export should have")
    if missing:  # not Fidelity's export, but a simple holdings list has what it needs
        positions = _simple(body, header_at, cell, skipped)
        if positions:
            accounts[SIMPLE_ACCOUNT[0]] = (SIMPLE_ACCOUNT[1], positions)
        body = []
    for n, row in enumerate(body, start=header_at + 2):
        if not any(c.strip() for c in row):
            break  # the disclaimer block starts after the first blank line
        number, raw_symbol = cell(row, "account_number") or "", (cell(row, "symbol") or "").upper()
        if not number or not raw_symbol:
            continue  # totals and notes
        if raw_symbol.startswith("PENDING"):
            continue
        name = cell(row, "account_name") or ""
        desc = (cell(row, "description") or "")[:80]
        qty, price = _money(cell(row, "quantity")), _money(cell(row, "last_price"))
        value, basis = _money(cell(row, "current_value")), _money(cell(row, "cost_basis"))
        if raw_symbol.endswith("**"):  # the core money-market position
            amount = value if value is not None else qty
            try:
                if amount is None:
                    raise ValueError("no amount")
                pos = Position(raw_symbol.rstrip("*"), desc, "cash", amount, Decimal(1), None)
            except ValueError:
                skipped.append((f"row {n}", "cash position without a usable amount"))
                continue
        elif not _TICKER.fullmatch(raw_symbol):
            skipped.append((raw_symbol[:16], "not a stock, ETF or mutual fund (options, bonds and CDs aren't tracked)"))
            continue
        elif raw_symbol == "CASH":  # review N2: it would merge with the cash row in the panel
            skipped.append((raw_symbol, "a holding named CASH can't be told apart from cash"))
            continue
        elif qty is None or price is None or qty <= 0 or price <= 0:
            skipped.append((raw_symbol, "no quantity or price"))
            continue
        else:
            kind: Kind = "fund" if _FUND.fullmatch(raw_symbol) else "equity"
            try:
                pos = Position(raw_symbol, desc, kind, qty, price, basis if basis is None or basis >= 0 else None)
            except ValueError:
                skipped.append((raw_symbol, "a value is out of range"))
                continue
        accounts.setdefault(number, (name, []))[1].append(pos)
    if not accounts:
        raise ImportError_("no positions found under the header")
    portfolio = Portfolio(
        tuple(Account(num, name, tuple(ps)) for num, (name, ps) in accounts.items()),
        _export_date(text, export_date),
        imported_at,
    )
    return ImportResult(portfolio, skipped)


def _table(p: Portfolio) -> dict[tuple[str, str], Decimal]:
    return {(a.number, pos.symbol): pos.quantity for a in p.accounts for pos in a.positions}


def changes(old: Portfolio, new: Portfolio) -> list[str]:
    """Human-readable differences for the confirmation step (shown only to the owner, in their terminal)."""
    from atlas.integrations.market.portfolio.model import mask

    before, after = _table(old), _table(new)
    out = []
    for key in sorted(before.keys() | after.keys()):
        acct, sym = mask(key[0]), key[1]
        if key not in before:
            out.append(f"+ {acct} {sym}: {after[key]}")
        elif key not in after:
            out.append(f"- {acct} {sym}: was {before[key]}")
        elif before[key] != after[key]:
            out.append(f"~ {acct} {sym}: {before[key]} -> {after[key]}")
    return out


def quantity_text(q: Decimal) -> str:
    """events.v1 ``Decimal``: plain digits, no exponent, no trailing zeros."""
    return format(q.normalize(), "f")


def diff(old: Portfolio, new: Portfolio) -> tuple[list[tuple[str, str, Decimal | None, Decimal | None]], int]:
    """(account number, symbol, quantity before, quantity after) for every position that changes, and how many
    stay the same. ``None``: not held. Unmasked: the caller masks for display."""
    before, after = _table(old), _table(new)
    rows, same = [], 0
    for key in sorted(before.keys() | after.keys()):
        b, a = before.get(key), after.get(key)
        if b == a:
            same += 1
        else:
            rows.append((key[0], key[1], b, a))
    return rows, same
