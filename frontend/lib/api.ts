export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

function apiKey(): string {
  if (typeof window === "undefined") return "";
  try {
    return localStorage.getItem("apiKey") || "";
  } catch {
    return "";
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const key = apiKey();
  if (key) headers["X-API-Key"] = key;
  const res = await fetch(`${API_URL}${path}`, { ...init, headers: { ...headers, ...(init.headers as object) } });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {}
    throw new Error(msg);
  }
  return res.json();
}

export type Metrics = {
  initial_capital: number;
  final_equity: number;
  net_pnl: number;
  total_return_pct: number;
  benchmark_return_pct: number | null;
  num_trades: number;
  win_rate_pct: number | null;
  profit_factor: number | null;
  expectancy: number | null;
  avg_win: number | null;
  avg_loss: number | null;
  max_drawdown_pct: number;
  sharpe: number | null;
  total_charges: number;
  gross_pnl: number;
  trading_days: number;
};

export type Trade = {
  id: number;
  symbol: string;
  direction: number;
  qty: number;
  entry_ts: string;
  entry_price: number;
  exit_ts: string;
  exit_price: number;
  gross_pnl: number;
  charges: number;
  net_pnl: number;
  entry_reason: string;
  exit_reason: string;
};

export type Group = "futures" | "options_buy" | "spreads" | "options_sell";
export type Leg = { kind: "FUT" | "CE" | "PE"; side: 1 | -1; strike: number | null; expiry: string | null; entry_price: number; label: string };

export type AccountTrade = Trade & {
  source: "auto" | "manual" | "";
  underlying: string;
  strategy: string;
  lots: number;
  margin: number;
  entry_spot: number;
  exit_spot: number;
  legs: (Leg & { exit_price: number })[];
  return_pct: number;                  // net P&L as % of margin
  predicted_return_pct: number | null; // model's 1h forecast at entry
  price_move_pct: number;              // what the index actually did while the trade was open
  model_correct: boolean | null;       // did it move the way the model said?
};

export type AccuracyScore = {
  forecasts: number;
  candles: number;
  direction_accuracy_pct: number | null;
  always_up_pct: number | null;          // the "dumb" baseline: % of moves that were up
  information_coefficient: number | null;
  follow_return_pct: number | null;      // avg move captured by trading the forecast direction, before costs
};

export type LeaderRow = {
  model: string;
  description: string;
  champion: boolean;
  live: AccuracyScore;
  walk_forward: {
    direction_accuracy_pct: number | null; always_up_pct: number | null;
    information_coefficient: number | null; follow_return_pct: number | null; fold_ic: (number | null)[]; trained_at: string | null;
  };
};

export type TradeAccuracy = {
  scored_trades: number;
  model_right: number;
  model_accuracy_pct: number | null;
  avg_predicted_pct: number | null;
  avg_actual_move_pct: number | null;
};

export type ModelAccuracy = {
  champion: string;
  leaderboard: LeaderRow[];
  promotion_rule: { min_candles: number; ic_margin: number };
  live: AccuracyScore & {
    model: string;
    index: Record<string, { forecasts: number; direction_accuracy_pct: number | null }>;
    counts: { total: number; resolved: number; scans: number };
    by_day: (AccuracyScore & { day: string })[];
    recent: { bar_ts: string; symbol: string; price: number;
      predicted_return_pct: number; actual_return_pct: number }[];
  };
  trades: Record<"all" | "auto" | "manual", TradeAccuracy>;
  backtest_history: { trained_at: string; data_as_of: string | null; direction_accuracy_pct: number | null;
    information_coefficient: number | null; follow_return_pct: number }[];
  current_model: ModelStats | null;
};

export type ModelStats = {
  model?: string;
  always_up_pct?: number | null;
  fold_ic?: (number | null)[];
  folds?: number;
  trained_at: string;
  horizon_minutes: number;
  train_rows: number;
  test_rows: number;
  direction_accuracy_pct: number | null;
  information_coefficient: number | null;
  follow_return_pct: number;
  avg_forecast_pct: number;
  avg_move_pct: number;
};

export type ScannerResult = {
  ready: boolean;
  refreshing: boolean;
  error: string | null;
  generated_at?: string;
  data_as_of?: string;
  model?: ModelStats;
  index: Record<string, { symbol: string; last_price: number; as_of: string; change_today_pct: number | null;
    predicted_return_pct: number; signals: string[] }>;
};

export type AutoSwitch = "auto_futures" | "auto_options_buy" | "auto_spreads";
export type Bot = Record<AutoSwitch, boolean> & {
  lots: number;
  min_predicted_return_pct: number;
  min_expected_profit: number;
  max_hold_minutes: number;
  daily_loss_limit_pct: number;
  futures_stop_pct: number;
  futures_target_pct: number;
  option_stop_pct: number;
  option_target_pct: number;
  spread_stop_pct: number;
  spread_target_pct: number;
  practice_when_closed: boolean;
  allow_naked_selling: boolean;
};

export type AccountPosition = {
  id: string;
  label: string;
  underlying: string;
  strategy: string;
  title: string;
  group: Group;
  view: number;
  lots: number;
  qty: number;
  source: "auto" | "manual";
  legs: (Leg & { last_price: number })[];
  priced_by: PricedBy;
  entry_ts: string;
  entry_spot: number;
  spot: number;
  margin: number;
  stop_pnl: number | null;
  target_pnl: number | null;
  unrealized_pnl: number;
  unrealized_pct: number;
};

export type PricedBy = "index" | "nse" | "estimate";

export type Structure = {
  strategy: string; title: string; group: Group; view: number; how: string; lots: number; qty: number; legs: Leg[];
  priced_by: PricedBy;
  net_premium: number | null;  // > 0 you pay, < 0 you receive
  margin: number;
  max_profit: number | null;   // null = no fixed limit
  max_loss: number | null;
  breakevens: number[];
  round_trip_cost: number;
  expected_profit: number | null;
};

export type BoardRow = {
  underlying: string; name: string; lot_size: number; expiry: string;
  spot: number | null; vix: number | null; as_of: string | null; forecast_as_of: string | null;
  change_today_pct: number | null; predicted_return_pct: number | null;
  option_prices_at: string | null;   // time of the real NSE option prices; null = estimated
  signals: string[]; structures: Structure[];
};

export type Candle = { ts: string; open: number; high: number; low: number; close: number };
export type Payoff = { spot: number; priced_by: PricedBy; breakevens: number[]; points: { level: number; expiry: number; now: number | null }[] };

export type GroupStats = { trades: number; net_pnl: number; charges: number; win_rate_pct: number | null };

export type Portfolio = {
  initial_capital: number;
  free_margin: number;
  equity: number;
  used_margin: number;
  unrealized_pnl: number;
  realized_pnl: number;
  today_realized_pnl: number;
  today_trades: number;
  total_return_pct: number;
  positions: AccountPosition[];
  by_source: Record<"auto" | "manual", GroupStats>;
  by_group: Record<Group, GroupStats>;
  metrics: Metrics;
};

export type Status = {
  server_time_ist: string;
  market_open: boolean;
  auto_enabled: boolean;
  auto_decisions: { ts: string; underlying: string; group: Group; predicted_return_pct: number | null;
    strategy: string | null; expected_profit: number | null; entered: boolean; reason: string }[];
  halted: boolean;
  killed: boolean;
  last_loop: string | null;
  last_error: string | null;
};

export type EquityPoint = { ts: string; equity: number };
export type EventRow = { ts: string; level: string; message: string };

export type Run = {
  id: number;
  kind: "backtest" | "paper";
  strategy: string;
  symbols: string[];
  interval: string;
  period: string | null;
  initial_capital: number;
  status: string;
  created_at: string;
  updated_at: string;
  metrics: Metrics | null;
  params?: Record<string, unknown>;
};

export type StrategyMeta = { name: string; description: string; default_params: Record<string, number> };
export type Meta = {
  strategies: StrategyMeta[];
  intervals: string[];
  default_symbols: string[];
  settings: Record<string, number | boolean>;
  auth_required: boolean;
};

export type ShadowPosition = {
  symbol: string; side: "LONG" | "SHORT"; qty: number; entry_price: number; entry_ts: string;
  last_price: number; unrealized_pnl: number; stop_price: number | null; target_price: number | null;
};
export type ShadowAccount = {
  id: string; title: string; strategy: string; interval: string; note: string;
  start_date: string; initial_capital: number; equity: number; cash: number;
  realized_pnl: number; unrealized_pnl: number; metrics: Metrics;
  positions: ShadowPosition[]; trades: Trade[]; data_as_of: string | null;
};
export type ShadowSummary = { updated_at: string | null; error: string | null; accounts: ShadowAccount[] };

// ---------- US practice account ----------
export type USSettings = { auto: boolean; max_loss: number; max_daily_loss: number; max_trades: number };
export type USRecord = {
  trades: number; win_rate_pct?: number; avg_return_pct?: number; avg_r?: number;
  avg_return_range_pct?: [number, number] | null; first_day?: string; last_day?: string; slippage_pct?: number;
};
export type USStock = {
  symbol: string; name: string; price: number; as_of: string; change_pct: number | null;
  state: "forming" | "waiting" | "triggered" | "expired" | "closed" | "no data";
  range_high: number | null; range_low: number | null; triggered_at: string | null; record: USRecord;
};
export type USPosition = {
  symbol: string; qty: number; source: string; entry_ts: string; entry_price: number; last_price: number;
  stop: number | null; target: number | null; unrealized_pnl: number; unrealized_pct: number;
};
export type USTrend = {
  on: boolean; error: string | null; start: string; started: boolean; initial_capital: number;
  value: number; return_pct: number; hold_value: number; hold_return_pct: number;
  funds: { symbol: string; price: number; average: number; above_pct: number; holding: boolean }[];
  positions: USPosition[];
  trades: Pick<Trade, "symbol" | "qty" | "entry_ts" | "entry_price" | "exit_ts" | "exit_price" | "net_pnl" | "exit_reason">[];
};
export type USBoard = {
  market: { open: boolean; now: string; next_open: string; closes: string };
  error: string | null; killed: boolean; settings: USSettings;
  account: { initial_capital: number; equity: number; cash: number; realized: number; unrealized: number;
    total_return_pct: number; trades_today: number; risk_left: number };
  positions: USPosition[]; trades: (Trade & { source: string })[]; stocks: USStock[]; record: USRecord; trend: USTrend;
};
export type USPlan = {
  symbol: string; price: number; stop: number; target: number; qty: number; blocked: string | null;
  decided_by?: string; cost?: number; max_loss?: number; target_profit?: number;
  odds: { replays: number; target_pct: number; stop_pct: number; neither_pct: number; avg_net_per_share: number } | null;
};
