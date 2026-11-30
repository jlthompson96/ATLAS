"""Portfolio CSV import from the HUD (events.v1 1.4.0, services.md 1.7.1, PLAN.md §2.16): atlas-market's preview,
save and discard; market.sock; atlas-ui's checks (device, privacy, step-up PIN); the mock. Everything here is fake."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from atlas.integrations.market import requestset
from atlas.integrations.market.portfolio.link import MarketClient
from atlas.integrations.market.portfolio.model import Account, AlertRules, Portfolio, Position
from atlas.integrations.market.portfolio.service import (
    IMPORT_WINDOW_MS,
    MAX_IMPORTS,
    PREVIEW_TTL_MS,
    MarketServer,
    PortfolioService,
)
from atlas.integrations.market.portfolio.vault import KdfParams, Vault
from atlas.ui_server.protocol import Contract
from atlas.uipeer import SameUserPeer

FIXTURE = Path(__file__).parent / "fixtures" / "fidelity_positions_fake.redacted.csv"
CSV = FIXTURE.read_text(encoding="utf-8-sig")
FAST = KdfParams(t=1, m=8 * 1024, p=1)
PASS = "atlas-mock-portfolio"  # noqa: S105 - obviously fake (CLAUDE.md)
NOW = 1_795_900_000_000
CONTRACT = Contract.load()
Json = dict[str, Any]


def frame(type_: str, payload: Json) -> Json:
    return {"v": 1, "type": type_, "seq": 0, "ts": NOW, "payload": payload}


def held(*rows: tuple[str, str, str]) -> Portfolio:
    """(account, symbol, quantity) rows; the rest is filler."""
    accounts: dict[str, list[Position]] = {}
    for number, sym, qty in rows:
        accounts.setdefault(number, []).append(Position(sym, "Fake", "equity", Decimal(qty), Decimal(10), None))
    rules, _ = AlertRules(Decimal(3)).add("SPY", "below", Decimal(500))
    return Portfolio(tuple(Account(n, "F", tuple(ps)) for n, ps in accounts.items()), "2026-11-01", NOW, rules)


class Rig:
    def __init__(self, tmp: Path, start: Portfolio | None = None, *, request_dir: bool = True) -> None:
        self.vault_path = tmp / "portfolio.atlas"
        vault = Vault(self.vault_path, params=FAST)
        vault.create(PASS, (start or held(("X00000001", "EXMPL", "7"))).to_json())
        vault.lock()
        self.published: list[Json] = []
        self.holdings: list[tuple[str, ...]] = []
        self.now = [NOW]
        self.dir = tmp
        requestset.save(tmp, {"symbols": ["SPY"], "extra": ["SPY"]})

        async def publish(p: Json) -> None:
            self.published.append(p)

        self.svc = PortfolioService(
            Vault(self.vault_path),
            publish,
            on_holdings=self.holdings.append,
            clock=lambda: self.now[0],
            request_dir=tmp if request_dir else None,
        )

    def on_disk(self) -> Portfolio:
        return Portfolio.from_json(Vault(self.vault_path, params=FAST).unlock(PASS))


def test_preview_is_valid_masked_and_changes_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    async def go() -> None:
        assert (await rig.svc.import_preview(CSV))[0] == "PORTFOLIO_LOCKED"
        assert await rig.svc.unlock(PASS) is None
        code, message, preview = await rig.svc.import_preview(CSV)
        assert code is None and message is None and preview is not None
        CONTRACT.validate("server", frame("portfolio.preview", preview))
        assert preview["accounts"] == 2 and preview["expires_at"] == NOW + PREVIEW_TTL_MS
        changes = {(c["account"], c["symbol"]): (c["before"], c["after"]) for c in preview["changes"]}
        assert changes[("…0001", "EXMPL")] == ("7", "10")  # 7 held now, 10 in the file
        assert all(c["account"].startswith("…") and len(c["account"]) <= 5 for c in preview["changes"])
        text = json.dumps(preview)
        assert "X00000001" not in text and "FAKE INDIVIDUAL" not in text  # masked, no account names
        assert rig.on_disk().accounts[0].positions[0].quantity == Decimal(7)  # nothing saved yet

    asyncio.run(go())


def test_save_keeps_alert_rules_updates_request_set_and_republishes(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        _, _, preview = await rig.svc.import_preview(CSV)
        assert preview is not None
        assert await rig.svc.import_save("imp-0000000000000000") == (
            "UNKNOWN_IMPORT",
            "That import has expired; drop the file again",
        )
        before = len(rig.published)
        assert await rig.svc.import_save(preview["import_id"]) == (None, None)
        saved = rig.on_disk()
        assert len(saved.accounts) == 2 and saved.alerts.move_pct == Decimal(3)
        assert [r.symbol for r in saved.alerts.rules] == ["SPY"]  # your rules survive an import
        extra = json.loads((tmp_path / "market.json").read_text())["extra"]
        assert {"EXMPL", "TEST", "SPY"} <= set(extra)  # D22: new holdings join the unlabelled list
        assert rig.holdings[-1] == ("EXMPL", "SPY", "TEST")
        assert len(rig.published) > before and rig.published[-1]["data"]["locked"] is False
        assert await rig.svc.import_save(preview["import_id"]) == (
            "UNKNOWN_IMPORT",
            "That import has expired; drop the file again",
        )  # used up

    asyncio.run(go())


def test_discard_expiry_replacement_and_rate_limit(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        _, _, first = await rig.svc.import_preview(CSV)
        _, _, second = await rig.svc.import_preview(CSV)
        assert first is not None and second is not None
        assert await rig.svc.import_discard(first["import_id"]) == "UNKNOWN_IMPORT"  # replaced by the second
        assert await rig.svc.import_discard(second["import_id"]) is None
        for _ in range(MAX_IMPORTS - 2):
            assert (await rig.svc.import_preview(CSV))[0] is None
        assert (await rig.svc.import_preview(CSV))[0] == "RATE_LIMITED"
        rig.now[0] += IMPORT_WINDOW_MS + 1
        _, _, last = await rig.svc.import_preview(CSV)
        assert last is not None
        rig.now[0] += PREVIEW_TTL_MS + 1
        assert (await rig.svc.import_save(last["import_id"]))[0] == "UNKNOWN_IMPORT"  # expired

    asyncio.run(go())


@pytest.mark.parametrize(
    "text",
    [
        "Name,Amount\nAlice,100\n",  # not a positions export
        "Account Number,Symbol\nX00000001,EXMPL\n",  # missing Quantity
        "\x00\x01\x02 not a csv at all",
    ],
)
def test_unusable_files_are_import_invalid_and_never_echo_values(
    tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = Rig(tmp_path, request_dir=False)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        code, message, preview = await rig.svc.import_preview(text)
        assert code == "IMPORT_INVALID" and preview is None and message
        assert "Alice" not in message and "100" not in message and "X00000001" not in message

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "Alice" not in caplog.text and "X00000001" not in caplog.text


def test_a_full_request_set_saves_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    requestset.save(tmp_path, {"symbols": ["SPY"], "extra": [f"X{i:03d}" for i in range(requestset.MAX_EXTRA)]})

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        _, _, preview = await rig.svc.import_preview(CSV)
        assert preview is not None
        code, _ = await rig.svc.import_save(preview["import_id"])
        assert code == "NOT_AVAILABLE"
        assert rig.on_disk().accounts[0].positions[0].quantity == Decimal(7)

    asyncio.run(go())


def test_market_socket_carries_the_import_and_never_logs_the_csv(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-mi-", dir="/tmp"))
        rig = Rig(base)
        server = MarketServer(rig.svc, SameUserPeer())
        await server.start(base / "market.sock")
        try:
            client = MarketClient(base / "market.sock")
            assert (await client.import_preview(CSV))[0] == "PORTFOLIO_LOCKED"
            assert await client.unlock(PASS) is None
            code, _, preview = await client.import_preview(CSV + "\n" * 1000)  # bigger than the old 8 KiB line limit
            assert code is None and preview is not None
            assert await client.import_decide("not-an-import-id", "save") == ("UNKNOWN_IMPORT", None)
            assert await client.import_decide(preview["import_id"], "save") == (None, None)
            assert len(rig.on_disk().accounts) == 2
        finally:
            await server.stop()
            shutil.rmtree(base, ignore_errors=True)
        assert (await MarketClient(base / "gone.sock").import_preview(CSV))[0] == "NOT_AVAILABLE"

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "X00000001" not in caplog.text and "EXAMPLE CORP" not in caplog.text


# --- atlas-ui ----------------------------------------------------------------------------------------------


PREVIEW: Json = {
    "import_id": "imp-00000000000000aa",
    "expires_at": NOW,
    "accounts": 1,
    "positions": 1,
    "changes": [{"account": "…0001", "symbol": "EXMPL", "before": "7", "after": "10"}],
    "unchanged": 0,
    "skipped": [],
}


def _session(role: str = "remote") -> Any:
    from tests.test_ui_session import Rig as SessionRig

    s = SessionRig(role=role)
    seen: list[tuple[str, Any]] = []

    async def preview(csv_text: str) -> tuple[str | None, str | None, Json | None]:
        seen.append(("preview", csv_text))
        return None, None, dict(PREVIEW)

    async def decide(import_id: str, decision: str) -> tuple[str | None, str | None]:
        seen.append((decision, import_id))
        return None, None

    s.backend.portfolio_import_preview = preview
    s.backend.portfolio_import_decide = decide
    return s, seen


def _result(s: Any) -> Json:
    return next(f["payload"] for f in reversed(s.frames) if f["type"] == "request.result")


def test_ui_sends_the_preview_to_this_device_and_needs_the_pin_to_save(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        s, seen = _session()
        await s.session.snapshot()
        await s.client(1, "portfolio.import", {"csv": CSV})
        assert _result(s)["ok"] is True and s.frames[-1]["type"] == "portfolio.preview"
        assert seen == [("preview", CSV)]
        decide = {"import_id": PREVIEW["import_id"], "decision": "save"}
        await s.client(2, "portfolio.import.decide", decide)
        assert _result(s)["code"] == "STEP_UP_REQUIRED" and len(seen) == 1
        await s.client(3, "stepup.verify", {"pin": "1234"})
        token = s.frames[-1]["payload"]["token"]
        await s.client(4, "portfolio.import.decide", {**decide, "step_up_token": token})
        assert _result(s)["ok"] is True and seen[-1] == ("save", PREVIEW["import_id"])
        await s.client(5, "portfolio.import.decide", {**decide, "step_up_token": token})
        assert _result(s)["code"] == "STEP_UP_REQUIRED"  # a token saves once
        await s.client(6, "portfolio.import.decide", {**decide, "decision": "discard"})
        assert _result(s)["ok"] is True and seen[-1] == ("discard", PREVIEW["import_id"])

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "EXAMPLE CORP" not in caplog.text and "X00000001" not in caplog.text  # the CSV is never logged


def test_ui_refuses_the_kiosk_and_privacy_mode_and_withholds_previews() -> None:
    async def go() -> None:
        kiosk, seen = _session("kiosk")
        await kiosk.session.snapshot()
        await kiosk.client(1, "portfolio.import", {"csv": CSV})
        assert _result(kiosk)["code"] == "FORBIDDEN_DEVICE" and seen == []

        s, seen = _session()
        await s.session.snapshot()
        await s.client(1, "privacy.set", {"on": True})
        await s.client(2, "portfolio.import", {"csv": CSV})
        assert _result(s)["code"] == "PRIVACY_MODE" and seen == []
        await s.client(3, "portfolio.import.decide", {"import_id": PREVIEW["import_id"], "decision": "save"})
        assert _result(s)["code"] == "PRIVACY_MODE"  # discard is allowed: test_r_discard_is_allowed_in_privacy_mode
        await s.session.emit("portfolio.preview", PREVIEW)  # even if one were produced, it is never sent
        assert "portfolio.preview" not in s.types()

    asyncio.run(go())


def test_ui_passes_market_refusals_through() -> None:
    async def go() -> None:
        s, _ = _session()

        async def refuse(csv_text: str) -> tuple[str | None, str | None, Json | None]:
            return "IMPORT_INVALID", "missing column(s): Quantity", None

        s.backend.portfolio_import_preview = refuse
        await s.session.snapshot()
        await s.client(1, "portfolio.import", {"csv": "x"})
        assert _result(s) == {
            "ref_seq": 1,
            "ok": False,
            "code": "IMPORT_INVALID",
            "message": "missing column(s): Quantity",
        }
        assert "portfolio.preview" not in s.types()

    asyncio.run(go())


# --- the mock ----------------------------------------------------------------------------------------------


def test_mock_import_flow() -> None:
    from atlas.ui_server.mock.session import MOCK_PASSPHRASE, MOCK_PIN
    from tests.test_mock_server import Harness, run

    async def go() -> None:
        h = Harness()
        await h.session.snapshot()
        assert h.result(await h.send("portfolio.import", {"csv": CSV}))["code"] == "PORTFOLIO_LOCKED"
        await h.send("portfolio.unlock", {"passphrase": MOCK_PASSPHRASE})
        assert h.result(await h.send("portfolio.import", {"csv": "a,b\n1,2"}))["code"] == "IMPORT_INVALID"
        out = await h.send("portfolio.import", {"csv": CSV})
        preview = next(f["payload"] for f in out if f["type"] == "portfolio.preview")
        decide = {"import_id": preview["import_id"], "decision": "save"}
        assert h.result(await h.send("portfolio.import.decide", decide))["code"] == "STEP_UP_REQUIRED"
        granted = await h.send("stepup.verify", {"pin": MOCK_PIN})
        token = next(f["payload"]["token"] for f in granted if f["type"] == "stepup.granted")
        out = await h.send("portfolio.import.decide", {**decide, "step_up_token": token})
        assert h.result(out)["ok"] is True and any(f["type"] == "panel.update" for f in out)
        assert h.result(await h.send("portfolio.import.decide", decide))["code"] == "UNKNOWN_IMPORT"

    run(go())


def test_add_extra_never_writes_a_request_set_the_poller_would_refuse(tmp_path: Path) -> None:
    full = [f"X{i:03d}" for i in range(requestset.MAX_EXTRA)]
    requestset.save(tmp_path, {"symbols": ["SPY"], "extra": full})
    with pytest.raises(requestset.RequestSetError):
        requestset.add_extra(tmp_path, ("NEWCO",))
    assert requestset.load(tmp_path)[1] == tuple(full)  # unchanged and still loadable
    assert requestset.add_extra(tmp_path, ("X000",)) == 0  # already there: fine


# --- review fixes (2026-11-30) -----------------------------------------------------------------------------


def test_r1_an_oversized_csv_is_refused_without_echoing_it() -> None:
    async def go() -> None:
        s, seen = _session()
        await s.session.snapshot()
        await s.client(1, "portfolio.import", {"csv": "Account Number,Symbol\nZ12345678,EXMPL\n" + "x" * 200_000})
        result = _result(s)
        assert result["code"] == "INVALID_MESSAGE" and seen == []
        assert "Z12345678" not in json.dumps(result) and "Account Number" not in json.dumps(result)
        await s.client(2, "portfolio.unlock", {"passphrase": "secret-" + "p" * 1100})
        assert "secret-" not in json.dumps(_result(s))  # older surfaces too

    asyncio.run(go())


def test_r2_one_pin_one_action_across_approvals_imports_and_privacy() -> None:
    async def go() -> None:
        s, seen = _session()
        await s.session.snapshot()
        await s.client(1, "portfolio.import", {"csv": CSV})
        await s.client(2, "stepup.verify", {"pin": "1234"})
        token = s.frames[-1]["payload"]["token"]
        decide = {"import_id": PREVIEW["import_id"], "decision": "save", "step_up_token": token}
        await s.client(3, "portfolio.import.decide", decide)
        assert _result(s)["ok"] is True
        assert ("stepup.consume", {"token": token}) in s.backend.calls  # core can't approve with it now
        # The other way round: a token spent on an approval can't save an import.
        await s.client(4, "stepup.verify", {"pin": "1234"})
        token2 = s.frames[-1]["payload"]["token"]
        approve = {"action_id": "act-1", "decision": "approve", "payload_sha256": "0" * 64, "step_up_token": token2}
        await s.client(5, "action.decide", approve)
        await s.client(6, "portfolio.import.decide", {**decide, "step_up_token": token2})
        assert _result(s)["code"] == "STEP_UP_REQUIRED" and seen[-1][0] == "save" and len(seen) == 2
        # Leaving privacy mode spends it too.
        await s.client(7, "privacy.set", {"on": True})
        await s.client(8, "stepup.verify", {"pin": "1234"})
        token3 = s.frames[-1]["payload"]["token"]
        await s.client(9, "privacy.set", {"on": False, "step_up_token": token3})
        assert ("stepup.consume", {"token": token3}) in s.backend.calls
        await s.client(10, "portfolio.import.decide", {**decide, "step_up_token": token3})
        assert _result(s)["code"] == "STEP_UP_REQUIRED"

    asyncio.run(go())


def test_r2_core_consumes_a_token_on_request() -> None:
    from atlas.core.approvals import StepUpRegistry

    reg = StepUpRegistry(lambda: NOW)
    reg.register("dev-1", "t" * 24, NOW + 60_000)
    assert reg.valid("dev-1", "t" * 24)
    reg.consume("t" * 24)
    assert not reg.valid("dev-1", "t" * 24)


def test_r2_stepup_consume_over_the_control_socket() -> None:
    from atlas.core.control import SameUserPeers
    from tests.test_core_control import connect, with_core

    async def body(core: Any, sock: Path, events: list[tuple[str, Json]]) -> None:
        client = await connect(sock, events)
        token = "u" * 24
        assert (
            await client.call(
                "stepup.register", device_id="dev-1", token=token, expires_at=int(time.time() * 1000) + 30_000
            )
        )["ok"]
        assert core.stepups.valid("dev-1", token)
        assert (await client.call("stepup.consume", token=token))["ok"] is True
        assert not core.stepups.valid("dev-1", token)
        too_short = "x" * 4
        assert (await client.call("stepup.consume", token=too_short))["code"] == "INVALID_MESSAGE"
        await client.close()

    with_core(SameUserPeers(), body)


def test_r_discard_is_allowed_in_privacy_mode() -> None:
    async def go() -> None:
        s, seen = _session()
        await s.session.snapshot()
        await s.client(1, "privacy.set", {"on": True})
        await s.client(2, "portfolio.import.decide", {"import_id": PREVIEW["import_id"], "decision": "discard"})
        assert _result(s)["ok"] is True and seen == [("discard", PREVIEW["import_id"])]

    asyncio.run(go())


def test_r3_cli_import_updates_the_request_set_before_the_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import functools

    from atlas.integrations.market.portfolio import __main__ as cli

    monkeypatch.setattr(cli, "Vault", functools.partial(Vault, params=FAST))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASS)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert cli.main(["init", "--dir", str(tmp_path)]) == 0
    requestset.save(tmp_path, {"symbols": ["SPY"], "extra": [f"X{i:03d}" for i in range(requestset.MAX_EXTRA)]})
    with pytest.raises(SystemExit, match="Nothing changed"):
        cli.main(["import", str(FIXTURE), "--dir", str(tmp_path)])
    assert Vault(tmp_path / "portfolio.atlas", params=FAST).unlock(PASS)["accounts"] == []


@pytest.mark.parametrize(
    ("number", "shown"), [("X00000001", "…0001"), ("X-12", "…"), ("1234", "…"), ("AB-CD-EF", "…CDEF")]
)
def test_r_short_account_numbers_are_not_shown(number: str, shown: str) -> None:
    from atlas.integrations.market.portfolio.service import _masked

    assert _masked(number) == shown


# --- a simple holdings list (Symbol / Description / Quantity / Average cost; the owner's format) ---------------

SIMPLE = (
    "Symbol,Description,Quantity,Average cost\n"
    "EXMPL,Example Corp,10,$80.00\n"
    "EXMPL,Example Corp (second lot),5,$110.00\n"
    "TEST,Test Inc,2.5,40\n"
    "FAKEX,Fake Index Fund,3,50\n"
    "SPAXX**,Money market,1200.50,\n"
    " -EXMPL261218C100,Some option,1,2\n"
    "NOCO,No cost,4,\n"
    ",,,\n"
)


def test_a_simple_holdings_list_imports_as_one_account() -> None:
    from atlas.integrations.market.portfolio.fidelity import parse_positions

    result = parse_positions(SIMPLE.encode(), export_date="2026-11-30")
    (acct,) = result.portfolio.accounts
    assert (acct.number, acct.name) == ("0000", "Holdings")
    pos = {p.symbol: p for p in acct.positions}
    assert set(pos) == {"EXMPL", "TEST", "CASH"}
    exmpl = pos["EXMPL"]  # two lots merged: 15 shares, basis 800 + 550
    assert (exmpl.quantity, exmpl.cost_basis, exmpl.kind) == (Decimal(15), Decimal(1350), "equity")
    assert exmpl.price == Decimal(90)  # valued at the average cost until live prices arrive
    assert pos["TEST"].cost_basis == Decimal(100)
    assert (pos["CASH"].kind, pos["CASH"].quantity) == ("cash", Decimal("1200.50"))
    assert {w for w, _ in result.skipped} == {"FAKEX", "-EXMPL261218C100", "NOCO"}
    assert result.portfolio.priced_symbols == ("EXMPL", "TEST")


def test_a_simple_list_through_the_preview(tmp_path: Path) -> None:
    rig = Rig(tmp_path, request_dir=False)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        code, _, preview = await rig.svc.import_preview(SIMPLE)
        assert code is None and preview is not None
        CONTRACT.validate("server", frame("portfolio.preview", preview))
        assert {c["account"] for c in preview["changes"]} == {"…", "…0001"}  # "0000" is fully masked
        assert (await rig.svc.import_save(preview["import_id"]))[0] is None
        assert [a.name for a in rig.on_disk().accounts] == ["Holdings"]

    asyncio.run(go())


def test_a_file_that_is_neither_format_names_both() -> None:
    from atlas.integrations.market.portfolio.fidelity import ImportError_, parse_positions

    with pytest.raises(ImportError_) as exc:
        parse_positions(b"Symbol,Description,Quantity\nEXMPL,Example,10\n")
    text = str(exc.value)
    assert "Average Cost (a simple" in text and "Account Number" in text and "EXMPL" not in text
