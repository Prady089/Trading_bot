"use client";

import { useState } from "react";
import PayoffChart from "@/components/PayoffChart";
import { api, type AccountPosition } from "@/lib/api";
import { istTime, money, num, pct, signedMoney, tone } from "@/lib/format";

export default function PositionList({
  positions, onChange, empty = "No open positions.",
}: {
  positions: AccountPosition[];
  onChange: (msg: string, ok: boolean) => void;
  empty?: string;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [chart, setChart] = useState<string | null>(null);
  if (!positions.length) return <div className="empty">{empty}</div>;

  const close = async (p: AccountPosition) => {
    setBusy(p.id);
    try {
      const t = await api<{ net_pnl: number }>(`/api/positions/${p.id}/close`, { method: "POST" });
      onChange(`Closed ${p.label}: ${signedMoney(t.net_pnl)}`, true);
    } catch (e) {
      onChange((e as Error).message, false);
    } finally {
      setBusy(null);
    }
  };

  return (
    <ul className="list">
      {positions.map((p) => (
        <li key={p.id} className="list-row wrap">
          <div className="list-main">
            <div>
              <strong>{p.label}</strong> <span className="pill">{p.lots} LOT{p.lots > 1 ? "S" : ""}</span>{" "}
              <span className="pill">{p.source.toUpperCase()}</span>{" "}
              {p.priced_by !== "index" && <span className="pill">{p.priced_by === "nse" ? "NSE PRICE" : "ESTIMATED"}</span>}
            </div>
            {p.legs.map((l) => (
              <div key={l.label + l.side} className="muted small">
                {l.side > 0 ? "Bought" : "Sold"} {p.legs.length > 1 && `${l.label} `}@ {num(l.entry_price)} → {num(l.last_price)}
              </div>
            ))}
            <div className="muted small">
              Index {num(p.entry_spot)} → {num(p.spot)} · margin {money(p.margin)} · {istTime(p.entry_ts)}
            </div>
            <div className="muted small">
              Stop {p.stop_pnl == null ? "none" : signedMoney(p.stop_pnl)} · Target {p.target_pnl == null ? "none" : signedMoney(p.target_pnl)}
            </div>
            <button className="link small" aria-expanded={chart === p.id} onClick={() => setChart(chart === p.id ? null : p.id)}>
              {chart === p.id ? "Hide payoff" : "Show payoff"}
            </button>
          </div>
          <div className="list-side">
            <div className={`strong ${tone(p.unrealized_pnl)}`}>{signedMoney(p.unrealized_pnl)}</div>
            <div className={`small ${tone(p.unrealized_pct)}`}>{pct(p.unrealized_pct)}</div>
            <button className="btn tiny" disabled={busy === p.id} onClick={() => close(p)}>{busy === p.id ? "…" : "Close"}</button>
          </div>
          {chart === p.id && <PayoffChart path={`/api/positions/${p.id}/payoff`} />}
        </li>
      ))}
    </ul>
  );
}
