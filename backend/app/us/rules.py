"""The opening-range breakout for US stocks: signal, plan, position size, past record and odds.

The rule and the limits follow github.com/Jakeschincariol/day-trader-skill (MIT licence), rewritten here:
range = first 15 minutes; buy on the first 5-minute candle that CLOSES above the range high; stop at the
middle of the range; target as far above the entry as the stop is below; out before the close. Long only.
Unlike the original, every result here includes trading costs.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import numpy as np

from app.models import Bar
from app.us.calendar import close_time

BAR = timedelta(minutes=5)
RANGE_BARS = 3
SLIPPAGE = 0.0003             # 0.03% on each buy and each sell. Most US brokers charge no commission.
MIN_REWARD_RISK = 1.0
MAX_POSITION_PCT = 50.0


def last_entry(d: date) -> time:
    return time(12, 30) if close_time(d) == time(13, 0) else time(15, 30)


def flat_by(d: date) -> time:
    return time(12, 55) if close_time(d) == time(13, 0) else time(15, 55)


@dataclass(frozen=True)
class Signal:
    range_high: float
    range_low: float
    trigger: Bar | None      # the candle that closed above the range

    @property
    def stop(self) -> float:
        return (self.range_high + self.range_low) / 2


def signal(bars: list[Bar]) -> Signal | None:
    """`bars` = one day's COMPLETED 5-minute candles. None until the first 15 minutes are complete."""
    head = bars[:RANGE_BARS]
    if len(head) < RANGE_BARS or [b.ts.time() for b in head] != [time(9, 30), time(9, 35), time(9, 40)]:
        return None
    hi = max(b.high for b in head)
    cutoff = last_entry(head[0].ts.date())
    trig = next((b for b in bars[RANGE_BARS:] if b.close > hi and (b.ts + BAR).time() <= cutoff), None)
    return Signal(hi, min(b.low for b in head), trig)


def exit_from(bars: list[Bar], entry_ts: datetime, stop: float, target: float) -> tuple[datetime, float, str] | None:
    """First exit after `entry_ts`, before slippage. Only candles that START after the entry count: an older
    candle's high or low may have happened before we bought. Stop and target in one candle = stop."""
    day, flat = entry_ts.date(), flat_by(entry_ts.date())
    for b in bars:
        if b.ts < entry_ts:
            continue
        if b.ts.date() != day or b.ts.time() >= flat:
            return b.ts, b.open, "sold before the close"
        if b.low <= stop:
            return b.ts, min(b.open, stop), "stop loss"
        if b.high >= target:
            return b.ts, max(b.open, target), "target"
    return None


def by_day(bars: list[Bar]) -> dict[date, list[Bar]]:
    out: dict[date, list[Bar]] = {}
    for b in bars:
        out.setdefault(b.ts.date(), []).append(b)
    return out


def record(bars: list[Bar], today: date) -> list[dict]:
    """The rule on every finished day we have: one row per trade, costs included."""
    rows = []
    for day, bs in by_day(bars).items():
        s = signal(bs) if day < today else None
        if not s or not s.trigger:
            continue
        entry = s.trigger.close * (1 + SLIPPAGE)
        target = entry + (entry - s.stop)
        out = exit_from(bs, s.trigger.ts + BAR, s.stop, target)
        if out is None:              # the day's last candles are missing: result unknown
            continue
        px = out[1] * (1 - SLIPPAGE)
        rows.append({"day": day.isoformat(), "symbol": bs[0].symbol, "reason": out[2], "return_pct": (px / entry - 1) * 100,
                     "r": (px - entry) / (entry - s.stop)})
    return rows


def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"trades": 0}
    r = np.array([x["return_pct"] for x in rows])
    return {"trades": n, "win_rate_pct": round(float((r > 0).mean() * 100), 1),
            "avg_return_pct": round(float(r.mean()), 3), "avg_r": round(float(np.mean([x["r"] for x in rows])), 3),
            # rough 95% range of the true average; days are not independent, so the real range is wider
            "avg_return_range_pct": [round(float(r.mean() + s * 1.96 * r.std(ddof=1) / n ** 0.5), 3) for s in (-1, 1)] if n > 1 else None,
            "first_day": min(x["day"] for x in rows), "last_day": max(x["day"] for x in rows)}


def odds(bars: list[Bar], today: date, start: time, entry: float, stop: float, target: float,
         replays: int = 10_000, seed: int = 19) -> dict | None:
    """Rebuild the rest of the day `replays` times from this stock's own past candles at the same time of day."""
    pools: dict[int, list[tuple[float, float, float]]] = {}
    for day, bs in by_day(bars).items():
        if day >= today:
            continue
        for a, b in zip(bs, bs[1:]):
            slot = (b.ts.hour * 60 + b.ts.minute - 570) // 5
            pools.setdefault(slot, []).append((b.high / a.close, b.low / a.close, b.close / a.close))
    end = flat_by(today)
    s0, s1 = -(-(start.hour * 60 + start.minute - 570) // 5), (end.hour * 60 + end.minute - 570) // 5
    if s0 >= s1:
        return None
    rng = np.random.default_rng(seed)
    px, out = np.full(replays, entry), np.zeros(replays)
    live = np.ones(replays, bool)
    stops = targets = 0
    for slot in range(max(s0, 1), s1):
        pool = np.array([x for k in range(slot - 2, slot + 3) for x in pools.get(k, [])])
        if len(pool) < 20:
            return None
        pick = pool[rng.integers(len(pool), size=replays)]
        hit_stop = live & (px * pick[:, 1] <= stop)
        hit_target = live & ~hit_stop & (px * pick[:, 0] >= target)
        out[hit_stop], out[hit_target] = stop, target
        stops, targets = stops + int(hit_stop.sum()), targets + int(hit_target.sum())
        live &= ~(hit_stop | hit_target)
        px = px * pick[:, 2]
    out[live] = px[live]
    net = out * (1 - SLIPPAGE) - entry * (1 + SLIPPAGE)
    return {"replays": replays, "target_pct": round(targets / replays * 100, 1), "stop_pct": round(stops / replays * 100, 1),
            "neither_pct": round(float(live.mean()) * 100, 1), "avg_net_per_share": round(float(net.mean()), 4)}


def size(entry: float, stop: float, target: float, equity: float, cash: float, risk_left: float, max_loss: float) -> dict:
    """Whole shares inside every limit, with the limit that decided. Raises ValueError with the reason if none fit.
    Risk per share includes the slippage on both sides, so the loss shown is what a normal stop-out really costs."""
    if not 0 < stop < entry:
        raise ValueError("The stop must be below the price")
    if target <= entry:
        raise ValueError("The target must be above the price")
    if (target - entry) / (entry - stop) < MIN_REWARD_RISK - 1e-6:
        raise ValueError("The target is closer than the stop: you would risk more than you can make")
    fill = entry * (1 + SLIPPAGE)
    per_share = fill - stop * (1 - SLIPPAGE)
    limits = {"max loss per trade": max_loss / per_share, "today's loss limit": max(risk_left, 0) / per_share,
              "half of the account": equity * MAX_POSITION_PCT / 100 / fill, "cash left": max(cash, 0) / fill}
    why = min(limits, key=limits.get)
    qty = int(limits[why])
    if qty < 1:
        raise ValueError(f"No whole share fits your limits ({why})")
    return {"qty": qty, "decided_by": why, "cost": round(qty * fill, 2), "max_loss": round(qty * per_share, 2),
            "target_profit": round(qty * (target * (1 - SLIPPAGE) - fill), 2)}
