"""Alert rules from the HUD and import preview totals (events.v1 1.7.0, services.md 1.7.2), plus the fixes from the
holdings/history security review: the vault's compare-and-swap (B1), the kiosk allowlist (S1), the import rebase (S2)
and nits N1-N4. Everything here is fake (CLAUDE.md)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import shutil
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from atlas.core.control import MAX_PANEL_BYTES
from atlas.integrations.market import requestset
from atlas.integrations.market.portfolio.fidelity import parse_positions
from atlas.integrations.market.portfolio.link import MarketClient
from atlas.integrations.market.portfolio.model import (
    HISTORY_SHOWN,
    MAX_HOLDING_ROWS,
    MAX_RULES,
    Account,
    AlertRules,
    HistoryPoint,
    Portfolio,
    Position,
    cost_basis_total,
    panel,
    valuation,
)
from atlas.integrations.market.portfolio.service import MAX_RULE_CHANGES, MarketServer
from atlas.integrations.market.portfolio.vault import Vault, VaultChanged
from atlas.integrations.market.twelvedata import RawQuote
from atlas.ui_server import privacy
from atlas.uipeer import SameUserPeer
from tests.test_portfolio_import import CONTRACT, CSV, FAST, NOW, PASS, Rig, frame

Json = dict[str, Any]
NEW_PASS = "atlas-mock-portfolio-2"  # noqa: S105 - obviously fake (CLAUDE.md)


def _rules(rig: Rig) -> Json:
    data: Json = rig.published[-1]["data"]
    CONTRACT.validate("server", frame("panel.update", rig.published[-1]))
    rules: Json = data["alert_rules"]
    return rules


# --- atlas-market: portfolio.alert_rule ------------------------------------------------------------------------


def test_add_remove_and_default_apply_at_once_and_are_saved(tmp_path: Path) -> None:
    rig = Rig(tmp_path)  # held(): default 3%, r1 SPY below 500

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        assert _rules(rig) == {
            "move_pct": "3",
            "rules": [{"rule_id": "r1", "symbol": "SPY", "kind": "below", "value": "500"}],
        }
        add = {"change": "add", "symbol": "QQQ", "kind": "above", "value": "550.25"}
        assert await rig.svc.alert_rule(add) == (None, None)
        assert _rules(rig)["rules"][-1] == {"rule_id": "r2", "symbol": "QQQ", "kind": "above", "value": "550.25"}
        assert "QQQ" in requestset.load(rig.dir)[1]  # a symbol you don't hold is requested (D22)
        assert rig.holdings[-1] == ("EXMPL", "QQQ", "SPY")
        assert await rig.svc.alert_rule({"change": "remove", "rule_id": "r1"}) == (None, None)
        assert await rig.svc.alert_rule({"change": "default", "move_pct": None}) == (None, None)
        assert _rules(rig) == {
            "move_pct": None,
            "rules": [{"rule_id": "r2", "symbol": "QQQ", "kind": "above", "value": "550.25"}],
        }
        on_disk = rig.on_disk().alerts
        assert on_disk.move_pct is None and [r.id for r in on_disk.rules] == ["r2"]
        assert await rig.svc.alert_rule({"change": "default", "move_pct": "4.5"}) == (None, None)
        assert rig.on_disk().alerts.move_pct == Decimal("4.5")

    asyncio.run(go())


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"change": "add", "symbol": "NVDA", "kind": "move", "value": "100.5"}, "RULE_INVALID"),
        ({"change": "add", "symbol": "NVDA", "kind": "move", "value": "0"}, "RULE_INVALID"),
        ({"change": "add", "symbol": "NVDA", "kind": "above", "value": "1000000000"}, "RULE_INVALID"),
        ({"change": "default", "move_pct": "0"}, "RULE_INVALID"),
        ({"change": "default", "move_pct": "101"}, "RULE_INVALID"),
        ({"change": "remove", "rule_id": "r9"}, "UNKNOWN_RULE"),
    ],
)
def test_refusals_change_nothing_and_never_echo_values(tmp_path: Path, change: Json, code: str) -> None:
    rig = Rig(tmp_path)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        before = rig.vault_path.read_bytes()
        got, message = await rig.svc.alert_rule(change)
        assert got == code and message
        for v in change.values():
            assert v not in ("100.5", "1000000000", "101") or v not in message
        assert rig.vault_path.read_bytes() == before

    asyncio.run(go())


def test_locked_rate_limited_and_at_most_50_rules(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)

    async def go() -> None:
        assert (await rig.svc.alert_rule({"change": "default", "move_pct": "5"}))[0] == "PORTFOLIO_LOCKED"
        assert await rig.svc.unlock(PASS) is None
        for i in range(MAX_RULES - 1):  # r1 is there already
            assert await rig.svc.alert_rule({"change": "add", "symbol": f"S{i}", "kind": "move", "value": "2"}) == (
                None,
                None,
            ), i
            rig.now[0] += 30_000  # 49 changes, spread so the rate limit doesn't apply
        assert (await rig.svc.alert_rule({"change": "add", "symbol": "ONE", "kind": "move", "value": "2"}))[0] == (
            "RULE_INVALID"
        )
        for _ in range(MAX_RULE_CHANGES):
            await rig.svc.alert_rule({"change": "default", "move_pct": "5"})
        assert (await rig.svc.alert_rule({"change": "default", "move_pct": "5"}))[0] == "RATE_LIMITED"

    asyncio.run(go())


def test_a_full_request_set_saves_no_rule(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    requestset.save(tmp_path, {"symbols": ["SPY"], "extra": [f"X{i:03d}" for i in range(requestset.MAX_EXTRA)]})

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        code, _ = await rig.svc.alert_rule({"change": "add", "symbol": "NEWX", "kind": "move", "value": "2"})
        assert code == "RULE_INVALID" and len(rig.on_disk().alerts.rules) == 1

    asyncio.run(go())


def test_market_socket_checks_the_shape_and_never_logs_symbols(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-ar-", dir="/tmp"))
        rig = Rig(base)
        server = MarketServer(rig.svc, SameUserPeer())
        await server.start(base / "market.sock")
        try:
            client = MarketClient(base / "market.sock")
            add = {"change": "add", "symbol": "ZZTOP", "kind": "move", "value": "2"}
            assert (await client.alert_rule(add))[0] == "PORTFOLIO_LOCKED"
            assert await client.unlock(PASS) is None
            assert await client.alert_rule(add) == (None, None)
            for bad in (
                {**add, "extra": 1},
                {**add, "value": "1e3"},
                {**add, "value": 2},
                {**add, "kind": "sideways"},
                {**add, "symbol": "lower"},
                {"change": "remove", "rule_id": "x1"},
                {"change": "default"},
                {"change": "rename"},
            ):
                assert (await client.alert_rule(bad))[0] == "INVALID_MESSAGE", bad
        finally:
            await server.stop()
            shutil.rmtree(base, ignore_errors=True)

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "ZZTOP" not in caplog.text


def test_mock_alert_rules() -> None:
    from atlas.ui_server.mock.session import MOCK_PASSPHRASE
    from tests.test_mock_server import Harness, run

    async def go() -> None:
        h = Harness()
        await h.session.snapshot()
        add = {"change": "add", "symbol": "QQQ", "kind": "above", "value": "550"}
        assert h.result(await h.send("portfolio.alert_rule", add))["code"] == "PORTFOLIO_LOCKED"
        await h.send("portfolio.unlock", {"passphrase": MOCK_PASSPHRASE})
        out = await h.send("portfolio.alert_rule", add)
        assert h.result(out)["ok"] is True
        rules = next(f["payload"]["data"]["alert_rules"] for f in out if f["type"] == "panel.update")
        assert rules["rules"][-1]["symbol"] == "QQQ"
        assert h.result(await h.send("portfolio.alert_rule", {"change": "remove", "rule_id": "r9"}))["code"] == (
            "UNKNOWN_RULE"
        )
        assert h.result(await h.send("portfolio.alert_rule", {"change": "default", "move_pct": "0"}))["code"] == (
            "RULE_INVALID"
        )

    run(go())


# --- atlas-ui ----------------------------------------------------------------------------------------------------


def test_ui_forwards_rules_without_a_pin_but_not_from_the_kiosk_or_in_privacy_mode() -> None:
    from tests.test_ui_session import Rig as SessionRig

    def result(s: Any) -> Json:
        return next(f["payload"] for f in reversed(s.frames) if f["type"] == "request.result")

    change = {"change": "add", "symbol": "NVDA", "kind": "move", "value": "3"}

    async def go() -> None:
        s = SessionRig()
        await s.session.snapshot()
        await s.client(1, "portfolio.alert_rule", change)
        assert result(s)["ok"] is True and s.backend.calls[-1] == ("portfolio.alert_rule", change)

        kiosk = SessionRig(role="kiosk")
        await kiosk.session.snapshot()
        await kiosk.client(1, "portfolio.alert_rule", change)
        assert result(kiosk)["code"] == "FORBIDDEN_DEVICE"
        assert not any(c[0] == "portfolio.alert_rule" for c in kiosk.backend.calls)

        p = SessionRig()
        await p.session.snapshot()
        await p.client(1, "privacy.set", {"on": True})
        await p.client(2, "portfolio.alert_rule", change)
        assert result(p)["code"] == "PRIVACY_MODE"
        assert not any(c[0] == "portfolio.alert_rule" for c in p.backend.calls)

    asyncio.run(go())


def _unlocked_shape_properties() -> set[str]:
    schema = json.loads((Path(__file__).parents[2] / "contracts" / "events.v1.schema.json").read_text("utf-8"))
    unlocked = next(s for s in schema["$defs"]["PortfolioData"]["oneOf"] if "total_value" in s["properties"])
    return set(unlocked["properties"])


def test_s1_every_portfolio_field_is_decided_for_the_kiosk() -> None:
    props = _unlocked_shape_properties()
    assert privacy.KIOSK_SHOWN.isdisjoint(privacy.KIOSK_HIDDEN)
    undecided = props - privacy.KIOSK_SHOWN - privacy.KIOSK_HIDDEN
    assert not undecided, f"decide whether the kiosk may see {sorted(undecided)} (ui_server/privacy.py)"


def test_s1_the_kiosk_gets_only_allowlisted_fields() -> None:
    data = {k: "x" for k in _unlocked_shape_properties() | {"some_future_field"}}
    update = {"panel_id": "portfolio", "data": data}
    seen = privacy.for_role(update, "kiosk")["data"]
    assert set(seen) == privacy.KIOSK_SHOWN and "alert_rules" not in seen
    assert privacy.for_role(update, "remote") is update


# --- import preview totals and the rebase (S2) -------------------------------------------------------------


def test_preview_carries_totals_before_the_lists_are_cut(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)
    rows = "\n".join(f"T{i:04d},{i + 1},10" for i in range(350))
    csv = "Symbol,Quantity,Average Cost\n" + rows + "\n" + "\n".join(f"BAD{i}!,1,1" for i in range(60))

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        code, _, preview = await rig.svc.import_preview(csv)
        assert code is None and preview is not None
        assert len(preview["changes"]) == 300 and preview["changes_total"] == 351  # 350 new, EXMPL gone
        assert len(preview["skipped"]) == 50 and preview["skipped_total"] == 60
        CONTRACT.validate("server", frame("portfolio.preview", preview))

    asyncio.run(go())


def test_s2_a_save_keeps_a_close_and_a_rule_made_after_the_preview(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        _, _, preview = await rig.svc.import_preview(CSV)
        assert preview is not None
        assert await rig.svc.alert_rule({"change": "default", "move_pct": "7"}) == (None, None)
        assert rig.svc.portfolio is not None
        point = HistoryPoint("2026-11-27", Decimal(1000), None)
        rig.svc.portfolio = dataclasses.replace(rig.svc.portfolio, history=(point,))  # as if a close was just recorded
        assert await rig.svc.import_save(preview["import_id"]) == (None, None)
        saved = rig.on_disk()
        assert saved.alerts.move_pct == Decimal(7) and saved.history == (point,)

    asyncio.run(go())


# --- B1: never write over a file changed behind atlas-market's back ------------------------------------------


def test_b1_a_terminal_passwd_is_never_undone_by_a_running_service(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)
    quotes = {"EXMPL": RawQuote(Decimal(11), 1.0, NOW, Decimal(10))}

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        cli = Vault(rig.vault_path, params=FAST)  # the terminal `passwd`, while the service holds the old key
        doc = cli.unlock(PASS)
        cli.change_passphrase(NEW_PASS, doc)
        cli.lock()
        code, message = await rig.svc.alert_rule({"change": "default", "move_pct": "4"})
        assert code == "PORTFOLIO_LOCKED" and message
        assert rig.published[-1]["data"] == {"locked": True} and not rig.svc.unlocked
        with pytest.raises(Exception, match="wrong passphrase"):
            Vault(rig.vault_path).unlock(PASS)  # the old passphrase stays dead
        assert await rig.svc.unlock(NEW_PASS) is None
        await rig.svc.on_quotes(quotes, NOW)
        assert rig.svc.unlocked

    asyncio.run(go())


def test_b1_the_daily_close_and_an_import_lock_instead_of_writing(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        _, _, preview = await rig.svc.import_preview(CSV)
        assert preview is not None
        changed = Vault(rig.vault_path, params=FAST)
        doc = changed.unlock(PASS)
        changed.save({**doc, "export_date": "2026-11-02"})  # a terminal `alerts` or `import`
        changed.lock()
        before = rig.vault_path.read_bytes()
        assert (await rig.svc.import_save(preview["import_id"]))[0] == "PORTFOLIO_LOCKED"
        assert rig.vault_path.read_bytes() == before and not rig.svc.unlocked

    asyncio.run(go())


def test_b1_vault_compare_and_swap(tmp_path: Path) -> None:
    path = tmp_path / "p.atlas"
    a = Vault(path, params=FAST)
    a.create(PASS, {"n": 1})
    a.save({"n": 2})  # its own writes are fine
    b = Vault(path, params=FAST)
    b.unlock(PASS)
    b.save({"n": 3})
    with pytest.raises(VaultChanged):
        a.save({"n": 4})
    assert not a.unlocked and Vault(path, params=FAST).unlock(PASS) == {"n": 3}
    c = Vault(tmp_path / "new.atlas", params=FAST)
    c._new_key(PASS)
    (tmp_path / "new.atlas").write_bytes(b"{}")
    with pytest.raises(VaultChanged):
        c.save({"n": 1})


# --- nits ----------------------------------------------------------------------------------------------------------


def test_n1_an_overflowing_row_is_skipped_not_a_traceback() -> None:
    data = b"Symbol,Quantity,Average Cost\nAAA,9e999999,9e999999\nBBB,2,10\n"
    result = parse_positions(data)
    assert [p.symbol for a in result.portfolio.accounts for p in a.positions] == ["BBB"]
    assert ("AAA", "a value is out of range") in result.skipped


def test_n2_a_fidelity_holding_named_cash_is_skipped() -> None:
    head = "Account Number,Account Name,Symbol,Description,Quantity,Last Price,Current Value,Cost Basis Total\n"
    rows = "X00000001,F,CASH,Odd ticker,10,5.00,50.00,40.00\nX00000001,F,SPAXX**,Money market,,,100.00,\n"
    result = parse_positions((head + rows).encode())
    kinds = {(p.symbol, p.kind) for a in result.portfolio.accounts for p in a.positions}
    assert kinds == {("SPAXX", "cash")} and any(what == "CASH" for what, _ in result.skipped)


def test_n3_history_cost_basis_counts_only_positions_with_one() -> None:
    held_ = (
        Position("AAA", "F", "equity", Decimal(10), Decimal(100), Decimal(800)),
        Position("BBB", "F", "equity", Decimal(5), Decimal(10), None),
        Position("SPAXX", "Cash", "cash", Decimal(300), Decimal(1), None),
    )
    p = Portfolio((Account("X00000001", "F", held_),), "2026-11-01", NOW)
    assert cost_basis_total(p) == Decimal(800)
    assert cost_basis_total(Portfolio((Account("X00000001", "F", held_[1:]),), "2026-11-01", NOW)) is None


def test_n4_a_worst_case_portfolio_panel_fits_core_and_the_contract() -> None:
    long = Decimal("123456789.12345678")
    positions = tuple(
        Position(f"S{i:03d}XXXXXX", "F" * 80, "equity", long, Decimal("99999.12345678"), long)
        for i in range(MAX_HOLDING_ROWS + 20)
    )
    rules = AlertRules(Decimal("99.12345678"))
    for i in range(MAX_RULES):
        rules, _ = rules.add(f"R{i:03d}XXXXXXX", "above", Decimal("999999999.12345678"))
    history = tuple(
        HistoryPoint(f"{2020 + i // 365:04d}-{1 + (i // 28) % 12:02d}-{1 + i % 28:02d}", long, long)
        for i in range(HISTORY_SHOWN + 10)
    )
    history = tuple(sorted({h.date: h for h in history}.values(), key=lambda h: h.date))
    p = Portfolio((Account("X00000001", "F", positions),), "2026-11-01", NOW, rules, history)
    quotes = {pos.symbol: RawQuote(Decimal("99999.12345678"), -9.99, NOW, Decimal("88888.1")) for pos in positions}
    data = valuation(p, quotes, NOW)
    data["alerts"] = [{"alert_id": f"a{i:063d}", "symbol": "S000XXXXXX", "message": "M" * 120} for i in range(10)]
    from atlas.integrations.market.portfolio.service import _rules_json

    data["alert_rules"] = _rules_json(rules)
    payload = panel(data, NOW)
    CONTRACT.validate("server", frame("panel.update", payload))
    size = len(json.dumps(payload))
    assert size <= MAX_PANEL_BYTES, f"worst-case portfolio panel is {size} bytes, core refuses over {MAX_PANEL_BYTES}"
