"use client";

import { useEffect, useState } from "react";
import PriceChart from "@/components/PriceChart";
import { api, type USPlan, type USStock } from "@/lib/api";
import { nyTime, pct, tone, usd } from "@/lib/format";

function stateText(s: USStock): string {
  const hi = usd(s.range_high);
  switch (s.state) {
    case "triggered": return `▲ Broke above ${hi} at ${nyTime(s.triggered_at!).split(", ").pop()}`;
    case "waiting": return `Waiting for a close above ${hi}`;
    case "forming": return "First 15 minutes still forming";
    case "expired": return "No breakout today";
    case "no data": return "First 15 minutes of prices missing today";
    default: return `Last price ${nyTime(s.as_of)}`;
  }
}

/** One US stock: its breakout status, and when opened a chart, a plan with odds, and Buy. */
export default function USStockCard({ s, onTraded }: { s: USStock; onTraded: (msg: string, ok: boolean) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`pick ${open ? "open" : ""}`}>
      <button className="pick-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="pick-main">
          <span><span className="pick-sym">{s.symbol}</span> <span className="muted small">{s.name}</span></span>
          <span className={`small ${s.state === "triggered" ? "up" : "muted"}`}>{stateText(s)}</span>
        </span>
        <span className="pick-pred"><strong>{usd(s.price)}</strong><span className={`small ${tone(s.change_pct)}`}>{pct(s.change_pct)}</span></span>
      </button>
      {open && <Order s={s} onTraded={onTraded} />}
    </div>
  );
}

function Order({ s, onTraded }: { s: USStock; onTraded: (msg: string, ok: boolean) => void }) {
  const [stop, setStop] = useState("");
  const [target, setTarget] = useState("");
  const [plan, setPlan] = useState<USPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Re-plan when the price moves or a number is typed. A late answer to an older question is dropped.
  useEffect(() => {
    let current = true;
    const id = setTimeout(async () => {
      const q = new URLSearchParams();
      if (Number(stop) > 0) q.set("stop", stop);
      if (Number(target) > 0) q.set("target", target);
      try {
        const p = await api<USPlan>(`/api/us/plan/${s.symbol}?${q}`);
        if (current) { setPlan(p); setError(null); }
      } catch (e) {
        if (current) { setPlan(null); setError((e as Error).message); }
      }
    }, 300);
    return () => { current = false; clearTimeout(id); };
  }, [s.symbol, s.price, s.as_of, stop, target]);

  const buy = async () => {
    setBusy(true);
    try {
      const r = await api<USPlan>("/api/us/orders", {
        method: "POST",
        body: JSON.stringify({ symbol: s.symbol, stop: Number(stop) || null, target: Number(target) || null }),
      });
      onTraded(`Bought ${r.qty} ${s.symbol} at about ${usd(r.price)}`, true);
    } catch (e) {
      onTraded((e as Error).message, false);
    } finally {
      setBusy(false);
    }
  };

  const o = plan?.odds;
  return (
    <div className="order">
      <PriceChart underlying={s.symbol} name={s.name} path={`/api/us/chart/${s.symbol}`} time={nyTime} />
      <div className="split">
        <label className="small muted">Stop ($)
          <input type="number" step="0.01" value={stop} placeholder={plan ? plan.stop.toFixed(2) : ""} onChange={(e) => setStop(e.target.value)} /></label>
        <label className="small muted">Target ($)
          <input type="number" step="0.01" value={target} placeholder={plan ? plan.target.toFixed(2) : ""} onChange={(e) => setTarget(e.target.value)} /></label>
      </div>
      {error && <p className="small warn-text">{error}</p>}
      {plan && plan.qty > 0 && (
        <p className="small">
          <strong>{plan.qty} share{plan.qty > 1 ? "s" : ""}</strong> for {usd(plan.cost)} (set by: {plan.decided_by}).
          At the stop you lose about <strong className="down">{usd(plan.max_loss)}</strong>, at the target you make
          about <strong className="up">{usd(plan.target_profit)}</strong>.
        </p>
      )}
      {o && (
        <div className="model-note small">
          <strong>Odds, from {o.replays.toLocaleString("en-US")} replays of this stock&apos;s last 60 days</strong>
          <div className="mini-stats">
            <div><span className="muted small">Target first</span><strong>{o.target_pct}%</strong></div>
            <div><span className="muted small">Stop first</span><strong>{o.stop_pct}%</strong></div>
            <div><span className="muted small">Neither</span><strong>{o.neither_pct}%</strong></div>
          </div>
          <p>Average result per share after costs: <strong className={tone(o.avg_net_per_share)}>{usd(o.avg_net_per_share)}</strong>. This is a
            shuffle of past moves, not a prediction.</p>
        </div>
      )}
      {s.record.trades > 0 && (
        <p className="muted small">The breakout rule on {s.symbol}: {s.record.trades} past trades, {s.record.win_rate_pct}% made money,
          average {s.record.avg_return_pct?.toFixed(3)}% after costs.</p>
      )}
      {plan?.blocked && <p className="small warn-text">{plan.blocked}</p>}
      <button className="btn buy wide" disabled={busy || !plan || !!plan.blocked} onClick={buy}>
        {busy ? "Buying…" : `Buy ${plan && plan.qty > 0 ? `${plan.qty} ` : ""}${s.symbol} (practice)`}
      </button>
    </div>
  );
}
