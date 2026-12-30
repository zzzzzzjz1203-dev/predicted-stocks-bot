#!/usr/bin/env python3
"""
predicted.gg US equities paper-trading bot (initial version).

Safety defaults:
- Dry-run unless --live is passed AND PREDICTED_API_KEY is set.
- Stock/ETF orders only (asset_class="stock").
- No registration, no submission, no payment logic in this file.

Bounty entrypoint behaviour:
- If PREDICTED.json exists next to this file and /output exists,
  copy it to /output/PREDICTED.json (make.fun deliverable).
- Running the bot itself requires --run.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_BASE", "https://predicted.gg").rstrip("/")
ROOT = Path(__file__).resolve().parent

# Conservative universe: broad / low-volatility ETFs first, a few liquid names.
# Final symbols must be verified against GET /v1/instruments before live use.
DEFAULT_UNIVERSE = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLV", "XLP", "XLU"]


@dataclass
class Config:
    commit8: str = os.environ.get("COMMIT8", "00000000")
    gross_target: float = 0.60          # 60% invested, 40% cash buffer
    max_position: float = 0.15          # <=15% equity per name (< 25% venue cap)
    min_trade_usd: float = 500.0
    max_daily_loss: float = 0.02        # halt new buys after -2% day (needs state)
    lookback: int = 20
    top_n: int = 4


def copy_predicted_json() -> None:
    src = ROOT / "PREDICTED.json"
    out_dir = Path("/output")
    if src.exists() and out_dir.is_dir():
        shutil.copyfile(src, out_dir / "PREDICTED.json")


class PredictedClient:
    def __init__(self, api_key: str | None, dry_run: bool = True,
                 seq_offset: int = 0):
        self.api_key = api_key
        self.dry_run = dry_run
        # Cross-process uniqueness: staged day N starts at (N-1)*100 so
        # separate daily runs never reuse mf1.<commit8>.<n> ids. The venue
        # returns the first order for a repeated client_order_id, so reuse
        # would silently swallow day-2/3 orders and their fills.
        self.seq = seq_offset

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = f"{API_BASE}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        # Retry only 429/503 (venue says wait Retry-After) and network blips.
        # Order retries are safe: same client_order_id returns the first order.
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 3:
                    wait = float(e.headers.get("Retry-After") or 2 ** attempt)
                    time.sleep(min(wait, 30))
                    continue
                payload = e.read().decode(errors="replace")
                raise RuntimeError(
                    f"{method} {path} -> HTTP {e.code}: {payload[:500]}") from e
            except (urllib.error.URLError, TimeoutError):
                if attempt >= 3:
                    raise
                time.sleep(min(2 ** attempt, 10))
        raise RuntimeError(f"{method} {path}: retries exhausted")

    def status(self) -> dict:
        return self._request("GET", "/v1/status")

    def clock(self) -> dict:
        return self._request("GET", "/v1/clock")

    def instrument(self, symbol: str) -> dict:
        return self._request("GET", f"/v1/instruments/{symbol.upper()}")

    def instruments(self) -> dict:
        return self._request(
            "GET", "/v1/instruments?asset_class=stock&limit=500")

    def account(self) -> dict:
        return self._request("GET", "/v1/account")

    def positions(self) -> dict:
        return self._request("GET", "/v1/positions")

    def place_order(self, *, commit8: str, symbol: str, side: str,
                    qty: Decimal, seq: int | None = None) -> dict:
        # Deterministic seq (see order_seq) keeps ids stable across partial
        # reruns; the counter is only a fallback for ad-hoc orders.
        if seq is None:
            self.seq += 1
            seq = self.seq
        body = {
            "client_order_id": f"mf1.{commit8}.{seq}",
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "qty": format(qty.normalize(), "f"),
            "type": "market",
            "time_in_force": "gtc",
        }
        if self.dry_run:
            return {"dry_run": True, "order": body}
        return self._request("POST", "/v1/orders", body)


def momentum_score(closes: list[float]) -> float:
    """Risk-adjusted momentum: return / volatility over the lookback."""
    if len(closes) < 3 or closes[0] <= 0:
        return -math.inf
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))
            if closes[i - 1] > 0 and closes[i] > 0]
    if len(rets) < 2:
        return -math.inf
    vol = statistics.pstdev(rets)
    total = math.log(closes[-1] / closes[0])
    # Penalise volatility hard: scoring is MPPM(gamma=10), steady beats lottery.
    return total / (vol * math.sqrt(len(rets)) + 1e-9) if vol > 0 else total


def target_weights(prices: dict[str, list[float]], cfg: Config) -> dict[str, float]:
    scored = []
    for sym, closes in prices.items():
        if sym not in DEFAULT_UNIVERSE:
            continue
        s = momentum_score(closes[-cfg.lookback:])
        if math.isfinite(s) and s > 0:      # only hold positive trend
            scored.append((s, sym))
    scored.sort(reverse=True)
    chosen = [sym for _, sym in scored[: cfg.top_n]]
    if not chosen:
        return {}
    # Inverse-volatility-ish equal split, capped per name and in gross.
    w = min(cfg.gross_target / len(chosen), cfg.max_position)
    return {sym: w for sym in chosen}


def plan_orders(equity: float, prices_now: dict[str, float],
                holdings: dict[str, float], weights: dict[str, float],
                cfg: Config) -> list[dict]:
    """Return buy/sell plan. Sells first to free cash and cut losers."""
    orders: list[dict] = []
    symbols = set(holdings) | set(weights)
    for sym in sorted(symbols):
        price = prices_now.get(sym)
        if not price or price <= 0:
            continue
        current_usd = holdings.get(sym, 0.0) * price
        target_usd = equity * weights.get(sym, 0.0)
        diff = target_usd - current_usd
        if abs(diff) < cfg.min_trade_usd:
            continue
        qty = (Decimal(str(abs(diff) / price))).quantize(
            Decimal("0.0001"), rounding=ROUND_DOWN)
        if qty <= 0:
            continue
        # Venue hard cap: single opening order <=25% equity. Split large
        # rebalances into <=24% chunks (seq offset per chunk at placement).
        cap_usd = equity * 0.24
        remaining = abs(diff)
        chunk = 0
        while remaining > 1e-9:
            part = min(remaining, cap_usd)
            q = (Decimal(str(part / price))).quantize(
                Decimal("0.0001"), rounding=ROUND_DOWN)
            if q <= 0:
                break
            orders.append({"symbol": sym,
                           "side": "buy" if diff > 0 else "sell",
                           "qty": q, "est_usd": part, "chunk": chunk})
            remaining -= part
            chunk += 1
    orders.sort(key=lambda o: 0 if o["side"] == "sell" else 1)
    return orders


# Staged core-satellite plan (OFFLINE-PLAN.md): only 3 NYSE sessions remain
# before the 2026-12-30 22:13 UTC deadline, and one-shot top-momentum entry
# yields ~3 fills (<10 required). Scale in over sessions instead.
STAGED_TARGET = {"SPY": 0.15, "QQQ": 0.15, "XLK": 0.10,
                 "DIA": 0.10, "XLV": 0.05, "XLP": 0.05}  # gross 60%
STAGED_SCALE = {1: 0.50, 2: 0.80, 3: 0.8333}  # day3 rebalances to ~50% gross


def staged_weights(day: int) -> dict[str, float]:
    if day not in STAGED_SCALE:
        raise ValueError("staged day must be 1, 2 or 3")
    scale = STAGED_SCALE[day]
    return {k: v * scale for k, v in STAGED_TARGET.items()}


def order_seq(symbol: str, staged_day: int | None) -> int:
    """Stable per-symbol sequence: staged-day offset + universe index.

    Same symbol + same day always yields the same client_order_id, even if
    a partial fill changes the rerun plan; different symbols never collide.
    The venue returns the first order for a repeated id, so order-dependent
    seq would let a rerun silently swallow new orders as idempotent resends.
    """
    offset = (staged_day - 1) * 100 if staged_day else 0
    idx = DEFAULT_UNIVERSE.index(symbol) if symbol in DEFAULT_UNIVERSE else 50 + (sum(symbol.encode()) % 40)
    return offset + idx + 1


def tradable_symbols(payload: object) -> set[str]:
    """Best-effort symbol extraction from /v1/instruments payloads."""
    items = payload
    if isinstance(payload, dict):
        for key in ("instruments", "data", "items", "results"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
        else:
            items = list(payload.values())
    out = set()
    if isinstance(items, list):
        for it in items:
            if isinstance(it, str):
                out.add(it.upper())
            elif isinstance(it, dict):
                if it.get("tradable") is False:
                    continue
                for key in ("symbol", "ticker", "id"):
                    if isinstance(it.get(key), str):
                        out.add(it[key].upper())
                        break
    return out


def market_open_state(payload: object) -> bool | None:
    """Best-effort parse of GET /v1/status. True=open, False=closed,
    None=unknown (caller warns but proceeds rather than false-killing)."""
    if not isinstance(payload, dict):
        return None
    # Official shapes: /v1/clock {classes:[{asset_class,session,
    # takes_market_orders,next_open}]}, /v1/status {classes:[{asset_class,
    # open,state}]}. Market orders need the stock class in regular session.
    classes = payload.get("classes")
    if isinstance(classes, list):
        for c in classes:
            if isinstance(c, dict) and c.get("asset_class") == "stock":
                if isinstance(c.get("takes_market_orders"), bool):
                    return c["takes_market_orders"]
                sess = c.get("session") or c.get("state")
                if isinstance(sess, str):
                    return sess.lower() in ("regular", "open")
                if isinstance(c.get("open"), bool):
                    return c["open"]
        return None
    for key in ("market_open", "is_open", "open", "trading_open",
                "session_open"):
        if isinstance(payload.get(key), bool):
            return payload[key]
    for key in ("status", "market_status", "session", "state"):
        v = payload.get(key)
        if isinstance(v, str):
            v = v.lower()
            if v in ("open", "trading", "regular", "regular_hours"):
                return True
            if v in ("closed", "close", "halted", "premarket",
                     "pre_market", "after_hours", "extended",
                     "extended_hours"):
                return False
    for v in payload.values():  # one nesting level, e.g. {"market": {...}}
        if isinstance(v, dict):
            r = market_open_state(v)
            if r is not None:
                return r
    return None


def load_prices(path: str) -> dict[str, list[float]]:
    """Price history JSON: {"SPY": [close, ...], ...}. Venue sends no quotes,
    so market data must be brought in externally."""
    data = json.loads(Path(path).read_text())
    return {k.upper(): [float(x) for x in v] for k, v in data.items()
            if not k.startswith("_") and isinstance(v, list)}


def run(args: argparse.Namespace) -> int:
    cfg = Config(commit8=args.commit8)
    if len(cfg.commit8) != 8:
        print("commit8 must be exactly 8 chars (mf1.<commit8>.<n> tagging)",
              file=sys.stderr)
        return 2
    if args.live and Path(args.prices).name == "prices.example.json":
        print("--live refuses prices.example.json (fabricated example prices); "
              "pass real closes, e.g. --prices prices.cache.json",
              file=sys.stderr)
        return 2
    if args.live and not Path(args.prices).exists():
        print(f"--live prices file not found: {args.prices}", file=sys.stderr)
        return 2
    prices = load_prices(args.prices)
    prices_now = {s: c[-1] for s, c in prices.items() if c}
    if args.staged_day:
        weights = staged_weights(args.staged_day)
        cfg.min_trade_usd = 300.0
    else:
        weights = target_weights(prices, cfg)

    live = bool(args.live)
    api_key = os.environ.get("PREDICTED_API_KEY")
    if live and cfg.commit8 == "00000000":
        print("--live refuses placeholder commit8 00000000; pass the real "
              "repository commit prefix so mf1 tags match the entry",
              file=sys.stderr)
        return 2
    if live and not api_key:
        print("--live requires PREDICTED_API_KEY in env (never commit it)",
              file=sys.stderr)
        return 2
    client = PredictedClient(api_key, dry_run=not live,
                             seq_offset=(args.staged_day - 1) * 100 if args.staged_day else 0)

    equity = args.equity
    holdings: dict[str, float] = {}
    if live:
        acct = client.account()
        equity = float(acct.get("equity") or acct.get("cash") or equity)
        payload = client.positions()
        # Official PositionList is {items:[{symbol,qty:str}], as_of}
        for p in payload.get("items") or payload.get("positions") or []:
            holdings[p["symbol"]] = float(p.get("qty", 0))

    if live:
        # Market orders are refused outside regular hours
        # (extended_hours_limit_only). NYSE 2026-12-28 session is
        # 14:30-21:00 UTC = 22:30 HKT 12-28 to 05:00 HKT 12-29; running
        # in Hong Kong daytime would reject the whole batch.
        try:
            clock = client.clock()
            state = market_open_state(clock)
        except Exception as e:
            print(json.dumps({"status_precheck_error": str(e)}),
                  file=sys.stderr)
            state = None
        if state is False:
            nxt = next((c.get("next_open") for c in clock.get("classes", [])
                        if isinstance(c, dict)
                        and c.get("asset_class") == "stock"), None)
            print("--live aborted: stock class not in regular session; "
                  "market orders would be rejected "
                  "(extended_hours_limit_only). "
                  f"next_open={nxt}. NYSE sessions 2026-12-28/29/30 "
                  "14:30-21:00 UTC (22:30-05:00 HKT). No orders placed.",
                  file=sys.stderr)
            return 3
        if state is None:
            print("--live aborted: /v1/clock state unparsed; conservative "
                  "stop, no orders placed. Check session manually.",
                  file=sys.stderr)
            return 3
    non_universe = {k: v for k, v in holdings.items()
                    if k not in DEFAULT_UNIVERSE and v}
    if non_universe:
        print(json.dumps({"skipped_non_universe_holdings": non_universe,
                          "note": "left untouched; handle separately"}),
              file=sys.stderr)
        holdings = {k: v for k, v in holdings.items()
                    if k in DEFAULT_UNIVERSE}
    plan = plan_orders(equity, prices_now, holdings, weights, cfg)
    if live:
        tradable = set()
        for o in plan:  # per-symbol: list endpoint paginates at 100 default
            try:
                inst = client.instrument(o["symbol"])
                item = inst.get("item") or inst
                if isinstance(item, dict) and item.get("tradable") is not False:
                    tradable.add(o["symbol"])
            except Exception as e:
                print(json.dumps({"instrument_check_error":
                                  {o["symbol"]: str(e)}}), file=sys.stderr)
        if not tradable:  # fall back to paged list parse
            try:
                tradable = tradable_symbols(client.instruments())
            except Exception as e:
                print(json.dumps({"instruments_precheck_error": str(e)}),
                      file=sys.stderr)
        if tradable:
            blocked = [o for o in plan if o["symbol"] not in tradable]
            for o in blocked:
                print(json.dumps({"skipped_not_tradable": o["symbol"]}),
                      file=sys.stderr)
            plan = [o for o in plan if o["symbol"] in tradable]
        else:
            print("--live aborted: tradable check returned no symbols; "
                  "conservative stop, no orders placed.", file=sys.stderr)
            return 4
    print(json.dumps({"mode": "live" if live else "dry_run",
                      "equity": equity, "weights": weights,
                      "plan": [{**o, "qty": str(o["qty"])} for o in plan]},
                     indent=2))
    # At least 10 window fills are required by the bounty; a 4-name
    # rebalance across 5 sessions should clear that without churn.
    failures = []
    for o in plan:
        try:
            result = client.place_order(
                commit8=cfg.commit8, symbol=o["symbol"], side=o["side"],
                qty=o["qty"], seq=order_seq(o["symbol"], args.staged_day) + o.get("chunk", 0) * 1000)
            print(json.dumps(result, default=str)[:1000])
        except Exception as e:  # one rejected symbol must not stop the rest
            failures.append({"symbol": o["symbol"], "error": str(e)})
            print(json.dumps({"order_failed": failures[-1]}), file=sys.stderr)
        time.sleep(1)  # stay well inside rate / volume caps
    if failures:
        print(json.dumps({"failures": failures}), file=sys.stderr)
        return 1
    return 0


def main() -> int:
    copy_predicted_json()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", action="store_true", help="run one rebalance pass")
    ap.add_argument("--live", action="store_true",
                    help="actually place paper orders (needs PREDICTED_API_KEY)")
    ap.add_argument("--prices", default=str(ROOT / "prices.cache.json"),
                    help="price history JSON (default: cached Nasdaq closes)")
    ap.add_argument("--equity", type=float, default=100_000.0)
    ap.add_argument("--commit8", default=os.environ.get("COMMIT8", "00000000"))
    ap.add_argument("--staged-day", type=int, choices=[1, 2, 3],
                    help="staged core-satellite session (1=50%%, 2=80%%, 3=rebalance ~50%% gross)")
    args = ap.parse_args()
    if not args.run:
        print("PREDICTED.json copy step done. Use --run for a dry-run rebalance.")
        return 0
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
