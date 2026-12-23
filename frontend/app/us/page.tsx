"use client";

import { useState } from "react";
import SafetyControls from "@/components/SafetyControls";
import USStockCard from "@/components/USStockCard";
import { useToast } from "@/components/Toast";
import { api, type USBoard, type USSettings } from "@/lib/api";
import { usePoll } from "@/lib/hooks";
import { nyTime, pct, signedUsd, tone, usd } from "@/lib/format";

const LIMITS: { key: "max_loss" | "max_daily_loss" | "max_trades"; label: string; help: string }[] = [
  { key: "max_loss", label: "Most to lose on one trade ($)", help: "Decides how many shares are bought." },
  { key: "max_daily_loss", label: "Most to lose in a day ($)", help: "Counts losses so far plus what open trades could still lose." },
  { key: "max_trades", label: "Trades per day", help: "Yours and Auto's together." },
];

export default function USPage() {
  const board = usePoll<USBoard>("/api/us/board", 15_000);
  const { show, node: toast } = useToast();
  const [busy, setBusy] = useState(false);
  const b = board.data;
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
    const v = window.prompt("Start the US account again with how many dollars? Open US trades are dropped. The NIFTY account is not touched.",
      String(b?.account.initial_capital ?? 10000));
    if (v == null) return;
    const capital = Number(v);
    if (!Number.isFinite(capital) || capital < 100) return show("Enter an amount of at least 100", false);
    send("/api/us/reset", "POST", { capital }, "US account restarted");
  };

  if (!b) {
    return <><div className="page-head"><h1>US stocks</h1></div>
      {board.error ? <div className="alert">Can&apos;t reach the backend: {board.error}</div> : <div className="empty">Loading US prices…</div>}</>;
  }
  const a = b.account, r = b.record;

  return (
    <>
      <div className="page-head">
        <h1>US stocks</h1>
        <span className={`chip ${b.market.open ? "on" : ""}`}>{b.market.open ? "● US open" : "US closed"}</span>
      </div>
      {board.error && <div className="alert">Can&apos;t reach the backend: {board.error}</div>}
      {b.error && <div className="alert">{b.error}. Retrying.</div>}

      <section className="card">
        <div className="muted small">Practice account, simulated dollars</div>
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

      <SafetyControls us open={b.positions.length} killed={b.killed} onDone={done} />

      <section className="card">
        <h2>The rule: first 15-minute breakout</h2>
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
          <button className="btn ghost wide" disabled={busy} onClick={reset}>Restart US account</button>
        </details>
      </section>

      {b.positions.length > 0 && (
        <section className="card">
          <h2>Open US trades</h2>
          <ul className="list">
            {b.positions.map((p) => (
              <li key={p.symbol} className="list-row">
                <div className="list-main">
                  <div><strong>{p.symbol}</strong> <span className="pill">{p.qty} SHARE{p.qty > 1 ? "S" : ""}</span> <span className="pill">{p.source.toUpperCase()}</span></div>
                  <div className="muted small">{usd(p.entry_price)} → {usd(p.last_price)} · {nyTime(p.entry_ts)} NY</div>
                  <div className="muted small">Stop {usd(p.stop)} · Target {usd(p.target)}</div>
                </div>
                <div className="list-side">
                  <div className={`strong ${tone(p.unrealized_pnl)}`}>{signedUsd(p.unrealized_pnl)}</div>
                  <div className={`small ${tone(p.unrealized_pct)}`}>{pct(p.unrealized_pct)}</div>
                  <button className="btn tiny" disabled={busy} onClick={() => sell(p.symbol)}>Sell</button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      <h2 className="section-title">Stocks</h2>
      {b.stocks.length === 0 && <div className="empty">Loading US prices…</div>}
      {b.stocks.map((s) => <USStockCard key={s.symbol} s={s} onTraded={done} />)}

      <section className="card">
        <h2>Closed US trades</h2>
        {b.trades.length === 0 ? <div className="empty">No closed US trades yet.</div> : (
          <ul className="list">
            {b.trades.map((t) => (
              <li key={t.id} className="list-row">
                <div className="list-main">
                  <div><strong>{t.symbol}</strong> <span className="pill">{t.qty} SHARE{t.qty > 1 ? "S" : ""}</span> <span className="pill">{(t.source || "").toUpperCase()}</span></div>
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
