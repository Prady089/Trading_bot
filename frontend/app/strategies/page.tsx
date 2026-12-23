"use client";

import Link from "next/link";
import ShadowAccounts from "@/components/ShadowAccounts";
import type { AccountTrade, Bot, Meta, Run } from "@/lib/api";
import { usePoll } from "@/lib/hooks";
import { pct, signedMoney, tone } from "@/lib/format";

/** Plain-language notes for the rule-based strategies (keyed by backend strategy name). */
const GUIDE: Record<string, { title: string; icon: string; how: string; good: string; bad: string }> = {
  opening_range: {
    title: "Opening range breakout", icon: "🚀",
    how: "Marks the high and low of the first 30 minutes after 09:15. A break above that range is a buy, a break below is a sell. At most one trade per index per day.",
    good: "News days with a clear direction after the open.", bad: "Quiet days where breakouts fade back into the range.",
  },
  supertrend: {
    title: "Supertrend", icon: "🌊",
    how: "Draws a trailing line one volatility-band (3 × ATR) away from price. When price closes through it the trend has flipped: buy on a flip up, sell short on a flip down. Stop just beyond the line, target 2× the risk.",
    good: "Days with one sustained move.", bad: "Sideways chop, which causes repeated small losses on false flips.",
  },
};

/** The three things Auto mode can trade, all driven by the same 1-hour index forecast. */
const AUTO = [
  { key: "auto_futures", title: "📊 AI futures", stop: "futures_stop_pct", target: "futures_target_pct",
    strategies: ["long_future", "short_future"],
    how: "Buys the index future when the forecast is up, sells it short when down. Moves one-for-one with the index, so gains and losses are largest here." },
  { key: "auto_options_buy", title: "🎟️ AI option buying", stop: "option_stop_pct", target: "option_target_pct",
    strategies: ["long_call", "long_put"],
    how: "Buys an at-the-money call (forecast up) or put (forecast down). You can only lose the premium, but it loses value every hour the index stands still." },
  { key: "auto_spreads", title: "🧩 AI spreads", stop: "spread_stop_pct", target: "spread_target_pct",
    strategies: ["bull_call_spread", "bull_put_spread", "bear_call_spread", "bear_put_spread"],
    how: "Buys one option and sells another, so both the best and worst case are fixed. The bot picks the spread with the best expected profit." },
] as const;

type Stats = { trades: number; net: number; winRate: number | null };
const stats = (ts: AccountTrade[]): Stats => {
  const wins = ts.filter((t) => t.net_pnl > 0).length;
  return {
    trades: ts.length,
    net: ts.reduce((s, t) => s + t.net_pnl, 0),
    winRate: ts.length ? Math.round((wins / ts.length) * 1000) / 10 : null,
  };
};

function LiveStats({ s }: { s: Stats }) {
  return (
    <div className="mini-stats">
      <div><span className="muted small">Trades</span><strong>{s.trades}</strong></div>
      <div><span className="muted small">Net P&L</span><strong className={tone(s.net)}>{signedMoney(s.net)}</strong></div>
      <div><span className="muted small">Win rate</span><strong>{s.winRate == null ? "–" : `${s.winRate}%`}</strong></div>
    </div>
  );
}

export default function StrategiesPage() {
  const bot = usePoll<Bot>("/api/bot", 30_000);
  const meta = usePoll<Meta>("/api/meta", 0);
  const runs = usePoll<Run[]>("/api/runs?kind=backtest&limit=200", 0);
  const auto = usePoll<AccountTrade[]>("/api/trades?source=auto&limit=1000", 60_000);
  const b = bot.data;

  const autoTrades = auto.data ?? [];
  const statsFor = (names: readonly string[]) => stats(autoTrades.filter((t) => names.includes(t.strategy)));
  // runs come newest first, so the first match is the latest backtest
  const latest = (name: string) => runs.data?.find((r) => r.strategy === name && r.metrics);

  return (
    <>
      <div className="page-head"><h1>Strategies</h1></div>
      {(bot.error || meta.error) && <div className="alert">Can&apos;t reach the backend: {bot.error || meta.error}</div>}

      <h2 className="section-title">Live paper test</h2>
      <section className="card">
        <h2>🏁 Strategy race</h2>
        <ShadowAccounts aiTrades={autoTrades} />
      </section>

      <h2 className="section-title">Live in Auto mode</h2>
      {b && AUTO.map((a) => (
        <section key={a.key} className="card">
          <div className="row-between">
            <h2>{a.title}</h2>
            <span className={`pill ${b[a.key] ? "long" : ""}`}>{b[a.key] ? "ON" : "OFF"}</span>
          </div>
          <p className="small">{a.how}</p>
          <div className="kv-chips">
            <span>{b.lots} lot / trade</span>
            <span className="up">Target {b[a.target]}%</span>
            <span className="down">Stop {b[a.stop]}%</span>
            <span>Hold ≤ {b.max_hold_minutes}m</span>
          </div>
          <LiveStats s={statsFor(a.strategies)} />
          <div className="link-row">
            <Link href="/trading" className="btn ghost">{b[a.key] ? "See trades" : "Turn on"}</Link>
            <Link href="/settings" className="btn ghost">Edit rules</Link>
          </div>
        </section>
      ))}

      <h2 className="section-title">Rule-based strategies</h2>
      <p className="muted small">
        Classic futures strategies you can replay on past index data with full charges. Both also run in the live paper test above.
      </p>
      {(meta.data?.strategies ?? []).map((s) => {
        const g = GUIDE[s.name];
        const r = latest(s.name);
        const m = r?.metrics;
        const beat = m && m.benchmark_return_pct != null ? m.total_return_pct - m.benchmark_return_pct : null;
        return (
          <section key={s.name} className="card">
            <h2>{g ? `${g.icon} ${g.title}` : s.name}</h2>
            <p className="small">{g?.how ?? s.description}</p>
            {g && (
              <ul className="small strat-fit">
                <li><span className="up">Works on:</span> {g.good}</li>
                <li><span className="down">Struggles on:</span> {g.bad}</li>
              </ul>
            )}
            {Object.keys(s.default_params).length > 0 && (
              <div className="kv-chips">
                {Object.entries(s.default_params).map(([k, v]) => <span key={k}>{k.replace(/_/g, " ")} {v}</span>)}
              </div>
            )}
            {m ? (
              <>
                <p className="muted small">
                  Last backtest: {r.symbols.join(", ")} · {r.interval} · {r.period} ·{" "}
                  <Link href={`/runs/${r.id}`}>details</Link>
                </p>
                <div className="mini-stats">
                  <div><span className="muted small">Return</span><strong className={tone(m.total_return_pct)}>{pct(m.total_return_pct)}</strong></div>
                  <div><span className="muted small">vs buy & hold</span><strong className={tone(beat)}>{pct(beat)}</strong></div>
                  <div><span className="muted small">Win rate</span><strong>{m.win_rate_pct == null ? "–" : `${m.win_rate_pct}%`}</strong></div>
                  <div><span className="muted small">Trades</span><strong>{m.num_trades}</strong></div>
                </div>
              </>
            ) : (
              <p className="muted small">Not backtested yet.</p>
            )}
            <Link href={`/backtest?strategy=${s.name}`} className="btn ghost wide center">Backtest {g?.title ?? s.name}</Link>
          </section>
        );
      })}
      {meta.data && <Link href="/runs" className="btn ghost wide center">All backtest history</Link>}

      <section className="card">
        <h2>📚 What the numbers mean</h2>
        <ul className="small">
          <li><strong>Win rate</strong>: the share of trades that made money. You can win 70% and still lose money if the losses are bigger than the wins.</li>
          <li><strong>vs buy &amp; hold</strong>: the strategy&apos;s return minus what you&apos;d have made just buying the index and holding (without leverage). Below 0 means doing nothing was better.</li>
          <li><strong>Profit factor</strong>: total profits ÷ total losses. Above 1.0 means profitable overall.</li>
          <li><strong>Max drawdown</strong>: the biggest fall from a high point, i.e. the worst stretch you&apos;d have to sit through.</li>
          <li><strong>Charges</strong>: brokerage, STT, exchange fee, SEBI fee, stamp duty and GST, all included in every result.</li>
        </ul>
      </section>
    </>
  );
}
