"""REST API consumed by the PWA. Run: uvicorn app.api.main:app --port 8000"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.config import DEFAULT_SYMBOLS, FUTURES, NIFTY_50, settings
from app.data.feed import INTERVAL_MINUTES, YFinanceFeed
from app.data.option_chain import OptionChainFeed
from app.engine.backtest import run_backtest
from app.live.service import AUTO_GROUPS, TradingService
from app.live.shadow import ShadowRunner
from app.predict.scanner import PROMOTE_IC_MARGIN, PROMOTE_MIN_CANDLES, Scanner
from app.push import Notifier
from app.storage.db import Store
from app.strategies import INDEX_STRATEGIES
from app.us.service import USService

logging.basicConfig(level=logging.INFO)

store = Store(settings.db_path)
feed = YFinanceFeed(settings)
scanner = Scanner(feed, NIFTY_50, store=store)
options = OptionChainFeed()
service = TradingService(feed, store, scanner, settings, options)
shadow = ShadowRunner(feed, store, settings)
us = USService(store)      # US practice account, in dollars
notifier = Notifier(store, us.trend.trades)


@asynccontextmanager
async def lifespan(_: FastAPI):
    options.start()
    service.start()
    shadow.start()
    us.start()
    notifier.start()
    yield
    notifier.stop()
    us.stop()
    options.stop()
    shadow.stop()
    service.stop()


app = FastAPI(title="TradeBot API", version="0.5.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])


def require_key(x_api_key: str | None = Header(default=None)) -> None:
    if settings.api_key and x_api_key != settings.api_key:
        raise HTTPException(401, "Invalid or missing API key (set it in Settings)")


def bad_request(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


# ---------- status ----------
@app.get("/api/health")
def health():
    return {"ok": True, **service.status()}


@app.get("/api/status")
def status():
    return {**service.status(), "scanner_refreshing": scanner.refreshing, "scanner_error": scanner.error,
            "scanner_generated_at": (scanner.result or {}).get("generated_at")}


# ---------- scanner / predictions ----------
@app.get("/api/scanner")
def get_scanner():
    r = scanner.result
    if not r:
        return {"ready": False, "refreshing": scanner.refreshing, "error": scanner.error, "index": {}}
    return {"ready": True, "refreshing": scanner.refreshing, "error": scanner.error, **r}


@app.get("/api/model/accuracy")
def model_accuracy(days: int | None = None, model: str | None = None):
    """Live forecast accuracy (scored 1h later), per-trade accuracy, model leaderboard, retrain history."""
    champ = scanner.champion
    return {"champion": champ, "live": scanner.live_accuracy(days, model), "trades": service.trade_accuracy(),
            "leaderboard": scanner.leaderboard(),
            "promotion_rule": {"min_candles": PROMOTE_MIN_CANDLES, "ic_margin": PROMOTE_IC_MARGIN},
            "backtest_history": store.model_runs(200, champ),
            "current_model": (scanner.result or {}).get("model")}


class ChampionRequest(BaseModel):
    model: str


@app.post("/api/model/champion", dependencies=[Depends(require_key)])
def set_champion(req: ChampionRequest):
    try:
        scanner.set_champion(req.model)
    except ValueError as e:
        raise bad_request(e) from e
    scanner.refresh_async()  # re-forecast with the new champion
    return {"champion": scanner.champion}


@app.get("/api/shadow")
def shadow_accounts():
    """Rule-based strategies paper-trading live, each in its own Rs 5 lakh account."""
    return shadow.summary()


@app.get("/api/board")
def board(lots: int = Query(1, ge=1, le=1000)):
    """NIFTY and BANKNIFTY: forecast plus every tradable structure, priced now."""
    return service.board(lots)


@app.post("/api/scanner/refresh", dependencies=[Depends(require_key)])
def refresh_scanner():
    scanner.refresh_async()
    return {"refreshing": True}


# ---------- portfolio ----------
@app.get("/api/portfolio")
def portfolio():
    return service.portfolio()


@app.get("/api/trades")
def trades(source: str | None = None, limit: int = 200):
    return list(reversed(service.trades(source)))[:limit]


@app.get("/api/equity")
def equity():
    return store.equity(service.run_id)


@app.get("/api/activity")
def activity(limit: int = 50):
    return store.events(service.run_id, limit)


class OrderRequest(BaseModel):
    underlying: str                   # NIFTY | BANKNIFTY
    strategy: str                     # a name from app.derivatives.structures.SPECS
    lots: int = 1
    stop_pct: float | None = Field(None, ge=0)     # % of index price (futures) or of premium (options)
    target_pct: float | None = Field(None, ge=0)


@app.post("/api/orders", dependencies=[Depends(require_key)])
def place_order(req: OrderRequest):
    try:
        return service.manual_order(req.underlying, req.strategy, req.lots, req.stop_pct, req.target_pct)
    except ValueError as e:
        raise bad_request(e) from e


@app.post("/api/positions/{position_id}/close", dependencies=[Depends(require_key)])
def close_position(position_id: str):
    try:
        return service.close(position_id)
    except ValueError as e:
        raise bad_request(e) from e


@app.get("/api/positions/{position_id}/payoff")
def position_payoff(position_id: str):
    try:
        return service.position_payoff(position_id)
    except ValueError as e:
        raise bad_request(e) from e


@app.get("/api/payoff")
def payoff(underlying: str, strategy: str, lots: int = Query(1, ge=1, le=1000)):
    try:
        return service.payoff(underlying, strategy, lots)
    except ValueError as e:
        raise bad_request(e) from e


@app.get("/api/chart/{underlying}")
def chart(underlying: str, span: str = "1d"):
    try:
        return service.chart(underlying, span)
    except ValueError as e:
        raise bad_request(e) from e


@app.post("/api/exit-all", dependencies=[Depends(require_key)])
def exit_all():
    return service.exit_all()


class KillRequest(BaseModel):
    on: bool


@app.post("/api/kill-switch", dependencies=[Depends(require_key)])
def kill_switch(req: KillRequest):
    us.block(req.on)                         # block both accounts first, then close both
    r = service.set_kill_switch(req.on)
    return {**r, "us": us.exit_all("kill switch") if req.on else None}


# ---------- phone notifications ----------
@app.get("/api/push/key")
def push_key():
    return {"key": notifier.keys["public"]}


class PushSub(BaseModel):
    endpoint: str
    keys: dict[str, str] = Field(default_factory=dict)


@app.post("/api/push/subscribe", dependencies=[Depends(require_key)])
def push_subscribe(req: PushSub):
    try:
        notifier.subscribe(req.model_dump())
    except ValueError as e:
        raise bad_request(e) from e
    return {"ok": True}


@app.post("/api/push/unsubscribe", dependencies=[Depends(require_key)])
def push_unsubscribe(req: PushSub):
    notifier.unsubscribe(req.endpoint)
    return {"ok": True}


@app.post("/api/push/test", dependencies=[Depends(require_key)])
def push_test(req: PushSub):
    try:
        return {"sent": notifier.test(req.endpoint)}
    except ValueError as e:
        raise bad_request(e) from e


# ---------- US practice account ----------
@app.get("/api/us/board")
def us_board():
    return us.board()


@app.get("/api/us/chart/{symbol}")
def us_chart(symbol: str, span: str = "1d"):
    try:
        return us.chart(symbol, span)
    except ValueError as e:
        raise bad_request(e) from e


@app.get("/api/us/plan/{symbol}")
def us_plan(symbol: str, stop: float | None = Query(None, gt=0), target: float | None = Query(None, gt=0)):
    try:
        return us.plan(symbol, stop, target)
    except ValueError as e:
        raise bad_request(e) from e


class USOrder(BaseModel):
    symbol: str
    stop: float | None = Field(None, gt=0)
    target: float | None = Field(None, gt=0)


@app.post("/api/us/orders", dependencies=[Depends(require_key)])
def us_buy(req: USOrder):
    try:
        return us.buy(req.symbol, req.stop, req.target)
    except ValueError as e:
        raise bad_request(e) from e


@app.post("/api/us/positions/{symbol}/close", dependencies=[Depends(require_key)])
def us_sell(symbol: str):
    try:
        return us.sell(symbol)
    except ValueError as e:
        raise bad_request(e) from e


@app.post("/api/us/exit-all", dependencies=[Depends(require_key)])
def us_exit_all():
    return us.exit_all()


@app.put("/api/us/settings", dependencies=[Depends(require_key)])
def us_settings(patch: dict):
    try:
        return us.update(patch)
    except ValueError as e:
        raise bad_request(e) from e


class USTrend(BaseModel):
    on: bool


@app.post("/api/us/trend", dependencies=[Depends(require_key)])
def us_trend(req: USTrend):
    try:
        return us.switch_trend(req.on)
    except ValueError as e:
        raise bad_request(e) from e


class USReset(BaseModel):
    capital: float = Field(10_000, ge=100, le=100_000_000)


@app.post("/api/us/reset", dependencies=[Depends(require_key)])
def us_reset(req: USReset):
    us.reset(req.capital)
    return us.board()


# ---------- bot settings ----------
@app.get("/api/bot")
def get_bot():
    from dataclasses import asdict
    return asdict(service.bot)


@app.put("/api/bot", dependencies=[Depends(require_key)])
def update_bot(patch: dict):
    from dataclasses import asdict
    import threading
    was = service.bot
    try:
        bot = service.update_settings(patch)
    except (TypeError, ValueError) as e:
        raise bad_request(e) from e
    if any(getattr(bot, k) and not getattr(was, k) for k in AUTO_GROUPS.values()):
        # Act on the current forecast right away instead of waiting for the next candle.
        threading.Thread(target=lambda: service.auto_enter(service.clock()), daemon=True).start()
    return asdict(bot)


class ResetRequest(BaseModel):
    capital: float = Field(500_000, gt=1000)


@app.post("/api/account/reset", dependencies=[Depends(require_key)])
def reset_account(req: ResetRequest):
    service.reset(req.capital)
    return service.portfolio()


# ---------- strategy lab (backtests) ----------
@app.get("/api/meta")
def meta():
    return {
        "strategies": [{"name": c.name, "description": c.description, "default_params": c.default_params}
                       for c in INDEX_STRATEGIES.values()],
        "intervals": list(INTERVAL_MINUTES),
        "default_symbols": DEFAULT_SYMBOLS,
        "settings": {k: getattr(settings, k) for k in (
            "initial_capital", "slippage_bps", "risk_per_trade_pct", "max_position_pct",
            "max_open_positions", "max_daily_loss_pct", "default_stop_loss_pct",
            "default_take_profit_pct", "allow_short", "margin_rate")},
        "auth_required": bool(settings.api_key),
    }


class BacktestRequest(BaseModel):
    strategy: str = "ema_crossover"
    symbols: list[str] = Field(default_factory=lambda: list(DEFAULT_SYMBOLS))
    interval: str = "15m"
    period: str = "60d"
    params: dict = Field(default_factory=dict)
    initial_capital: float | None = None
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None


@app.post("/api/backtests", dependencies=[Depends(require_key)])
async def create_backtest(req: BacktestRequest):
    bad = [x for x in req.symbols if x.upper() not in FUTURES]
    if bad or not req.symbols:
        raise HTTPException(400, f"Backtests run on {', '.join(FUTURES)} only")
    if req.strategy not in INDEX_STRATEGIES:
        raise HTTPException(400, f"Unknown strategy {req.strategy}")
    if req.interval not in INTERVAL_MINUTES:
        raise HTTPException(400, f"Interval must be one of {list(INTERVAL_MINUTES)}")
    s = settings.with_overrides(initial_capital=req.initial_capital,
                                default_stop_loss_pct=req.stop_loss_pct,
                                default_take_profit_pct=req.take_profit_pct)
    try:
        res = await run_in_threadpool(run_backtest, feed, req.strategy, req.symbols,
                                      req.interval, req.period, req.params, s)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Backtest failed: {e}") from e
    if res.metrics["trading_days"] == 0:
        raise HTTPException(422, "No market data returned. Check symbols, or shorten the period "
                                 "(15m data only goes back 60 days).")
    run_id = store.create_run("backtest", req.strategy, [x.upper() for x in req.symbols], req.interval,
                              req.period, req.params, s.initial_capital, "done")
    store.update_run(run_id, metrics=res.metrics)
    store.add_trades(run_id, res.trades)
    store.add_equity(run_id, res.equity)
    store.add_events(run_id, res.events[-500:])
    return {"run_id": run_id, "metrics": res.metrics, "symbols_without_data": res.symbols_without_data}


@app.get("/api/runs")
def list_runs(kind: str | None = "backtest", limit: int = 50):
    return store.list_runs(kind, limit)


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    run.pop("state", None)
    return run


@app.get("/api/runs/{run_id}/trades")
def run_trades(run_id: int):
    return store.trades(run_id)


@app.get("/api/runs/{run_id}/equity")
def run_equity(run_id: int):
    return store.equity(run_id)
