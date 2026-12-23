"use client";

import { useState } from "react";
import Link from "next/link";
import IndexCard from "@/components/IndexCard";
import ModelNote from "@/components/ModelNote";
import PositionList from "@/components/PositionList";
import SafetyControls from "@/components/SafetyControls";
import TradeList from "@/components/TradeList";
import { useToast } from "@/components/Toast";
import { api, type AccountTrade, type AutoSwitch, type BoardRow, type Bot, type Portfolio, type ScannerResult, type Status } from "@/lib/api";
import { usePoll } from "@/lib/hooks";
import { GROUP_LABEL, istTime, money } from "@/lib/format";

const SWITCHES: { key: AutoSwitch; label: string; help: string }[] = [
  { key: "auto_futures", label: "Futures", help: "Buys or sells the index future." },
  { key: "auto_options_buy", label: "Buy options", help: "Buys a call or a put. Loss is limited to the premium." },
  { key: "auto_spreads", label: "Spreads", help: "Opens the best defined-risk spread for the forecast direction." },
];

export default function TradingPage() {
  const scan = usePoll<ScannerResult>("/api/scanner", 30_000);
  const board = usePoll<BoardRow[]>("/api/board", 30_000);
  const bot = usePoll<Bot>("/api/bot", 0);
  const status = usePoll<Status>("/api/status", 30_000);
  const pf = usePoll<Portfolio>("/api/portfolio", 15_000);
  const trades = usePoll<AccountTrade[]>("/api/trades?limit=10", 15_000);
  const { show, node: toast } = useToast();
  const [switching, setSwitching] = useState(false);

  const b = bot.data;
  const st = status.data;
  const s = scan.data;
  const marketOpen = !!st?.market_open;
  const anyAuto = !!b && SWITCHES.some((x) => b[x.key]);

  const reloadAll = () => { pf.reload(); board.reload(); trades.reload(); status.reload(); };

  const toggle = async (key: AutoSwitch, label: string, on: boolean) => {
    setSwitching(true);
    try {
      await api<Bot>("/api/bot", { method: "PUT", body: JSON.stringify({ [key]: on }) });
      await bot.reload();
      show(`Auto ${label.toLowerCase()} ${on ? "ON" : "OFF"}`, true);
      setTimeout(reloadAll, 3000);
    } catch (e) {
      show((e as Error).message, false);
    } finally {
      setSwitching(false);
    }
  };

  const refresh = async () => {
    try {
      await api("/api/scanner/refresh", { method: "POST" });
      show("Making a fresh forecast…", true);
      setTimeout(() => { scan.reload(); board.reload(); }, 25_000);
    } catch (e) {
      show((e as Error).message, false);
    }
  };

  return (
    <>
      <div className="page-head">
        <h1>Trading</h1>
        <button className="btn tiny" onClick={refresh} disabled={s?.refreshing}>{s?.refreshing ? "Forecasting…" : "Refresh"}</button>
      </div>
      {(board.error || bot.error) && <div className="alert">Can&apos;t reach the backend: {board.error || bot.error}</div>}

      <SafetyControls open={pf.data?.positions.length ?? 0} killed={!!st?.killed}
        onDone={(m, ok) => { show(m, ok); bot.reload(); reloadAll(); }} />

      <section className={`card ${anyAuto ? "auto-card" : ""}`}>
        <div className="row-between">
          <h2>🤖 Auto mode</h2>
          <Link href="/settings" className="small">Edit rules →</Link>
        </div>
        <p className="small muted">
          Every 15 minutes the bot looks at both indices. It opens a trade only if the forecast would still make money after
          slippage and charges, so many days it may not trade at all.
        </p>
        <div className="settings-list">
          {SWITCHES.map((x) => (
            <label key={x.key} className="setting">
              <span className="setting-text"><span className="strong">{x.label}</span><span className="muted small">{x.help}</span></span>
              <input type="checkbox" className="switch" checked={!!b?.[x.key]} disabled={!b || switching || !!st?.killed}
                onChange={(e) => toggle(x.key, x.label, e.target.checked)} />
            </label>
          ))}
        </div>
        {anyAuto && !marketOpen && <p className="small warn-text">Market is closed. The bot resumes on the next trading day.</p>}
        {st?.halted && <p className="small warn-text">Paused for today: daily loss limit reached.</p>}
        {anyAuto && (st?.auto_decisions.length ?? 0) > 0 && (
          <details className="model-note">
            <summary>Last look at {istTime(st!.auto_decisions[0].ts)}: {st!.auto_decisions.filter((d) => d.entered).length} trade(s) opened</summary>
            <ul className="small">
              {st!.auto_decisions.map((d) => (
                <li key={d.underlying + d.group}><strong>{d.underlying} {GROUP_LABEL[d.group].toLowerCase()}</strong>: {d.reason}</li>
              ))}
            </ul>
          </details>
        )}
      </section>

      {pf.data && pf.data.positions.length > 0 && (
        <section className="card">
          <h2>Open positions</h2>
          <PositionList positions={pf.data.positions} onChange={(m, ok) => { show(m, ok); reloadAll(); }} />
        </section>
      )}

      {b && board.data ? board.data.map((row) => (
        <IndexCard key={row.underlying} row={row} bot={b} free={pf.data?.free_margin ?? 0} marketOpen={marketOpen}
          onTraded={(m, ok) => { show(m, ok); reloadAll(); }} />
      )) : !board.error && <div className="empty">Loading index prices…</div>}

      <p className="muted small">
        &quot;NSE&quot; option prices are the latest traded prices, adjusted for the index move since then. &quot;Estimated&quot; ones are calculated from India VIX and can be far off.
      </p>
      {s && !s.ready && <p className="muted small">{s.error ? `Forecast error: ${s.error}` : "First forecast is being prepared (about 20 seconds)…"}</p>}
      {s?.model && <ModelNote m={s.model} />}

      <section className="card">
        <div className="row-between"><h2>Latest closed trades</h2><Link href="/portfolio" className="small">All trades →</Link></div>
        <TradeList trades={trades.data ?? []} />
      </section>
      {pf.data && <p className="muted small center">Free margin {money(pf.data.free_margin)} · simulated money only</p>}
      {toast}
    </>
  );
}
