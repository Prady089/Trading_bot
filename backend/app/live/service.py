"""The paper trading account: NIFTY / BANKNIFTY futures and options, shared by Manual and Auto modes.

- Manual: you open any structure (future, call, put, spread, iron condor, naked short) at the latest price.
- Auto:   every 15 minutes, for each index and each switched-on group (futures, option buying, spreads),
          the bot prices the structures that match the forecast direction. It opens the best one only if
          its EXPECTED profit, should the forecast come true, is positive after slippage and all charges.
- Every minute in market hours, positions are checked against 1-minute index candles for stop, target,
  maximum holding time and the 15:15 square-off.
Option premiums follow real NSE prices when a fresh option chain is available, otherwise they are estimates
(see app/derivatives/pricing.py). State is saved to SQLite.
"""
from __future__ import annotations

import logging
import threading
from bisect import bisect_right
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from types import SimpleNamespace

from app import config
from app.config import IST, UNDERLYINGS, Settings
from app.data.feed import DataFeed
from app.data.option_chain import Chain, OptionChainFeed
from app.derivatives.account import DerivativesAccount
from app.derivatives.pricing import next_expiry
from app.derivatives.structures import SPECS, apply_chain, describe, make_quote, payoff_curve, priced_by
from app.engine.metrics import compute_metrics
from app.predict.scanner import Scanner
from app.storage.db import Store

log = logging.getLogger("account")
ACCOUNT = "derivatives-account"
VIX = "INDIAVIX"
AUTO_GROUPS = {"futures": "auto_futures", "options_buy": "auto_options_buy", "spreads": "auto_spreads"}


@dataclass
class BotSettings:
    auto_futures: bool = False
    auto_options_buy: bool = False
    auto_spreads: bool = False
    lots: int = 1                         # per auto trade
    min_predicted_return_pct: float = 0.03   # ignore forecasts smaller than this
    min_expected_profit: float = 0.0      # Rs per trade, after slippage and charges
    max_hold_minutes: int = 60            # auto exits after this (model predicts 1 hour ahead)
    daily_loss_limit_pct: float = 3.0     # auto stops opening trades for the day after this loss
    futures_stop_pct: float = 0.5         # % of the index price
    futures_target_pct: float = 1.0
    option_stop_pct: float = 30.0         # % of the premium paid
    option_target_pct: float = 50.0
    spread_stop_pct: float = 50.0         # % of the net premium paid or received
    spread_target_pct: float = 50.0
    allow_naked_selling: bool = False     # single sold options: loss has no limit
    practice_when_closed: bool = True     # allow manual orders outside market hours (filled at last price)

    @classmethod
    def from_dict(cls, d: dict) -> "BotSettings":
        kw = {}
        for f in fields(cls):
            if f.name not in d:
                continue
            v, default = d[f.name], f.default
            if isinstance(default, bool):
                if not isinstance(v, bool):
                    raise ValueError(f"{f.name} must be true or false")
            elif isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v < 1e9:
                raise ValueError(f"{f.name} must be a number, 0 or more")
            elif isinstance(default, int):
                v = int(v)
            kw[f.name] = v
        if kw.get("lots", 1) < 1:
            raise ValueError("lots must be at least 1")
        return cls(**kw)

    def exits(self, group: str) -> tuple[float, float]:
        if group == "futures":
            return self.futures_stop_pct, self.futures_target_pct
        if group == "options_buy":
            return self.option_stop_pct, self.option_target_pct
        return self.spread_stop_pct, self.spread_target_pct

    @property
    def any_auto(self) -> bool:
        return self.auto_futures or self.auto_options_buy or self.auto_spreads


@dataclass(frozen=True)
class Market:
    spot: float
    vix: float | None
    ts: datetime


class TradingService:
    LOOP_SECONDS = 60

    def __init__(self, feed: DataFeed, store: Store, scanner: Scanner, s: Settings,
                 options: OptionChainFeed | None = None):
        self.feed, self.store, self.scanner, self.s, self.options = feed, store, scanner, s, options
        self.lock = threading.RLock()
        self.clock = lambda: datetime.now(IST)  # injectable for tests
        self.bot = BotSettings.from_dict(store.kv_get("deriv_bot_settings", {k: config.AUTO_ON_FIRST_START for k in AUTO_GROUPS.values()}))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_loop: datetime | None = None
        self.last_error: str | None = None
        self._last_scan_slot: datetime | None = None
        self._day: str | None = None
        self._day_start_equity = 0.0
        self.halted = False
        self._live_check: tuple[str, str, datetime] | None = None   # (day, state, checked_at)
        self._check_lock = threading.Lock()
        self._quotes: dict[str, Market] = {}
        self._quotes_at: datetime | None = None
        self._charts: dict[tuple[str, str], tuple[datetime, list[dict]]] = {}
        self.decisions: list[dict] = []   # what auto mode decided at its last look, and why
        self._load_account()
        if hasattr(scanner, "on_event"):
            scanner.on_event = lambda msg, level="info": self._event(msg, level)

    # ---------- account persistence ----------
    def _create_run(self, capital: float) -> None:
        self.run_id = self.store.create_run("account", ACCOUNT, list(UNDERLYINGS), "1m", None, {}, capital, "running")
        self.account = DerivativesAccount(capital)
        self._save()

    def _load_account(self) -> None:
        run = self.store.latest_run("account")
        if run is None or run["strategy"] != ACCOUNT:
            if run is not None:   # the old stock account: keep its history, stop trading it
                self.store.update_run(run["id"], status="stopped")
            self._create_run(self.s.initial_capital)
            return
        self.run_id = run["id"]
        self.account = DerivativesAccount(run["initial_capital"])
        if run.get("state"):
            self.account.restore(run["state"])

    def _save(self) -> None:
        self.store.update_run(self.run_id, state=self.account.snapshot())

    def _event(self, msg: str, level: str = "info", ts: datetime | None = None) -> None:
        self.store.add_events(self.run_id, [((ts or self.clock()).isoformat(timespec="seconds"), level, msg)])

    def _snapshot_equity(self, ts: datetime | None = None) -> None:
        self.store.add_equity(self.run_id, [((ts or self.clock()).isoformat(timespec="seconds"),
                                             round(self.account.equity(), 2))])

    def reset(self, capital: float) -> None:
        with self.lock:
            self.store.update_run(self.run_id, status="stopped")
            self._create_run(capital)
            self._day = None
            self.halted = False
            self.decisions = []
            self._snapshot_equity()
            self._event(f"Account reset with Rs {capital:,.0f}")

    # ---------- market clock ----------
    def market_open(self, now: datetime) -> bool:
        """Open by the clock AND actually trading today (catches NSE holidays and dead data feeds)."""
        return self._clock_open(now) and self.trading_today(now)

    def _clock_open(self, now: datetime) -> bool:
        return now.weekday() < 5 and self.s.market_open <= now.time() < self.s.market_close

    HOLIDAY_PROBE = "NIFTY"

    def trading_today(self, now: datetime) -> bool:
        """True once today's candles exist, so the bot never trades on yesterday's prices."""
        return now.weekday() < 5 and self._day_state(now) == "live"

    def _day_state(self, now: datetime) -> str:
        """"live", "holiday" (the feed answers, but its newest candle is from an earlier day) or "outage"
        (the feed doesn't answer). "live" is cached for the day; the others are re-checked."""
        day = now.date().isoformat()
        if now < datetime.combine(now.date(), self.s.market_open, IST) + timedelta(minutes=5):
            return "live"   # first candles can take a few minutes to appear
        with self._check_lock:
            c = self._live_check if self._live_check and self._live_check[0] == day else None
            wait = timedelta(minutes=1 if c and c[1] == "outage" else 5)
            if c and (c[1] == "live" or now - c[2] < wait):
                return c[1]
            try:
                bars = self.feed.history_many([self.HOLIDAY_PROBE], "1m", "5d").get(self.HOLIDAY_PROBE, [])
                state = "outage" if not bars else "live" if bars[-1].ts.date() == now.date() else "holiday"
            except Exception:  # noqa: BLE001
                log.exception("holiday check failed")
                state = "outage"
            self._live_check = (day, state, now)
            if state != (c[1] if c else "live"):
                self._event(*{
                    "live": ("Market data is back: trading resumed", "info"),
                    "holiday": ("No trading today (NSE holiday): paused", "warn"),
                    "outage": ("Market data isn't answering: paused, open positions kept, retrying every minute", "warn"),
                }[state])
            return state

    def _void_stale_entries(self, now: datetime) -> None:
        """Cancel today's entries that were filled while the market wasn't really trading."""
        with self.lock:
            stale = [i for i, p in self.account.positions.items() if p.entry_ts.date() == now.date()]
            for pid in stale:
                p = self.account.void(pid)
                self._event(f"VOIDED {p.label}: filled at a stale price on a non-trading day, cancelled at no cost", "warn")
            if stale:
                self._save()
                self._snapshot_equity(now)

    def _scan_slot(self, now: datetime) -> datetime:
        """Start of the current 15-minute candle (aligned to 09:15)."""
        open_dt = datetime.combine(now.date(), self.s.market_open, IST)
        k = max(0, int((now - open_dt).total_seconds() // 900))
        return open_dt + timedelta(minutes=15 * k)

    # ---------- prices ----------
    def market(self, max_age_s: int = 0) -> dict[str, Market]:
        """Latest index levels and India VIX, cached for up to `max_age_s` seconds."""
        now = self.clock()
        if self._quotes_at and self._quotes and (now - self._quotes_at).total_seconds() < max_age_s:
            return self._quotes
        data = self.feed.history_many([*UNDERLYINGS, VIX], "1m", "5d")
        v = data.get(VIX) or []
        vix = v[-1].close if v else next((m.vix for m in self._quotes.values()), None)
        fresh = {u: Market(data[u][-1].close, vix, data[u][-1].ts) for u in UNDERLYINGS if data.get(u)}
        if fresh:
            self._quotes, self._quotes_at = fresh, now
        return fresh

    def _market_for(self, underlying: str, group: str, max_age_s: int = 0) -> Market:
        m = self.market(max_age_s).get(underlying)
        if m is None:
            raise ValueError(f"No price available for {underlying}")
        if m.vix is None and group != "futures":
            raise ValueError("India VIX is unavailable, so option prices can't be estimated right now")
        return m

    CHAIN_MAX_AGE = timedelta(minutes=10)   # in market hours; the index itself is re-read every minute

    def _chain(self, underlying: str, now: datetime) -> Chain | None:
        """NSE option prices, if recent enough to trust: 10 minutes in market hours, else the last session's."""
        c, m = self.options and self.options.get(underlying), self._quotes.get(underlying)
        if c is None:
            return None
        fresh = now - c.ts <= self.CHAIN_MAX_AGE if self._clock_open(now) else m is not None and c.ts.date() == m.ts.date()
        return c if fresh else None

    def _remark(self, p, now: datetime) -> None:
        """Move a position opened on real NSE prices to the latest ones. One opened on estimates stays on them,
        so switching the source never shows up as profit or loss."""
        if priced_by(p.legs) == "nse":
            apply_chain(p.legs, self._chain(p.underlying, now))

    # ---------- loop ----------
    def start(self) -> None:
        if not self.scanner.result:
            self.scanner.refresh_async()
        self._thread = threading.Thread(target=self._loop, name="account-loop", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)
        with self.lock:
            self._save()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(self.clock())
                self.last_error = None
            except Exception as e:  # noqa: BLE001
                log.exception("tick failed")
                self.last_error = str(e)
            self._stop.wait(self.LOOP_SECONDS)

    def tick(self, now: datetime) -> None:
        self.last_loop = now
        in_session = now.weekday() < 5 and self.s.market_open <= now.time() < \
            (datetime.combine(now.date(), self.s.market_close) + timedelta(minutes=5)).time()
        if not in_session:
            return
        if self._clock_open(now) and not self.trading_today(now):
            if self._day_state(now) == "holiday":   # never on an outage: those entries are real
                self._void_stale_entries(now)
            return
        self.monitor(now)
        slot = self._scan_slot(now)
        # Rescan ~1 minute after each 15m candle closes.
        if slot != self._last_scan_slot and now >= slot + timedelta(seconds=60):
            self._last_scan_slot = slot
            self.scanner.refresh()
            self.auto_enter(now)

    # ---------- position monitoring ----------
    def monitor(self, now: datetime) -> None:
        with self.lock:
            acct, held = self.account, {p.underlying for p in self.account.positions.values()}
        if not held:
            self._daily_risk(now)
            return
        data = self.feed.history_many([*sorted(held), VIX], "1m", "5d")
        vix_bars = data.get(VIX) or []
        vix_ts = [b.ts for b in vix_bars]
        with self.lock:
            if self.account is not acct:
                return   # account was reset while prices were downloading
            closed = []
            for pid, p in list(acct.positions.items()):
                for bar in data.get(p.underlying) or []:
                    if bar.ts < p.checked_until or bar.ts + timedelta(minutes=1) > now:
                        continue  # already checked, or candle still forming
                    k = bisect_right(vix_ts, bar.ts)
                    t = acct.process_bar(pid, bar, vix_bars[k - 1].close if k else p.vix, self.s.square_off_at,
                                         self.bot.max_hold_minutes if p.source == "auto" else None)
                    if t:
                        closed.append(t)
                        break
            self._record(closed)
            for p in acct.positions.values():
                self._remark(p, now)
            self._snapshot_equity(now)
            self._daily_risk(now)

    def _record(self, closed: list[dict]) -> None:
        self.store.add_deriv_trades(self.run_id, closed)
        self._save()
        for t in closed:
            self._event(f"CLOSED {t['symbol']} {t['exit_reason']}: {t['net_pnl']:+,.2f}",
                        ts=datetime.fromisoformat(t["exit_ts"]))

    def _daily_risk(self, now: datetime) -> None:
        d = now.date().isoformat()
        eq = self.account.equity()
        if d != self._day:
            self._day, self._day_start_equity, self.halted = d, eq, False
        elif not self.halted and eq <= self._day_start_equity * (1 - self.bot.daily_loss_limit_pct / 100):
            self.halted = True
            self._event(f"Auto trading paused for today: daily loss limit {self.bot.daily_loss_limit_pct}% hit", "warn")

    # ---------- exit all / kill switch ----------
    @property
    def killed(self) -> bool:
        """Kill switch pressed today. Clears itself the next day."""
        return self.store.kv_get("kill_switch_day") == self.clock().date().isoformat()

    def exit_all(self, reason: str = "exit all") -> dict:
        """Close every position at the latest price. Anything without a price stays open and is reported."""
        with self.lock:
            held = list(self.account.positions)
        if not held:
            return {"closed": 0, "net_pnl": 0.0, "still_open": []}
        quotes, now, closed, still_open = self.market(), self.clock(), [], []
        with self.lock:
            for pid, p in list(self.account.positions.items()):
                m = quotes.get(p.underlying)
                if m is None:
                    still_open.append(p.label)
                else:
                    self._remark(p, now)
                    closed.append(self.account.close(pid, m.spot, m.vix or p.vix, now, reason))
            self._record(closed)
            self._snapshot_equity(now)
        return {"closed": len(closed), "net_pnl": round(sum(t["net_pnl"] for t in closed), 2), "still_open": still_open}

    def set_kill_switch(self, on: bool) -> dict:
        """On: Auto off, no new trades today, everything closed. Blocking comes first, so it holds even if closing fails."""
        with self.lock:
            self.store.kv_set("kill_switch_day", self.clock().date().isoformat() if on else None)
            if on:
                self.update_settings({k: False for k in AUTO_GROUPS.values()})
            self._event("KILL SWITCH ON: no new trades today" if on else "Kill switch released", "warn" if on else "info")
        return {"killed": on, **(self.exit_all("kill switch") if on else {"closed": 0, "net_pnl": 0.0, "still_open": []})}

    # ---------- charts ----------
    CHART_RANGES = {"1d": ("5m", "5d"), "5d": ("30m", "5d"), "1mo": ("1d", "1mo")}   # range -> (candle, download)

    def chart(self, underlying: str, span: str) -> list[dict]:
        if underlying not in UNDERLYINGS or span not in self.CHART_RANGES:
            raise ValueError("Unknown index or range")
        now, hit = self.clock(), self._charts.get((underlying, span))
        if hit and now - hit[0] < timedelta(seconds=60):
            return hit[1]
        interval, period = self.CHART_RANGES[span]
        bars = self.feed.history_many([underlying], interval, period).get(underlying) or []
        if span == "1d" and bars:
            bars = [b for b in bars if b.ts.date() == bars[-1].ts.date()]
        out = [{"ts": b.ts.isoformat(), "open": round(b.open, 2), "high": round(b.high, 2), "low": round(b.low, 2),
                "close": round(b.close, 2)} for b in bars]
        if not out:
            if hit:
                return hit[1]   # the last good chart; its candles carry their own times
            raise ValueError("The price feed isn't answering right now")
        self._charts[(underlying, span)] = (now, out)
        return out

    def payoff(self, underlying: str, strategy: str, lots: int) -> dict:
        if underlying not in UNDERLYINGS or strategy not in SPECS:
            raise ValueError("Unknown index or strategy")
        m, now = self._market_for(underlying, SPECS[strategy].group, 30), self.clock()
        q = make_quote(strategy, underlying, lots, m.spot, m.vix or 0, now, self._chain(underlying, now))
        return payoff_curve(q.legs, underlying, q.qty, m.spot, m.vix or 0, now)

    def position_payoff(self, pid: str) -> dict:
        with self.lock:
            p = self.account.positions.get(pid)
            if p is None:
                raise ValueError("That position is no longer open")
            return payoff_curve(p.legs, p.underlying, p.qty, p.spot, p.vix, p.marked_at)

    # ---------- auto mode ----------
    FORECAST_MAX_AGE = timedelta(minutes=40)   # from the START of the 15m candle it was made from

    def auto_enter(self, now: datetime) -> list[str]:
        b, entered = self.bot, []
        if not b.any_auto or self.halted or self.killed or not self.market_open(now) or now.time() >= self.s.no_new_entries_after:
            return []
        decisions: list[dict] = []
        for u in UNDERLYINGS:
            f = self.forecast(u)
            pred = f and f["predicted_return_pct"]
            for group, switch in AUTO_GROUPS.items():
                if not getattr(b, switch):
                    continue
                d = {"ts": now.isoformat(timespec="seconds"), "underlying": u, "group": group, "predicted_return_pct": pred,
                     "strategy": None, "expected_profit": None, "entered": False}
                decisions.append(d)
                try:
                    label = self._auto_one(u, group, f, now, d)
                    if label:
                        entered.append(label)
                except ValueError as e:
                    d["reason"] = str(e)
        self.decisions = decisions
        return entered

    def _auto_one(self, u: str, group: str, f: dict | None, now: datetime, d: dict) -> str | None:
        """Open the best structure of one group on one index, or explain in `d` why not."""
        b = self.bot
        if not f or now - datetime.fromisoformat(f["as_of"]) > self.FORECAST_MAX_AGE:
            raise ValueError("No fresh forecast yet")
        pred = f["predicted_return_pct"]
        if pred == 0 or abs(pred) < b.min_predicted_return_pct:
            raise ValueError(f"Forecast {pred:+.3f}% is smaller than your {b.min_predicted_return_pct}% minimum")
        m = self._market_for(u, group, 30)
        if now - m.ts > timedelta(minutes=15):
            raise ValueError("Index price is more than 15 minutes old")
        view = 1 if pred > 0 else -1
        with self.lock:
            if self.killed or not getattr(self.bot, AUTO_GROUPS[group]):
                raise ValueError("Switched off")
            if any(p.underlying == u and p.source == "auto" and SPECS[p.strategy].group == group
                   for p in self.account.positions.values()):
                raise ValueError("Already holding an auto trade here")
            horizon, chain = min(60, b.max_hold_minutes or 60), self._chain(u, now)
            quotes = [make_quote(s.name, u, b.lots, m.spot, m.vix or 0, now, chain)
                      for s in SPECS.values() if s.group == group and s.view == view]
            best = max(quotes, key=lambda q: q.expected_net(pred, now, horizon))
            exp = best.expected_net(pred, now, horizon)
            d["strategy"], d["expected_profit"] = best.strategy, round(exp, 2)
            if exp <= b.min_expected_profit:
                raise ValueError(f"Expected Rs {exp:+,.0f} after costs even if the forecast is right")
            reason = f"AI forecast {pred:+.3f}% in 1h, expected Rs {exp:+,.0f} after costs"
            p = self.account.open(best, now, *b.exits(group), reason, "auto", pred)
            d["entered"], d["reason"] = True, "Opened"
            self._save()
            self._snapshot_equity(now)
            self._event(f"AUTO {SPECS[p.strategy].title}: {p.label} {p.lots} lot(s) - {reason}")
            return p.label

    # ---------- manual mode ----------
    def manual_order(self, underlying: str, strategy: str, lots: int, stop_pct: float | None,
                     target_pct: float | None) -> dict:
        underlying = underlying.upper()
        if underlying not in UNDERLYINGS:
            raise ValueError(f"Only {' and '.join(UNDERLYINGS)} derivatives can be traded")
        if strategy not in SPECS:
            raise ValueError(f"Unknown strategy {strategy}")
        if not 1 <= lots <= 1000:
            raise ValueError("Lots must be at least 1")
        if SPECS[strategy].group == "options_sell" and not self.bot.allow_naked_selling:
            raise ValueError("Selling single options is off. Turn it on in Settings if you accept unlimited risk.")
        now = self.clock()
        is_open = self.market_open(now)
        if not is_open and not self.bot.practice_when_closed:
            raise ValueError("Market is closed. Enable practice mode in Settings to trade anyway.")
        if is_open and now.time() >= self.s.square_off_at:
            raise ValueError("No new trades after 15:15: intraday positions are being squared off")
        m = self._market_for(underlying, SPECS[strategy].group)
        f = self.forecast(underlying)
        with self.lock:
            if self.killed:
                raise ValueError("Kill switch is on: no new trades today")
            if any(p.underlying == underlying and p.strategy == strategy for p in self.account.positions.values()):
                raise ValueError(f"You already hold this {underlying} position. Close it first.")
            q = make_quote(strategy, underlying, lots, m.spot, m.vix or 0, now, self._chain(underlying, now))
            p = self.account.open(q, now, stop_pct, target_pct, f"manual {SPECS[strategy].title}", "manual",
                                  f["predicted_return_pct"] if f else None)
            self._save()
            self._snapshot_equity(now)
            note = "" if is_open else " (practice: market closed, last traded price)"
            self._event(f"MANUAL {SPECS[strategy].title}: {p.label} {lots} lot(s), index at {m.spot:,.2f}{note}")
            return {"position": self._position(p), "price_as_of": m.ts.isoformat(), "market_open": is_open}

    def close(self, pid: str, reason: str = "manual close") -> dict:
        with self.lock:
            p = self.account.positions.get(pid)
            if p is None:
                raise ValueError("That position is no longer open")
        m = self._market_for(p.underlying, SPECS[p.strategy].group)
        now = self.clock()
        with self.lock:
            if self.account.positions.get(pid) is not p:
                raise ValueError("That position was just closed")
            self._remark(p, now)
            t = self.account.close(pid, m.spot, m.vix or p.vix, now, reason)
            self._record([t])
            self._snapshot_equity(now)
        return with_return(t)

    # ---------- quotes for the app ----------
    def forecast(self, underlying: str) -> dict | None:
        return ((self.scanner.result or {}).get("index") or {}).get(underlying)

    def board(self, lots: int = 1) -> list[dict]:
        """Each index with its forecast and every structure priced as if opened now."""
        now, quotes, out = self.clock(), self.market(30), []
        for u, cfg in UNDERLYINGS.items():
            f, m = self.forecast(u) or {}, quotes.get(u)
            pred, chain = f.get("predicted_return_pct"), self._chain(u, now)
            row = {"underlying": u, "name": cfg["name"], "lot_size": cfg["lot_size"], "expiry": next_expiry(u, now).isoformat(),
                   "spot": m and round(m.spot, 2), "vix": m and m.vix, "as_of": m and m.ts.isoformat(),
                   "forecast_as_of": f.get("as_of"), "change_today_pct": f.get("change_today_pct"),
                   "predicted_return_pct": pred, "by_model": f.get("by_model", {}), "signals": f.get("signals", []),
                   "option_prices_at": chain and chain.ts.isoformat(),   # None = estimated from India VIX
                   "structures": []}
            if m:
                row["structures"] = [describe(make_quote(s.name, u, lots, m.spot, m.vix or 0, now, chain), now, pred)
                                     for s in SPECS.values() if m.vix or s.group == "futures"]
            out.append(row)
        return out

    # ---------- settings ----------
    def update_settings(self, patch: dict) -> BotSettings:
        with self.lock:
            was = self.bot
            self.bot = BotSettings.from_dict({**asdict(was), **patch})
            self.store.kv_set("deriv_bot_settings", asdict(self.bot))
            for group, switch in AUTO_GROUPS.items():
                if getattr(was, switch) != getattr(self.bot, switch):
                    self._event(f"Auto {group.replace('_', ' ')} {'ON' if getattr(self.bot, switch) else 'OFF'}")
        return self.bot

    # ---------- reporting ----------
    def trades(self, source: str | None = None) -> list[dict]:
        rows = [with_return(r) for r in self.store.trades(self.run_id)]
        return [r for r in rows if not source or r.get("source") == source]

    def _position(self, p) -> dict:
        gross, spec = p.gross(), SPECS[p.strategy]
        return {
            "id": p.id, "label": p.label, "underlying": p.underlying, "strategy": p.strategy, "title": spec.title,
            "priced_by": priced_by(p.legs), "group": spec.group, "view": spec.view, "lots": p.lots, "qty": p.qty, "source": p.source,
            "legs": [{**asdict(l), "label": l.label(p.underlying),
                      "last_price": round(l.price(p.underlying, p.spot, p.vix, p.marked_at), 2)} for l in p.legs],
            "entry_ts": p.entry_ts.isoformat(), "entry_spot": round(p.entry_spot, 2), "spot": round(p.spot, 2),
            "marked_at": p.marked_at.isoformat(), "margin": round(p.margin, 2), "entry_charges": p.entry_charges,
            "stop_pnl": p.stop_pnl and round(-p.stop_pnl, 2), "target_pnl": p.target_pnl and round(p.target_pnl, 2),
            "unrealized_pnl": round(gross, 2), "unrealized_pct": round(gross / p.margin * 100, 2) if p.margin else 0,
            "entry_reason": p.entry_reason, "predicted_return_pct": p.predicted_return_pct,
        }

    def portfolio(self) -> dict:
        now = self.clock()
        with self.lock:
            a = self.account
            positions = [self._position(p) for p in a.positions.values()]
            equity, free, margin, initial = a.equity(), a.free(), a.used_margin(), a.initial_capital
        trades = self.store.trades(self.run_id)
        today = now.date().isoformat()
        today_tr = [t for t in trades if t["exit_ts"].startswith(today)]
        tr_objs = [SimpleNamespace(**t) for t in trades]
        eq = [(r["ts"], r["equity"]) for r in self.store.equity(self.run_id)]
        if not eq or eq[-1][1] != round(equity, 2):
            eq.append((now.isoformat(timespec="seconds"), round(equity, 2)))
        by_source = {src: _stats([t for t in trades if t["source"] == src]) for src in ("auto", "manual")}
        by_group = {g: _stats([t for t in trades if t["strategy"] in SPECS and SPECS[t["strategy"]].group == g])
                    for g in ("futures", "options_buy", "spreads", "options_sell")}
        return {
            "initial_capital": initial,
            "free_margin": round(free, 2),
            "equity": round(equity, 2),
            "used_margin": round(margin, 2),
            "unrealized_pnl": round(sum(p["unrealized_pnl"] for p in positions), 2),
            "realized_pnl": round(sum(t["net_pnl"] for t in trades), 2),
            "today_realized_pnl": round(sum(t["net_pnl"] for t in today_tr), 2),
            "today_trades": len(today_tr),
            "total_return_pct": round((equity - initial) / initial * 100, 2),
            "positions": sorted(positions, key=lambda p: p["entry_ts"], reverse=True),
            "by_source": by_source,
            "by_group": by_group,
            "metrics": compute_metrics(tr_objs, eq, initial),
        }

    def trade_accuracy(self) -> dict:
        """Did the stock move the way the model forecast, trade by trade?"""
        out = {}
        rows = [with_return(r) for r in self.store.trades(self.run_id)]
        for src in ("all", "auto", "manual"):
            ts = [r for r in rows if r["model_correct"] is not None and (src == "all" or r["source"] == src)]
            right = [r for r in ts if r["model_correct"]]
            out[src] = {"scored_trades": len(ts), "model_right": len(right),
                        "model_accuracy_pct": round(len(right) / len(ts) * 100, 1) if ts else None,
                        "avg_predicted_pct": round(sum(r["predicted_return_pct"] for r in ts) / len(ts), 3) if ts else None,
                        "avg_actual_move_pct": round(sum(r["price_move_pct"] for r in ts) / len(ts), 3) if ts else None}
        return out

    def status(self) -> dict:
        now = self.clock()
        return {
            "server_time_ist": now.isoformat(timespec="seconds"),
            "market_open": self.market_open(now),
            "auto_enabled": self.bot.any_auto,
            "auto_decisions": self.decisions,
            "halted": self.halted,
            "killed": self.killed,
            "last_loop": self.last_loop.isoformat(timespec="seconds") if self.last_loop else None,
            "last_error": self.last_error,
            "option_feed_error": self.options.error if self.options else "off",
        }


def _stats(ts: list[dict]) -> dict:
    wins = sum(1 for t in ts if t["net_pnl"] > 0)
    return {"trades": len(ts), "net_pnl": round(sum(t["net_pnl"] for t in ts), 2),
            "charges": round(sum(t["charges"] for t in ts), 2),
            "win_rate_pct": round(wins / len(ts) * 100, 1) if ts else None}


def with_return(t: dict) -> dict:
    """Adds the return on margin, and whether the INDEX moved the way the model forecast during the trade."""
    margin, a, b = t.get("margin"), t.get("entry_spot"), t.get("exit_spot")
    move = (b / a - 1) * 100 if a and b else 0.0
    pred = t.get("predicted_return_pct")
    correct = None if not pred or move == 0 else (pred > 0) == (move > 0)
    return {**t, "return_pct": round(t["net_pnl"] / margin * 100, 2) if margin else 0.0,
            "price_move_pct": round(move, 3), "model_correct": correct}
