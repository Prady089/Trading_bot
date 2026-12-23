"""Shadow strategy accounts: replay since the start date, warm-up never trades. Offline."""
import math

import pytest
from datetime import date, datetime, timedelta

from app.config import IST, Settings
from app.live.shadow import SPECS, ShadowRunner
from app.storage.db import Store
from tests.test_engine import day_bars
from tests.test_service import FakeFeed


def wavy(sym, days):
    bars = []
    for d in range(days):
        day = datetime(2026, 1, 5) + timedelta(days=d)
        if day.weekday() < 5:
            bars += day_bars(sym, day, [100 + 4 * math.sin((d * 25 + i) / 3) for i in range(25)])
    return bars


def test_replay_trades_only_after_start(tmp_path):
    feed = FakeFeed()
    feed.bars = {s: wavy(s, 14) for s in ("NIFTY-FUT", "BANKNIFTY-FUT")}
    s = Settings(db_path=str(tmp_path / "s.db"))
    r = ShadowRunner(feed, Store(s.db_path), s)
    r.starts = {sp.id: date(2026, 1, 12) for sp in SPECS}
    r.clock = lambda: datetime(2026, 1, 20, 18, 0, tzinfo=IST)
    out = r.refresh()
    st = out["fut_supertrend_15m"]
    assert st["metrics"]["num_trades"] > 0
    assert all(t["entry_ts"] >= "2026-01-12" for t in st["trades"])     # warm-up days never trade
    if not st["positions"]:
        assert st["equity"] == pytest.approx(st["initial_capital"] + st["realized_pnl"], abs=0.1)
    # deterministic: a second replay (e.g. after a restart) gives identical results
    again = r.refresh()["fut_supertrend_15m"]
    assert again["realized_pnl"] == st["realized_pnl"] and again["metrics"]["num_trades"] == st["metrics"]["num_trades"]
    assert {a["id"] for a in r.summary()["accounts"]} == {sp.id for sp in SPECS}


def test_start_date_persists(tmp_path):
    s = Settings(db_path=str(tmp_path / "s.db"))
    store = Store(s.db_path)
    store.kv_set("shadow_start", {"fut_supertrend_15m": "2026-01-01"})
    r = ShadowRunner(FakeFeed(), store, s)
    assert r.starts["fut_supertrend_15m"] == date(2026, 1, 1)                # existing account keeps its start
    assert all(sp.id in store.kv_get("shadow_start") for sp in SPECS)    # new accounts get registered


def test_history_survives_yahoo_60_day_window(tmp_path):
    """Old candles come from our own database once the feed stops serving them."""
    feed = FakeFeed()
    full = {s: wavy(s, 28) for s in ("NIFTY-FUT", "BANKNIFTY-FUT")}
    s = Settings(db_path=str(tmp_path / "s.db"))
    r = ShadowRunner(feed, Store(s.db_path), s)
    r.starts = {sp.id: date(2026, 1, 8) for sp in SPECS}
    cut = datetime(2026, 1, 20, tzinfo=IST)
    feed.bars = {k: [b for b in v if b.ts < cut] for k, v in full.items()}
    r.clock = lambda: datetime(2026, 1, 19, 18, 0, tzinfo=IST)
    before = r.refresh()["fut_supertrend_15m"]
    assert before["metrics"]["num_trades"] > 0
    feed.bars = {k: [b for b in v if b.ts >= cut] for k, v in full.items()}      # the old days are gone
    r.clock = lambda: datetime(2026, 2, 1, 18, 0, tzinfo=IST)
    after = r.refresh()["fut_supertrend_15m"]
    feed.bars = full
    fresh = ShadowRunner(feed, Store(str(tmp_path / "f.db")), s)
    fresh.starts, fresh.clock = r.starts, r.clock
    assert after["realized_pnl"] == fresh.refresh()["fut_supertrend_15m"]["realized_pnl"]
    assert after["metrics"]["num_trades"] > before["metrics"]["num_trades"]
