"""Portfolio value history (events.v1 1.6.0): one point per trading day's close, in the encrypted document, kept
across imports, never to the kiosk. Everything here is fake."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from atlas.integrations.market.portfolio.model import (
    HISTORY_SHOWN,
    Account,
    HistoryPoint,
    Portfolio,
    Position,
    panel,
    valuation,
)
from atlas.integrations.market.portfolio.service import PortfolioService
from atlas.integrations.market.portfolio.vault import KdfParams, Vault
from atlas.integrations.market.twelvedata import RawQuote
from atlas.ui_server import privacy
from atlas.ui_server.protocol import Contract

FAST = KdfParams(t=1, m=8 * 1024, p=1)
PASS = "atlas-mock-portfolio"  # noqa: S105 - obviously fake (CLAUDE.md)
FRI_OPEN = 1795204800000  # Fri 2026-11-20 15:00 ET (market open)
FRI_AFTER = 1795208700000  # Fri 16:05 ET (after the close)
SAT = 1795273200000  # Sat 2026-11-21 10:00 ET
THU_CLOSE = 1795122000000  # Thu 2026-11-19 16:00 ET
MON_AFTER = 1795467900000  # Mon 2026-11-23 16:05 ET
Json = dict[str, Any]


def holding() -> Portfolio:
    pos = Position("EXMPL", "Example", "equity", Decimal(10), Decimal(100), Decimal(800))
    return Portfolio((Account("X00000001", "A", (pos,)),), "2026-11-19", FRI_OPEN)


def q(price: str, at: int) -> dict[str, RawQuote]:
    return {"EXMPL": RawQuote(Decimal(price), 1.0, at, Decimal(100))}


class Rig:
    def __init__(self, tmp: Path, start: Portfolio | None = None) -> None:
        self.path = tmp / "portfolio.atlas"
        vault = Vault(self.path, params=FAST)
        vault.create(PASS, (start or holding()).to_json())
        vault.lock()
        self.published: list[Json] = []

        async def publish(p: Json) -> None:
            self.published.append(p)

        self.svc = PortfolioService(Vault(self.path), publish)

    def on_disk(self) -> Portfolio:
        return Portfolio.from_json(Vault(self.path, params=FAST).unlock(PASS))


def test_one_point_per_close_only_from_that_sessions_quotes(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        await rig.svc.on_quotes(q("110", FRI_OPEN), FRI_OPEN)  # mid-session: the last close was Thursday's
        assert rig.on_disk().history == ()
        await rig.svc.on_quotes(q("120", FRI_AFTER - 60_000), FRI_AFTER)  # the after-close round
        (point,) = rig.on_disk().history
        assert (point.date, point.value, point.cost_basis) == ("2026-11-20", Decimal(1200), Decimal(800))
        await rig.svc.on_quotes(q("121", FRI_AFTER), SAT)  # Saturday's startup round, Friday's quotes: done already
        assert len(rig.on_disk().history) == 1
        data = rig.published[-1]["data"]
        assert data["history"] == [{"date": "2026-11-20", "value": "1200.00", "cost_basis": "800.00"}]
        Contract.load().validate(
            "server", {"v": 1, "type": "panel.update", "seq": 0, "ts": SAT, "payload": rig.published[-1]}
        )
        await rig.svc.on_quotes(q("130", MON_AFTER - 60_000), MON_AFTER)
        assert [p.date for p in rig.on_disk().history] == ["2026-11-20", "2026-11-23"]

    asyncio.run(go())


def test_a_weekend_startup_records_the_friday_it_missed_but_not_stale_quotes(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        await rig.svc.on_quotes(q("105", THU_CLOSE), SAT)  # Thursday's quotes on Saturday: not Friday's close
        assert rig.on_disk().history == ()
        await rig.svc.on_quotes(q("115", FRI_AFTER - 60_000), SAT)
        assert [(p.date, p.value) for p in rig.on_disk().history] == [("2026-11-20", Decimal(1150))]

    asyncio.run(go())


def test_an_unlock_after_the_close_records_the_close_it_missed(tmp_path: Path) -> None:
    """A restart locks the portfolio; the after-close round still runs (locked), and the unlock that evening records
    that close from the quotes already held. Once the next session's quotes arrive, the missed close is a gap."""
    rig = Rig(tmp_path)
    clock = [FRI_AFTER]
    rig.svc._clock = lambda: clock[0]

    async def go() -> None:
        await rig.svc.on_quotes(q("120", FRI_AFTER - 60_000), FRI_AFTER)  # locked: nothing written
        assert rig.on_disk().history == ()
        clock[0] = FRI_AFTER + 3 * 3600_000  # Friday evening
        assert await rig.svc.unlock(PASS) is None
        assert [(p.date, p.value) for p in rig.on_disk().history] == [("2026-11-20", Decimal(1200))]
        assert rig.published[-1]["data"]["history"][-1]["date"] == "2026-11-20"
        assert await rig.svc.unlock(PASS) is None  # a second unlock adds nothing
        assert len(rig.on_disk().history) == 1

    asyncio.run(go())


def test_an_unlock_mid_session_does_not_record_the_close_it_missed(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.svc._clock = lambda: FRI_OPEN

    async def go() -> None:
        await rig.svc.on_quotes(q("110", FRI_OPEN), FRI_OPEN)  # Friday's session; Thursday's close passed locked
        assert await rig.svc.unlock(PASS) is None
        assert rig.on_disk().history == ()

    asyncio.run(go())


def test_an_unlock_between_the_close_and_the_after_close_round_waits_for_that_round(tmp_path: Path) -> None:
    """Review finding 1: the 15:30 round's quotes carry Friday's date, but they are not the close."""
    rig = Rig(tmp_path)
    rig.svc._clock = lambda: FRI_AFTER - 4 * 60_000  # 16:01

    async def go() -> None:
        await rig.svc.on_quotes(q("110", FRI_OPEN + 1800_000), FRI_OPEN + 1800_000)  # the 15:30 round, locked
        assert await rig.svc.unlock(PASS) is None
        assert rig.on_disk().history == ()
        await rig.svc.on_quotes(q("120", FRI_AFTER - 60_000), FRI_AFTER)  # the after-close round
        assert [(p.date, p.value) for p in rig.on_disk().history] == [("2026-11-20", Decimal(1200))]

    asyncio.run(go())


def test_an_unlock_whose_close_write_finds_the_file_changed_is_not_ok(tmp_path: Path) -> None:
    """Review finding 2: the file changed outside atlas-market during the record, so the portfolio locked again."""
    rig = Rig(tmp_path)
    rig.svc._clock = lambda: FRI_AFTER + 3600_000
    vault = rig.svc._vault
    save = vault.save

    def racing(doc: Json) -> None:
        other = Vault(rig.path, params=FAST)
        other.save({**other.unlock(PASS), "export_date": "2026-11-21"})  # a terminal `import` in between
        save(doc)

    vault.save = racing  # type: ignore[method-assign]

    async def go() -> None:
        await rig.svc.on_quotes(q("120", FRI_AFTER - 60_000), FRI_AFTER)
        assert await rig.svc.unlock(PASS) == "NOT_AVAILABLE"
        assert not rig.svc.unlocked and rig.on_disk().history == ()
        assert rig.published[-1]["data"] == {"locked": True}

    asyncio.run(go())


def test_history_survives_a_hud_import(tmp_path: Path) -> None:
    start = Portfolio(holding().accounts, "2026-11-19", FRI_OPEN, history=(HistoryPoint("2026-11-19", Decimal(1000)),))
    rig = Rig(tmp_path, start)
    csv = "Symbol,Quantity,Average cost\nEXMPL,12,80\n"

    async def go() -> None:
        assert await rig.svc.unlock(PASS) is None
        _, _, preview = await rig.svc.import_preview(csv)
        assert preview is not None
        assert (await rig.svc.import_save(preview["import_id"]))[0] is None
        assert [p.date for p in rig.on_disk().history] == ["2026-11-19"]

    asyncio.run(go())


def test_valuation_sends_the_latest_400_and_bad_documents_are_refused() -> None:
    points = tuple(
        HistoryPoint(f"{2020 + i // 336:04d}-{1 + (i // 28) % 12:02d}-{1 + i % 28:02d}", Decimal(i)) for i in range(450)
    )
    data = valuation(Portfolio(holding().accounts, history=points), {}, SAT)
    assert len(data["history"]) == HISTORY_SHOWN and data["history"][-1]["value"] == "449.00"
    doc = Portfolio(holding().accounts, history=points[:2]).to_json()
    doc["history"].reverse()
    with pytest.raises(ValueError):
        Portfolio.from_json(doc)  # out of order (a tampered or broken document)
    doc["history"] = [{"date": "yesterday", "value": "1"}]
    with pytest.raises(ValueError):
        Portfolio.from_json(doc)


def test_the_kiosk_never_gets_history() -> None:
    p = Portfolio(holding().accounts, history=(HistoryPoint("2026-11-19", Decimal(1000)),))
    payload = panel(valuation(p, {}, SAT), SAT)
    assert "history" in payload["data"]
    kiosk = privacy.for_role(payload, "kiosk")
    assert "history" not in kiosk["data"] and "holdings" not in kiosk["data"] and kiosk["data"]["total_value"]
