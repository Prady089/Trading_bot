"use client";

import { useState } from "react";
import SafetyControls from "@/components/SafetyControls";
import USStockCard from "@/components/USStockCard";
import { useToast } from "@/components/Toast";
import { api, type USBoard, type USSettings } from "@/lib/api";
import { usePoll, useTradeLink } from "@/lib/hooks";
import { nyTime, pct, signedUsd, tone, usd } from "@/lib/format";

const LIMITS: { key: "max_loss" | "max_daily_loss" | "max_trades"; label: string; help: string }[] = [
  { key: "max_loss", label: "Most to lose on one trade ($)", help: "Decides how many shares are bought." },
  { key: "max_daily_loss", label: "Most to lose in a day ($)", help: "Counts losses so far plus what open trades could still lose." },
  { key: "max_trades", label: "Trades per day", help: "Yours and Auto's together." },
];

/** Why nothing is open right now. */
function idleReason(b: USBoard): string {
  if (b.killed) return "The kill switch is on, so nothing new is bought.";
  if (!b.market.open) return `The US market is closed. It opens ${nyTime(b.market.next_open)} New York time.`;
  if (!b.settings.auto) return "The breakout bot is off.";
  if (b.account.trades_today >= b.settings.max_trades) return `The breakout bot has used today's ${b.settings.max_trades} trades.`;
  if (b.stocks.some((s) => s.state === "forming")) return "Waiting for the first 15 minutes to finish.";
  const w = b.stocks.filter((s) => s.state === "waiting").map((s) => s.symbol);
  return w.length ? `The breakout bot is waiting for ${w.join(", ")} to break out.` : "No more breakouts to wait for today.";
}

export default function USPage() {
  const board = usePoll<USBoard>("/api/us/board", 15_000);
  const { show, node: toast } = useToast();
  const [busy, setBusy] = useState(false);
  const b = board.data;
  useTradeLink(!!b);
  const done = (m: string, ok: boolean) => { show(m, ok); board.reload(); };

  const send = async (path: string, method: string, body: object, msg: string) => {
    setBusy(true);
    try {
      await api(path, { method, body: JSON.stringify(body) });
      done(msg, true);
    } catch (e) {
      done((e as Error).message, false);
    } finally {
      setBusy(false);
    }
  };
  const save = (patch: Partial<USSettings>, msg: string) => send("/api/us/settings", "PUT", patch, msg);

  const sell = async (symbol: string) => {
    setBusy(true);
    try {
      const r = await api<{ net_pnl: number }>(`/api/us/positions/${symbol}/close`, { method: "POST" });
      done(`Sold ${symbol}: ${signedUsd(r.net_pnl)}`, true);
    } catch (e) {
      done((e as Error).message, false);
    } finally {
      setBusy(false);
    }
  };

  const reset = () => {
    const v = window.prompt("Start the breakout account again with how many dollars? Its open trades are dropped. The other accounts are not touched.",
      String(b?.account.initial_capital ?? 10000));
    if (v == null) return;
    const capital = Number(v);
    if (!Number.isFinite(capital) || capital < 100) return show("Enter an amount of at least 100", false);
    send("/api/us/reset", "POST", { capital }, "Breakout account restarted");
  };

  if (!b) {
    return <><div className="page-head"><h1>US stocks</h1></div>
      {board.error ? <div className="alert">Can&apos;t reach the backend: {board.error}</div> : <div className="empty">Loading US prices…</div>}</>;
  }
  const a = b.account, r = b.record, t = b.trend;
  const positions = [...b.positions, ...t.positions];
  const closed = [...b.trades.map((x) => ({ ...x, key: `b${x.id}` })), ...t.trades.map((x) => ({ ...x, source: "200-day", key: x.symbol + x.exit_ts }))]
    .sort((x, y) => Date.parse(y.exit_ts) - Date.parse(x.exit_ts));
  const race = [
    { name: "Breakout bot", value: a.equity, start: a.initial_capital, ret: a.total_return_pct },
    { name: "200-day bot", value: t.value, start: t.initial_capital, ret: t.return_pct },
    { name: "Just holding SPY and QQQ", value: t.hold_value, start: t.initial_capital, ret: t.hold_return_pct },
  ];

  return (
    <>
      <div className="page-head">
        <h1>US stocks</h1>
        <span className={`chip ${b.market.open ? "on" : ""}`}>{b.market.open ? "● US open" : "US closed"}</span>
      </div>
      {board.error && <div className="alert">Can&apos;t reach the backend: {board.error}</div>}
      {b.error && <div className="alert">{b.error}. Retrying.</div>}

      <section className="card">
        <div className="muted small">Breakout bot and your own trades, simulated dollars</div>
        <div className="big">{usd(a.equity)}</div>
        <div className={`small ${tone(a.total_return_pct)}`}>{pct(a.total_return_pct)} since start</div>
        <div className="mini-stats">
          <div><span className="muted small">Cash</span><strong>{usd(a.cash)}</strong></div>
          <div><span className="muted small">Open P&amp;L</span><strong className={tone(a.unrealized)}>{signedUsd(a.unrealized)}</strong></div>
          <div><span className="muted small">Trades today</span><strong>{a.trades_today} of {b.settings.max_trades}</strong></div>
        </div>
        <p className="muted small">
          {b.market.open
            ? `New York time ${nyTime(b.market.now)}. Closes at ${b.market.closes}.`
            : `Opens ${nyTime(b.market.next_open)} New York time (${new Date(b.market.next_open).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })} yours).`}
        </p>
      </section>

      <section className="card">
        <h2>Open US trades</h2>
        {positions.length === 0 ? <p className="muted small">Nothing open. {idleReason(b)}</p> : (
          <ul className="list">
            {positions.map((p) => (
              <li key={p.source + p.symbol} className="list-row">
                <div className="list-main">
                  <div><strong>{p.symbol}</strong> <span className="pill">{p.qty} SHARE{p.qty === 1 ? "" : "S"}</span> <span className="pill">{p.source.toUpperCase()}</span></div>
                  <div className="muted small">{usd(p.entry_price)} → {usd(p.last_price)} · {nyTime(p.entry_ts)} NY</div>
                  <div className="muted small">{p.stop == null ? "Held until it closes below its 200-day average" : `Stop ${usd(p.stop)} · Target ${usd(p.target)}`}</div>
                </div>
                <div className="list-side">
                  <div className={`strong ${tone(p.unrealized_pnl)}`}>{signedUsd(p.unrealized_pnl)}</div>
                  <div className={`small ${tone(p.unrealized_pct)}`}>{pct(p.unrealized_pct)}</div>
                  {p.stop != null && <button className="btn tiny" disabled={busy} onClick={() => sell(p.symbol)}>Sell</button>}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <SafetyControls us open={positions.length} killed={b.killed} onDone={done} />

      <section className="card">
        <h2>Which one is winning?</h2>
        <ul className="list">
          {race.map((x) => (
            <li key={x.name} className="list-row">
              <div className="list-main"><strong>{x.name}</strong><div className="muted small">Started with {usd(x.start)}</div></div>
              <div className="list-side"><div className="strong">{usd(x.value)}</div><div className={`small ${tone(x.ret)}`}>{pct(x.ret)}</div></div>
            </li>
          ))}
        </ul>
        {!t.started && <p className="muted small">The 200-day bot and the holding account make their first purchase at the next market open.</p>}
      </section>

      <section className="card">
        <h2>200-day bot: the slow rule</h2>
        <p className="small">Holds SPY and QQQ, half the money in each, only while they close above their average price of the last 200 days.
          Otherwise it stays in cash. It buys and sells at the next open, about 3 times a year.</p>
        {t.error && <p className="small warn-text">{t.error}. Retrying.</p>}
        <ul className="list">
          {t.funds.map((f) => (
            <li key={f.symbol} className="list-row">
              <div className="list-main"><strong>{f.symbol}</strong> <span className="pill">{f.holding ? "HOLDING" : "IN CASH"}</span>
                <div className="muted small">Now {usd(f.price)} · 200-day average {usd(f.average)}</div></div>
              <div className="list-side small">{Math.abs(f.above_pct).toFixed(1)}% {f.above_pct > 0 ? "above" : "below"}</div>
            </li>
          ))}
        </ul>
        <p className="muted small">Past test, 2013 to 2026 after costs: SPY made 10.0% a year with a worst fall of 19%. Just holding SPY made more,
          14.4% a year, but fell 34% at worst.</p>
        <label className="setting">
          <span className="setting-text"><span className="strong">200-day bot</span>
            <span className="muted small">Switching it off sells what it holds. On buys at the next open.</span></span>
          <input type="checkbox" className="switch" checked={t.on} disabled={busy || b.killed}
            onChange={(e) => {
              const on = e.target.checked;
              if (on || t.positions.length === 0 || window.confirm("Switch the 200-day bot off and sell what it holds?"))
                send("/api/us/trend", "POST", { on }, `200-day bot ${on ? "ON" : "OFF"}`);
            }} />
        </label>
      </section>

      <section className="card">
        <h2>Breakout bot: first 15 minutes</h2>
        <p className="small">
          Note the highest price of the first 15 minutes. Buy when a 5-minute candle closes above it. Stop at the middle of that
          range, target the same distance above, and sell before the close.
        </p>
        {r.trades > 0 && (
          <div className={(r.avg_return_pct ?? 0) < 0 ? "alert" : "model-note"}>
            <strong>{(r.avg_return_pct ?? 0) < 0 ? "This rule has been losing money." : "Past result."}</strong>{" "}
            {r.trades} trades from {r.first_day} to {r.last_day}: {r.win_rate_pct}% made money, average {r.avg_return_pct?.toFixed(3)}% per
            trade after costs. Costs counted: {r.slippage_pct?.toFixed(2)}% on each buy and each sell.
          </div>
        )}
        <label className="setting">
          <span className="setting-text"><span className="strong">Auto</span>
            <span className="muted small">Buys each new breakout by itself, within the limits below.</span></span>
          <input type="checkbox" className="switch" checked={b.settings.auto} disabled={busy || b.killed}
            onChange={(e) => save({ auto: e.target.checked }, `US Auto ${e.target.checked ? "ON" : "OFF"}`)} />
        </label>
        <details className="guide">
          <summary>Limits</summary>
          {LIMITS.map((l) => (
            <label key={l.key} className="setting">
              <span className="setting-text"><span className="strong">{l.label}</span><span className="muted small">{l.help}</span></span>
              <span className="setting-input">
                <input type="number" min={1} key={b.settings[l.key]} defaultValue={b.settings[l.key]} disabled={busy}
                  onBlur={(e) => {
                    const v = Number(e.target.value);
                    if (v !== b.settings[l.key]) save({ [l.key]: v }, "Saved");
                  }} />
              </span>
            </label>
          ))}
          <button className="btn ghost wide" disabled={busy} onClick={reset}>Restart breakout account</button>
        </details>
      </section>

      <h2 className="section-title">Stocks</h2>
      {b.stocks.length === 0 && <div className="empty">Loading US prices…</div>}
      {b.stocks.map((s) => <USStockCard key={s.symbol} s={s} onTraded={done} />)}

      <section className="card">
        <h2>Closed US trades</h2>
        {closed.length === 0 ? <div className="empty">No closed US trades yet.</div> : (
          <ul className="list">
            {closed.map((t) => (
              <li key={t.key} id={`t-${t.key}`} className="list-row">
                <div className="list-main">
                  <div><strong>{t.symbol}</strong> <span className="pill">{t.qty} SHARE{t.qty === 1 ? "" : "S"}</span> <span className="pill">{(t.source || "").toUpperCase()}</span></div>
                  <div className="muted small">{usd(t.entry_price)} → {usd(t.exit_price)} · {t.exit_reason}</div>
                  <div className="muted small">{nyTime(t.entry_ts)} → {nyTime(t.exit_ts)} NY</div>
                </div>
                <div className={`strong ${tone(t.net_pnl)}`}>{signedUsd(t.net_pnl)}</div>
              </li>
            ))}
          </ul>
        )}
      </section>
      <p className="muted small center">Free Yahoo prices, which can lag. Practice only: this is not connected to any broker. Taxes are not counted.</p>
      {toast}
    </>
  );
}
