"""Second US bot: hold SPY and QQQ only while they are above their 200-day average. Own $10,000 practice account.

The rule is decided on finished daily closes and filled at the NEXT morning's open, costs included. The account is
rebuilt from daily candles every time, from its start date and the log of on/off switches, so restarts, splits and
dividends cannot corrupt it. Prices are dividend-adjusted: dividends count as reinvested.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta

from app.models import Bar
from app.storage.db import Store
from app.us.calendar import ET, OPEN, is_open
from app.us.rules import SLIPPAGE

log = logging.getLogger("us.trend")

FUNDS = ("SPY", "QQQ")
CAPITAL = 10_000.0
AVERAGE = 200


def yahoo_daily(symbols: list[str], start: date) -> dict[str, list[Bar]]:
    import yfinance as yf

    df = yf.download(symbols, start=start.isoformat(), interval="1d", group_by="ticker", auto_adjust=True, threads=True, progress=False)
    out: dict[str, list[Bar]] = {}
    for sym in symbols:
        if df is None or df.empty or sym not in df.columns.get_level_values(0):
            continue
        sub = df[sym].dropna(subset=["Open", "High", "Low", "Close"])
        out[sym] = [Bar(sym, datetime.combine(ts.date(), OPEN, ET), float(o), float(h), float(l), float(c), 0.0)
                    for ts, o, h, l, c in zip(sub.index, sub["Open"], sub["High"], sub["Low"], sub["Close"])]
    return {s: b for s, b in out.items() if len(b) > AVERAGE}


class TrendBot:
    REFRESH = timedelta(minutes=2)
    IDLE_REFRESH = timedelta(minutes=30)

    def __init__(self, store: Store, clock, fetch=yahoo_daily):
        self.store, self.clock, self.fetch = store, clock, fetch
        self.lock = threading.RLock()
        self.bars: dict[str, list[Bar]] = {}
        self.fetched_at: dict[str, datetime] = {}
        self.tried_at: datetime | None = None
        self.error: str | None = None
        saved = store.kv_get("us_trend")
        if not saved:
            saved = {"start": clock().astimezone(ET).date().isoformat(), "switches": []}
            store.kv_set("us_trend", saved)
        self.start = date.fromisoformat(saved["start"])
        self.switches: list[dict] = saved["switches"]     # {"ts", "on", "sold": {fund: price / previous close}}

    @property
    def on(self) -> bool:
        return self.switches[-1]["on"] if self.switches else True

    # ---------- prices ----------
    def refresh_if_due(self) -> None:
        now = self.clock().astimezone(ET)
        if self.tried_at and now - self.tried_at < (self.REFRESH if is_open(now) or not self.bars else self.IDLE_REFRESH):
            return
        self.tried_at = now
        try:
            got = self.fetch(list(FUNDS), self.start - timedelta(days=AVERAGE * 2))
        except Exception as e:  # noqa: BLE001
            log.warning("daily prices failed: %s", e)
            got = {}
        with self.lock:
            self.bars.update(got)
            self.fetched_at.update({s: now for s in got})
            missing = [s for s in FUNDS if s not in self.bars]
            self.error = f"No daily prices for {', '.join(missing)}" if missing else None

    # ---------- account ----------
    def _on_at(self, ts: datetime) -> bool:
        past = [s for s in self.switches if datetime.fromisoformat(s["ts"]) < ts]
        return past[-1]["on"] if past else True

    def _replay(self, sym: str) -> dict:
        """One fund, half of the money: every buy and sell since the start date."""
        bars, half = self.bars[sym], CAPITAL / len(FUNDS)
        cash, shares, hold, trades, entry = half, 0.0, None, [], None

        def sell(ts: datetime, price: float, reason: str) -> None:
            nonlocal cash, shares, entry
            px = price * (1 - SLIPPAGE)
            pnl = shares * (px - entry[1])
            trades.append({"symbol": sym, "qty": round(shares, 3), "entry_ts": entry[0].isoformat(), "entry_price": round(entry[1], 2),
                           "exit_ts": ts.isoformat(), "exit_price": round(px, 2), "net_pnl": round(pnl, 2), "exit_reason": reason, "source": "200-day"})
            cash, shares, entry = shares * px, 0.0, None

        for i, b in enumerate(bars):
            if b.ts.date() <= self.start or i < AVERAGE:
                continue
            prev = bars[i - 1].close
            above, on = prev > self._average(bars, i - 1), self._on_at(b.ts)
            if hold is None:
                hold = half / (b.open * (1 + SLIPPAGE))
            if on and above and not shares:
                entry = (b.ts, b.open * (1 + SLIPPAGE))
                cash, shares = 0.0, cash / entry[1]
            elif shares and not (on and above):
                sell(b.ts, b.open, "closed below its 200-day average" if on else "switched off")
            for s in self.switches:
                ts = datetime.fromisoformat(s["ts"])
                if shares and ts.date() == b.ts.date() and ts >= b.ts and sym in s.get("sold", {}):
                    sell(ts, prev * s["sold"][sym], "switched off")
        last = bars[-1].close
        return {"value": cash + shares * last, "hold_value": hold * last if hold else half, "shares": shares, "entry": entry, "trades": trades}

    @staticmethod
    def _average(bars: list[Bar], i: int) -> float:
        return sum(b.close for b in bars[i - AVERAGE + 1:i + 1]) / AVERAGE

    def switch(self, on: bool) -> dict:
        """Off sells at the current price, or at the next open if the market is closed or the price is old.
        On buys at the next open, if the rule says so."""
        with self.lock:
            now = self.clock().astimezone(ET)
            result = {"closed": 0, "net_pnl": 0.0, "still_open": []}
            if on == self.on:
                return result
            before = {s: self._replay(s) for s in self.bars}
            sold = {}
            for sym, r in before.items():
                if on or not r["shares"]:
                    continue
                today = self.bars[sym][-1]
                if is_open(now) and today.ts.date() == now.date() and now - self.fetched_at[sym] < timedelta(minutes=10):
                    sold[sym] = today.close / self.bars[sym][-2].close
                else:
                    result["still_open"].append(f"{sym} (sells at the next open)")
            self.switches.append({"ts": now.isoformat(), "on": on, "sold": sold})
            self.store.kv_set("us_trend", {"start": self.start.isoformat(), "switches": self.switches})
            done = [self._replay(s)["trades"][-1]["net_pnl"] for s in sold]
            return {**result, "closed": len(done), "net_pnl": round(sum(done), 2)}

    def holding(self) -> bool:
        with self.lock:
            return any(self._replay(s)["shares"] for s in self.bars)

    def trades(self) -> list[dict]:
        with self.lock:
            return [t for s in self.bars for t in self._replay(s)["trades"]]

    def summary(self) -> dict:
        with self.lock:
            rows = {s: self._replay(s) for s in FUNDS if s in self.bars}
            funds, positions = [], []
            for sym, r in rows.items():
                bars = self.bars[sym]
                last, avg = bars[-1].close, self._average(bars, len(bars) - 1)
                funds.append({"symbol": sym, "price": round(last, 2), "average": round(avg, 2), "above_pct": round((last / avg - 1) * 100, 2),
                              "holding": bool(r["shares"])})
                if r["shares"]:
                    ts, px = r["entry"]
                    positions.append({"symbol": sym, "qty": round(r["shares"], 3), "source": "200-day", "entry_ts": ts.isoformat(),
                                      "entry_price": round(px, 2), "last_price": round(last, 2), "stop": None, "target": None,
                                      "unrealized_pnl": round(r["shares"] * (last - px), 2), "unrealized_pct": round((last / px - 1) * 100, 2)})
            waiting = CAPITAL / len(FUNDS) * (len(FUNDS) - len(rows))
            value, hold = (sum(r[k] for r in rows.values()) + waiting for k in ("value", "hold_value"))
            return {"on": self.on, "error": self.error, "start": self.start.isoformat(), "initial_capital": CAPITAL,
                    "started": any(b[-1].ts.date() > self.start for b in self.bars.values()),
                    "value": round(value, 2), "return_pct": round((value / CAPITAL - 1) * 100, 2),
                    "hold_value": round(hold, 2), "hold_return_pct": round((hold / CAPITAL - 1) * 100, 2),
                    "funds": funds, "positions": positions, "trades": [t for r in rows.values() for t in r["trades"]]}
