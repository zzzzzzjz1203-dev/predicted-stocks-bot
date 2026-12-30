import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import Config, momentum_score, plan_orders, target_weights  # noqa: E402


def test_momentum_positive_trend_beats_flat():
    up = [100 + i for i in range(20)]
    flat = [100.0] * 20
    assert momentum_score(up) > momentum_score(flat)


def test_weights_capped():
    prices = {s: [100 + i * 0.5 for i in range(20)]
              for s in ["SPY", "QQQ", "IWM", "DIA", "XLK"]}
    w = target_weights(prices, Config())
    assert w and sum(w.values()) <= 0.60 + 1e-9
    assert all(v <= 0.15 + 1e-9 for v in w.values())


def test_plan_sells_before_buys_and_respects_min_trade():
    cfg = Config()
    plan = plan_orders(100_000, {"SPY": 600, "QQQ": 500},
                       {"SPY": 10}, {"QQQ": 0.15}, cfg)
    assert [o["side"] for o in plan] == ["sell", "buy"]
    small = plan_orders(100_000, {"SPY": 600}, {"SPY": 25}, {"SPY": 0.15}, cfg)
    assert small == []
