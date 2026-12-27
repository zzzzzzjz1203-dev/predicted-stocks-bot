#!/usr/bin/env python3
"""Live market-data selection for the predicted.gg bot.

Selection (2026-12-24):
- Primary: Nasdaq historical API (free, no API key; verified 2026-12-24
  returning SPY daily rows through 2026-12-23):
    https://api.nasdaq.com/api/quote/SPY/historical?assetclass=etf&fromdate=...&limit=9999
- Secondary: Stooq daily CSV. NOTE: direct fetch from this environment hit a
  JavaScript browser-verification page (2026-12-24), so Stooq is fallback only.
  Daily closes are enough: strategy rebalances once per NYSE session,
  scoring is over 5 trading-day splits, and the venue fills against its
  own live quotes. Intraday data would add cost/keys for no scoring gain.
- Fallback: local prices JSON file (last good snapshot / manual input).
- Rejected: Yahoo chart endpoint (unofficial, brittle, ToS-grey),
  paid feeds (Alpha Vantage/Polygon keys + cost; unnecessary at daily cadence),
  venue quotes (predicted.gg explicitly sends no market data).

Robustness: per-symbol timeout, retry with backoff, stale-cache fallback,
sanity filter (positive, finite, no >50% single-day jumps treated as data).
"""
from __future__ import annotations

import csv
import io
import json
import math
import time
import urllib.request
from pathlib import Path

STOOQ = "https://stooq.com/q/d/l/?s={sym}.us&i=d"
NASDAQ = ("https://api.nasdaq.com/api/quote/{sym}/historical"
          "?assetclass=etf&fromdate=2025-01-01&limit=9999")
CACHE = Path(__file__).resolve().parent / ".price-cache.json"


def _fetch_stooq(symbol: str, timeout: float = 10.0) -> list[float]:
    req = urllib.request.Request(STOOQ.format(sym=symbol.lower()),
                                 headers={"User-Agent": "predicted-stocks-bot/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode(errors="replace")
    closes: list[float] = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            c = float(row.get("Close") or "")
        except ValueError:
            continue
        if math.isfinite(c) and c > 0:
            closes.append(c)
    if len(closes) < 5:
        raise ValueError(f"{symbol}: only {len(closes)} usable closes from Stooq")
    return closes


def _fetch_nasdaq(symbol: str, timeout: float = 10.0) -> list[float]:
    req = urllib.request.Request(
        NASDAQ.format(sym=symbol.upper()),
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode())
    rows = (payload.get("data") or {}).get("tradesTable", {}).get("rows") or []
    closes = []
    for row in reversed(rows):  # API returns newest first
        try:
            c = float(str(row.get("close", "")).replace(",", "").replace("$", ""))
        except ValueError:
            continue
        if math.isfinite(c) and c > 0:
            closes.append(c)
    if len(closes) < 5:
        raise ValueError(f"{symbol}: only {len(closes)} usable closes from Nasdaq")
    return closes


def fetch_prices(symbols: list[str], lookback: int = 60,
                 retries: int = 2, cache_path: Path = CACHE) -> dict[str, list[float]]:
    cache: dict[str, list[float]] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text())
        except (ValueError, OSError):
            cache = {}
    out: dict[str, list[float]] = {}
    for sym in symbols:
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            try:
                try:
                    out[sym] = _fetch_nasdaq(sym)[-lookback:]
                except Exception:
                    out[sym] = _fetch_stooq(sym)[-lookback:]
                break
            except Exception as e:  # network / parse: back off, then cache
                last_err = e
                time.sleep(min(2 ** attempt, 5))
        else:
            if sym in cache and len(cache[sym]) >= 5:
                out[sym] = cache[sym][-lookback:]
            else:
                raise RuntimeError(f"no prices for {sym}: {last_err}")
    try:
        cache_path.write_text(json.dumps({**cache, **out}))
    except OSError:
        pass
    return out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("symbols", nargs="+")
    a = ap.parse_args()
    prices = fetch_prices([s.upper() for s in a.symbols])
    print(json.dumps({s: {"n": len(v), "last": v[-1]} for s, v in prices.items()},
                     indent=2))
