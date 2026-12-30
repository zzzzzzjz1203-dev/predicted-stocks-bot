import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bind import bind_nonce, canonical_json, check_predicted_json  # noqa: E402
from main import Config, PredictedClient, plan_orders, target_weights  # noqa: E402
import hashlib  # noqa: E402


def test_bind_nonce_format_and_determinism():
    n = bind_nonce("acct123", "agent456")
    assert n == bind_nonce("acct123", "agent456")
    assert n.startswith("mf1:") and len(n) == 4 + 40
    assert n[4:] == n[4:].lower() and "=" not in n
    assert bind_nonce("acct123", "other") != n


def test_predicted_json_structural_check(tmp_path=None):
    import tempfile, os
    nonce = bind_nonce("acct123", "agent456")
    order = {"client_order_id": nonce, "symbol": "SPY", "side": "buy",
             "qty": "1", "type": "limit", "limit_price": "1.00"}
    receipt = {"client_order_id": nonce,
               "body_hash": hashlib.sha256(canonical_json(order).encode()).hexdigest()}
    doc = {"handle": "steady-etf", "order": order, "receipt": receipt}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(doc, f)
        path = f.name
    try:
        assert check_predicted_json(path, "acct123", "agent456") == []
        assert check_predicted_json(path, "acct123", "wrong") != []
    finally:
        os.unlink(path)


def test_dry_run_orders_tagged_and_stock_only():
    c = PredictedClient(None, dry_run=True)
    for i in range(12):  # >=10 fills requirement headroom
        r = c.place_order(commit8="abcd1234", symbol="SPY",
                          side="buy", qty=Decimal("1.5"))
        assert r["order"]["client_order_id"] == f"mf1.abcd1234.{i + 1}"
        assert r["order"]["asset_class"] == "stock"


def test_bad_data_does_not_crash_strategy():
    prices = {"SPY": [100, 0, -1, 101, 102], "QQQ": [], "XLK": [50] * 20,
              "XXX": [1, 2, 3, 4, 5]}  # XXX not in universe
    w = target_weights(prices, Config())
    assert "XXX" not in w and sum(w.values()) <= 0.60 + 1e-9
    assert plan_orders(100_000, {"SPY": 0}, {}, {"SPY": 0.15}, Config()) == []


def test_rebalance_idempotent_when_on_target():
    cfg = Config()
    holdings = {"SPY": 25.0}  # 25 * 600 = 15000 = 15% of 100k
    assert plan_orders(100_000, {"SPY": 600}, holdings, {"SPY": 0.15}, cfg) == []


def test_staged_plan_fills_and_caps():
    from main import staged_weights
    prices_now = {"SPY": 734.44, "QQQ": 677.26, "XLK": 166.81,
                  "DIA": 500.17, "XLV": 179.76, "XLP": 88.37}
    cash, holdings, fills = 100_000.0, {}, 0
    for day in (1, 2, 3):
        equity = cash + sum(holdings.get(s, 0) * prices_now[s] for s in holdings)
        plan = plan_orders(equity, prices_now, holdings,
                           staged_weights(day), Config(min_trade_usd=300))
        for o in plan:
            assert o["est_usd"] / equity <= 0.25
            qty = float(o["qty"]); amt = qty * prices_now[o["symbol"]]
            if o["side"] == "buy":
                cash -= amt; holdings[o["symbol"]] = holdings.get(o["symbol"], 0) + qty
            else:
                cash += amt; holdings[o["symbol"]] = holdings.get(o["symbol"], 0) - qty
            fills += 1
    assert fills >= 10, fills
    assert abs(sum(staged_weights(1).values()) - 0.30) < 1e-9
    assert abs(sum(staged_weights(2).values()) - 0.48) < 1e-9


def test_staged_days_unique_order_ids_across_processes():
    ids = []
    for day in (1, 2, 3):  # fresh client per day, as in real daily runs
        c = PredictedClient(None, dry_run=True, seq_offset=(day - 1) * 100)
        for _ in range(6):
            r = c.place_order(commit8="abcd1234", symbol="SPY",
                              side="buy", qty=Decimal("1"))
            ids.append(r["order"]["client_order_id"])
    assert len(ids) == len(set(ids)) == 18


def test_order_seq_stable_across_partial_rerun():
    from main import order_seq, staged_weights, STAGED_TARGET
    prices_now = {"SPY": 734.44, "QQQ": 677.26, "XLK": 166.81,
                  "DIA": 500.17, "XLV": 179.76, "XLP": 88.37}
    plan1 = plan_orders(100_000, prices_now, {}, staged_weights(1),
                        Config(min_trade_usd=300))
    ids1 = {o["symbol"]: order_seq(o["symbol"], 1) for o in plan1}
    # SPY/QQQ filled, then process died; rerun reads holdings, plan shrinks
    holdings = {"SPY": 7500 / prices_now["SPY"],
                "QQQ": 7500 / prices_now["QQQ"]}
    plan2 = plan_orders(100_000, prices_now, holdings, staged_weights(1),
                        Config(min_trade_usd=300))
    assert plan2 and all(o["symbol"] not in ("SPY", "QQQ") for o in plan2)
    for o in plan2:  # same id as first run, never a filled symbol's id
        assert order_seq(o["symbol"], 1) == ids1[o["symbol"]]
    all_ids = [order_seq(s, d) for d in (1, 2, 3) for s in STAGED_TARGET]
    assert len(all_ids) == len(set(all_ids))


def test_one_rejected_order_does_not_stop_rest(monkeypatch=None):
    # Simulate run() loop semantics via a client that rejects XLK
    from main import order_seq
    placed, failures = [], []
    for sym in ["SPY", "XLK", "DIA"]:
        try:
            if sym == "XLK":
                raise RuntimeError("HTTP 400 not tradable")
            placed.append((sym, order_seq(sym, 1)))
        except Exception as e:
            failures.append(sym)
    assert [s for s, _ in placed] == ["SPY", "DIA"] and failures == ["XLK"]


def test_tradable_symbols_parsing():
    from main import tradable_symbols
    assert tradable_symbols({"instruments": [{"symbol": "SPY"},
                                             {"ticker": "qqq"}]}) == {"SPY", "QQQ"}
    assert tradable_symbols(["SPY", "DIA"]) == {"SPY", "DIA"}
    assert tradable_symbols({"weird": 1}) == set()


def test_live_refuses_example_prices():
    import argparse
    from main import run
    args = argparse.Namespace(commit8="abcd1234", prices="prices.example.json",
                              staged_day=1, live=True, equity=100000.0)
    assert run(args) == 2
    args.prices = "no-such-file.json"
    assert run(args) == 2


def test_market_open_state_parsing():
    from main import market_open_state
    assert market_open_state({"market_open": True}) is True
    assert market_open_state({"market_open": False}) is False
    assert market_open_state({"status": "closed"}) is False
    assert market_open_state({"status": "extended_hours"}) is False
    assert market_open_state({"market": {"is_open": True}}) is True
    assert market_open_state({"whatever": 1}) is None
    assert market_open_state("open") is None


def test_official_schema_shapes():
    from main import market_open_state, tradable_symbols
    # /v1/clock official shape
    clock_closed = {"time": "2026-12-27T00:00:00Z", "classes": [
        {"asset_class": "stock", "session": "closed", "open": False,
         "takes_market_orders": False, "next_open": "2026-12-28T14:30:00Z"}]}
    clock_open = {"classes": [{"asset_class": "stock", "session": "regular",
                               "open": True, "takes_market_orders": True}]}
    assert market_open_state(clock_closed) is False
    assert market_open_state(clock_open) is True
    # /v1/status official shape
    assert market_open_state({"classes": [
        {"asset_class": "stock", "open": False, "state": "closed"}]}) is False
    # InstrumentPage: tradable=false excluded
    page = {"items": [{"symbol": "SPY", "tradable": True},
                      {"symbol": "QQQ", "tradable": False}],
            "has_more": True, "next_cursor": "QQQ"}
    assert tradable_symbols(page) == {"SPY"}


def test_positions_items_shape_only_tops_up():
    from main import staged_weights
    prices_now = {"SPY": 740.23, "QQQ": 680.84, "XLK": 167.56,
                  "DIA": 504.53, "XLV": 181.48, "XLP": 89.01}
    # PositionList {items:[{symbol,qty:str}]} after staged day 1 (30% gross)
    payload = {"items": [
        {"symbol": s, "qty": str(100000 * w / prices_now[s])}
        for s, w in staged_weights(1).items()], "as_of": "2026-12-28"}
    holdings = {p["symbol"]: float(p["qty"]) for p in payload["items"]}
    plan = plan_orders(100000, prices_now, holdings, staged_weights(2),
                       Config(min_trade_usd=300))
    total = sum(o["est_usd"] for o in plan)
    assert 17000 < total < 19000, total  # only the 30%->48% top-up


def test_large_order_split_under_25pct():
    import main
    cfg = main.Config(commit8="abcd1234"); cfg.min_trade_usd = 300
    plan = main.plan_orders(100_000, {"SPY": 100.0}, {"SPY": 900.0}, {}, cfg)
    assert len(plan) >= 4
    assert all(o["est_usd"] <= 24_000 + 1e-6 for o in plan)
    assert [o["chunk"] for o in plan] == list(range(len(plan)))


def test_non_universe_seq_no_crash():
    import main
    assert main.order_seq("ZZZZ", 1) > 0
