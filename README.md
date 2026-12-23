# TradeBot: NIFTY and BANKNIFTY derivatives paper-trading bot

Trades NIFTY and BANKNIFTY futures, options and spreads with **simulated money on live index prices**.
**Option prices** are NSE's last traded prices when they can be fetched, otherwise estimates from India VIX. The app labels which. Indian stocks are never traded.
A separate **US practice account** trades 12 large US stocks and funds in simulated dollars.
You can use it to measure whether a strategy really works before any real money is involved.

```
frontend/  Next.js PWA (phone + web): live P&L, positions, backtests, history
backend/   Python: data feed → strategy → risk manager → simulated broker → SQLite
```

## Quick start (Windows)
Double-click **`start.bat`**. It installs what it needs the first time, starts everything and opens
http://localhost:3000. Run **`stop.bat`** to stop it. Logs are in `%LOCALAPPDATA%\TradeBot`.
The bot only trades while it is running and the PC is awake.

## Manual setup (for development)

**Backend**
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m pytest -q                          # offline tests
.\.venv\Scripts\python -m scripts.run_backtest --all          # backtest every strategy on real NSE data
.\.venv\Scripts\python -m uvicorn app.api.main:app --port 8000
```

**Frontend** (in a second terminal)
```powershell
cd frontend
npm install
npm run dev        # http://localhost:3000
```

The PWA installs to your home screen only on HTTPS. Locally it works as a normal web app.
After deploying (Vercel for the frontend, Railway or a VPS for the backend), open it on your phone
and choose "Add to Home screen".

## The app (6 tabs)

- **Home**: account value, Auto bot status, index forecast, recent activity
- **Trading**: per index, every future, option and spread with margin, max profit/loss, break-even, costs and the profit if the forecast is right. An index chart, payoff charts, Exit all and a kill switch. Auto switches for futures, option buying and spreads, plus why the bot did or didn't trade.
- **US**: 12 large US stocks and funds on live 5-minute prices, with breakout signals, a plan (shares, max loss, odds), practice buying, Auto and limits. Its own dollar account.
- **Strategies**: the three Auto strategies, the live strategy race, and backtests of rule-based strategies on index futures
- **Portfolio**: open positions, results by source and by instrument, equity curve, trade history
- **Settings**: auto-trading rules, sold-option opt-in, account reset, API key, and the **Advanced** page (model accuracy)

## How it works

| Component | File | Notes |
|---|---|---|
| Predictors | `backend/app/predict/model.py` | Competing models predicting the 1-hour index return: `ridge_base`, `ridge_ctx`, `lgbm_ctx`. **Trained on NIFTY 50 stock candles, scored on the two indices** (training on index candles alone tested worse). 5-fold walk-forward with a 1-hour purge gap. |
| Scanner | `backend/app/predict/scanner.py` | Every 15 min: retrains all models, forecasts both indices, scores each forecast 1 hour later. A challenger becomes active only after beating the champion live (250+ candles, IC +0.05). |
| Option pricing | `backend/app/derivatives/pricing.py` | Black-Scholes with India VIX as volatility, and the expiry calendar. Swap in broker quotes here. |
| Structures | `backend/app/derivatives/structures.py` | Futures, calls, puts, spreads, iron condor, naked shorts: legs, payoff, margin, expected profit after costs |
| Paper account | `backend/app/derivatives/account.py`, `live/service.py` | Margin, stops/targets on 1m index candles, Manual + Auto, persisted to SQLite |
| Strategy race | `backend/app/live/shadow.py` | Supertrend and opening range (15m), 1 futures lot per index, each in its own Rs 5 lakh account, replayed through the backtest engine from candles saved in SQLite. |
| US account | `backend/app/us/` | First-15-minute breakout, long only, $10,000 to start. Rule and limits follow [day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) (MIT), rewritten, with costs added. Past record is recalculated daily from 60 days of candles. NYSE holidays and early closes are built in. |
| US 200-day bot | `backend/app/us/trend.py` | Holds SPY and QQQ only while above their 200-day average, in its own $10,000 account, shown next to buy and hold. Rebuilt from daily candles on every refresh. |
| Market data | `backend/app/data/feed.py` | yfinance (free, may lag by a few minutes). Swap in Upstox/Dhan by implementing `DataFeed`. |
| Strategies | `backend/app/strategies/` | `ema_crossover`, `rsi_reversion`, `opening_range`, `supertrend`. Add your own by subclassing `Strategy`. |
| Risk manager | `backend/app/risk/manager.py` | Daily loss halt and position limits (index futures trade a fixed number of lots) |
| Simulated broker | `backend/app/broker/simulated.py` | Next-bar-open fills, slippage, stops/targets, gap handling |
| NSE charges | `backend/app/broker/costs.py` | Brokerage, STT, exchange, SEBI, stamp duty, GST (verify current rates) |
| Engine | `backend/app/engine/core.py` | One code path for backtests and the strategy race. The Auto/Manual account has its own fill logic in `derivatives/account.py`. |
| API | `backend/app/api/main.py` | REST API for the PWA (`/docs` for Swagger) |

### Known simplifications
- One volatility (VIX) for every strike and expiry: no skew. BANKNIFTY uses VIX x `BANKNIFTY_IV_MULT` (1.2, a guess).
- Futures are priced at the index level: no basis, no rollover cost.
- Margins are approximations. Lot sizes, expiry weekday, STT and margin % are env-configurable: check NSE circulars.
- "Expected profit" assumes the whole forecast move happens. The forecasts have shown little proven skill so far.

### Rules against fooling ourselves
- Auto opens a trade only if its expected profit is positive after slippage and all charges.
- Backtests and strategy race: signals are computed at a bar's **close** and filled at the **next bar's open**, so there is no look-ahead.
- If a stop and a target are both hit in the same bar, the **stop** is assumed to hit first.
- If price gaps through a stop, the fill is at the (worse) open price.
- All NSE charges and slippage are included. Compare every result against the **buy & hold** benchmark.
- Models are judged on **live** forecasts (made before the outcome existed), not just backtests, and
  must beat "always guess up", not 50%.
- The scanner ignores the 15m candle that is still forming, so live features match training features.
- On NSE holidays (no candles for today) the bot pauses instead of trading on yesterday's prices.

## Hosting
Railway runs `backend/` and redeploys on every push to `main`. Vercel runs `frontend/` with `NEXT_PUBLIC_API_URL` set to the
Railway address. The hosted copy starts with Auto on for both markets (`AUTO_ON_FIRST_START`): the Indian bot trades in NSE
hours and the US bot in New York hours. Set `APP_API_KEY` on Railway. Keep `DB_PATH` on a volume, or trades are lost on redeploy.

## Phone notifications
Settings has a switch and a **Send test** button. One Web Push message per closed trade (`backend/app/push.py`), silent from
11 PM to 7 AM India time. The keys are made on first start and kept in SQLite. On iPhone, add the app to the home screen first.

## Data limits (yfinance)
1m bars: last 7 days · 5m/15m/30m: last 60 days · 1h: ~2 years · 1d: decades.

## Option prices (testing setup)
`start.bat` installs [Indian Option MCP](https://github.com/devag7/Indian-Option-MCP) 1.6.0, a free, unofficial reader of NSE's
website. The backend runs it in the background and refreshes about once a minute in market hours. NSE can be slow or
block it; chains older than 10 minutes are ignored and prices fall back to estimates. It gets none of the app's keys.
The version is pinned: read the code before changing it in `start.ps1`.

## Roadmap
1. Replace the testing setup with a paid or broker option feed (Upstox / Dhan), including real bid and ask prices
2. Push notifications for trades and daily summaries
3. Deployment (Vercel + Railway) and PostgreSQL
4. Real-money execution, only after weeks of consistent paper results on real quotes and compliance with
   SEBI's retail algo framework
