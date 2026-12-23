"""Option prices (Black-Scholes) from the index level and a volatility.

With a fresh NSE chain (data/option_chain.py) each leg uses the volatility implied by its real traded price,
so it matches NSE at the snapshot and moves with the index until the next one. Without a chain the
premium is only an ESTIMATE from India VIX. Simplifications of the estimate:
- volatility = India VIX for every strike and expiry (no skew or term structure); BANKNIFTY scales it up
- zero interest rate / no futures basis, so options and futures are priced off the same index level
Real premiums will differ, often by a lot close to expiry.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from app.config import IST, NSE_HOLIDAYS, UNDERLYINGS

YEAR_SECONDS = 365 * 24 * 3600


def _cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def option_price(kind: str, spot: float, strike: float, years: float, sigma: float) -> float:
    if years <= 0 or sigma <= 0:
        return max(0.0, spot - strike if kind == "CE" else strike - spot)
    sd = sigma * math.sqrt(years)
    d1 = math.log(spot / strike) / sd + sd / 2
    call = spot * _cdf(d1) - strike * _cdf(d1 - sd)
    return max(0.0, call if kind == "CE" else call - spot + strike)


def implied_vol(kind: str, price: float, spot: float, strike: float, years: float) -> float:
    """Volatility at which option_price() gives `price`, kept within 1% to 300%."""
    lo, hi = 0.01, 3.0
    for _ in range(50):
        mid = (lo + hi) / 2
        if option_price(kind, spot, strike, years, mid) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def years_to(expiry: date, now: datetime) -> float:
    close = datetime(expiry.year, expiry.month, expiry.day, 15, 30, tzinfo=IST)
    return max(0.0, (close - now).total_seconds() / YEAR_SECONDS)


def _trading_day_on_or_before(d: date) -> date:
    while d.weekday() >= 5 or d in NSE_HOLIDAYS:
        d -= timedelta(days=1)
    return d


def next_expiry(underlying: str, now: datetime, min_days: int = 1) -> date:
    """Nearest expiry at least `min_days` away (default skips expiry day, when premiums collapse)."""
    u = UNDERLYINGS[underlying]
    first = now.date() + timedelta(days=min_days)
    # An expiry moved earlier by a holiday can come from a nominal date a few days later.
    for i in range(80):
        nominal = first + timedelta(days=i)
        if nominal.weekday() != u["expiry_weekday"]:
            continue
        if u["expiry_cycle"] == "monthly" and (nominal + timedelta(days=7)).month == nominal.month:
            continue
        actual = _trading_day_on_or_before(nominal)
        if actual >= first:
            return actual
    raise ValueError(f"No expiry found for {underlying}")
