"""Simulated derivatives account. A position is a whole structure (1-4 legs) opened and closed together.

equity = capital + realised net P&L + open P&L - entry charges of open positions; free = equity - margin.
Stops and targets are rupee P&L levels checked against each 1-minute index candle:
- a candle that opens beyond the stop exits at the open (gap), otherwise at the stop level itself
- if stop and target are both reachable inside one candle, the stop is assumed to hit first
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import datetime, time, timedelta

from app.derivatives.structures import SPECS, Leg, Quote, gross_pnl, net_debit
from app.models import Bar


@dataclass
class DerivPosition:
    id: str
    underlying: str
    strategy: str
    lots: int
    qty: int
    legs: list[Leg]
    entry_ts: datetime
    entry_spot: float
    entry_charges: float
    margin: float
    stop_pnl: float | None      # positive rupee loss that triggers the stop
    target_pnl: float | None    # rupee profit that triggers the target
    entry_reason: str
    source: str
    predicted_return_pct: float | None
    spot: float                 # latest mark
    vix: float
    marked_at: datetime
    checked_until: datetime     # candles before this have been processed

    def gross(self, spot: float | None = None, at: datetime | None = None, vix: float | None = None) -> float:
        return gross_pnl(self.legs, self.underlying, self.qty, spot or self.spot, vix or self.vix, at or self.marked_at)

    @property
    def label(self) -> str:
        if len(self.legs) == 1:
            return self.legs[0].label(self.underlying)
        return f"{self.underlying} {SPECS[self.strategy].title}"

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("entry_ts", "marked_at", "checked_until"):
            d[k] = d[k].isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "DerivPosition":
        names = {f.name for f in fields(cls)}
        d = {k: v for k, v in d.items() if k in names}
        d["legs"] = [Leg(**l) for l in d["legs"]]
        for k in ("entry_ts", "marked_at", "checked_until"):
            d[k] = datetime.fromisoformat(d[k])
        return cls(**d)


class DerivativesAccount:
    def __init__(self, capital: float):
        self.initial_capital = capital
        self.realized = 0.0
        self.seq = 0
        self.positions: dict[str, DerivPosition] = {}

    def equity(self) -> float:
        return self.initial_capital + self.realized + sum(p.gross() - p.entry_charges for p in self.positions.values())

    def used_margin(self) -> float:
        return sum(p.margin for p in self.positions.values())

    def free(self) -> float:
        return self.equity() - self.used_margin()

    def open(self, q: Quote, now: datetime, stop_pct: float | None, target_pct: float | None, reason: str,
             source: str, predicted: float | None) -> DerivPosition:
        """stop/target: % of the index price for futures, % of the premium paid or received for options."""
        if q.margin + q.entry_charges > self.free():
            raise ValueError(f"Not enough margin: needs about Rs {q.margin:,.0f}, you have Rs {self.free():,.0f} free")
        base = (q.spot if SPECS[q.strategy].group == "futures" else abs(net_debit(q.legs))) * q.qty
        self.seq += 1
        p = DerivPosition(
            id=str(self.seq), underlying=q.underlying, strategy=q.strategy, lots=q.lots, qty=q.qty, legs=q.legs,
            entry_ts=now, entry_spot=q.spot, entry_charges=q.entry_charges, margin=q.margin,
            stop_pnl=base * stop_pct / 100 if stop_pct else None,
            target_pnl=base * target_pct / 100 if target_pct else None,
            entry_reason=reason, source=source, predicted_return_pct=predicted, spot=q.spot, vix=q.vix, marked_at=now,
            checked_until=now.replace(second=0, microsecond=0) + timedelta(minutes=1))
        self.positions[p.id] = p
        return p

    def close(self, pid: str, spot: float, vix: float, at: datetime, reason: str) -> dict:
        p = self.positions.pop(pid)
        gross, exit_charges, legs = 0.0, 0.0, []
        for l in p.legs:
            px = round(l.fill(l.price(p.underlying, spot, vix, at), -l.side), 2)
            gross += l.side * (px - l.entry_price) * p.qty
            exit_charges += l.charges(px, -l.side, p.qty)
            legs.append({**asdict(l), "label": l.label(p.underlying), "exit_price": px})
        charges = p.entry_charges + exit_charges
        self.realized += gross - charges
        one = legs[0] if len(legs) == 1 else None
        net = lambda k: round(sum(l["side"] * l[k] for l in legs), 2)
        return {
            "symbol": p.label, "underlying": p.underlying, "strategy": p.strategy, "lots": p.lots, "qty": p.qty,
            "direction": SPECS[p.strategy].view, "entry_ts": p.entry_ts.isoformat(), "exit_ts": at.isoformat(),
            "entry_price": one["entry_price"] if one else net("entry_price"),
            "exit_price": one["exit_price"] if one else net("exit_price"),
            "entry_spot": round(p.entry_spot, 2), "exit_spot": round(spot, 2), "margin": round(p.margin, 2),
            "gross_pnl": round(gross, 2), "charges": round(charges, 2), "net_pnl": round(gross - charges, 2),
            "entry_reason": p.entry_reason, "exit_reason": reason, "source": p.source,
            "predicted_return_pct": p.predicted_return_pct, "legs": legs,
        }

    def void(self, pid: str) -> DerivPosition:
        """Cancel an entry as if it never happened (for fills on bad data)."""
        return self.positions.pop(pid)

    def _spot_at_pnl(self, p: DerivPosition, level: float, a: float, b: float, at: datetime, vix: float) -> float:
        """Index level between a and b where the position's P&L crosses `level`."""
        fa = p.gross(a, at, vix) - level
        for _ in range(40):
            m = (a + b) / 2
            fm = p.gross(m, at, vix) - level
            if (fm > 0) == (fa > 0):
                a = m
            else:
                b = m
        return b

    def process_bar(self, pid: str, bar: Bar, vix: float, square_off: time, max_hold: int | None) -> dict | None:
        """Run one completed 1-minute candle. Returns the closed trade, if it closed."""
        p, end = self.positions[pid], bar.ts + timedelta(minutes=1)
        if bar.ts.time() >= square_off:
            return self.close(pid, bar.open, vix, bar.ts, "intraday square-off")
        at_open = p.gross(bar.open, bar.ts, vix)
        for level, reason, hit in ((None if p.stop_pnl is None else -p.stop_pnl, "stop-loss", lambda v, l: v <= l),
                                   (p.target_pnl, "take-profit", lambda v, l: v >= l)):
            if level is None:
                continue
            if hit(at_open, level):
                return self.close(pid, bar.open, vix, bar.ts, reason)
            for extreme in (bar.low, bar.high):
                if hit(p.gross(extreme, bar.ts, vix), level):
                    return self.close(pid, self._spot_at_pnl(p, level, bar.open, extreme, bar.ts, vix), vix, bar.ts, reason)
        p.spot, p.vix, p.marked_at, p.checked_until = bar.close, vix, end, end
        if max_hold and end >= p.entry_ts + timedelta(minutes=max_hold):
            return self.close(pid, bar.close, vix, end, f"time exit ({max_hold} min)")
        return None

    def snapshot(self) -> dict:
        return {"realized": self.realized, "seq": self.seq, "positions": [p.to_dict() for p in self.positions.values()]}

    def restore(self, snap: dict) -> None:
        self.realized, self.seq = snap["realized"], snap["seq"]
        self.positions = {d["id"]: DerivPosition.from_dict(d) for d in snap["positions"]}
