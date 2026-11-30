"""Portfolio holdings in the panel (events.v1 1.5.0): rows per symbol, the ``priced`` flag, and never to the kiosk.
Everything here is fake."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

from atlas.integrations.market.portfolio.fidelity import parse_positions
from atlas.integrations.market.portfolio.model import Account, Portfolio, Position, panel, valuation
from atlas.integrations.market.twelvedata import RawQuote
from atlas.ui_server import privacy
from atlas.ui_server.protocol import Contract

NOW = 1_795_900_000_000
CONTRACT = Contract.load()
Json = dict[str, Any]


def frame(payload: Json) -> Json:
    return {"v": 1, "type": "panel.update", "seq": 0, "ts": NOW, "payload": payload}


def two_accounts() -> Portfolio:
    a = Account("X00000001", "A", (
        Position("EXMPL", "Example", "equity", Decimal(10), Decimal(100), Decimal(800)),
        Position("FAKEX", "Fund", "fund", Decimal("20.5"), Decimal(50), Decimal(1000)),
        Position("SPAXX", "Cash", "cash", Decimal(1000), Decimal(1), None),
    ))  # fmt: skip
    b = Account("X00000002", "B", (Position("EXMPL", "Example", "equity", Decimal(5), Decimal(100), None),))
    return Portfolio((a, b), "2026-11-27", NOW)


def test_rows_per_symbol_across_accounts_with_priced_flags() -> None:
    data = valuation(two_accounts(), {}, NOW)
    CONTRACT.validate("server", frame(panel(data, NOW)))
    rows = {r["symbol"]: r for r in data["holdings"]}
    assert list(rows) == ["EXMPL", "FAKEX", "CASH"]  # largest value first
    ex = rows["EXMPL"]
    assert (ex["quantity"], ex["value"], ex["priced"]) == ("15", "1500.00", "export")
    assert "cost_basis" not in ex  # one lot had no basis: no gain shown rather than a wrong one
    assert (rows["FAKEX"]["gain"], rows["FAKEX"]["gain_pct"]) == ("25.00", 2.5)
    assert rows["CASH"]["kind"] == "cash" and "gain" not in rows["CASH"]
    live = valuation(two_accounts(), {"EXMPL": RawQuote(Decimal("110.123456789"), 10.0, NOW, Decimal(100))}, NOW)
    ex = next(r for r in live["holdings"] if r["symbol"] == "EXMPL")
    assert (ex["priced"], ex["price"], ex["day_change"]) == ("live", "110.12345679", "151.85")


def test_a_simple_list_is_priced_at_cost_until_a_quote() -> None:
    simple = parse_positions(b"Symbol,Quantity,Average cost\nEXMPL,10,80\n").portfolio
    assert Portfolio.from_json(simple.to_json()) == simple  # price_from survives the vault
    (row,) = valuation(simple, {}, NOW)["holdings"]
    assert (row["priced"], row["price"], row["gain"]) == ("cost", "80", "0.00")
    (row,) = valuation(simple, {"EXMPL": RawQuote(Decimal(90), 1.0, NOW)}, NOW)["holdings"]
    assert (row["priced"], row["gain"], row["gain_pct"]) == ("live", "100.00", 12.5)


def test_the_kiosk_never_gets_holdings_and_privacy_drops_them() -> None:
    from tests.test_ui_session import Rig

    payload = panel(valuation(two_accounts(), {}, NOW), NOW)

    async def go() -> None:
        kiosk, remote = Rig(role="kiosk"), Rig()
        for rig in (kiosk, remote):
            rig.backend.model.apply("panel.update", payload)
            await rig.session.snapshot()
            await rig.session.emit("panel.update", payload)
        snap = next(f for f in kiosk.frames if f["type"] == "sync.snapshot")
        sent = [f for f in kiosk.frames if f["type"] == "panel.update"]
        assert "holdings" not in snap["payload"]["panels"][0]["data"] and "holdings" not in sent[-1]["payload"]["data"]
        assert sent[-1]["payload"]["data"]["top_movers"]  # the kiosk keeps the total and movers
        remote_sent = [f for f in remote.frames if f["type"] == "panel.update"]
        assert len(remote_sent[-1]["payload"]["data"]["holdings"]) == 3
        await remote.client(1, "privacy.set", {"on": True})
        await remote.session.emit("panel.update", payload)
        assert "holdings" not in remote.frames[-1]["payload"]["data"]

    asyncio.run(go())
    assert payload["data"]["holdings"]  # stripping copies; the shared model keeps its data
    assert privacy.for_role(payload, "remote") is payload
