"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import Notifications from "@/components/Notifications";
import { useToast } from "@/components/Toast";
import { api, API_URL, type AutoSwitch, type Bot } from "@/lib/api";
import { usePoll } from "@/lib/hooks";

type NumKey = Exclude<keyof Bot, AutoSwitch | "practice_when_closed">;
type Field = { key: NumKey; label: string; help: string; step?: string; suffix?: string };

const GENERAL: Field[] = [
  { key: "lots", label: "Lots per auto trade", help: "One futures lot ties up about ₹2 lakh of margin; a bought option about ₹10,000–15,000.", step: "1" },
  { key: "min_predicted_return_pct", label: "Minimum forecast (up or down)", help: "Ignore forecasts smaller than this.", step: "0.01", suffix: "%" },
  { key: "min_expected_profit", label: "Minimum expected profit", help: "Per trade, after slippage and all charges, if the forecast comes true. 0 = just cover the costs.", step: "50", suffix: "₹" },
  { key: "max_hold_minutes", label: "Max holding time", help: "Close auto trades after this long. The model predicts 60 minutes ahead.", step: "15", suffix: "min" },
  { key: "daily_loss_limit_pct", label: "Daily loss limit", help: "If the account falls this much in a day, the bot stops opening trades until tomorrow.", step: "0.5", suffix: "%" },
];
const EXITS: Field[] = [
  { key: "futures_stop_pct", label: "Futures stop", help: "% move of the index. 0.5% of NIFTY is roughly ₹8,000 per lot.", step: "0.1", suffix: "%" },
  { key: "futures_target_pct", label: "Futures target", help: "% move of the index.", step: "0.1", suffix: "%" },
  { key: "option_stop_pct", label: "Bought option stop", help: "% of the premium you paid.", step: "5", suffix: "%" },
  { key: "option_target_pct", label: "Bought option target", help: "% of the premium you paid.", step: "5", suffix: "%" },
  { key: "spread_stop_pct", label: "Spread / sold option stop", help: "% of the net premium paid or received.", step: "5", suffix: "%" },
  { key: "spread_target_pct", label: "Spread / sold option target", help: "% of the net premium paid or received.", step: "5", suffix: "%" },
];
const FIELDS = [...GENERAL, ...EXITS];
const INTS: NumKey[] = ["lots", "max_hold_minutes"];

export default function SettingsPage() {
  const bot = usePoll<Bot>("/api/bot", 0);
  const [form, setForm] = useState<Record<string, string>>({});
  const [practice, setPractice] = useState(true);
  const [naked, setNaked] = useState(false);
  const [capital, setCapital] = useState("500000");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const { show, node: toast } = useToast();

  useEffect(() => {
    if (!bot.data) return;
    setForm(Object.fromEntries(FIELDS.map((f) => [f.key, String(bot.data![f.key] ?? "")])));
    setPractice(bot.data.practice_when_closed);
    setNaked(bot.data.allow_naked_selling);
  }, [bot.data]);

  useEffect(() => {
    try { setApiKey(localStorage.getItem("apiKey") || ""); } catch {}
  }, []);

  const save = async () => {
    setBusy(true);
    try {
      const patch: Record<string, number | boolean> = { practice_when_closed: practice, allow_naked_selling: naked };
      for (const f of FIELDS) {
        const v = Number(form[f.key]);
        if (!Number.isFinite(v) || v < 0) throw new Error(`${f.label}: enter a valid number`);
        patch[f.key] = INTS.includes(f.key) ? Math.round(v) : v;
      }
      await api<Bot>("/api/bot", { method: "PUT", body: JSON.stringify(patch) });
      await bot.reload();
      show("Rules saved", true);
    } catch (e) {
      show((e as Error).message, false);
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    if (!window.confirm?.(`Reset the paper account to ₹${Number(capital).toLocaleString("en-IN")}? Open positions and history start fresh.`)) return;
    try {
      await api("/api/account/reset", { method: "POST", body: JSON.stringify({ capital: Number(capital) }) });
      show("Paper account reset", true);
    } catch (e) {
      show((e as Error).message, false);
    }
  };

  const saveKey = () => {
    try { localStorage.setItem("apiKey", apiKey); show("API key saved on this device", true); } catch { show("Couldn't save", false); }
  };

  return (
    <>
      <div className="page-head"><h1>Settings</h1></div>
      {bot.error && <div className="alert">Can&apos;t reach the backend: {bot.error}</div>}

      <Notifications show={show} />

      <section className="card">
        <h2>Trading rules</h2>
        <p className="muted small">Turn Auto on or off in the Trading tab. Stops and targets are also the defaults for manual trades; 0 means none.</p>
        <div className="settings-list">
          {FIELDS.map((f) => (
            <label key={f.key} className="setting">
              <span className="setting-text">
                <span className="strong">{f.label}</span>
                <span className="muted small">{f.help}</span>
              </span>
              <span className="setting-input">
                {f.suffix === "₹" && <span className="muted">₹</span>}
                <input type="number" inputMode="decimal" step={f.step} min="0" value={form[f.key] ?? ""}
                  onChange={(e) => setForm({ ...form, [f.key]: e.target.value })} />
                {f.suffix && f.suffix !== "₹" && <span className="muted">{f.suffix}</span>}
              </span>
            </label>
          ))}
          <label className="setting">
            <span className="setting-text">
              <span className="strong">Practice when market is closed</span>
              <span className="muted small">Allow manual trades outside 09:15–15:30. They fill at the last traded price.</span>
            </span>
            <input type="checkbox" className="switch" checked={practice} onChange={(e) => setPractice(e.target.checked)} />
          </label>
          <label className="setting">
            <span className="setting-text">
              <span className="strong">Allow selling single options</span>
              <span className="muted small">Adds a &quot;Sell options&quot; tab for manual trades. The loss has no limit, so spreads are the safer way to sell.</span>
            </span>
            <input type="checkbox" className="switch" checked={naked} onChange={(e) => setNaked(e.target.checked)} />
          </label>
        </div>
        <button className="btn primary wide" onClick={save} disabled={busy || !bot.data}>{busy ? "Saving…" : "Save rules"}</button>
      </section>

      <section className="card">
        <h2>Strategies &amp; backtests</h2>
        <p className="muted small">How each strategy works, its live results and the backtest lab are on the Strategies tab.</p>
        <Link href="/strategies" className="btn ghost wide center">Open Strategies</Link>
      </section>

      <section className="card">
        <h2>Paper account</h2>
        <label className="setting">
          <span className="setting-text">
            <span className="strong">Starting capital</span>
            <span className="muted small">Reset to begin a fresh test. Old history is kept in the database.</span>
          </span>
          <span className="setting-input"><span className="muted">₹</span>
            <input type="number" step="10000" min="10000" value={capital} onChange={(e) => setCapital(e.target.value)} />
          </span>
        </label>
        <button className="btn danger wide" onClick={reset}>Reset paper account</button>
      </section>

      <section className="card">
        <h2>Advanced</h2>
        <p className="muted small">Model scores and forecast history.</p>
        <Link href="/advanced" className="btn ghost wide center">Open Advanced</Link>
      </section>

      <section className="card">
        <h2>Connection</h2>
        <p className="muted small">Server: {API_URL}</p>
        <label className="setting">
          <span className="setting-text">
            <span className="strong">API key</span>
            <span className="muted small">Only needed if the server has APP_API_KEY set (recommended once deployed).</span>
          </span>
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} autoComplete="off" />
        </label>
        <button className="btn ghost wide" onClick={saveKey}>Save key on this device</button>
      </section>
      {toast}
    </>
  );
}
