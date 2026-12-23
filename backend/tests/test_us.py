from datetime import date, datetime, time, timedelta

import pytest

from app.models import Bar
from app.storage.db import Store
from app.us import rules
from app.us.calendar import ET, close_time, holidays, is_open, is_trading_day, next_open
from app.us.service import STOCKS, USService

DAY = date(2026, 12, 22)


def bars(closes, day=DAY, sym="NVDA", wick=0.0):
    out, prev, t = [], closes[0], datetime.combine(day, time(9, 30), ET)
    for c in closes:
        out.append(Bar(sym, t, prev, max(prev, c) + wick, min(prev, c) - wick, c, 1000))
        prev, t = c, t + rules.BAR
    return out


def at(h, m, day=DAY):
    return datetime.combine(day, time(h, m), ET)


@pytest.fixture
def us(tmp_path):
    data = {s: [100.0] for s in STOCKS}
    u = USService(Store(str(tmp_path / "t.db")), fetch=lambda syms, period: {s: bars(data[s], sym=s) for s in syms if data[s]},
                  fetch_daily=lambda syms, start: {})
    u.data = data

    def go(now):
        u.clock = lambda: now
        u.refresh()
    u.go = go
    return u


BREAKOUT = [101, 99, 100, 100, 102]       # range 99-101 (first open 101), middle 100, closes at 102 by 9:55


def test_calendar():
    assert date(2026, 4, 3) in holidays(2026) and date(2027, 3, 26) in holidays(2027)      # Good Friday
    assert date(2026, 7, 3) in holidays(2026) and date(2026, 11, 26) in holidays(2026)
    assert date(2021, 12, 31) not in holidays(2021) and is_trading_day(date(2021, 12, 31))
    assert close_time(date(2026, 12, 24)) == close_time(date(2026, 11, 27)) == time(13, 0)
    assert not is_open(at(13, 0, date(2026, 12, 24))) and is_open(at(12, 59, date(2026, 12, 24)))
    assert next_open(at(16, 0, date(2026, 12, 24))) == at(9, 30, date(2026, 12, 28))        # Christmas, weekend


def test_signal_needs_a_close_above_the_range():
    b = bars([101, 99, 100, 100, 100.5])
    b[4] = Bar("NVDA", b[4].ts, 100, 105, 100, 101, 1)            # wick above, close exactly at the high
    s = rules.signal(b)
    assert (s.range_high, s.range_low, s.stop, s.trigger) == (101, 99, 100, None)
    assert rules.signal(bars(BREAKOUT)).trigger.close == 102
    assert rules.signal(b[:2]) is None and rules.signal(b[1:]) is None


def test_exits_stop_first_gap_and_flat():
    b = bars([100] * 78)
    assert rules.exit_from(b, at(10, 0), 95, 105)[0] == at(15, 55)
    b[10] = Bar("NVDA", b[10].ts, 100, 110, 90, 100, 1)
    assert rules.exit_from(b, at(10, 0), 95, 105)[1:] == (95, "stop loss")
    assert rules.exit_from(b, b[10].ts + timedelta(minutes=1), 95, 105)[2] == "sold before the close"   # earlier wick ignored
    b[10] = Bar("NVDA", b[10].ts, 93, 94, 90, 92, 1)
    assert rules.exit_from(b, at(10, 0), 95, 105)[1] == 93


def test_early_close_day_sells_before_one():
    d = date(2026, 12, 24)
    assert rules.exit_from(bars([100] * 42, d), at(10, 0, d), 95, 105)[0] == at(12, 55, d)


def test_record_includes_costs():
    rows = rules.record(bars(BREAKOUT + [102] * 73), date(2026, 12, 23))
    assert len(rows) == 1 and rows[0]["return_pct"] == pytest.approx(-0.06, abs=0.001)
    assert rules.record(bars(BREAKOUT + [102] * 73), DAY) == []       # today is never part of the record


def test_size_limits():
    p = rules.size(100, 99, 102, 10_000, 10_000, 150, 50)
    assert p["decided_by"] == "max loss per trade" and p["max_loss"] <= 50 < p["max_loss"] / p["qty"] * (p["qty"] + 1)
    assert rules.size(100, 99, 102, 10_000, 1_000, 150, 50)["decided_by"] == "cash left"
    assert rules.size(100, 99.9, 102, 10_000, 10_000, 150, 50)["decided_by"] == "half of the account"
    for bad in ((100, 101, 102), (100, 99, 100.5), (100, 99, 99)):
        with pytest.raises(ValueError):
            rules.size(*bad, 10_000, 10_000, 150, 50)
    with pytest.raises(ValueError, match="today's loss limit"):
        rules.size(100, 99, 102, 10_000, 10_000, 0, 50)


def test_odds_flat_market_costs_money():
    past = [b for i in range(1, 8) for b in bars([100] * 78, DAY - timedelta(days=i), wick=0.01)]
    o = rules.odds(past, DAY, time(10, 0), 100, 99, 101, replays=500)
    assert o["neither_pct"] == 100 and o["avg_net_per_share"] == pytest.approx(-0.06)


def test_buy_target_and_restart(us):
    us.data["NVDA"] = list(BREAKOUT)
    us.go(at(9, 56))
    assert us.board()["stocks"][4]["state"] == "triggered"
    p = us.buy("NVDA")
    assert (p["stop"], p["target"]) == (100, 104) and p["max_loss"] <= 50
    with pytest.raises(ValueError, match="already hold"):
        us.buy("NVDA")
    again = USService(us.store, us.fetch)
    assert again.positions["NVDA"].qty == p["qty"]
    us.data["NVDA"] += [103, 105]
    us.go(at(10, 5))
    b = us.board()
    assert not b["positions"] and b["trades"][0]["exit_reason"] == "target"
    assert b["account"]["equity"] == pytest.approx(10_000 + b["trades"][0]["net_pnl"], abs=0.01)
    assert b["trades"][0]["net_pnl"] == pytest.approx(p["target_profit"], abs=0.05)


def test_stop_inside_the_candle_we_bought_in(us):
    us.data["NVDA"] = list(BREAKOUT)
    us.go(at(9, 54))
    us.buy("NVDA")
    us.data["NVDA"][-1] = 99.5
    us.go(at(9, 54) + timedelta(seconds=45))
    assert us.board()["trades"][0]["exit_reason"] == "stop loss"


def test_position_left_overnight_is_closed_at_that_days_flat_time(us):
    us.data["NVDA"] = list(BREAKOUT)
    us.go(at(9, 56))
    us.buy("NVDA")
    us.data["NVDA"] += [102] * 73                                    # app was off; everything arrives next morning
    us.go(at(9, 0, date(2026, 12, 23)))
    assert us.board()["trades"][0]["exit_ts"] == at(15, 55).isoformat()


def test_auto_buys_fresh_breakouts_only(us):
    us.update({"auto": True, "max_trades": 1})
    us.data["NVDA"] = us.data["AMD"] = list(BREAKOUT)
    us.go(at(9, 57))
    assert list(us.positions) == ["NVDA"] and us.positions["NVDA"].source == "auto"      # trade limit stops the second
    us.sell("NVDA")
    us.update({"max_trades": 5})
    us.go(at(9, 58))
    assert list(us.positions) == ["AMD"]                                                  # never the same stock twice a day
    us.data["TSLA"] = BREAKOUT + [102] * 6
    us.go(at(10, 26))
    assert "TSLA" not in us.positions


def test_refuses_closed_stale_and_late(us):
    us.data["NVDA"] = list(BREAKOUT)
    us.go(at(9, 56))
    us.clock = lambda: at(10, 30)
    with pytest.raises(ValueError, match="No fresh price"):
        us.buy("NVDA")
    us.data["NVDA"] = BREAKOUT + [102] * 69
    us.go(at(15, 40))
    with pytest.raises(ValueError, match="Too late"):
        us.buy("NVDA")
    us.clock = lambda: at(17, 0)
    with pytest.raises(ValueError, match="closed"):
        us.buy("NVDA")


def test_kill_switch_survives_midnight_in_india(us):
    us.update({"auto": True})
    us.data["NVDA"] = us.data["AMD"] = BREAKOUT + [102] * 60
    us.go(at(13, 20))
    us.buy("NVDA")
    us.block(True)
    assert us.exit_all()["closed"] == 1 and not us.settings["auto"]
    us.go(at(13, 40))                                                # past midnight in India
    with pytest.raises(ValueError, match="Kill switch"):
        us.buy("AMD")
    with pytest.raises(ValueError):
        us.update({"auto": True})
    us.clock = lambda: at(10, 0, date(2026, 12, 23))
    assert not us.killed()
    us.clock = lambda: at(20, 0)                                     # pressed after the close: covers the next session
    us.block(True)
    us.clock = lambda: at(10, 0, date(2026, 12, 23))
    assert us.killed()


def test_outage_keeps_position(us):
    us.data["NVDA"] = list(BREAKOUT)
    us.go(at(9, 56))
    us.buy("NVDA")
    us.data["NVDA"] = []
    us.go(at(10, 30))
    assert "NVDA" in us.positions and "NVDA" in us.board()["error"]
    r = us.exit_all()
    assert r["closed"] == 0 and r["still_open"] == ["NVDA"]


def test_settings_checked(us):
    for bad in ({"auto": 1}, {"max_loss": 0}, {"max_trades": True}, {"x": 1}):
        with pytest.raises(ValueError):
            us.update(bad)


def test_one_skipped_stock_is_retried_and_not_reported(us):
    us.go(at(9, 56))
    calls, real = [], us.fetch
    us.fetch = lambda syms, period: calls.append(syms) or {s: b for s, b in real(syms, period).items() if s != "SPY" or len(calls) > 1}
    us.go(at(9, 57))
    assert calls[1] == ["SPY"] and us.fetched_at["SPY"] == at(9, 57)
    us.data["SPY"] = []
    us.go(at(9, 58))
    assert us.board()["error"] is None
    us.go(at(10, 2))
    assert "SPY" in us.board()["error"]


def test_hosted_copy_starts_with_auto_on_but_saved_switches_win(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "AUTO_ON_FIRST_START", True)
    store = Store(str(tmp_path / "h.db"))
    u = USService(store, fetch=lambda s, p: {})
    assert u.settings["auto"] and u.settings["max_trades"] == 10
    u.update({"auto": False})
    assert not USService(store, fetch=lambda s, p: {}).settings["auto"]


def test_kill_switch_turns_the_200_day_bot_off_and_blocks_it(us):
    us.go(at(10, 0))
    us.block(True)
    us.exit_all("kill switch")
    assert not us.trend.on
    with pytest.raises(ValueError, match="Kill switch"):
        us.switch_trend(True)
    us.block(False)
    us.switch_trend(True)
    assert us.board()["trend"]["on"]
