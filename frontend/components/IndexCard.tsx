"use client";

import { useState } from "react";
import PayoffChart from "@/components/PayoffChart";
import PriceChart from "@/components/PriceChart";
import { api, type AccountPosition, type Bot, type BoardRow, type Group, type Structure } from "@/lib/api";
import { GROUP_LABEL, istTime, money, num, pct, signedMoney, tone } from "@/lib/format";

const GROUPS: Group[] = ["futures", "options_buy", "spreads", "options_sell"];
const VIEW = { 1: "▲ rises", [-1]: "▼ falls", 0: "↔ stays put" } as Record<number, string>;

/** One index: its 1h forecast, and every future / option / spread you can open on it. */
export default function IndexCard({
  row, bot, free, marketOpen, onTraded,
}: {
  row: BoardRow;
  bot: Bot;
  free: number;
  marketOpen: boolean;
  onTraded: (msg: string, ok: boolean) => void;
}) {
  const [group, setGroup] = useState<Group>("futures");
  const [open, setOpen] = useState<string | null>(null);
  const groups = GROUPS.filter((g) => g !== "options_sell" || bot.allow_naked_selling);
  const list = row.structures.filter((s) => s.group === group);
  const expiry = new Date(`${row.expiry}T00:00:00+05:30`)
    .toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" });

  return (
    <section className="card">
      <div className="row-between">
        <div>
          <h2>{row.name}</h2>
          <div className="small">
            <strong>{num(row.spot)}</strong> <span className={tone(row.change_today_pct)}>{pct(row.change_today_pct)}</span>
          </div>
        </div>
        <div className="pick-pred">
          <span className={`pred ${tone(row.predicted_return_pct)}`}>
            {row.predicted_return_pct == null ? "–" : `${row.predicted_return_pct > 0 ? "+" : ""}${row.predicted_return_pct.toFixed(3)}%`}
          </span>
          <span className="muted small">forecast, next 1h</span>
        </div>
      </div>
      <p className="muted small">
        Lot {row.lot_size} · options expire {expiry} · India VIX {num(row.vix)} · price at {row.as_of ? istTime(row.as_of) : "–"}
      </p>
      {row.signals.length > 0 && <div className="tags">{row.signals.map((t) => <span key={t} className="tagchip">{t}</span>)}</div>}

      <PriceChart underlying={row.underlying} name={row.name} />

      <div className="segmented small-seg" role="tablist" aria-label={`${row.name} instruments`}>
        {groups.map((g) => (
          <button key={g} role="tab" aria-selected={g === group} className={g === group ? "on" : ""}
            onClick={() => { setGroup(g); setOpen(null); }}>{GROUP_LABEL[g]}</button>
        ))}
      </div>
      {list.length === 0 && (
        <div className="empty">{row.spot == null ? "No price available right now." : "Option prices need India VIX, which is unavailable right now."}</div>
      )}
      {group !== "futures" && list.length > 0 && (
        <p className="small">
          {list.every((s) => s.priced_by === "nse") && row.option_prices_at
            ? <><span className="pill long">NSE PRICES</span> <span className="muted">from {istTime(row.option_prices_at)}</span></>
            : <><span className="pill">ESTIMATED PRICES</span> <span className="muted">NSE option prices aren&apos;t available right now</span></>}
        </p>
      )}
      {list.map((s) => (
        <StructureRow key={s.strategy} s={s} row={row} bot={bot} free={free} marketOpen={marketOpen}
          open={open === s.strategy} onToggle={() => setOpen(open === s.strategy ? null : s.strategy)}
          onTraded={(m, ok) => { if (ok) setOpen(null); onTraded(m, ok); }} />
      ))}
    </section>
  );
}

function StructureRow({
  s, row, bot, free, marketOpen, open, onToggle, onTraded,
}: {
  s: Structure; row: BoardRow; bot: Bot; free: number; marketOpen: boolean; open: boolean;
  onToggle: () => void; onTraded: (msg: string, ok: boolean) => void;
}) {
  const fut = s.group === "futures";
  const [defSl, defTp] = fut ? [bot.futures_stop_pct, bot.futures_target_pct]
    : s.group === "options_buy" ? [bot.option_stop_pct, bot.option_target_pct]
    : [bot.spread_stop_pct, bot.spread_target_pct];
  const [lots, setLots] = useState("1");
  const [sl, setSl] = useState(String(defSl));
  const [tp, setTp] = useState(String(defTp));
  const [busy, setBusy] = useState(false);

  const n = Math.max(0, Math.floor(Number(lots) || 0));
  const x = (v: number) => (v / s.lots) * n;
  const base = fut ? (row.spot ?? 0) * s.qty : Math.abs(s.net_premium ?? 0);
  const premium = s.net_premium ?? 0;

  const order = async () => {
    setBusy(true);
    try {
      const r = await api<{ position: AccountPosition; market_open: boolean }>("/api/orders", {
        method: "POST",
        body: JSON.stringify({
          underlying: row.underlying, strategy: s.strategy, lots: n,
          stop_pct: Number(sl) || null, target_pct: Number(tp) || null,
        }),
      });
      onTraded(`Opened ${r.position.label}, ${n} lot(s)${r.market_open ? "" : " (practice fill)"}`, true);
    } catch (e) {
      onTraded((e as Error).message, false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`pick ${open ? "open" : ""}`}>
      <button className="pick-head" onClick={onToggle} aria-expanded={open}>
        <span className="pick-main">
          <span className="pick-sym">{s.title}</span>
          <span className="muted small">Profits if index {VIEW[s.view]}</span>
          <span className="muted small">
            {fut ? `Margin ${money(s.margin)}` : `${premium > 0 ? "Pay" : "Receive"} ${money(Math.abs(premium))} · margin ${money(s.margin)}`}
          </span>
        </span>
        <span className="pick-pred">
          <span className={`strong ${tone(s.expected_profit)}`}>{signedMoney(s.expected_profit)}</span>
          <span className="muted small">if forecast is right</span>
        </span>
      </button>
      {open && (
        <div className="order">
          <p className="small">{s.how}</p>
          <ul className="small">
            {s.legs.map((l) => <li key={l.label + l.side}>{l.side > 0 ? "Buy" : "Sell"} {l.label} @ {num(l.entry_price)}</li>)}
          </ul>
          {n > 0 && <PayoffChart path={`/api/payoff?underlying=${row.underlying}&strategy=${s.strategy}&lots=${n}`} />}
          <div className="order-grid">
            <label>Lots<input type="number" inputMode="numeric" min="1" step="1" value={lots} onChange={(e) => setLots(e.target.value)} /></label>
            <label>Stop %<input type="number" inputMode="decimal" min="0" value={sl} onChange={(e) => setSl(e.target.value)} /></label>
            <label>Target %<input type="number" inputMode="decimal" min="0" value={tp} onChange={(e) => setTp(e.target.value)} /></label>
          </div>
          <p className="muted small">
            Stop and target are % of {fut ? "the index price" : "the premium"}: stop at about{" "}
            <span className="down">−{money((x(base) * (Number(sl) || 0)) / 100)}</span>, target about{" "}
            <span className="up">+{money((x(base) * (Number(tp) || 0)) / 100)}</span>. 0 = none.
          </p>
          <div className="kv-chips">
            <span>Margin {money(x(s.margin))}</span>
            <span>Costs {money(x(s.round_trip_cost))}</span>
            <span className="up">Max profit {s.max_profit == null ? "no cap" : money(x(s.max_profit))}</span>
            <span className="down">Max loss {s.max_loss == null ? "no cap" : money(x(s.max_loss))}</span>
          </div>
          {s.group === "options_sell" && <p className="small warn-text">Selling an option without a hedge can lose far more than the premium received.</p>}
          {x(s.margin) > free && <p className="small warn-text">Needs more margin than the {money(free)} you have free.</p>}
          {!marketOpen && <p className="muted small">Market closed: fills at the last traded price.</p>}
          <button className={`btn wide ${s.view < 0 ? "sell" : "buy"}`} disabled={busy || n < 1} onClick={order}>
            {busy ? "Placing…" : `${s.title}, ${n} lot(s)`}
          </button>
        </div>
      )}
    </div>
  );
}
