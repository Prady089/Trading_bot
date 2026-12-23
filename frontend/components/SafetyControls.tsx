"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { signedMoney, signedUsd } from "@/lib/format";

type Result = { closed: number; net_pnl: number; still_open: string[]; us?: Result | null };

/** Exit all, and the kill switch: Auto off, everything closed, no new trades until tomorrow. */
export default function SafetyControls({ open, killed, onDone, us = false }: {
  us?: boolean;   // on the US page: Exit all closes US trades. The kill switch always covers both accounts.
  open: number; killed: boolean; onDone: (msg: string, ok: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);

  const run = async (path: string, body: object, prefix: string) => {
    setBusy(true);
    try {
      const r = await api<Result>(path, { method: "POST", body: JSON.stringify(body) });
      const parts = [
        r.closed && `closed ${r.closed} trade(s), ${(us && !("us" in r) ? signedUsd : signedMoney)(r.net_pnl)}`,
        r.us?.closed && `closed ${r.us.closed} US trade(s), ${signedUsd(r.us.net_pnl)}`,
      ].filter(Boolean);
      const closed = parts.join("; ") || "nothing to close";
      const stuck = [...r.still_open, ...(r.us?.still_open ?? [])];
      if (stuck.length) onDone(`${prefix}. Still open: ${stuck.join(", ")}`, false);
      else onDone(`${prefix}: ${closed}`, true);
    } catch (e) {
      onDone((e as Error).message, false);
    } finally {
      setBusy(false);
    }
  };

  if (killed) {
    return (
      <div className="alert row-between">
        <span><strong>Kill switch is on.</strong> No new trades {us ? "this US session" : "until tomorrow"}.</span>
        <button className="btn tiny" disabled={busy} onClick={() => {
          if (window.confirm("Release the kill switch and allow new trades today? Auto stays off until you turn it on."))
            run("/api/kill-switch", { on: false }, "Kill switch released");
        }}>Release</button>
      </div>
    );
  }
  return (
    <div className="link-row safety">
      <button className="btn ghost" disabled={busy || open === 0} onClick={() => {
        if (window.confirm(`Close all ${open} open ${us ? "US " : ""}trade(s) at the latest price?${us ? " This also switches the 200-day bot off, or it would buy again." : ""}`)) run(us ? "/api/us/exit-all" : "/api/exit-all", {}, "Exit all");
      }}>Exit all{open > 0 && ` (${open})`}</button>
      <button className="btn danger" disabled={busy} onClick={() => {
        if (window.confirm("Kill switch: close every trade in both accounts (India and US), turn Auto off and block new trades until tomorrow?"))
          run("/api/kill-switch", { on: true }, "Kill switch on");
      }}>Kill switch</button>
    </div>
  );
}
