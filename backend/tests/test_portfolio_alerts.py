"""Portfolio alerts (PLAN.md §2.16): the rules in the encrypted document, the engine, the panel, the CLI, and the
notice atlas-core gives at the next turn. Every symbol, quantity and price here is fake."""

from __future__ import annotations

import asyncio
import functools
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from atlas.core.portfolio_answer import alert_notice
from atlas.integrations.market.portfolio import __main__ as cli
from atlas.integrations.market.portfolio.alerts import MAX_SHOWN, AlertEngine
from atlas.integrations.market.portfolio.model import (
    MAX_RULES,
    Account,
    AlertRule,
    AlertRules,
    Portfolio,
    Position,
    panel,
)
from atlas.integrations.market.portfolio.service import PortfolioService
from atlas.integrations.market.portfolio.vault import KdfParams, Vault
from atlas.integrations.market.twelvedata import RawQuote
from atlas.ui_server.protocol import Contract

FAST = KdfParams(t=1, m=8 * 1024, p=1)
PASS = "atlas-mock-portfolio"  # noqa: S105 - obviously fake (CLAUDE.md)
DAY_MS = 86_400_000
NOW = 1_795_900_000_000  # 2026-11-28 (US Eastern), a Saturday: the engine doesn't care, quotes do
CANARY_QTY = Decimal("31337.123")  # must never appear in any alert text


def holding(symbol: str, kind: str = "equity") -> Position:
    return Position(symbol, "Fake Co", kind, CANARY_QTY, Decimal("100"), Decimal("1000"))  # type: ignore[arg-type]


def portfolio(*symbols: str, rules: AlertRules | None = None) -> Portfolio:
    acct = Account("X00000009", "Fake", tuple(holding(s) for s in symbols))
    return Portfolio((acct,), "2026-11-27", NOW, rules if rules is not None else AlertRules())


def q(price: str, pct: float, at: int = NOW) -> RawQuote:
    return RawQuote(Decimal(price), pct, at)


# --- rules in the document ---------------------------------------------------------------------------------


def test_rules_round_trip_and_old_documents_get_the_default() -> None:
    rules, r1 = AlertRules().add("SPY", "above", Decimal("600"))
    rules, r2 = rules.add("EXMPL", "move", Decimal("2.5"))
    p = portfolio("EXMPL", rules=rules)
    assert Portfolio.from_json(p.to_json()) == p
    assert (r1.id, r2.id) == ("r1", "r2")
    doc = p.to_json()
    del doc["alerts"]  # written before alerts existed
    assert Portfolio.from_json(doc).alerts == AlertRules(Decimal(5), ())
    off = AlertRules(None, ())
    assert Portfolio.from_json(portfolio(rules=off).to_json()).alerts.move_pct is None


def test_rule_ids_reuse_gaps_and_remove() -> None:
    rules = AlertRules()
    for sym in ("AAA", "BBB", "CCC"):
        rules, _ = rules.add(sym, "move", Decimal(3))
    removed = rules.remove("r2")
    assert removed is not None and rules.remove("r9") is None
    again, rule = removed.add("DDD", "below", Decimal(10))
    assert rule.id == "r2" and [r.id for r in again.rules] == ["r1", "r3", "r2"]


@pytest.mark.parametrize(
    "build",
    [
        lambda: AlertRule("x1", "SPY", "above", Decimal(1)),  # bad id
        lambda: AlertRule("r1", "spy; rm", "above", Decimal(1)),  # bad symbol
        lambda: AlertRule("r1", "SPY", "sideways", Decimal(1)),  # type: ignore[arg-type]
        lambda: AlertRule("r1", "SPY", "move", Decimal(0)),
        lambda: AlertRule("r1", "SPY", "move", Decimal(102)),
        lambda: AlertRule("r1", "SPY", "above", Decimal("-5")),
        lambda: AlertRule("r1", "SPY", "above", Decimal("NaN")),
        lambda: AlertRules(Decimal(0)),
        lambda: AlertRules(rules=(AlertRule("r1", "A", "move", Decimal(1)),) * 2),  # duplicate id
        lambda: AlertRules(rules=tuple(AlertRule(f"r{i}", "A", "move", Decimal(1)) for i in range(1, MAX_RULES + 2))),
    ],
)
def test_bad_rules_are_refused(build: Any) -> None:
    with pytest.raises(ValueError):
        build()


def test_a_tampered_alerts_section_refuses_the_document() -> None:
    doc = portfolio("EXMPL").to_json()
    doc["alerts"] = {"move_pct": "5", "rules": [{"id": "r1", "symbol": "<b>", "kind": "above", "value": "1"}]}
    with pytest.raises(ValueError):
        Portfolio.from_json(doc)


# --- the engine --------------------------------------------------------------------------------------------


def test_default_rule_fires_once_a_day_for_holdings_only() -> None:
    eng, p = AlertEngine(), portfolio("EXMPL", "TEST")
    assert eng.check(p, {"EXMPL": q("104", 4.99), "TEST": q("100", -1.0)}, NOW) == []
    fired = eng.check(p, {"EXMPL": q("106", 6.21), "TEST": q("94", -5.0), "SPY": q("1", 50.0)}, NOW + 1)
    assert [(f.symbol, f.message) for f in fired] == [
        ("EXMPL", "Up 6.21% today (±5% alert)"),
        ("TEST", "Down 5.00% today (±5% alert)"),
    ]  # SPY isn't held and has no rule
    again = eng.check(p, {"EXMPL": q("108", 8.0), "TEST": q("94", -5.0)}, NOW + 2)
    assert again == fired  # same alerts, same ids: no second chime, no second notice
    tomorrow = NOW + DAY_MS
    assert eng.check(p, {"EXMPL": q("108", 8.0, at=NOW)}, tomorrow) == []  # yesterday's quote: not today's move
    assert len(eng.check(p, {"EXMPL": q("108", 8.0, at=tomorrow)}, tomorrow)) == 1


def test_own_move_rule_replaces_the_default_and_default_can_be_off() -> None:
    rules, _ = AlertRules().add("EXMPL", "move", Decimal(2))
    eng = AlertEngine()
    fired = eng.check(portfolio("EXMPL", rules=rules), {"EXMPL": q("103", 3.0)}, NOW)
    assert [f.message for f in fired] == ["Up 3.00% today (your ±2% alert)"]
    off = AlertRules(None, ())
    assert AlertEngine().check(portfolio("EXMPL", rules=off), {"EXMPL": q("150", 50.0)}, NOW) == []


def test_price_levels_fire_on_reaching_and_rearm_only_after_crossing_back() -> None:
    rules, _ = AlertRules(None).add("SPY", "above", Decimal("600"))
    rules, _ = rules.add("SPY", "below", Decimal("500"))
    p, eng = portfolio(rules=rules), AlertEngine()
    assert eng.check(p, {"SPY": q("599.99", 0.1)}, NOW) == []
    fired = eng.check(p, {"SPY": q("600.00", 0.2)}, NOW + 1)
    assert [f.message for f in fired] == ["At 600.00, above your 600.00 alert"]
    day2 = NOW + DAY_MS
    assert eng.check(p, {"SPY": q("610", 1.0, at=day2)}, day2) == []  # still above since yesterday: no repeat
    assert eng.check(p, {"SPY": q("590", -1.0, at=day2)}, day2 + 1) == []  # crossed back: armed again
    assert len(eng.check(p, {"SPY": q("1,000".replace(",", ""), 1.0, at=day2)}, day2 + 2)) == 1
    assert eng.check(p, {"SPY": q("499", -1.0, at=day2)}, day2 + 3)[-1].message == "At 499.00, below your 500.00 alert"


def test_a_removed_rule_forgets_its_state_and_ids_are_stable_and_symbol_free() -> None:
    rules, _ = AlertRules(None).add("SPY", "above", Decimal("600"))
    eng = AlertEngine()
    (first,) = eng.check(portfolio(rules=rules), {"SPY": q("601", 1.0)}, NOW)
    assert first.alert_id.startswith("pa-20261128-") and "SPY" not in first.alert_id
    assert AlertEngine().check(portfolio(rules=rules), {"SPY": q("601", 1.0)}, NOW)[0].alert_id == first.alert_id
    assert eng.check(portfolio(rules=AlertRules(None)), {"SPY": q("601", 1.0)}, NOW + 1) == []  # removed: gone
    assert eng._waiting_to_rearm == set()


def test_a_new_rule_reusing_a_removed_rules_id_is_its_own_alert() -> None:
    """Review S1: ids like r1 are reused; alert state and alert ids follow what a rule checks, not its id."""
    nvda, _ = AlertRules(None).add("NVDA", "above", Decimal("100"))
    eng = AlertEngine()
    (old,) = eng.check(portfolio(rules=nvda), {"NVDA": q("101", 1.0)}, NOW)
    removed = nvda.remove("r1")
    assert removed is not None
    aapl, rule = removed.add("AAPL", "below", Decimal("50"))
    assert rule.id == "r1"
    (new,) = eng.check(portfolio(rules=aapl), {"NVDA": q("101", 1.0), "AAPL": q("49", -2.0)}, NOW + 1)
    assert new.symbol == "AAPL" and new.alert_id != old.alert_id
    announced: set[str] = set()
    assert alert_notice(_panel([old.to_json()]), announced) is not None
    assert alert_notice(_panel([new.to_json()]), announced) is not None  # core says the new one too


def test_a_value_that_rounds_to_zero_is_refused_not_saved() -> None:
    """Review B1: 1e-9 used to be kept as 0E-8 and then refused on every later load."""
    for kind in ("move", "above", "below"):
        with pytest.raises(ValueError):
            AlertRules().add("NVDA", kind, Decimal("0.000000001"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        AlertRules(Decimal("1e-9"))


def test_at_most_ten_shown_newest_kept_and_no_quantities_in_messages() -> None:
    syms = [f"S{i:02d}" for i in range(14)]
    eng, p = AlertEngine(), portfolio(*syms)
    for i, s in enumerate(syms):
        shown = eng.check(p, {s: q("100", 9.0)}, NOW + i)
    assert len(shown) == MAX_SHOWN and shown[-1].symbol == "S13" and shown[0].symbol == "S04"
    text = json.dumps([f.to_json() for f in shown])
    assert str(CANARY_QTY) not in text and "1000" not in text and "X00000009" not in text


def test_funds_and_cash_never_alert() -> None:
    acct = Account("X1", "F", (holding("FXAIX", "fund"), holding("SPAXX", "cash")))
    p = Portfolio((acct,), "2026-11-27", NOW, AlertRules())
    assert AlertEngine().check(p, {"FXAIX": q("1", 50.0), "SPAXX": q("1", 50.0)}, NOW) == []


# --- the service and the panel -----------------------------------------------------------------------------


def _service(tmp: Path, p: Portfolio) -> tuple[PortfolioService, list[dict[str, Any]], list[tuple[str, ...]]]:
    vault = Vault(tmp / "portfolio.atlas", params=FAST)
    vault.create(PASS, p.to_json())
    vault.lock()
    published: list[dict[str, Any]] = []
    holdings: list[tuple[str, ...]] = []

    async def publish(payload: dict[str, Any]) -> None:
        published.append(payload)

    return PortfolioService(Vault(tmp / "portfolio.atlas"), publish, on_holdings=holdings.append), published, holdings


def test_the_panel_carries_todays_alerts_and_stays_valid(tmp_path: Path) -> None:
    rules, _ = AlertRules().add("SPY", "below", Decimal("500"))
    svc, published, holdings = _service(tmp_path, portfolio("EXMPL", rules=rules))
    contract = Contract.load()

    async def go() -> None:
        assert await svc.unlock(PASS) is None
        assert holdings == [("EXMPL", "SPY")]  # the rule's symbol is requested too (hidden, D22)
        assert "alerts" not in published[-1]["data"]
        await svc.on_quotes({"EXMPL": q("107", 7.0), "SPY": q("480", -2.0)}, NOW)
        alerts = published[-1]["data"]["alerts"]
        assert sorted(a["symbol"] for a in alerts) == ["EXMPL", "SPY"]
        frame = {"v": 1, "type": "panel.update", "seq": 0, "ts": NOW, "payload": published[-1]}
        contract.validate("server", frame)

    asyncio.run(go())


def test_a_failing_alert_check_still_publishes_the_panel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svc, published, _ = _service(tmp_path, portfolio("EXMPL"))

    def boom(*_: object) -> list[Any]:
        raise ArithmeticError("x")

    async def go() -> None:
        assert await svc.unlock(PASS) is None
        monkeypatch.setattr(svc._alerts, "check", boom)
        await svc.on_quotes({"EXMPL": q("107", 7.0)}, NOW)
        assert published[-1]["data"]["locked"] is False and "alerts" not in published[-1]["data"]

    asyncio.run(go())


# --- the CLI -----------------------------------------------------------------------------------------------


def test_cli_alerts_add_list_remove_default_and_import_keeps_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Vault", functools.partial(Vault, params=FAST))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASS)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    run = functools.partial(cli.main)
    d = ["--dir", str(tmp_path)]
    assert run(["init", *d]) == 0
    assert run(["alerts", *d]) == 0
    assert "±5% in a day" in capsys.readouterr().out
    assert run(["alerts", *d, "add", "spy", "--above", "600"]) == 0
    assert run(["alerts", *d, "add", "EXMPL", "--move", "2.5"]) == 0
    assert run(["alerts", *d, "default", "off"]) == 0
    out = capsys.readouterr().out
    assert "r1  SPY  price above 600" in out and "r2  EXMPL  moves ±2.5%" in out and "Default" in out
    assert "SPY" in json.loads((tmp_path / "market.json").read_text())["extra"]
    fixture = Path(__file__).parent / "fixtures" / "fidelity_positions_fake.redacted.csv"
    assert run(["import", str(fixture), *d]) == 0
    kept = Portfolio.from_json(Vault(tmp_path / "portfolio.atlas", params=FAST).unlock(PASS)).alerts
    assert kept.move_pct is None and [r.id for r in kept.rules] == ["r1", "r2"]
    assert run(["alerts", *d, "remove", "r1"]) == 0
    with pytest.raises(SystemExit, match="No rule r1"):
        run(["alerts", *d, "remove", "r1"])
    with pytest.raises(SystemExit, match="Not a ticker"):
        run(["alerts", *d, "add", "no way", "--below", "1"])
    with pytest.raises(SystemExit, match="Can't change"):
        run(["alerts", *d, "add", "SPY", "--move", "500"])
    with pytest.raises(SystemExit, match="not a number"):
        run(["alerts", *d, "default", "lots"])
    with pytest.raises(SystemExit, match="Can't change"):
        run(["alerts", *d, "add", "SPY", "--above", "0.000000001"])  # review B1
    before = Vault(tmp_path / "portfolio.atlas", params=FAST).unlock(PASS)
    market = tmp_path / "market.json"
    doc = json.loads(market.read_text())
    doc["extra"] = sorted({*doc["extra"], *(f"X{i:03d}" for i in range(200))})  # past MAX_EXTRA
    market.write_text(json.dumps(doc))
    with pytest.raises(SystemExit, match="Nothing changed"):
        run(["alerts", *d, "add", "NEWSYM", "--move", "3"])  # review S2: no rule without its symbol requested
    assert Vault(tmp_path / "portfolio.atlas", params=FAST).unlock(PASS) == before


def test_cli_a_document_that_does_not_load_is_a_message_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "Vault", functools.partial(Vault, params=FAST))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASS)
    doc = portfolio("EXMPL").to_json()
    doc["alerts"] = {"move_pct": "0E-8", "rules": []}  # what B1 used to write
    Vault(tmp_path / "portfolio.atlas", params=FAST).create(PASS, doc)
    with pytest.raises(SystemExit, match="contents are invalid"):
        cli.main(["alerts", "--dir", str(tmp_path)])


# --- atlas-core's notice at the next turn ------------------------------------------------------------------


def _panel(alerts: list[dict[str, str]], locked: bool = False) -> dict[str, Any]:
    if locked:
        return panel({"locked": True}, NOW)
    return {"panel_id": "portfolio", "data": {"locked": False, "alerts": alerts}}


def test_alert_notice_once_per_alert_newest_three() -> None:
    announced: set[str] = set()
    a = [{"alert_id": f"pa-{i}", "symbol": f"S{i}", "message": f"Up {i}.00% today (±5% alert)"} for i in range(5)]
    first = alert_notice(_panel(a[:1]), announced)
    assert first == "Portfolio alert, sir. S0: Up 0.00% today (±5% alert)."
    assert alert_notice(_panel(a[:1]), announced) is None
    many = alert_notice(_panel(a), announced)
    assert many is not None and many.startswith("Portfolio alerts, sir. S2:") and "S4" in many and "S1" not in many
    assert many.endswith("And 1 more on the Portfolio panel.")
    assert alert_notice(_panel(a), announced) is None
    assert alert_notice(_panel([]), announced) is None and announced == set()  # a new day forgets old ids


def test_no_notice_when_locked_or_without_a_portfolio() -> None:
    assert alert_notice(None, set()) is None
    assert alert_notice(_panel([], locked=True), set()) is None


def test_core_says_new_alerts_first_once_and_then_answers() -> None:
    from atlas.core.control import SameUserPeers
    from tests.test_core_control import connect, with_core

    alert = {"alert_id": "pa-20261128-0123456789ab", "symbol": "EXMPL", "message": "Up 6.21% today (±5% alert)"}
    data = {"locked": False, "currency": "USD", "total_value": "1.00", "day_change": "0.00", "day_change_pct": 0.0,
            "as_of": NOW, "top_movers": [], "alerts": [alert]}  # fmt: skip

    async def body(core: Any, sock: Path, events: list[tuple[str, dict[str, Any]]]) -> None:
        await core.hub.emit("panel.update", panel(data, NOW))
        client = await connect(sock, events)
        await client.call("subscribe")

        async def turn(text: str) -> list[str]:
            for _ in range(200):  # the previous turn clears its busy flag just after its last message
                start = len(events)
                reply = await client.call("text.input", device_id="dev-1", text=text)
                if reply["ok"] or reply.get("code") != "BUSY":
                    break
                await asyncio.sleep(0.01)
            assert reply["ok"] is True
            for _ in range(200):
                said = [p["text"] for t, p in events[start:] if t == "transcript.final" and p["role"] == "assistant"]
                notice_only = said == [said[0]] if said and said[0].startswith("Portfolio alert") else False
                if said and not notice_only:
                    return said
                await asyncio.sleep(0.01)
            raise AssertionError("no reply")

        first = await turn("what time is it")
        assert first[0] == "Portfolio alert, sir. EXMPL: Up 6.21% today (±5% alert)." and len(first) == 2
        second = await turn("what time is it")
        assert not any(s.startswith("Portfolio alert") for s in second)
        await client.close()

    with_core(SameUserPeers(), body)
