#!/usr/bin/env python3
"""Measure which SearXNG engines answer from this network (PLAN §2.13 bake-off).

Usage (SearXNG already up on loopback):

  python3 deploy/searxng/bakeoff.py
  python3 deploy/searxng/bakeoff.py --base-url http://127.0.0.1:8888

Prints ok-rate and result counts per engine using ``!bang`` queries so results are
attributed to that engine. Re-run after changing ``settings.yml`` keep_only.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence

# Candidate set for Mac private instance (general + Wikipedia). Names must match SearXNG.
DEFAULT_ENGINES: dict[str, str] = {
    "brave": "!br",
    "google cse": "!gcs",
    "wikipedia": "!wp",
    "duckduckgo": "!ddg",
    "bing": "!bi",
    "startpage": "!sp",
    "mojeek": "!mjk",
    "qwant": "!qw",
    "google": "!go",
}

DEFAULT_QUERIES: tuple[str, ...] = (
    "blue ridge parkway history",
    "how weather works atmosphere",
    "saturn planet rings",
)


def _search(base: str, query: str, timeout: float) -> dict[str, object]:
    url = base.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "atlas-searx-bakeoff/0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — loopback admin tool
        return json.loads(resp.read().decode())


def _engine_counts(results: Sequence[object]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in results:
        if not isinstance(row, dict):
            continue
        eng = row.get("engine") or row.get("engines")
        if isinstance(eng, list):
            for name in eng:
                out[str(name)] = out.get(str(name), 0) + 1
        elif eng is not None:
            out[str(eng)] = out.get(str(eng), 0) + 1
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-url", default="http://127.0.0.1:8888")
    p.add_argument("--timeout", type=float, default=25.0)
    p.add_argument("--sleep", type=float, default=0.6, help="pause between queries")
    args = p.parse_args(argv)

    print(f"SearXNG bake-off against {args.base_url}")
    print(f"queries ({len(DEFAULT_QUERIES)}): {', '.join(DEFAULT_QUERIES)}")
    print()

    for name, bang in DEFAULT_ENGINES.items():
        ok = fail = hits = 0
        notes: list[str] = []
        for q in DEFAULT_QUERIES:
            try:
                data = _search(args.base_url, f"{bang} {q}", args.timeout)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                fail += 1
                notes.append(type(exc).__name__)
                time.sleep(args.sleep)
                continue
            results = data.get("results") if isinstance(data.get("results"), list) else []
            counts = _engine_counts(results)  # type: ignore[arg-type]
            hits += sum(counts.values())
            # Count success only when this engine (or a close name) produced hits.
            # Exact engine name only (avoid "google" matching "google cse").
            matched = sum(n for eng, n in counts.items() if eng.lower() == name.lower())
            unresp = data.get("unresponsive_engines") or []
            if matched > 0:
                ok += 1
            else:
                fail += 1
                if unresp:
                    notes.append(str(unresp)[:120])
                elif counts:
                    notes.append("other:" + ",".join(sorted(counts)[:4]))
                else:
                    notes.append("empty")
            time.sleep(args.sleep)
        err = f"  notes={notes[:2]}" if notes else ""
        print(f"{name:12} ok={ok}/{len(DEFAULT_QUERIES)} hits={hits:3}{err}")

    print()
    print("Prefer engines with ok==N and stable hits; drop CAPTCHA / access-denied engines from keep_only.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
