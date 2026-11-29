"""The portfolio (PLAN.md §2.16, D20-D23): vault, Fidelity import, valuation, unlock service, market.sock, the
template answer, the CLI. Every account, symbol and amount here is fake."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import shutil
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from atlas.audit.peercred import PeerCredentialError, SockLike
from atlas.core.control import PanelRefused, check_panel_update
from atlas.core.portfolio_answer import portfolio_answer
from atlas.integrations.market.portfolio import __main__ as cli
from atlas.integrations.market.portfolio import vault as vault_mod
from atlas.integrations.market.portfolio.fidelity import ImportError_, changes, parse_positions
from atlas.integrations.market.portfolio.link import MarketClient
from atlas.integrations.market.portfolio.model import Account, Portfolio, Position, mask, money, panel, valuation
from atlas.integrations.market.portfolio.service import MarketServer, PortfolioService, UnlockLimiter
from atlas.integrations.market.portfolio.vault import BadPassphrase, KdfParams, Vault, VaultError
from atlas.integrations.market.twelvedata import RawQuote, Watchlist
from atlas.ui_server.protocol import Contract
from atlas.uipeer import SameUserPeer

FIXTURE = Path(__file__).parent / "fixtures" / "fidelity_positions_fake.redacted.csv"
FAST = KdfParams(t=1, m=8 * 1024, p=1)
PASS = "atlas-mock-portfolio"  # noqa: S105 - obviously fake (CLAUDE.md)
NOW = 1_795_900_000_000
CONTRACT = Contract.load()


def fake_portfolio() -> Portfolio:
    return parse_positions(FIXTURE.read_bytes()).portfolio


# --- vault -------------------------------------------------------------------------------------------------


def test_vault_round_trip_and_nothing_readable_on_disk(tmp_path: Path) -> None:
    v = Vault(tmp_path / "portfolio.atlas", params=FAST)
    doc = fake_portfolio().to_json()
    v.create(PASS, doc)
    raw = (tmp_path / "portfolio.atlas").read_bytes()
    assert b"EXMPL" not in raw and b"X00000001" not in raw and PASS.encode() not in raw
    assert (tmp_path / "portfolio.atlas").stat().st_mode & 0o777 == 0o600
    v.lock()
    assert not v.unlocked
    assert Vault(tmp_path / "portfolio.atlas").unlock(PASS) == json.loads(json.dumps(doc, sort_keys=True))


def test_wrong_passphrase_and_tampering_are_both_refused(tmp_path: Path) -> None:
    path = tmp_path / "portfolio.atlas"
    Vault(path, params=FAST).create(PASS, {"v": 1, "accounts": []})
    with pytest.raises(BadPassphrase):
        Vault(path).unlock("not-the-passphrase")
    doc = json.loads(path.read_text())
    ct = bytearray(vault_mod._unb64(doc["ct"]))
    ct[0] ^= 1
    path.write_text(json.dumps({**doc, "ct": vault_mod._b64(bytes(ct))}))
    with pytest.raises(BadPassphrase):
        Vault(path).unlock(PASS)


def test_header_is_authenticated(tmp_path: Path) -> None:
    path = tmp_path / "portfolio.atlas"
    Vault(path, params=FAST).create(PASS, {"v": 1, "accounts": []})
    doc = json.loads(path.read_text())
    doc["kdf"]["t"] = 2  # a different (still legal) cost: the key and the AAD no longer match
    path.write_text(json.dumps(doc))
    with pytest.raises(BadPassphrase):
        Vault(path).unlock(PASS)


def test_absurd_kdf_parameters_are_refused_before_any_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "portfolio.atlas"
    Vault(path, params=FAST).create(PASS, {"v": 1, "accounts": []})
    calls: list[int] = []
    monkeypatch.setattr(vault_mod, "hash_secret_raw", lambda *a, **k: calls.append(1) or b"\0" * 32)
    for field, value in (("m", 4 * 1024 * 1024), ("t", 1000), ("p", 64), ("m", 1)):
        doc = json.loads(path.read_text())
        doc["kdf"][field] = value
        bad = tmp_path / f"bad-{field}-{value}.atlas"
        bad.write_text(json.dumps(doc))
        with pytest.raises(VaultError, match="out of range"):
            Vault(bad).unlock(PASS)
    assert calls == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: {**d, "format": "other"},
        lambda d: {**d, "v": 2},
        lambda d: {**d, "nonce": "AAAA"},
        lambda d: {**d, "ct": "!!"},
        lambda d: {**d, "kdf": {**d["kdf"], "alg": "argon2i"}},
        lambda d: {**d, "kdf": {**d["kdf"], "t": True}},
        lambda d: {**d, "kdf": {**d["kdf"], "extra": 1}},
    ],
)
def test_malformed_files_are_vault_errors_not_crashes(tmp_path: Path, mutate: Any) -> None:
    path = tmp_path / "portfolio.atlas"
    Vault(path, params=FAST).create(PASS, {"v": 1, "accounts": []})
    path.write_text(json.dumps(mutate(json.loads(path.read_text()))))
    with pytest.raises(VaultError):
        Vault(path).unlock(PASS)


def test_fresh_nonce_per_write_and_passphrase_change(tmp_path: Path) -> None:
    path = tmp_path / "portfolio.atlas"
    v = Vault(path, params=FAST)
    v.create(PASS, {"v": 1, "accounts": []})
    n1 = json.loads(path.read_text())["nonce"]
    v.save({"v": 1, "accounts": []})
    assert json.loads(path.read_text())["nonce"] != n1
    salt = json.loads(path.read_text())["kdf"]["salt"]
    v.change_passphrase("another-fake-passphrase", {"v": 1, "accounts": []})
    assert json.loads(path.read_text())["kdf"]["salt"] != salt
    with pytest.raises(BadPassphrase):
        Vault(path).unlock(PASS)
    assert Vault(path).unlock("another-fake-passphrase")["v"] == 1


def test_vault_refusals(tmp_path: Path) -> None:
    v = Vault(tmp_path / "portfolio.atlas", params=FAST)
    with pytest.raises(VaultError, match="12"):
        v.create("short", {"v": 1})
    with pytest.raises(VaultError, match="no portfolio file"):
        v.unlock(PASS)
    with pytest.raises(VaultError, match="locked"):
        v.save({"v": 1})
    v.create(PASS, {"v": 1, "accounts": []})
    with pytest.raises(VaultError, match="already exists"):
        Vault(tmp_path / "portfolio.atlas", params=FAST).create(PASS, {"v": 1})
    key = v._key
    assert key is not None
    v.lock()
    assert set(key) == {0}  # the key buffer is overwritten


# --- Fidelity import ---------------------------------------------------------------------------------------


def test_fidelity_positions_import() -> None:
    result = parse_positions(FIXTURE.read_bytes())
    p = result.portfolio
    assert p.export_date == "2026-11-28"
    assert [a.number for a in p.accounts] == ["X00000001", "X00000002"]
    first = {pos.symbol: pos for pos in p.accounts[0].positions}
    assert first["SPAXX"].kind == "cash" and first["SPAXX"].quantity == Decimal("1000.00")
    assert first["EXMPL"].kind == "equity" and first["EXMPL"].cost_basis == Decimal("800.00")
    assert first["FAKEX"].kind == "fund" and first["FAKEX"].quantity == Decimal("20.5")
    assert p.accounts[1].positions[0].cost_basis == Decimal("110.00")
    assert [s for s, _ in result.skipped] == ["-EXMPL261218C150"]  # the option; pending activity and totals vanish
    assert p.priced_symbols == ("EXMPL", "TEST")


def test_columns_are_found_by_name_not_position() -> None:
    lines = FIXTURE.read_text(encoding="utf-8-sig").splitlines()
    import csv
    import io

    rows = list(csv.reader(io.StringIO("\n".join(lines[:4]))))
    order = [2, 0, 1, 5, 4, 3, *range(6, len(rows[0]))]
    shuffled = "\n".join(",".join(f'"{r[i]}"' if i < len(r) else "" for i in order) for r in rows)
    p = parse_positions(shuffled.encode()).portfolio
    assert {pos.symbol: pos.quantity for pos in p.accounts[0].positions}["EXMPL"] == Decimal(10)


def test_unusable_files_name_columns_never_values() -> None:
    with pytest.raises(ImportError_, match="no header row"):
        parse_positions(b"a,b,c\n1,2,3\n")
    with pytest.raises(ImportError_) as err:
        parse_positions(b"Symbol,Quantity\nSECRET,5\n")
    assert "Account Number" in str(err.value) and "SECRET" not in str(err.value)
    with pytest.raises(ImportError_):
        parse_positions(b"\xff\xfe")


def test_changes_list_quantities_with_masked_accounts() -> None:
    old = fake_portfolio()
    acct = old.accounts[0]
    new = Portfolio(
        (
            Account(
                acct.number,
                acct.name,
                (*acct.positions[1:], Position("NEWCO", "", "equity", Decimal(3), Decimal(9), None)),
            ),
        ),
    )
    out = changes(old, new)
    assert "+ …0001 NEWCO: 3" in out and "- …0001 SPAXX: was 1000.00" in out and "- …0002 TEST: was 5" in out
    assert not any("X00000001" in line for line in out)


# --- valuation ---------------------------------------------------------------------------------------------


def _q(price: str, pct: float, prev: str | None = None) -> RawQuote:
    return RawQuote(Decimal(price), pct, NOW, None if prev is None else Decimal(prev))


def test_valuation_in_decimal() -> None:
    p = fake_portfolio()
    quotes = {"EXMPL": _q("110.00", 10.0, "100.00"), "TEST": _q("18.00", -10.0)}
    data = valuation(p, quotes, NOW)
    # cash 1000 + EXMPL 10*110 + FAKEX 20.5*50 (NAV) + TEST 5*18 = 3215
    assert data["total_value"] == "3215.00"
    # EXMPL +100; TEST prev close derived from -10%: 18/0.9 = 20 -> -10
    assert data["day_change"] == "90.00"
    assert data["day_change_pct"] == pytest.approx(round(90 / 3125 * 100, 2))
    # gains: EXMPL 1100-800, FAKEX 1025-1050, TEST 90-110 -> 255 on a 1960 basis
    assert data["total_gain"] == "255.00" and data["total_gain_pct"] == pytest.approx(13.01)
    assert data["nav_as_of"] == "2026-11-28"
    assert [m["symbol"] for m in data["top_movers"]] == ["EXMPL", "TEST", "FAKEX"]
    assert data["top_movers"][0] == {"symbol": "EXMPL", "change_pct": 10.0, "value": "1100.00", "weight_pct": 34.21}
    CONTRACT.validate("server", {"v": 1, "type": "panel.update", "seq": 0, "ts": NOW, "payload": panel(data, NOW)})


def test_valuation_before_any_quote_uses_export_prices() -> None:
    data = valuation(fake_portfolio(), {}, NOW)
    assert data["total_value"] == "3125.00" and data["day_change"] == "0.00" and data["day_change_pct"] == 0.0


def test_money_and_mask() -> None:
    assert (
        money(Decimal("-0.001")) == "0.00" and money(Decimal("1.005")) == "1.00" and money(Decimal("2.015")) == "2.02"
    )
    assert mask("X00000001") == "…0001" and mask("123") == "…"


def test_the_panel_goes_through_core_only_from_atlas_market() -> None:
    payload = panel(valuation(fake_portfolio(), {}, NOW), NOW)
    assert check_panel_update("atlas-market", payload) == payload
    with pytest.raises(PanelRefused):
        check_panel_update("atlas-panels", payload)
    with pytest.raises(PanelRefused):
        check_panel_update("atlas-market", {**payload, "sensitivity": "personal"})


# --- the service and market.sock -------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t = 0.0


def make_service(
    tmp: Path, *, with_file: bool = True
) -> tuple[PortfolioService, list[dict[str, Any]], list[tuple[str, ...]], Clock]:
    vault = Vault(tmp / "portfolio.atlas", params=FAST)
    if with_file:
        vault.create(PASS, fake_portfolio().to_json())
        vault.lock()
    published: list[dict[str, Any]] = []
    holdings: list[tuple[str, ...]] = []
    clock = Clock()

    async def publish(p: dict[str, Any]) -> None:
        published.append(p)

    svc = PortfolioService(
        Vault(tmp / "portfolio.atlas"),
        publish,
        on_holdings=holdings.append,
        clock=lambda: NOW,
        limiter=UnlockLimiter(lambda: clock.t),
    )
    return svc, published, holdings, clock


def test_unlock_publishes_and_hands_over_the_holdings(tmp_path: Path) -> None:
    async def go() -> None:
        svc, published, holdings, _ = make_service(tmp_path)
        await svc.start()
        assert published == [panel({"locked": True}, NOW)]
        assert await svc.unlock("wrong passphrase") == "BAD_PASSPHRASE"
        assert await svc.unlock(PASS) is None
        assert holdings == [("EXMPL", "TEST")]
        assert published[-1]["data"]["locked"] is False
        await svc.on_quotes({"EXMPL": _q("110.00", 10.0, "100.00")}, NOW + 1)
        assert published[-1]["updated_at"] == NOW + 1 and published[-1]["data"]["day_change"] == "100.00"

    asyncio.run(go())


def test_unlock_is_rate_limited_in_the_service(tmp_path: Path) -> None:
    async def go() -> None:
        svc, _, _, clock = make_service(tmp_path)
        for _ in range(5):
            assert await svc.unlock("wrong passphrase") == "BAD_PASSPHRASE"
        assert await svc.unlock(PASS) == "RATE_LIMITED"  # even the right one, during the lockout
        clock.t += 301
        assert await svc.unlock(PASS) is None

    asyncio.run(go())


def test_no_file_means_not_available_and_no_panel(tmp_path: Path) -> None:
    async def go() -> None:
        svc, published, _, _ = make_service(tmp_path, with_file=False)
        await svc.start()
        assert published == []
        assert await svc.unlock(PASS) == "NOT_AVAILABLE"
        await svc.on_quotes({}, NOW)
        assert published == []

    asyncio.run(go())


class Refuse:
    def identify(self, sock: SockLike) -> str:
        raise PeerCredentialError("no")


def test_market_socket_round_trip_and_peer_check(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-m-", dir="/tmp"))
        svc, published, _, _ = make_service(base)
        server = MarketServer(svc, SameUserPeer())
        await server.start(base / "market.sock")
        try:
            assert (base / "market.sock").stat().st_mode & 0o777 == 0o660
            client = MarketClient(base / "market.sock")
            assert await client.unlock("wrong passphrase") == "BAD_PASSPHRASE"
            assert await client.unlock(PASS) is None
            assert published[-1]["data"]["locked"] is False
        finally:
            await server.stop()
        refusing = MarketServer(svc, Refuse())
        await refusing.start(base / "market2.sock")
        try:
            assert await MarketClient(base / "market2.sock").unlock(PASS) == "NOT_AVAILABLE"
        finally:
            await refusing.stop()
            shutil.rmtree(base, ignore_errors=True)
        assert await MarketClient(base / "gone.sock").unlock(PASS) == "NOT_AVAILABLE"

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert PASS not in caplog.text and "wrong passphrase" not in caplog.text.replace(
        "portfolio unlock: wrong passphrase", ""
    )


# --- watchlist, answers, CLI -------------------------------------------------------------------------------


def test_holdings_are_requested_but_never_shown() -> None:
    wl = Watchlist.with_indices(["AMD"]).with_extra(("EXMPL", "TEST"))
    assert {"EXMPL", "TEST"} <= set(wl.requested)
    assert [e.symbol for e in wl.display] == ["SPY", "QQQ", "DIA", "AMD"]


def test_template_answer_gives_percentages_only() -> None:
    assert portfolio_answer("what time is it", None) is None
    assert "no portfolio" in (portfolio_answer("how's my portfolio today?", None) or "")
    assert "locked" in (portfolio_answer("how is my portfolio doing", panel({"locked": True}, NOW)) or "")
    unlocked = panel(valuation(fake_portfolio(), {"EXMPL": _q("110.00", 10.0, "100.00")}, NOW), NOW)
    reply = portfolio_answer("How are my investments?", unlocked) or ""
    assert reply.startswith("Your portfolio is up 3.20% today")  # +100 on 3125 and "EXMPL up 10.00%" in reply
    assert "$" not in reply and "1100" not in reply and "3325" not in reply


def test_cli_init_import_and_hidden_symbols(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Vault", functools.partial(Vault, params=FAST))
    answers = iter([PASS, PASS])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["init", "--dir", str(tmp_path)]) == 0
    assert cli.main(["import", str(FIXTURE), "--dir", str(tmp_path), "--dry-run"]) == 0
    assert Vault(tmp_path / "portfolio.atlas").unlock(PASS)["accounts"] == []  # the dry run wrote nothing
    answers = iter([PASS])
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert cli.main(["import", str(FIXTURE), "--dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "X00000001" not in out and "…0001" in out
    doc = json.loads((tmp_path / "market.json").read_text())
    assert set(doc) == {"symbols", "extra"} and {"EXMPL", "TEST"} <= set(doc["extra"])  # unlabelled, among decoys
    assert len(Portfolio.from_json(Vault(tmp_path / "portfolio.atlas").unlock(PASS)).accounts) == 2


def test_session_forwards_unlock_and_never_logs_the_passphrase(caplog: pytest.LogCaptureFixture) -> None:
    from tests.test_ui_session import Rig as SessionRig

    async def go() -> None:
        s = SessionRig()
        seen: list[str] = []

        async def unlock(passphrase: str) -> str | None:
            seen.append(passphrase)
            return None if passphrase == PASS else "BAD_PASSPHRASE"

        s.backend.portfolio_unlock = unlock  # type: ignore[method-assign]
        await s.session.snapshot()
        await s.client(1, "portfolio.unlock", {"passphrase": "nope"})
        assert s.frames[-1]["payload"]["code"] == "BAD_PASSPHRASE"
        await s.client(2, "portfolio.unlock", {"passphrase": PASS})
        assert s.frames[-1]["payload"]["ok"] is True
        assert seen == ["nope", PASS]
        kiosk = SessionRig(role="kiosk")
        kiosk.backend.portfolio_unlock = unlock  # type: ignore[method-assign]
        await kiosk.client(1, "portfolio.unlock", {"passphrase": PASS})
        assert kiosk.frames[-1]["payload"]["code"] == "FORBIDDEN_DEVICE" and seen == ["nope", PASS]

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert PASS not in caplog.text


# --- review findings (2026-11-29), each pinned ---------------------------------------------------------------


def _edge_portfolio() -> Portfolio:
    """A cost basis of $0.10 next to an unknown one: the near-zero basis made total_gain_pct ~ 25 million %."""
    return Portfolio(
        (
            Account(
                "X00000003",
                "FAKE",
                (
                    Position("EXMPL", "", "equity", Decimal(250), Decimal(100), Decimal("0.10")),
                    Position("TEST", "", "equity", Decimal(1), Decimal(100), None),
                ),
            ),
        )
    )


def test_b1_percentages_are_clamped_and_the_panel_stays_valid() -> None:
    data = valuation(_edge_portfolio(), {"EXMPL": _q("100.00", -150.0)}, NOW)  # also S2: -150% from a provider
    assert data["total_gain_pct"] == 100000.0
    CONTRACT.validate("server", {"v": 1, "type": "panel.update", "seq": 0, "ts": NOW, "payload": panel(data, NOW)})


def test_b1_a_rejected_frame_is_logged_without_its_values(caplog: pytest.LogCaptureFixture) -> None:
    from tests.test_ui_session import Rig as SessionRig

    async def go() -> None:
        s = SessionRig()
        await s.session.snapshot()
        bad = panel({**valuation(fake_portfolio(), {}, NOW), "total_gain_pct": 9e9}, NOW)  # out of range
        await s.session.emit("panel.update", bad)

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "dropped outgoing panel.update" in caplog.text
    for amount in ("3125.00", "1000.00", "1025.00", "9000000000"):
        assert amount not in caplog.text


def test_s1_kdf_costs_are_capped() -> None:
    for params in (KdfParams(t=5), KdfParams(m=512 * 1024), KdfParams(p=8)):
        with pytest.raises(VaultError, match="out of range"):
            params.check()
    KdfParams().check()


def test_s2_absurd_values_are_refused_at_import_and_on_load() -> None:
    csv_text = FIXTURE.read_text(encoding="utf-8-sig").replace(",10,$100.00,", ",1e30,$100.00,")
    result = parse_positions(csv_text.encode())
    assert ("EXMPL", "a value is out of range") in result.skipped
    doc = fake_portfolio().to_json()
    doc["accounts"][0]["positions"][1]["quantity"] = "1e30"
    with pytest.raises(ValueError):
        Portfolio.from_json(doc)


def test_s2_a_failing_portfolio_never_stops_the_market_round() -> None:
    from atlas.integrations.market.poller import MarketPoller
    from atlas.integrations.market.requestset import DECOY_POOL

    published: list[dict[str, Any]] = []

    async def publish(p: dict[str, Any]) -> None:
        published.append(p)

    async def fetch(symbols: tuple[str, ...]) -> bytes:
        quote = {"close": "10.0", "percent_change": "1.0", "last_quote_at": 1795900000}
        return json.dumps({s: quote for s in symbols}).encode()

    async def broken(quotes: Any, now: int) -> None:
        raise ArithmeticError("boom")

    async def no_sleep(_s: float) -> None: ...

    wl = Watchlist.with_indices(["AMD"], DECOY_POOL[:26])
    poller = MarketPoller(wl, fetch, publish, on_quotes=broken, sleep=no_sleep, clock=lambda: NOW)
    assert asyncio.run(poller.round()) is True and published


def test_n2_a_failed_second_unlock_leaves_the_first_alone(tmp_path: Path) -> None:
    async def go() -> None:
        svc, published, _, _ = make_service(tmp_path)
        assert await svc.unlock(PASS) is None
        assert await svc.unlock("wrong passphrase") == "BAD_PASSPHRASE"
        assert await svc.unlock("\ud800 lone surrogate") == "NOT_AVAILABLE"
        assert svc.unlocked and svc._vault.unlocked
        await svc.publish(NOW + 5)
        assert published[-1]["data"]["locked"] is False

    asyncio.run(go())


def test_n3_one_failure_after_a_lockout_locks_again(tmp_path: Path) -> None:
    async def go() -> None:
        svc, _, _, clock = make_service(tmp_path)
        for _ in range(5):
            await svc.unlock("wrong passphrase")
        clock.t += 301
        assert await svc.unlock("wrong passphrase") == "BAD_PASSPHRASE"
        assert await svc.unlock(PASS) == "RATE_LIMITED"

    asyncio.run(go())


def test_n4_long_non_ascii_passphrases_work_over_the_socket(tmp_path: Path) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-m-", dir="/tmp"))
        long_pass = "é" * 1000
        Vault(base / "portfolio.atlas", params=FAST).create(long_pass, fake_portfolio().to_json())
        svc, _, _, _ = make_service(base, with_file=False)
        server = MarketServer(svc, SameUserPeer())
        await server.start(base / "market.sock")
        try:
            assert await MarketClient(base / "market.sock").unlock(long_pass) is None
        finally:
            await server.stop()
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_n10_privacy_redaction_of_a_real_valuation_has_no_amounts() -> None:
    from atlas.ui_server.privacy import filter_outgoing

    full = panel(valuation(fake_portfolio(), {"EXMPL": _q("110.00", 10.0, "100.00")}, NOW), NOW)
    redacted = filter_outgoing("panel.update", full, True, NOW)
    assert redacted is not None and redacted["data"] == {
        "locked": False,
        "day_change_pct": full["data"]["day_change_pct"],
    }
    CONTRACT.validate("server", {"v": 1, "type": "panel.update", "seq": 0, "ts": NOW, "payload": redacted})


def test_n10_the_spoken_answer_carries_no_amount_from_the_panel() -> None:
    unlocked = panel(valuation(fake_portfolio(), {"EXMPL": _q("110.00", 10.0, "100.00")}, NOW), NOW)
    reply = portfolio_answer("How are my investments?", unlocked) or ""
    data = unlocked["data"]
    amounts = [data["total_value"], data["day_change"], data.get("total_gain", "x")]
    amounts += [m["value"] for m in data["top_movers"]]
    assert "EXMPL up 10.00%" in reply
    for amount in amounts:
        assert amount not in reply and amount.split(".")[0] not in reply.split()


def test_n10_holdings_never_reach_the_markets_panel() -> None:
    from atlas.integrations.market.poller import MarketPoller
    from atlas.integrations.market.requestset import DECOY_POOL

    published: list[dict[str, Any]] = []

    async def publish(p: dict[str, Any]) -> None:
        published.append(p)

    async def fetch(symbols: tuple[str, ...]) -> bytes:
        quote = {"close": "10.0", "percent_change": "1.0", "last_quote_at": 1795900000}
        return json.dumps({s: quote for s in symbols}).encode()

    async def no_sleep(_s: float) -> None: ...

    wl = Watchlist.with_indices(["AMD"], (*DECOY_POOL[:26], "EXMPL", "TEST"))
    asyncio.run(MarketPoller(wl, fetch, publish, sleep=no_sleep, clock=lambda: NOW).round())
    shown = [q["symbol"] for q in published[-1]["data"]["quotes"]]
    assert shown == ["SPY", "QQQ", "DIA", "AMD"]
