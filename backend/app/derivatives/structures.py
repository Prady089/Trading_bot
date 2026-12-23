"""Tradable structures on NIFTY / BANKNIFTY: futures, single options and spreads, all as a list of legs."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from app.broker.costs import IndianFuturesCosts, IndianOptionsCosts
from app.config import (EXPOSURE_MARGIN_PCT, FUTURES_MARGIN_PCT, FUTURES_SLIPPAGE_BPS, OPTION_SLIPPAGE_PCT,
                        UNDERLYINGS)
from app.derivatives.pricing import implied_vol, next_expiry, option_price, years_to
from app.models import Side

if TYPE_CHECKING:
    from app.data.option_chain import Chain

FUT_COSTS, OPT_COSTS = IndianFuturesCosts(), IndianOptionsCosts()


@dataclass(frozen=True)
class StructureSpec:
    name: str
    title: str
    group: str                            # "futures" | "options_buy" | "spreads" | "options_sell"
    view: int                             # +1 profits when the index rises, -1 when it falls, 0 when it stays put
    legs: tuple[tuple[str, int, int], ...]  # (FUT|CE|PE, +1 buy / -1 sell, strike offset in spread widths from ATM)
    how: str


SPECS: dict[str, StructureSpec] = {s.name: s for s in (
    StructureSpec("long_future", "Buy future", "futures", 1, (("FUT", 1, 0),), "Gains or loses with every index point."),
    StructureSpec("short_future", "Sell future", "futures", -1, (("FUT", -1, 0),), "Gains when the index falls."),
    StructureSpec("long_call", "Buy call", "options_buy", 1, (("CE", 1, 0),), "Pay a premium; gains if the index rises enough."),
    StructureSpec("long_put", "Buy put", "options_buy", -1, (("PE", 1, 0),), "Pay a premium; gains if the index falls enough."),
    StructureSpec("bull_call_spread", "Bull call spread", "spreads", 1, (("CE", 1, 0), ("CE", -1, 1)),
                  "Cheaper than a call, but profit is capped."),
    StructureSpec("bear_put_spread", "Bear put spread", "spreads", -1, (("PE", 1, 0), ("PE", -1, -1)),
                  "Cheaper than a put, but profit is capped."),
    StructureSpec("bull_put_spread", "Bull put spread", "spreads", 1, (("PE", -1, 0), ("PE", 1, -1)),
                  "Collect premium; keep it if the index holds or rises."),
    StructureSpec("bear_call_spread", "Bear call spread", "spreads", -1, (("CE", -1, 0), ("CE", 1, 1)),
                  "Collect premium; keep it if the index holds or falls."),
    StructureSpec("iron_condor", "Iron condor", "spreads", 0,
                  (("PE", -1, -1), ("PE", 1, -2), ("CE", -1, 1), ("CE", 1, 2)),
                  "Collect premium; keep it if the index stays in a range."),
    StructureSpec("short_call", "Sell call", "options_sell", -1, (("CE", -1, 1),), "Collect premium. Loss is UNLIMITED if the index rises."),
    StructureSpec("short_put", "Sell put", "options_sell", 1, (("PE", -1, -1),), "Collect premium. Loss is very large if the index falls."),
)}


@dataclass
class Leg:
    kind: str                 # FUT | CE | PE
    side: int                 # +1 bought, -1 sold
    strike: float | None = None
    expiry: str | None = None  # ISO date
    entry_price: float = 0.0
    iv: float | None = None    # volatility implied by the real NSE price; None = estimated from India VIX

    def label(self, underlying: str) -> str:
        if self.kind == "FUT":
            return f"{underlying} FUT"
        return f"{underlying} {date.fromisoformat(self.expiry):%d %b} {self.strike:g} {self.kind}"

    def price(self, underlying: str, spot: float, vix: float, at: datetime) -> float:
        if self.kind == "FUT":
            return spot
        sigma = self.iv or vix / 100 * UNDERLYINGS[underlying]["iv_mult"]
        return option_price(self.kind, spot, self.strike, years_to(date.fromisoformat(self.expiry), at), sigma)

    def fill(self, mid: float, side: int) -> float:
        """Price actually paid (side +1) or received (side -1), after half the bid-ask spread."""
        slip = mid * FUTURES_SLIPPAGE_BPS / 1e4 if self.kind == "FUT" else max(0.05, mid * OPTION_SLIPPAGE_PCT / 100)
        return max(0.0, mid + side * slip)

    def charges(self, price: float, side: int, qty: int) -> float:
        c = FUT_COSTS if self.kind == "FUT" else OPT_COSTS
        return c.charges(Side.BUY if side > 0 else Side.SELL, price, qty)


def build_legs(strategy: str, underlying: str, spot: float, now: datetime) -> list[Leg]:
    u, spec = UNDERLYINGS[underlying], SPECS[strategy]
    atm = round(spot / u["strike_step"]) * u["strike_step"]
    out = []
    for kind, side, off in spec.legs:
        if kind == "FUT":
            out.append(Leg(kind, side))
        else:
            out.append(Leg(kind, side, float(atm + off * u["spread_width"]), next_expiry(underlying, now).isoformat()))
    return out


def apply_chain(legs: list[Leg], chain: "Chain | None") -> bool:
    """Price the option legs from NSE's traded prices. All legs or none, so a spread never mixes real and estimated."""
    opts = [l for l in legs if l.kind != "FUT"]
    if not opts or chain is None or any(date.fromisoformat(l.expiry) != chain.expiry or (l.kind, l.strike) not in chain.prices
                                        for l in opts):
        return False
    for l in opts:
        l.iv = implied_vol(l.kind, chain.prices[l.kind, l.strike], chain.spot, l.strike, years_to(chain.expiry, chain.ts))
    return True


def priced_by(legs: list[Leg]) -> str:
    """"index" (futures), "nse" (real option prices) or "estimate" (India VIX)."""
    opts = [l for l in legs if l.kind != "FUT"]
    return "index" if not opts else "nse" if all(l.iv for l in opts) else "estimate"


def gross_pnl(legs: list[Leg], underlying: str, qty: int, spot: float, vix: float, at: datetime) -> float:
    return sum(l.side * (l.price(underlying, spot, vix, at) - l.entry_price) for l in legs) * qty


def net_debit(legs: list[Leg]) -> float:
    """Premium per unit: > 0 paid, < 0 received. Options only."""
    return sum(l.side * l.entry_price for l in legs if l.kind != "FUT")


def payoff_profile(legs: list[Leg]) -> dict:
    """Best / worst case per unit and break-evens if held to expiry. None = no fixed limit."""
    def pay(s: float) -> float:
        return sum(l.side * ((s if l.kind == "FUT" else option_price(l.kind, s, l.strike, 0, 0)) - l.entry_price)
                   for l in legs)
    up = sum(l.side for l in legs if l.kind in ("FUT", "CE"))         # slope above the highest strike
    down = sum(-l.side if l.kind == "FUT" else l.side for l in legs if l.kind in ("FUT", "PE"))
    ref = max(l.strike or l.entry_price for l in legs)
    pts = sorted({0.0, *(l.strike or l.entry_price for l in legs), ref * 3})
    vals = [pay(p) for p in pts]
    evens = []
    for (a, va), (b, vb) in zip(zip(pts, vals), list(zip(pts, vals))[1:]):
        if va * vb < 0:
            evens.append(a - va * (b - a) / (vb - va))
        elif va == 0 and a > 0:
            evens.append(a)
    return {"max_profit": None if up > 0 or down > 0 else max(vals),
            "max_loss": None if up < 0 or down < 0 else -min(vals),
            "breakevens": [round(e, 2) for e in evens]}


def margin_required(legs: list[Leg], qty: int, spot: float) -> float:
    """Approximate broker margin. Futures and naked shorts: FUTURES_MARGIN_PCT of contract value.
    Bought options: the premium. Spreads: worst-case loss + exposure margin on the short legs."""
    shorts = sum(1 for l in legs if l.kind != "FUT" and l.side < 0)
    worst = payoff_profile(legs)["max_loss"]
    if worst is None:
        return spot * qty * FUTURES_MARGIN_PCT / 100
    return worst * qty + shorts * spot * qty * EXPOSURE_MARGIN_PCT / 100


@dataclass
class Quote:
    """A structure priced as if opened now: legs carry their (slipped) fill prices."""
    strategy: str
    underlying: str
    lots: int
    qty: int
    spot: float
    vix: float
    legs: list[Leg]
    entry_charges: float
    margin: float

    def expected_net(self, move_pct: float, now: datetime, minutes: int) -> float:
        """Net P&L if the index moves `move_pct` over `minutes`, after both sides' slippage and charges."""
        return self.exit_net(self.spot * (1 + move_pct / 100), self.vix, now + timedelta(minutes=minutes))

    def exit_net(self, spot: float, vix: float, at: datetime) -> float:
        total = -self.entry_charges
        for l in self.legs:
            px = l.fill(l.price(self.underlying, spot, vix, at), -l.side)
            total += l.side * (px - l.entry_price) * self.qty - l.charges(px, -l.side, self.qty)
        return total


def make_quote(strategy: str, underlying: str, lots: int, spot: float, vix: float, now: datetime,
               chain: "Chain | None" = None) -> Quote:
    legs = build_legs(strategy, underlying, spot, now)
    apply_chain(legs, chain)
    qty = lots * UNDERLYINGS[underlying]["lot_size"]
    charges = 0.0
    for l in legs:
        l.entry_price = round(l.fill(l.price(underlying, spot, vix, now), l.side), 2)
        charges += l.charges(l.entry_price, l.side, qty)
    return Quote(strategy, underlying, lots, qty, spot, vix, legs, round(charges, 2), margin_required(legs, qty, spot))


def describe(q: Quote, now: datetime, predicted_pct: float | None, horizon: int = 60) -> dict:
    """Everything the app shows about a structure before you trade it (rupees for `lots` lots)."""
    spec, prof = SPECS[q.strategy], payoff_profile(q.legs)
    rs = lambda v: None if v is None else round(v * q.qty, 2)
    is_fut = spec.group == "futures"
    return {
        "strategy": q.strategy, "title": spec.title, "group": spec.group, "view": spec.view, "how": spec.how,
        "lots": q.lots, "qty": q.qty, "priced_by": priced_by(q.legs),
        "legs": [{**asdict(l), "label": l.label(q.underlying)} for l in q.legs],
        "net_premium": None if is_fut else round(net_debit(q.legs) * q.qty, 2),   # > 0 you pay, < 0 you receive
        "margin": round(q.margin, 2), "max_profit": rs(prof["max_profit"]), "max_loss": rs(prof["max_loss"]),
        "breakevens": prof["breakevens"],
        "round_trip_cost": round(-q.exit_net(q.spot, q.vix, now), 2),
        "expected_profit": None if predicted_pct is None else round(q.expected_net(predicted_pct, now, horizon), 2),
    }


def payoff_curve(legs: list[Leg], underlying: str, qty: int, spot: float, vix: float, now: datetime) -> dict:
    """P&L in rupees across index levels, before charges: at expiry, and if the index moved there right now."""
    strikes = [l.strike for l in legs if l.strike]
    reach = max(spot * 0.03, 1.6 * max((abs(k - spot) for k in strikes), default=0))
    levels = sorted({round(spot + reach * i / 30, 2) for i in range(-30, 31)} | set(strikes))
    is_option = bool(strikes)

    def at_expiry(s: float) -> float:
        return sum(l.side * ((option_price(l.kind, s, l.strike, 0, 0) if l.strike else s) - l.entry_price) for l in legs) * qty

    return {"spot": round(spot, 2), "priced_by": priced_by(legs), "breakevens": payoff_profile(legs)["breakevens"],
            "points": [{"level": s, "expiry": round(at_expiry(s), 2),
                        "now": round(gross_pnl(legs, underlying, qty, s, vix, now), 2) if is_option else None}
                       for s in levels]}
