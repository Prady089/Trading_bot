"use client";

import { useState } from "react";
import type { Payoff } from "@/lib/api";
import { usePoll } from "@/lib/hooks";
import { num, signedMoney, tone } from "@/lib/format";

const W = 400, H = 190, L = 4, R = 58, T = 16, B = 18;
const short = (v: number) => {
  const a = Math.abs(v), s = v < 0 ? "−" : v > 0 ? "+" : "";
  return `${s}₹${a >= 100_000 ? `${(a / 100_000).toFixed(1)}L` : a >= 1000 ? `${(a / 1000).toFixed(1)}k` : a.toFixed(0)}`;
};

/** Profit or loss across index levels: at expiry (solid) and if the index moved there right now (dashed). */
export default function PayoffChart({ path }: { path: string }) {
  const { data, error } = usePoll<Payoff>(path, 30_000);
  const [hover, setHover] = useState<number | null>(null);
  if (!data) return <div className="empty">{error ? `Payoff unavailable: ${error}` : "Drawing payoff…"}</div>;

  const p = data.points, hasNow = p[0].now != null;
  const all = p.flatMap((d) => (d.now == null ? [d.expiry] : [d.expiry, d.now])).concat(0);
  const lo = Math.min(...all), hi = Math.max(...all), a = p[0].level, z = p[p.length - 1].level;
  const x = (v: number) => L + ((v - a) / (z - a)) * (W - L - R);
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  const path_ = (k: "expiry" | "now") => p.map((d, i) => `${i ? "L" : "M"}${x(d.level).toFixed(1)},${y(d[k] ?? 0).toFixed(1)}`).join("");
  const area = `${path_("expiry")}L${x(z)},${y(0)}L${x(a)},${y(0)}Z`;
  const nearest = (lvl: number) => p.reduce((m, d, i) => (Math.abs(d.level - lvl) < Math.abs(p[m].level - lvl) ? i : m), 0);
  const i = hover ?? nearest(data.spot), at = p[i];
  const id = path.replace(/\W/g, "");
  const ticks = [hi, 0, lo].filter((v, n, arr) => arr.findIndex((o) => Math.abs(y(o) - y(v)) < 11) === n);

  return (
    <div className="chart payoff">
      <div className="small chart-readout">
        Index at <strong>{num(at.level, 0)}</strong> ({(at.level / data.spot - 1) * 100 >= 0 ? "+" : ""}{((at.level / data.spot - 1) * 100).toFixed(1)}%)
        <div className="legend">
          <span><i className="key expiry" />{hasNow ? "At expiry" : "Profit / loss"} <strong className={tone(at.expiry)}>{signedMoney(at.expiry)}</strong></span>
          {hasNow && <span><i className="key now" />Right now <strong className={tone(at.now)}>{signedMoney(at.now)}</strong></span>}
        </div>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0} aria-label="Profit and loss by index level. Use arrow keys to inspect."
        onPointerLeave={() => setHover(null)} onBlur={() => setHover(null)}
        onKeyDown={(e) => {
          const d = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0;
          if (d) { e.preventDefault(); setHover(Math.max(0, Math.min(p.length - 1, i + d))); }
        }}
        onPointerMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          setHover(nearest(a + ((((e.clientX - r.left) / r.width) * W - L) / (W - L - R)) * (z - a)));
        }}>
        <clipPath id={`${id}u`}><rect x={0} y={0} width={W} height={y(0)} /></clipPath>
        <clipPath id={`${id}d`}><rect x={0} y={y(0)} width={W} height={H} /></clipPath>
        <path d={area} className="gain" clipPath={`url(#${id}u)`} />
        <path d={area} className="loss" clipPath={`url(#${id}d)`} />
        {ticks.map((v) => <text key={v} x={W - R + 5} y={y(v) + 3} className="axis">{short(v)}</text>)}
        <line x1={L} x2={W - R} y1={y(0)} y2={y(0)} className="zero" />
        <line x1={x(data.spot)} x2={x(data.spot)} y1={T} y2={H - B} className="grid" />
        <text x={x(data.spot)} y={10} textAnchor="middle" className="axis">now {num(data.spot, 0)}</text>
        {hasNow && <path d={path_("now")} className="line now" />}
        <path d={path_("expiry")} className="line expiry" />
        {data.breakevens.filter((b) => b > a && b < z).map((b) => <circle key={b} cx={x(b)} cy={y(0)} r={4} className="dot" />)}
        {hover != null && <line x1={x(at.level)} x2={x(at.level)} y1={T} y2={H - B} className="chart-cursor" />}
        <text x={L} y={H - 4} className="axis">{num(a, 0)}</text>
        <text x={W - R} y={H - 4} textAnchor="end" className="axis">{num(z, 0)}</text>
      </svg>
      <p className="muted small">
        Dots mark break-even{data.breakevens.length > 0 && <>: {data.breakevens.map((b) => num(b, 0)).join(" and ")}</>}. Before charges.
        {hasNow && (data.priced_by === "nse" ? " From NSE option prices." : " Estimated option prices.")}
      </p>
      <details className="small">
        <summary>Show as table</summary>
        <table>
          <thead><tr><th>Index</th><th className="r">{hasNow ? "At expiry" : "P&L"}</th>{hasNow && <th className="r">Right now</th>}</tr></thead>
          <tbody>
            {p.filter((_, n) => n % 6 === 0 || n === p.length - 1).map((d) => (
              <tr key={d.level}><td>{num(d.level, 0)}</td><td className="r">{signedMoney(d.expiry)}</td>{hasNow && <td className="r">{signedMoney(d.now)}</td>}</tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
