"use client";

import { useState } from "react";
import type { Candle } from "@/lib/api";
import { usePoll } from "@/lib/hooks";
import { istTime, num } from "@/lib/format";

const SPANS = [["1d", "1D"], ["5d", "5D"], ["1mo", "1M"]] as const;
const W = 400, H = 170, L = 4, R = 52, T = 8, B = 18;

/** Price candles. Rising candles are hollow and falling ones filled, so direction never depends on colour alone. */
export default function PriceChart({ underlying, name, path = `/api/chart/${underlying}`, time = istTime }: {
  underlying: string; name: string; path?: string; time?: (iso: string) => string;
}) {
  const [span, setSpan] = useState<string>("1d");
  const [hover, setHover] = useState<number | null>(null);
  const { data, error } = usePoll<Candle[]>(`${path}?span=${span}`, 15_000);
  const c = data ?? [];

  const lo = Math.min(...c.map((b) => b.low)), hi = Math.max(...c.map((b) => b.high));
  const d = hi < 1000 ? 2 : 0;   // cents matter on a share, not on an index
  const step = (W - L - R) / Math.max(c.length, 1);
  const x = (i: number) => L + step * (i + 0.5);
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  const ticks = [hi, (hi + lo) / 2, lo];
  const i = hover == null ? c.length - 1 : Math.min(hover, c.length - 1);
  const b = c[i];
  const label = (ts: string) => (span === "1d" ? time(ts).split(", ").pop() : time(ts).split(", ")[0]);

  return (
    <div className="chart price-chart">
      <div className="row-between">
        <div className="small chart-readout" aria-live="off">
          {b ? (
            <><strong>{num(b.close)}</strong> <span className="muted">
              {span === "1mo" ? label(b.ts) : time(b.ts)} · O {num(b.open, d)} H {num(b.high, d)} L {num(b.low, d)}</span></>
          ) : <span className="muted">{error ? "Chart unavailable, retrying…" : "Loading chart…"}</span>}
        </div>
        <div className="segmented small-seg" aria-label="Chart range">
          {SPANS.map(([k, t]) => (
            <button key={k} className={span === k ? "on" : ""} aria-pressed={span === k}
              onClick={() => { setSpan(k); setHover(null); }}>{t}</button>
          ))}
        </div>
      </div>
      {c.length > 1 && (
        <svg viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0}
          aria-label={`${name} candles, ${num(c[0].open)} to ${num(c[c.length - 1].close)}. Use arrow keys to inspect.`}
          onPointerLeave={() => setHover(null)} onBlur={() => setHover(null)}
          onKeyDown={(e) => {
            const move = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0;
            if (move) { e.preventDefault(); setHover(Math.max(0, Math.min(c.length - 1, i + move))); }
          }}
          onPointerMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            setHover(Math.max(0, Math.min(c.length - 1, Math.floor((((e.clientX - r.left) / r.width) * W - L) / step))));
          }}>
          {ticks.map((v) => (
            <g key={v}>
              <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} className="grid" />
              <text x={W - R + 5} y={y(v) + 3} className="axis">{num(v, d)}</text>
            </g>
          ))}
          <text x={L} y={H - 4} className="axis">{label(c[0].ts)}</text>
          <text x={W - R} y={H - 4} textAnchor="end" className="axis">{label(c[c.length - 1].ts)}</text>
          {hover != null && <line x1={x(i)} x2={x(i)} y1={T} y2={H - B} className="chart-cursor" />}
          {c.map((k, n) => {
            const up = k.close >= k.open, w = Math.max(1.5, Math.min(9, step - 2));
            const top = y(Math.max(k.open, k.close)), h = Math.max(1, Math.abs(y(k.open) - y(k.close)));
            return (
              <g key={k.ts} className={up ? "candle up" : "candle down"}>
                <line x1={x(n)} x2={x(n)} y1={y(k.high)} y2={top} />
                <line x1={x(n)} x2={x(n)} y1={top + h} y2={y(k.low)} />
                <rect x={x(n) - w / 2} y={top} width={w} height={h} />
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}
