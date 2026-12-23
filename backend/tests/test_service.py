"""Derivatives paper account: orders, auto mode, exits, persistence, holidays, migration. Offline."""
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from app.broker.costs import IndianFuturesCosts
from app.config import FUTURES_MARGIN_PCT, IST, UNDERLYINGS, Settings
from app.data.feed import DataFeed, YFinanceFeed
from app.data.option_chain import Chain
from app.derivatives.pricing import next_expiry
from app.live.service import TradingService
from app.models import Bar, Side
from app.predict.model import Predictor, build_features
from app.storage.db import Store

DAY = datetime(2026, 1, 5, tzinfo=IST)  # a Monday
T0 = DAY.replace(hour=11)
LOT = UNDERLYINGS["NIFTY"]["lot_size"]


def minute_bars(sym: str, prices: list[float], start: datetime) -> list[Bar]:
    return [Bar(sym, start + timedelta(minutes=i), p, p * 1.00001, p * 0.99999, p, 0) for i, p in enumerate(prices)]


class FakeFeed(DataFeed):
    trading = True   # False simulates an NSE holiday: the newest candles are from an earlier day
    down = False     # True simulates an outage: no candles at all

    def __init__(self):
        self.bars: dict[str, list[Bar]] = {}

    def history(self, symbol, interval, period):
        bars = [] if self.down else self.bars.get(symbol.upper(), [])
        return bars if self.trading else [replace(b, ts=b.ts - timedelta(days=3)) for b in bars]

    def latest_completed(self, symbol, interval, now):
        return self.history(symbol, interval, "")


class FakeScanner:
    refreshing = False

    def __init__(self, **preds):
        self.set(T0 - timedelta(minutes=16), **preds)

    def set(self, as_of, **preds):
        self.result = {"index": {u: {"symbol": u, "as_of": as_of.isoformat(), "predicted_return_pct": p}
                                 for u, p in preds.items()}}

    def refresh(self):
        return self.result

    def refresh_async(self):
        pass


def make(tmp_path, capital=500_000, **preds):
    s = Settings(initial_capital=capital, db_path=str(tmp_path / "t.db"))
    feed = FakeFeed()
    svc = TradingService(feed, Store(s.db_path), FakeScanner(**(preds or {"NIFTY": 0.1})), s)
    svc.clock = lambda: T0
    quote(feed, T0)
    return feed, svc


def quote(feed, now, nifty=25_000.0, bank=56_000.0, vix=13.0):
    t = now - timedelta(minutes=1)
    feed.bars = {"NIFTY": minute_bars("NIFTY", [nifty], t), "BANKNIFTY": minute_bars("BANKNIFTY", [bank], t),
                 "INDIAVIX": minute_bars("INDIAVIX", [vix], t)}


def path(feed, prices, start=T0 + timedelta(minutes=1), sym="NIFTY"):
    feed.bars[sym] = minute_bars(sym, prices, start)


def test_future_margin_target_and_charges(tmp_path):
    feed, svc = make(tmp_path)
    r = svc.manual_order("NIFTY", "long_future", 1, 0.5, 1.0)
    fill = r["position"]["legs"][0]["entry_price"]
    assert fill == pytest.approx(25_000 * 1.0003)                      # 3 bps slippage
    pf = svc.portfolio()
    assert pf["used_margin"] == pytest.approx(25_000 * LOT * FUTURES_MARGIN_PCT / 100)
    assert pf["free_margin"] == pytest.approx(pf["equity"] - pf["used_margin"], abs=0.02)
    assert pf["equity"] < 500_000                                      # entry costs show immediately

    path(feed, [25_100, 25_300, 25_300])                               # opens the 2nd candle beyond the 1% target
    svc.monitor(T0 + timedelta(minutes=10))
    (t,) = svc.trades()
    out = 25_300 * 0.9997
    c = IndianFuturesCosts()
    assert t["exit_reason"] == "take-profit" and t["exit_price"] == pytest.approx(out, abs=0.01)
    assert t["net_pnl"] == pytest.approx((out - fill) * LOT - c.charges(Side.BUY, fill, LOT) - c.charges(Side.SELL, out, LOT), abs=1.5)
    assert t["model_correct"] is True
    assert svc.portfolio()["equity"] == pytest.approx(500_000 + t["net_pnl"], abs=0.02)


def test_stop_fills_at_stop_level_inside_a_candle(tmp_path):
    feed, svc = make(tmp_path)
    svc.manual_order("NIFTY", "short_future", 1, 0.5, 1.0)
    feed.bars["NIFTY"] = [Bar("NIFTY", T0 + timedelta(minutes=1), 25_000, 25_400, 24_000, 25_000, 0)]
    svc.monitor(T0 + timedelta(minutes=5))
    (t,) = svc.trades()
    assert t["exit_reason"] == "stop-loss"                             # target was reachable too: assume the worse
    assert t["exit_spot"] == pytest.approx(25_000 * 0.9997 + 125, abs=1)   # at the stop, not the candle's high


def test_option_and_spread_round_trips(tmp_path):
    feed, svc = make(tmp_path)
    svc.manual_order("NIFTY", "long_put", 1, None, None)
    svc.manual_order("NIFTY", "bull_put_spread", 1, None, None)
    path(feed, [25_000 - 10 * i for i in range(20)])                   # the index falls 190 points
    svc.monitor(T0 + timedelta(minutes=30))
    pos = {p["strategy"]: p for p in svc.portfolio()["positions"]}
    assert pos["long_put"]["unrealized_pnl"] > 0 > pos["bull_put_spread"]["unrealized_pnl"]
    quote(feed, T0, nifty=24_810)
    for p in pos.values():
        svc.close(p["id"])
    ts = {t["strategy"]: t for t in svc.trades()}
    assert len(ts["bull_put_spread"]["legs"]) == 2 and ts["long_put"]["net_pnl"] > 0 > ts["bull_put_spread"]["net_pnl"]
    assert svc.portfolio()["equity"] == pytest.approx(500_000 + sum(t["net_pnl"] for t in ts.values()), abs=0.02)
    with pytest.raises(ValueError, match="no longer open"):
        svc.close(pos["long_put"]["id"])


def test_rejects_stocks_missing_margin_and_missing_vix(tmp_path):
    feed, svc = make(tmp_path, capital=100_000)
    with pytest.raises(ValueError, match="Only NIFTY and BANKNIFTY"):
        svc.manual_order("RELIANCE", "long_future", 1, None, None)
    with pytest.raises(ValueError, match="Not enough margin"):
        svc.manual_order("NIFTY", "long_future", 1, None, None)
    del feed.bars["INDIAVIX"]
    svc._quotes = {}
    with pytest.raises(ValueError, match="VIX"):
        svc.manual_order("NIFTY", "long_call", 1, None, None)
    assert svc.portfolio()["positions"] == []


def test_auto_only_trades_when_forecast_beats_costs(tmp_path):
    feed, svc = make(tmp_path, NIFTY=0.015, BANKNIFTY=-0.5)
    assert svc.auto_enter(T0) == []                                    # everything is off by default
    svc.update_settings({"auto_futures": True, "auto_options_buy": True, "auto_spreads": True,
                         "min_predicted_return_pct": 0.01})
    svc.auto_enter(T0)
    held = svc.portfolio()["positions"]
    assert held and {p["underlying"] for p in held} == {"BANKNIFTY"}   # 0.015% on NIFTY can't cover its costs
    assert all(p["view"] == -1 and p["source"] == "auto" for p in held)
    assert len({p["group"] for p in held}) == len(held)                # one per group
    nifty = [d for d in svc.decisions if d["underlying"] == "NIFTY"]
    assert len(nifty) == 3 and all(not d["entered"] and "after costs" in d["reason"] for d in nifty)
    assert svc.auto_enter(T0) == []                                    # never doubles up


def test_auto_ignores_stale_forecast_and_late_entries(tmp_path):
    feed, svc = make(tmp_path, NIFTY=0.9)
    svc.update_settings({"auto_futures": True})
    svc.scanner.set(T0 - timedelta(days=1), NIFTY=0.9)
    assert svc.auto_enter(T0) == [] and "fresh forecast" in svc.decisions[0]["reason"]
    late = DAY.replace(hour=15, minute=5)
    svc.scanner.set(late - timedelta(minutes=16), NIFTY=0.9)
    assert svc.auto_enter(late) == []


def test_auto_time_exit_and_square_off(tmp_path):
    feed, svc = make(tmp_path, NIFTY=0.9)
    svc.update_settings({"auto_futures": True, "max_hold_minutes": 30, "futures_stop_pct": 0, "futures_target_pct": 0})
    assert len(svc.auto_enter(T0)) == 1
    path(feed, [25_000.0] * 60)
    svc.monitor(T0 + timedelta(minutes=50))
    assert svc.trades()[0]["exit_reason"] == "time exit (30 min)"
    quote(feed, T0)
    svc.manual_order("NIFTY", "iron_condor", 1, None, None)            # manual: no time exit, still squared off
    path(feed, [25_000.0] * 25, DAY.replace(hour=15))
    svc.monitor(DAY.replace(hour=15, minute=26))
    t = svc.trades()[-1]
    assert t["exit_reason"] == "intraday square-off" and t["exit_ts"].startswith("2026-01-05T15:15")


def test_restart_restores_positions_and_equity(tmp_path):
    feed, svc = make(tmp_path)
    svc.manual_order("BANKNIFTY", "bear_call_spread", 2, 50, 50)
    again = TradingService(feed, svc.store, svc.scanner, svc.s)
    again.clock = svc.clock
    assert again.portfolio()["positions"] == svc.portfolio()["positions"]
    assert again.account.equity() == pytest.approx(svc.account.equity())


def test_old_stock_account_is_archived_not_deleted(tmp_path):
    s = Settings(db_path=str(tmp_path / "old.db"))
    store = Store(s.db_path)
    old = store.create_run("account", "paper-account", [], "1m", None, {}, 100_000, "running")
    store.update_run(old, state={"broker": {"cash": 1}})
    store.kv_set("bot_settings", {"auto_enabled": True})
    svc = TradingService(FakeFeed(), store, FakeScanner(), s)
    assert svc.run_id != old and svc.portfolio()["initial_capital"] == 500_000
    assert store.get_run(old)["status"] == "stopped" and store.get_run(old)["state"]["broker"] == {"cash": 1}
    assert not svc.bot.any_auto                                        # auto must be switched on again


def test_holiday_pauses_and_voids(tmp_path):
    feed, svc = make(tmp_path, NIFTY=0.9)
    svc.update_settings({"auto_futures": True})
    svc.manual_order("NIFTY", "long_call", 1, None, None)
    assert svc.portfolio()["equity"] < 500_000
    feed.trading, svc._live_check = False, None
    assert svc.auto_enter(T0) == []
    svc.tick(T0 + timedelta(minutes=10))
    pf = svc.portfolio()
    assert pf["positions"] == [] and pf["equity"] == 500_000 and svc.trades() == []


def test_outage_pauses_but_keeps_positions(tmp_path):
    feed, svc = make(tmp_path)
    svc.manual_order("NIFTY", "long_call", 1, None, None)
    feed.down, svc._live_check = True, None              # app restarted while the feed is unreachable
    svc.tick(T0 + timedelta(minutes=10))
    assert not svc.market_open(T0 + timedelta(minutes=10))
    assert len(svc.portfolio()["positions"]) == 1
    feed.down = False
    assert svc.market_open(T0 + timedelta(minutes=11))   # back within a minute, not five
    assert len(svc.portfolio()["positions"]) == 1
    msgs = [e["message"] for e in svc.store.events(svc.run_id)]
    assert sum("isn't answering" in m for m in msgs) == 1 and sum("data is back" in m for m in msgs) == 1


def test_feed_retries_only_what_is_missing(monkeypatch):
    feed, calls = YFinanceFeed(Settings()), []
    feed.RETRY_SECONDS = 0

    def batch(symbols, interval, period):
        calls.append(symbols)
        return {s: [] if s == "NIFTY" and len(calls) == 1 else ["bar"] for s in symbols}
    monkeypatch.setattr(feed, "_batch", batch)
    assert feed.history_many(["NIFTY", "BANKNIFTY"], "1m", "5d") == {"NIFTY": ["bar"], "BANKNIFTY": ["bar"]}
    assert calls == [["NIFTY", "BANKNIFTY"], ["NIFTY"]]


def test_chart_keeps_last_good_candles_in_an_outage(tmp_path):
    feed, svc = make(tmp_path)
    good = svc.chart("NIFTY", "1d")
    feed.down, svc.clock = True, lambda: T0 + timedelta(minutes=5)
    assert good and svc.chart("NIFTY", "1d") == good
    with pytest.raises(ValueError, match="isn't answering"):
        svc.chart("BANKNIFTY", "1d")


def test_real_option_prices_with_fallback(tmp_path):
    feed, svc = make(tmp_path)
    exp = next_expiry("NIFTY", T0)

    def chain(ts, atm):
        return Chain("NIFTY", 25_000.0, exp, ts, {(k, 25_000.0): atm for k in ("CE", "PE")})
    chains = {"NIFTY": chain(T0, 60.0)}
    svc.options = SimpleNamespace(get=chains.get, error=None)
    p = svc.manual_order("NIFTY", "long_call", 1, None, None)["position"]
    assert p["priced_by"] == "nse" and p["legs"][0]["entry_price"] == pytest.approx(60 * 1.005, abs=0.01)
    by = {s["strategy"]: s["priced_by"] for s in svc.board()[0]["structures"]}
    assert by["long_put"] == "nse" and by["long_future"] == "index"
    assert by["bull_call_spread"] == "estimate"                               # its second strike has no NSE price
    chains["NIFTY"] = chain(T0 + timedelta(minutes=1), 80.0)                  # premium jumps, index doesn't
    svc.clock = lambda: T0 + timedelta(minutes=2)
    path(feed, [25_000.0])
    svc.monitor(svc.clock())
    assert svc.portfolio()["positions"][0]["legs"][0]["last_price"] == pytest.approx(80, abs=0.5)
    svc.clock = lambda: T0 + timedelta(minutes=20)                            # chain is now 19 minutes old
    quote(feed, svc.clock())
    assert svc.board()[0]["option_prices_at"] is None
    assert svc.manual_order("NIFTY", "long_put", 1, None, None)["position"]["priced_by"] == "estimate"
    chains["NIFTY"] = chain(svc.clock(), 20.0)                                # NSE back: the estimated one must not jump
    before = svc.account.positions["2"].gross()
    svc._remark(svc.account.positions["2"], svc.clock())
    assert svc.account.positions["2"].gross() == before
    again = TradingService(feed, svc.store, svc.scanner, svc.s)               # survives a restart
    assert [q["priced_by"] for q in again.portfolio()["positions"]] == [q["priced_by"] for q in svc.portfolio()["positions"]]


def test_settings_validation(tmp_path):
    _, svc = make(tmp_path)
    for bad in ({"lots": 0}, {"lots": "x"}, {"futures_stop_pct": -1}, {"auto_futures": 1}):
        with pytest.raises(ValueError):
            svc.update_settings(bad)


def test_exit_all_and_kill_switch(tmp_path):
    feed, svc = make(tmp_path, NIFTY=0.9)
    svc.update_settings({"auto_futures": True})
    svc.manual_order("NIFTY", "iron_condor", 1, None, None)
    svc.manual_order("BANKNIFTY", "long_put", 1, None, None)
    r = svc.exit_all()
    assert r["closed"] == 2 and r["still_open"] == [] and svc.portfolio()["positions"] == []
    assert r["net_pnl"] == pytest.approx(svc.portfolio()["realized_pnl"])

    svc.manual_order("NIFTY", "long_call", 1, None, None)
    del feed.bars["NIFTY"]                                             # closing fails: no NIFTY price
    r = svc.set_kill_switch(True)
    assert r["killed"] and r["still_open"] and not svc.bot.any_auto    # still blocked, and it says what is open
    quote(feed, T0)
    with pytest.raises(ValueError, match="Kill switch"):
        svc.manual_order("BANKNIFTY", "long_put", 1, None, None)
    svc.update_settings({"auto_futures": True})
    assert svc.auto_enter(T0) == []
    assert svc.exit_all()["closed"] == 1
    assert TradingService(feed, svc.store, svc.scanner, svc.s).store.kv_get("kill_switch_day") == "2026-01-05"
    svc.clock = lambda: T0 + timedelta(days=1)
    assert not svc.killed                                              # clears itself the next day


def test_naked_selling_needs_opt_in(tmp_path):
    _, svc = make(tmp_path)
    with pytest.raises(ValueError, match="Settings"):
        svc.manual_order("NIFTY", "short_call", 1, None, None)
    svc.update_settings({"allow_naked_selling": True})
    svc.manual_order("NIFTY", "short_call", 1, None, None)


def test_payoff_and_chart(tmp_path):
    feed, svc = make(tmp_path)
    pid = svc.manual_order("NIFTY", "bull_put_spread", 1, None, None)["position"]["id"]
    d = next(s for s in svc.board()[0]["structures"] if s["strategy"] == "bull_put_spread")
    for c in (svc.payoff("NIFTY", "bull_put_spread", 1), svc.position_payoff(pid)):
        exp = [p["expiry"] for p in c["points"]]
        assert max(exp) == pytest.approx(d["max_profit"], abs=1) and min(exp) == pytest.approx(-d["max_loss"], abs=1)
        assert c["points"][0]["level"] < c["breakevens"][0] < c["points"][-1]["level"]
        near = min(c["points"], key=lambda p: abs(p["level"] - 25_000))
        assert abs(near["now"]) < 400                                  # right after entry: only slippage
    assert svc.payoff("NIFTY", "long_future", 1)["points"][0]["now"] is None
    assert svc.chart("NIFTY", "1d")[-1]["close"] == 25_000
    with pytest.raises(ValueError):
        svc.chart("TCS", "1d")


def test_predictor_learns_a_real_signal():
    """If next-hour return genuinely depends on a feature, the model should find it."""
    rng = np.random.default_rng(0)
    frames = {}
    for k in range(8):
        bars, p = [], 100.0
        for d in range(25):
            day = DAY + timedelta(days=d)
            for i in range(25):
                # mean-reverting price: a fall in the last bar predicts a rise later
                p *= 1 + rng.normal(0, 0.002)
                ts = day.replace(hour=9, minute=15) + timedelta(minutes=15 * i)
                bars.append(Bar(f"S{k}", ts, p, p * 1.001, p * 0.999, p, 1000 + rng.integers(0, 500)))
                p = 100 + (p - 100) * 0.7  # strong pull back to 100
        frames[f"S{k}"] = build_features(bars)
    stats = Predictor().fit(frames)
    assert stats["direction_accuracy_pct"] > 55
    assert stats["information_coefficient"] > 0.1
