"""Central settings. Everything tunable lives here and can be overridden via env vars / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
BACKEND_DIR = Path(__file__).resolve().parent.parent

# NIFTY 50 constituents. NEVER TRADED: their candles only train the index forecast model (training on
# the index alone tested worse out of sample). The list (index is rebalanced every 6 months - check niftyindices.com
# and update this list). Symbols with no data are skipped automatically.
NIFTY_50 = [
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BAJAJ-AUTO", "BAJFINANCE",
    "BAJAJFINSV", "BEL", "BHARTIARTL", "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT", "ETERNAL",
    "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HINDALCO", "HINDUNILVR", "ICICIBANK", "INDIGO",
    "INFY", "ITC", "JIOFIN", "JSWSTEEL", "KOTAKBANK", "LT", "M&M", "MARUTI", "MAXHEALTH",
    "NESTLEIND", "NTPC", "ONGC", "POWERGRID", "RELIANCE", "SBILIFE", "SBIN", "SHRIRAMFIN",
    "SUNPHARMA", "TATACONSUM", "TMPV", "TATASTEEL", "TCS", "TECHM", "TITAN", "TRENT",
    "ULTRACEMCO", "WIPRO",
]


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


# Index futures in the simulator. Intraday only (squared off at 15:15 like stocks), priced off the
# live index. Lot sizes are revised by NSE from time to time - check the latest NSE circular.
FUTURES = {
    "NIFTY-FUT": {"name": "NIFTY 50 futures", "underlying": "NIFTY", "lot_size": int(_f("NIFTY_LOT_SIZE", 65))},
    "BANKNIFTY-FUT": {"name": "BANK NIFTY futures", "underlying": "BANKNIFTY",
                      "lot_size": int(_f("BANKNIFTY_LOT_SIZE", 30))},
}
FUTURES_MARGIN_PCT = _f("FUTURES_MARGIN_PCT", 12.0)   # SPAN + exposure, roughly 10-13% for index futures
DEFAULT_SYMBOLS = list(FUTURES)
FUTURES_SLIPPAGE_BPS = _f("SLIPPAGE_BPS", 3)

# Option contract rules. NSE changes these: check the latest circular. Weekday: Monday=0, Tuesday=1.
UNDERLYINGS = {
    "NIFTY": {"name": "NIFTY 50", "future": "NIFTY-FUT", "lot_size": FUTURES["NIFTY-FUT"]["lot_size"],
              "strike_step": 50, "spread_width": 200, "expiry_cycle": "weekly",
              "expiry_weekday": int(_f("EXPIRY_WEEKDAY", 1)), "iv_mult": 1.0},
    "BANKNIFTY": {"name": "BANK NIFTY", "future": "BANKNIFTY-FUT", "lot_size": FUTURES["BANKNIFTY-FUT"]["lot_size"],
                  "strike_step": 100, "spread_width": 500, "expiry_cycle": "monthly",
                  "expiry_weekday": int(_f("EXPIRY_WEEKDAY", 1)), "iv_mult": _f("BANKNIFTY_IV_MULT", 1.2)},
}
# Comma-separated YYYY-MM-DD. An expiry on a holiday moves to the previous trading day.
NSE_HOLIDAYS = {date.fromisoformat(d.strip()) for d in os.getenv("NSE_HOLIDAYS", "").split(",") if d.strip()}
OPTION_SLIPPAGE_PCT = _f("OPTION_SLIPPAGE_PCT", 0.5)   # half the bid-ask spread, % of premium, per leg per fill
EXPOSURE_MARGIN_PCT = _f("EXPOSURE_MARGIN_PCT", 2.0)   # extra margin per short option leg in a spread


# The hosted copy (Railway) starts with Auto on for both markets, so it runs unattended. Each bot trades only in its
# own market's hours. Used only until Auto settings are saved for the first time; after that the app's switches decide.
AUTO_ON_FIRST_START = os.getenv("AUTO_ON_FIRST_START", "true" if os.getenv("RAILWAY_ENVIRONMENT") else "false").lower() == "true"


@dataclass(frozen=True)
class Settings:
    # Account
    initial_capital: float = _f("INITIAL_CAPITAL", 500_000)
    margin_rate: float = _f("MARGIN_RATE", 1.0)  # 1.0 = no leverage; 0.2 = 5x intraday leverage

    # Execution realism
    slippage_bps: float = _f("SLIPPAGE_BPS", 3)  # 3 bps = 0.03% per fill

    # Risk
    risk_per_trade_pct: float = _f("RISK_PER_TRADE_PCT", 1.0)   # % of equity lost if stop hits
    max_position_pct: float = _f("MAX_POSITION_PCT", 20.0)      # max notional per position, % of equity
    max_open_positions: int = int(_f("MAX_OPEN_POSITIONS", 5))
    max_daily_loss_pct: float = _f("MAX_DAILY_LOSS_PCT", 2.0)   # halt new entries for the day after this
    default_stop_loss_pct: float = _f("DEFAULT_STOP_LOSS_PCT", 1.0)
    default_take_profit_pct: float = _f("DEFAULT_TAKE_PROFIT_PCT", 2.0)
    futures_lots: int = 1   # backtests and the strategy race trade this many lots per signal
    allow_short: bool = os.getenv("ALLOW_SHORT", "true").lower() == "true"

    # NSE session (IST)
    market_open: time = time(9, 15)
    market_close: time = time(15, 30)
    no_new_entries_after: time = time(15, 0)   # bar *end* time
    square_off_at: time = time(15, 15)         # bar *start* time; brokers auto square-off ~15:20

    # Storage / API
    db_path: str = os.getenv("DB_PATH", str(BACKEND_DIR / "data" / "trading.db"))
    api_key: str = os.getenv("APP_API_KEY", "")  # if set, required for start/stop/backtest
    cors_origins: list[str] = field(
        default_factory=lambda: os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
    )

    def with_overrides(self, **kw) -> "Settings":
        return replace(self, **{k: v for k, v in kw.items() if v is not None})


settings = Settings()
