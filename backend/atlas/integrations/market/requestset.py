"""What atlas-market asks the provider for, and how it hides your holdings in it (D22, threat T15).

The provider sees every symbol ATLAS requests, and the API key ties them to you. So every poll requests the
same set: the symbols you chose to *see* (``symbols``, shown in the Markets panel) plus ``extra``, which is never
shown. ``extra`` holds this install's decoys **and** your holdings in one unlabelled list:

* The decoys are drawn **once per install**, at random, from the public ``DECOY_POOL`` below: a random 25 to 40
  of them. Neither the repository (public) nor the card says which ``extra`` symbols are decoys, and the size of
  the set doesn't reveal how many holdings were added to it.
* The portfolio import adds held stocks and ETFs to ``extra``. Nothing is ever removed, so a sale doesn't change
  the request set either.
* Residual risk, accepted: a holding that is **not** in ``DECOY_POOL`` (a small cap, say) can be singled out by
  anyone who subtracts the pool. The pool is deliberately broad (large caps, popular ETFs, some well-known
  mid caps) to keep that rare.

Stored as ``market.json`` in atlas-market's state directory (``backend/.atlas-dev`` on the Mac), 0600, written
atomically. Symbols only: amounts and accounts live only in the encrypted portfolio file.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import tempfile
from pathlib import Path
from typing import Any, Final

from atlas.integrations.market.twelvedata import SYMBOL_RE

MARKET_FILE: Final = "market.json"
MIN_DECOYS: Final = 25
MAX_DECOYS: Final = 40
MAX_EXTRA: Final = 120

# Well-known US large caps, popular ETFs and some widely followed mid caps. Public on purpose: what protects you
# is that each install uses a random, unrecorded subset of it, mixed with the holdings.
DECOY_POOL: Final[tuple[str, ...]] = tuple(
    [
        "AAPL",
        "MSFT",
        "NVDA",
        "AMZN",
        "GOOGL",
        "GOOG",
        "META",
        "TSLA",
        "AVGO",
        "BRK.B",
        "JPM",
        "V",
        "MA",
        "LLY",
        "UNH",
        "XOM",
        "JNJ",
        "WMT",
        "PG",
        "HD",
        "COST",
        "ORCL",
        "NFLX",
        "BAC",
        "KO",
        "PEP",
        "ABBV",
        "MRK",
        "CVX",
        "ADBE",
        "CRM",
        "AMD",
        "TMO",
        "ACN",
        "MCD",
        "CSCO",
        "ABT",
        "LIN",
        "DHR",
        "WFC",
        "INTC",
        "TXN",
        "DIS",
        "PM",
        "VZ",
        "CMCSA",
        "NKE",
        "QCOM",
        "IBM",
        "AMGN",
        "NEE",
        "UPS",
        "HON",
        "INTU",
        "AMAT",
        "LOW",
        "SPGI",
        "CAT",
        "GS",
        "RTX",
        "UNP",
        "BA",
        "SBUX",
        "ISRG",
        "BKNG",
        "GE",
        "PLD",
        "MS",
        "BLK",
        "DE",
        "ELV",
        "MDT",
        "T",
        "AXP",
        "SYK",
        "LMT",
        "GILD",
        "ADP",
        "MDLZ",
        "TJX",
        "CB",
        "MMC",
        "ADI",
        "VRTX",
        "REGN",
        "C",
        "CI",
        "SCHW",
        "MO",
        "PGR",
        "LRCX",
        "ZTS",
        "SO",
        "BSX",
        "DUK",
        "BDX",
        "ETN",
        "NOW",
        "PANW",
        "KLAC",
        "SNPS",
        "CDNS",
        "EQIX",
        "SHW",
        "ICE",
        "CME",
        "MU",
        "APD",
        "CL",
        "ITW",
        "AON",
        "MCO",
        "CSX",
        "NSC",
        "WM",
        "EMR",
        "USB",
        "PNC",
        "TGT",
        "FDX",
        "GD",
        "NOC",
        "HUM",
        "MCK",
        "ORLY",
        "AZO",
        "MAR",
        "HLT",
        "MNST",
        "KDP",
        "KHC",
        "GIS",
        "HSY",
        "STZ",
        "CMG",
        "YUM",
        "DG",
        "DLTR",
        "ROST",
        "LULU",
        "F",
        "GM",
        "PYPL",
        "UBER",
        "ABNB",
        "SNOW",
        "CRWD",
        "PLTR",
        "GEV",
        "RKLB",
        "OXY",
        "COP",
        "EOG",
        "SLB",
        "PSX",
        "MPC",
        "VLO",
        "KMI",
        "WMB",
        "OKE",
        "HAL",
        "DVN",
        "AIG",
        "MET",
        "PRU",
        "AFL",
        "ALL",
        "TRV",
        "BK",
        "STT",
        "TROW",
        "MMM",
        "GLW",
        "DOW",
        "DD",
        "LYB",
        "NUE",
        "FCX",
        "NEM",
        "SPG",
        "O",
        "PSA",
        "AMT",
        "CCI",
        "DLR",
        "WELL",
        "AVB",
        "EQR",
        "ED",
        "D",
        "AEP",
        "EXC",
        "SRE",
        "XEL",
        "PEG",
        "WEC",
        "KR",
        "SYY",
        "ADM",
        "HCA",
        "CVS",
        "BIIB",
        "MRNA",
        "DXCM",
        "IDXX",
        "A",
        "IQV",
        "CTAS",
        "PAYX",
        "FAST",
        "GWW",
        "ODFL",
        "ROK",
        "PH",
        "DOV",
        "AME",
        "EA",
        "TTWO",
        "WDAY",
        "ADSK",
        "FTNT",
        "ANET",
        "MRVL",
        "NXPI",
        "MCHP",
        "ON",
        "DELL",
        "HPQ",
        "HPE",
        "CHTR",
        "TMUS",
        "EBAY",
        "ETSY",
        "DAL",
        "UAL",
        "LUV",
        "CCL",
        "RCL",
        "MGM",
        "LVS",
        "WYNN",
        "KMB",
        "CLX",
        "CHD",
        "TSN",
        "HRL",
        "CAG",
        "CPB",
        "SJM",
        "TT",
        "CARR",
        "OTIS",
        "LHX",
        "TDG",
        "HWM",
        "VMC",
        "MLM",
        "PPG",
        "ECL",
        "IFF",
        "ZBH",
        "EW",
        "BAX",
        "STE",
        "ALGN",
        "MTD",
        "WAT",
        "TSCO",
        "BBY",
        "KMX",
        "POOL",
        "DPZ",
        "DRI",
        "SHOP",
        "SPOT",
        "COIN",
        "DDOG",
        "NET",
        "ZS",
        "TEAM",
        "HUBS",
        "MDB",
        "OKTA",
        "ROKU",
        "PINS",
        "SNAP",
        "RBLX",
        "DKNG",
        "SPY",
        "QQQ",
        "DIA",
        "IWM",
        "VTI",
        "VOO",
        "IVV",
        "VEA",
        "VWO",
        "EFA",
        "EEM",
        "AGG",
        "BND",
        "TLT",
        "IEF",
        "SHY",
        "LQD",
        "HYG",
        "GLD",
        "SLV",
        "USO",
        "XLK",
        "XLF",
        "XLE",
        "XLV",
        "XLY",
        "XLP",
        "XLI",
        "XLU",
        "XLB",
        "XLRE",
        "XLC",
        "SMH",
        "SOXX",
        "ARKK",
        "VNQ",
        "VIG",
        "VYM",
        "SCHD",
        "SCHX",
        "QUAL",
        "MTUM",
        "IJH",
        "IJR",
        "VB",
        "VO",
        "VUG",
        "VTV",
        "RSP",
    ]
)


class RequestSetError(ValueError):
    pass


def pick_decoys(rng: random.Random | None = None) -> tuple[str, ...]:
    """A random 25-40 symbols from the pool (``secrets.SystemRandom`` unless a test passes a seeded one)."""
    r = rng or secrets.SystemRandom()
    return tuple(sorted(r.sample(DECOY_POOL, r.randint(MIN_DECOYS, MAX_DECOYS))))


def _clean(values: Any, what: str) -> list[str]:
    if not isinstance(values, list) or not all(isinstance(s, str) and SYMBOL_RE.fullmatch(s) for s in values):
        raise RequestSetError(f"{what} in {MARKET_FILE} is not a list of symbols")
    return list(values)


def load(directory: Path, *, rng: random.Random | None = None) -> tuple[list[str], tuple[str, ...]]:
    """``(symbols to show, extra)``. Creates this install's decoys on first use and saves them.

    An unreadable file is an error, never a silent reset: a reset would draw new decoys and add the holdings again
    later, which is exactly the change in the request set that D22 hides.
    """
    path = directory / MARKET_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        doc = {}
    except (OSError, ValueError):
        raise RequestSetError(f"{path} is unreadable; fix or remove it (removing it draws new decoys)") from None
    if not isinstance(doc, dict):
        raise RequestSetError(f"{path} is not a JSON object")
    symbols = _clean(doc.get("symbols", []), "symbols")
    if "extra" not in doc:
        legacy = _clean(doc.get("hidden", []), "hidden")  # a feat/portfolio build before per-install decoys
        doc = {"symbols": symbols, "extra": sorted(set(pick_decoys(rng)) | set(legacy))}
        save(directory, doc)
    extra = _clean(doc["extra"], "extra")
    if len(extra) > MAX_EXTRA:
        raise RequestSetError(f"{path} lists more than {MAX_EXTRA} extra symbols")
    return symbols, tuple(extra)


def set_symbols(directory: Path, symbols: list[str]) -> None:
    _, extra = load(directory)
    save(directory, {"symbols": symbols, "extra": list(extra)})


def add_extra(directory: Path, symbols: tuple[str, ...]) -> int:
    """Union ``symbols`` (your holdings) into ``extra``; nothing is ever removed. Returns how many were new."""
    shown, extra = load(directory)
    for s in symbols:
        if not SYMBOL_RE.fullmatch(s):
            raise RequestSetError("not a ticker symbol")
    merged = sorted(set(extra) | set(symbols))
    if len(merged) > MAX_EXTRA:  # never write a file that load() refuses: the poller couldn't start
        raise RequestSetError(f"the request set would list more than {MAX_EXTRA} extra symbols")
    save(directory, {"symbols": shown, "extra": merged})
    return len(merged) - len(extra)


def save(directory: Path, doc: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / MARKET_FILE
    fd, tmp = tempfile.mkstemp(dir=directory, prefix="." + MARKET_FILE + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f)
            f.flush()
            os.fsync(f.fileno())
        Path(tmp).chmod(0o600)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
