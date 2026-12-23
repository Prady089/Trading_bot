from datetime import date, datetime, time, timedelta

import pytest

from app.models import Bar
from app.storage.db import Store
from app.us.calendar import ET, OPEN, is_trading_day
from app.us.rules import SLIPPAGE
from app.us.trend import CAPITAL, TrendBot

START = date(2026, 6, 1)


def days(n_after):
    d, before, after = START, [], []
    while len(before) < 210:
        if is_trading_day(d):
            before.append(d)
        d -= timedelta(days=1)
    d = START + timedelta(days=1)
    while len(after) < n_after:
        if is_trading_day(d):
            after.append(d)
        d += timedelta(days=1)
    return before[::-1] + after


def series(after, base=100.0):
    """Flat at `base`, ending a little higher on the start day, then the given (open, close) days."""
    ds = days(len(after))
    px = [(base, base)] * 209 + [(base, base + 5)] + after
    return [Bar("X", datetime.combine(d, OPEN, ET), o, max(o, c), min(o, c), c, 0) for d, (o, c) in zip(ds, px)]


@pytest.fixture
def make(tmp_path):
    def f(after, at=time(12, 0)):
        bars = series(after)
        box = {"now": datetime.combine(START, time(12, 0), ET), "bars": bars}
        bot = TrendBot(Store(str(tmp_path / "t.db")), lambda: box["now"], lambda s, start: {x: box["bars"] for x in s})
        box["now"] = datetime.combine(bars[-1].ts.date(), at, ET)
        bot.refresh_if_due()
        return bot, box
    return f


def test_buys_next_open_and_sells_after_a_close_below(make):
    bot, _ = make([(110, 112), (112, 90), (88, 89)])
    s = bot.summary()
    t = s["trades"][0]
    assert t["entry_price"] == pytest.approx(110 * (1 + SLIPPAGE), abs=0.01) and t["exit_price"] == pytest.approx(88 * (1 - SLIPPAGE), abs=0.01)
    assert "200-day average" in t["exit_reason"] and not s["positions"]
    assert s["value"] == pytest.approx(CAPITAL * 88 / 110 * (1 - SLIPPAGE) / (1 + SLIPPAGE), abs=0.05)
    assert s["hold_value"] == pytest.approx(CAPITAL * 89 / 110 / (1 + SLIPPAGE), abs=0.05)


def test_nothing_happens_before_the_first_open(make):
    bot, _ = make([])
    s = bot.summary()
    assert (s["value"], s["hold_value"], s["positions"], s["started"]) == (CAPITAL, CAPITAL, [], False)


def test_switch_off_sells_now_and_survives_restart_and_dividend(make):
    bot, box = make([(110, 112), (112, 115)])
    r = bot.switch(False)
    assert r["closed"] == 2 and r["net_pnl"] > 0 and not bot.summary()["positions"]
    value = bot.summary()["value"]
    box["bars"] = [Bar(b.symbol, b.ts, b.open * .99, b.high * .99, b.low * .99, b.close * .99, 0) for b in box["bars"]]   # re-adjusted history
    again = TrendBot(bot.store, bot.clock, bot.fetch)
    again.refresh_if_due()
    assert not again.on and again.summary()["value"] == pytest.approx(value, abs=0.05)


def test_switch_off_after_hours_sells_at_next_open_then_on_again(make):
    bot, box = make([(110, 112)], at=time(18, 0))
    r = bot.switch(False)
    assert r["closed"] == 0 and len(r["still_open"]) == 2 and bot.holding()
    box["bars"] = series([(110, 112), (113, 114)])
    box["now"] = datetime.combine(box["bars"][-1].ts.date(), time(12, 0), ET)
    bot.refresh_if_due()
    assert not bot.holding() and bot.summary()["trades"][0]["exit_price"] == pytest.approx(113 * (1 - SLIPPAGE), abs=0.01)
    bot.switch(True)
    assert not bot.holding()                                   # buys at the next open, not now
    box["bars"] = series([(110, 112), (113, 114), (116, 117)])
    box["now"] += timedelta(days=1)
    bot.refresh_if_due()
    assert bot.holding()


def test_failed_download_keeps_last_prices(make):
    bot, box = make([(110, 112)])
    bot.fetch = lambda s, start: (_ for _ in ()).throw(OSError("down"))
    box["now"] += timedelta(hours=1)
    bot.refresh_if_due()
    assert bot.holding() and bot.switch(False)["closed"] == 0   # old price: waits for the next open
