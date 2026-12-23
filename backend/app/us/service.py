"""US practice account: 5-minute prices, breakout signals, simulated buying and selling in dollars.
Separate from the NIFTY account; the app's kill switch blocks both. Nothing here can reach a real broker."""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta

from app import config
from app.models import Bar, Position, Trade
from app.storage.db import Store
from app.us import rules
from app.us.calendar import ET, close_time, is_open, is_trading_day, next_open
from app.us.trend import TrendBot, yahoo_daily

log = logging.getLogger("us")

STOCKS = {"SPY": "S&P 500 fund", "QQQ": "Nasdaq 100 fund", "AAPL": "Apple", "MSFT": "Microsoft", "NVDA": "Nvidia",
          "AMZN": "Amazon", "GOOGL": "Alphabet (Google)", "META": "Meta", "TSLA": "Tesla", "AVGO": "Broadcom",
          "AMD": "Advanced Micro Devices", "NFLX": "Netflix"}
CAPITAL = 10_000.0
DEFAULTS = {"auto": False, "max_loss": 50.0, "max_daily_loss": 150.0, "max_trades": 3}
STALE = timedelta(minutes=10)         # never trade on prices older than this
WARN_AFTER = timedelta(minutes=3)
FRESH_TRIGGER = timedelta(minutes=10)  # Auto skips a breakout it noticed later than this


def yahoo_bars(symbols: list[str], period: str) -> dict[str, list[Bar]]:
    """5-minute candles in New York time. The last one may still be forming."""
    import yfinance as yf

    df = yf.download(symbols, period=period, interval="5m", group_by="ticker", auto_adjust=True, threads=True, progress=False)
    out: dict[str, list[Bar]] = {}
    for sym in symbols:
        if df is None or df.empty or sym not in df.columns.get_level_values(0):
            continue
        sub = df[sym].dropna(subset=["Open", "High", "Low", "Close"])
        if sub.empty:
            continue
        idx = sub.index.tz_convert(ET)
        out[sym] = [Bar(sym, ts.to_pydatetime(), float(o), float(h), float(l), float(c), float(v or 0))
                    for ts, o, h, l, c, v in zip(idx, sub["Open"], sub["High"], sub["Low"], sub["Close"], sub["Volume"])
                    if ts.minute % 5 == 0 and ts.second == 0 and rules.time(9, 30) <= ts.time() < rules.time(16, 0)]
    return out


class USService:
    LOOP_SECONDS = 15
    REFRESH = timedelta(seconds=45)
    IDLE_REFRESH = timedelta(minutes=30)

    def __init__(self, store: Store, fetch=yahoo_bars, fetch_daily=yahoo_daily):
        self.store, self.fetch = store, fetch
        self.clock = lambda: datetime.now(ET)
        self.lock = threading.RLock()
        self._fetching = threading.Lock()
        self.bars: dict[str, list[Bar]] = {}
        self.fetched_at: dict[str, datetime] = {}   # per symbol: when its prices last arrived
        self.tried_at: datetime | None = None
        self.full_day: date | None = None           # day the 60-day history was last loaded
        self.record_: tuple[date, dict] | None = None
        self.error: str | None = None
        self._stop = threading.Event()
        self.trend = TrendBot(store, lambda: self.clock(), fetch_daily)
        run = store.latest_run("us_paper")
        self.run_id = run["id"] if run else self._new_run(CAPITAL)
        self.capital = run["initial_capital"] if run else CAPITAL
        saved = (run or {}).get("state") or {}
        self.positions = {k: Position.from_dict(p) for k, p in saved.get("positions", {}).items()}
        self.settings = {**DEFAULTS, **store.kv_get("us_settings", {"auto": True, "max_trades": 10} if config.AUTO_ON_FIRST_START else {})}

    def _new_run(self, capital: float) -> int:
        return self.store.create_run("us_paper", "orb", list(STOCKS), "5m", None, {}, capital, "running")

    # ---------- loop ----------
    def start(self) -> None:
        threading.Thread(target=self._loop, name="us", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                now = self.clock()
                busy = self.full_day is None or is_open(now) or self._unfinished(now)
                if self.tried_at is None or now - self.tried_at >= (self.REFRESH if busy else self.IDLE_REFRESH):
                    self.refresh()
            except Exception as e:  # noqa: BLE001
                log.exception("US refresh failed")
                self.error = f"US prices unavailable: {e}"
            self.trend.refresh_if_due()
            self._stop.wait(self.LOOP_SECONDS)

    def _unfinished(self, now: datetime) -> bool:
        """The last candles of the day arrive just after the close."""
        n = now.astimezone(ET)
        return is_trading_day(n.date()) and is_open(n - timedelta(minutes=10))

    def refresh(self) -> None:
        with self._fetching:
            now = self.clock()
            self.tried_at = now
            full = self.full_day != now.date()
            period = "60d" if full else "1d"
            got = self.fetch(list(STOCKS), period)
            missing = [s for s in STOCKS if s not in got]
            if missing:                       # Yahoo now and then skips a stock: ask once more
                got |= self.fetch(missing, period)
            with self.lock:
                for sym, new in got.items():
                    first = new[0].ts
                    self.bars[sym] = [b for b in self.bars.get(sym, []) if b.ts < first] + new
                    self.fetched_at[sym] = now
                missing = [s for s in STOCKS if s not in got]
                old = [s for s in missing if s not in self.fetched_at or now - self.fetched_at[s] > WARN_AFTER]
                self.error = f"No new US prices for {', '.join(old)}" if old else None
                if full and not missing:
                    self.full_day = now.date()
                if self.record_ is None or self.record_[0] != now.date() or (full and not missing):
                    self.record_ = (now.date(), self._make_record(now.date()))
                self._check_exits(now)
                self._auto(now)

    def _make_record(self, today: date) -> dict:
        rows = [r for bs in self.bars.values() for r in rules.record(bs, today)]
        return {**rules.summarise(rows), "slippage_pct": rules.SLIPPAGE * 100,
                "by_symbol": {s: rules.summarise([r for r in rows if r["symbol"] == s]) for s in STOCKS}}

    # ---------- prices ----------
    def _today(self, sym: str, now: datetime, completed: bool = False) -> list[Bar]:
        return [b for b in self.bars.get(sym, []) if b.ts.date() == now.date() and (not completed or b.ts + rules.BAR <= now)]

    def _live(self, sym: str, now: datetime) -> Bar:
        """The newest candle, or ValueError if it is too old to trade on."""
        if not is_open(now):
            raise ValueError("The US market is closed")
        today = self._today(sym, now)
        if not today or now - self.fetched_at[sym] > STALE or now - today[-1].ts > STALE + rules.BAR:
            raise ValueError(f"No fresh price for {sym}, so nothing was traded")
        return today[-1]

    # ---------- account ----------
    def _trades(self) -> list[dict]:
        return self.store.trades(self.run_id)

    def _save(self) -> None:
        self.store.update_run(self.run_id, state={"positions": {k: p.to_dict() for k, p in self.positions.items()}})

    def _money(self, now: datetime, trades: list[dict]) -> dict:
        realized = sum(t["net_pnl"] for t in trades)
        cost = sum(p.qty * p.avg_price for p in self.positions.values())
        value = sum(p.qty * (self.bars[s][-1].close if self.bars.get(s) else p.avg_price) for s, p in self.positions.items())
        today = now.date().isoformat()
        closed = [t for t in trades if t["entry_ts"][:10] == today]
        lost = -min(0.0, sum(t["net_pnl"] for t in trades if t["exit_ts"][:10] == today))
        at_risk = sum(p.qty * (p.avg_price - p.stop_price * (1 - rules.SLIPPAGE)) for p in self.positions.values())
        return {"cash": self.capital + realized - cost, "equity": self.capital + realized - cost + value, "realized": realized,
                "unrealized": value - cost, "trades_today": len(closed) + len(self.positions),
                "risk_left": self.settings["max_daily_loss"] - lost - at_risk}

    def _plan(self, sym: str, now: datetime, price: float, stop: float | None, target: float | None) -> dict:
        """Price, stop, target and size. `blocked` says why it cannot be bought; the plan is still shown."""
        sig = rules.signal(self._today(sym, now, completed=True))
        if stop is None:
            stop = sig.stop if sig and sig.trigger and sig.stop < price * 0.999 else price * 0.99
        stop = round(stop, 2)
        target = round(2 * price - stop + 0.005, 2) if target is None else round(target, 2)
        m = self._money(now, self._trades())
        plan = {"symbol": sym, "price": round(price, 4), "stop": stop, "target": target, "qty": 0, "blocked": None}
        try:
            plan |= rules.size(price, stop, target, m["equity"], m["cash"], m["risk_left"], self.settings["max_loss"])
            if self.killed():
                raise ValueError("Kill switch is on: no new trades today")
            if sym in self.positions:
                raise ValueError(f"You already hold {sym}. Sell it first.")
            if m["trades_today"] >= self.settings["max_trades"]:
                raise ValueError(f"You have used today's {self.settings['max_trades']} trades")
            if not is_open(now):
                raise ValueError("The US market is closed")
            if now.time() < rules.time(9, 45):
                raise ValueError("Trading starts at 9:45, after the first 15 minutes")
            if now.time() >= rules.last_entry(now.date()):
                raise ValueError("Too late in the day for a new trade")
        except ValueError as e:
            plan["blocked"] = str(e)
        return plan

    def plan(self, sym: str, stop: float | None = None, target: float | None = None) -> dict:
        now = self.clock().astimezone(ET)
        with self.lock:
            bars = self.bars.get(sym)
            if sym not in STOCKS or not bars:
                raise ValueError(f"No price for {sym} yet")
            bars, plan = list(bars), self._plan(sym, now, bars[-1].close, stop, target)
        start = now.time() if is_open(now) and now.time() > rules.time(9, 45) else rules.time(9, 45)
        ok = 0 < plan["stop"] < plan["price"] < plan["target"]
        plan["odds"] = rules.odds(bars, now.date(), start, plan["price"], plan["stop"], plan["target"]) if ok else None
        return plan

    def buy(self, sym: str, stop: float | None = None, target: float | None = None, source: str = "manual",
            reason: str = "bought by you") -> dict:
        with self.lock:
            now = self.clock().astimezone(ET)
            if sym not in STOCKS:
                raise ValueError(f"Unknown stock {sym}")
            bar = self._live(sym, now)
            p = self._plan(sym, now, bar.close, stop, target)
            if p["blocked"]:
                raise ValueError(p["blocked"])
            self.positions[sym] = Position(sym, p["qty"], bar.close * (1 + rules.SLIPPAGE), now, p["stop"], p["target"],
                                           0.0, reason, source)
            self._save()
            self._event(f"{source.upper()} bought {p['qty']} {sym} at ${bar.close:,.2f}, stop ${p['stop']:,.2f}, target ${p['target']:,.2f}")
            return p

    def _close(self, sym: str, ts: datetime, price: float, reason: str) -> dict:
        p, px = self.positions.pop(sym), price * (1 - rules.SLIPPAGE)
        pnl = (px - p.avg_price) * p.qty
        t = Trade(sym, 1, p.qty, p.entry_ts, p.avg_price, ts, px, pnl, 0.0, pnl, p.entry_reason, reason, p.source)
        self.store.add_trades(self.run_id, [t])
        self._save()
        self._event(f"Sold {p.qty} {sym} at ${price:,.2f} ({reason}): ${pnl:+,.2f}")
        return {"symbol": sym, "net_pnl": round(pnl, 2), "reason": reason}

    def sell(self, sym: str, reason: str = "sold by you") -> dict:
        with self.lock:
            if sym not in self.positions:
                raise ValueError(f"You do not hold {sym}")
            now = self.clock().astimezone(ET)
            return self._close(sym, now, self._live(sym, now).close, reason)

    def exit_all(self, reason: str = "exit all") -> dict:
        """Sells everything in both US accounts. The 200-day bot is switched off, or it would buy again tomorrow."""
        done, still_open = [], []
        with self.lock:
            for sym in list(self.positions):
                try:
                    done.append(self.sell(sym, reason))
                except ValueError as e:
                    log.warning("could not sell %s: %s", sym, e)
                    still_open.append(sym)
        t = self.trend.switch(False) if self.trend.on and (self.killed() or self.trend.holding()) else {"closed": 0, "net_pnl": 0, "still_open": []}
        return {"closed": len(done) + t["closed"], "net_pnl": round(sum(d["net_pnl"] for d in done) + t["net_pnl"], 2),
                "still_open": still_open + t["still_open"]}

    def switch_trend(self, on: bool) -> dict:
        if on and self.killed():
            raise ValueError("Kill switch is on: no new trades today")
        r = self.trend.switch(on)
        self._event(f"200-day bot switched {'on' if on else 'off'}")
        return r

    def _check_exits(self, now: datetime) -> None:
        now = now.astimezone(ET)
        for sym, p in list(self.positions.items()):
            out = rules.exit_from(self.bars.get(sym, []), p.entry_ts, p.stop_price, p.target_price)
            if out:
                self._close(sym, *out)
                continue
            try:                      # the candle we bought in: only its latest price is surely after the entry
                price = self._live(sym, now).close
            except ValueError:
                continue
            if price <= p.stop_price or price >= p.target_price:
                self._close(sym, now, price, "stop loss" if price <= p.stop_price else "target")

    def _auto(self, now: datetime) -> None:
        now = now.astimezone(ET)
        if not self.settings["auto"] or self.killed() or not is_open(now):
            return
        done = {t["symbol"] for t in self._trades() if t["entry_ts"][:10] == now.date().isoformat()} | set(self.positions)
        fresh = []
        for sym in STOCKS:
            s = rules.signal(self._today(sym, now, completed=True))
            if sym not in done and s and s.trigger and now - (s.trigger.ts + rules.BAR) <= FRESH_TRIGGER:
                fresh.append((s.trigger.ts, sym))
        for _, sym in sorted(fresh, key=lambda x: x[0]):
            try:
                self.buy(sym, source="auto", reason="broke above the first 15 minutes")
            except ValueError as e:
                log.info("auto skipped %s: %s", sym, e)

    def _event(self, msg: str, level: str = "info") -> None:
        self.store.add_events(self.run_id, [(self.clock().isoformat(timespec="seconds"), level, msg)])

    # ---------- kill switch ----------
    def killed(self) -> bool:
        return (self.store.kv_get("us_blocked_until") or "") >= self.clock().astimezone(ET).date().isoformat()

    def block(self, on: bool) -> None:
        """No new trades until the end of this US session, or of the next one if the market is closed.
        It has its own date because the US session runs past midnight in India."""
        now = self.clock().astimezone(ET)
        day = now.date() if is_open(now) else next_open(now).date()
        with self.lock:
            self.store.kv_set("us_blocked_until", day.isoformat() if on else None)
            if on:
                self.update({"auto": False})
            self._event("KILL SWITCH ON" if on else "Kill switch released", "warn" if on else "info")

    # ---------- settings ----------
    LIMITS = {"max_loss": (1, 100_000), "max_daily_loss": (1, 1_000_000), "max_trades": (1, 20)}

    def update(self, patch: dict) -> dict:
        new = dict(self.settings)
        for k, v in patch.items():
            if k == "auto" and isinstance(v, bool):
                new[k] = v
            elif k in self.LIMITS and isinstance(v, (int, float)) and not isinstance(v, bool) and self.LIMITS[k][0] <= v <= self.LIMITS[k][1]:
                new[k] = int(v) if k == "max_trades" else float(v)
            else:
                raise ValueError(f"Bad value for {k}")
        if new["auto"] and not self.settings["auto"] and self.killed():
            raise ValueError("Kill switch is on: no new trades today")
        with self.lock:
            self.settings = new
            self.store.kv_set("us_settings", new)
        return new

    def reset(self, capital: float) -> None:
        with self.lock:
            self.run_id, self.capital, self.positions = self._new_run(capital), capital, {}
            self._save()

    # ---------- views ----------
    def board(self) -> dict:
        now = self.clock().astimezone(ET)
        with self.lock:
            trades = self._trades()
            m = self._money(now, trades)
            record = self.record_[1] if self.record_ else {"trades": 0}
            return {
                "market": {"open": is_open(now), "now": now.isoformat(timespec="seconds"), "next_open": next_open(now).isoformat(),
                           "closes": close_time(now.date()).strftime("%H:%M")},
                "error": self.error, "killed": self.killed(), "settings": self.settings,
                "account": {"initial_capital": self.capital, "total_return_pct": round((m["equity"] / self.capital - 1) * 100, 2),
                            **{k: round(v, 2) for k, v in m.items()}},
                "positions": [self._position(s, p) for s, p in self.positions.items()],
                "trades": list(reversed(trades))[:20],
                "stocks": [self._row(s, now) for s in STOCKS if self.bars.get(s)],
                "trend": self.trend.summary(),
                "record": {k: v for k, v in record.items() if k != "by_symbol"},
            }

    def _position(self, sym: str, p: Position) -> dict:
        last = self.bars[sym][-1].close if self.bars.get(sym) else p.avg_price
        return {"symbol": sym, "qty": p.qty, "source": p.source, "entry_ts": p.entry_ts.isoformat(), "entry_price": round(p.avg_price, 2),
                "last_price": round(last, 2), "stop": p.stop_price, "target": p.target_price,
                "unrealized_pnl": round((last - p.avg_price) * p.qty, 2), "unrealized_pct": round((last / p.avg_price - 1) * 100, 2)}

    def _row(self, sym: str, now: datetime) -> dict:
        bars = self.bars[sym]
        day = bars[-1].ts.date()
        prev = next((b for b in reversed(bars) if b.ts.date() < day), None)
        sig = rules.signal(self._today(sym, now, completed=True))
        if not is_open(now):
            state = "closed"
        elif sig is None:
            state = "forming" if now.time() < rules.time(9, 50) else "no data"
        elif sig.trigger:
            state = "triggered"
        else:
            state = "waiting" if now.time() < rules.last_entry(now.date()) else "expired"
        last = bars[-1]
        rec = (self.record_[1]["by_symbol"].get(sym) if self.record_ else None) or {"trades": 0}
        return {"symbol": sym, "name": STOCKS[sym], "price": round(last.close, 2), "as_of": min(last.ts + rules.BAR, max(self.fetched_at[sym].astimezone(ET), last.ts)).isoformat(),
                "change_pct": round((last.close / prev.close - 1) * 100, 2) if prev else None, "state": state,
                "range_high": round(sig.range_high, 2) if sig else None, "range_low": round(sig.range_low, 2) if sig else None,
                "triggered_at": (sig.trigger.ts + rules.BAR).isoformat() if sig and sig.trigger else None, "record": rec}

    def chart(self, sym: str, span: str) -> list[dict]:
        with self.lock:
            bars = list(self.bars.get(sym) or [])
        if not bars or span not in ("1d", "5d", "1mo"):
            raise ValueError(f"No chart for {sym}")
        days = list(rules.by_day(bars).values())[-{"1d": 1, "5d": 5, "1mo": 22}[span]:]
        step = {"1d": 1, "5d": 6, "1mo": 100}[span]
        groups = [d[i:i + step] for d in days for i in range(0, len(d), step)]
        return [{"ts": g[0].ts.isoformat(), "open": round(g[0].open, 2), "high": round(max(b.high for b in g), 2),
                 "low": round(min(b.low for b in g), 2), "close": round(g[-1].close, 2)} for g in groups]
