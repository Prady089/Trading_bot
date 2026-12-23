"use client";

import { useEffect, useState } from "react";
import { pushOff, pushOn, pushState, pushTest, type PushState } from "@/lib/push";

const HELP: Partial<Record<PushState, string>> = {
  "needs-install": "On iPhone: open this page in Safari, tap Share, then Add to Home Screen. Open TradeBot from the new icon and come back here.",
  blocked: "Notifications are blocked for this app. Allow them in your phone or browser settings, then come back.",
  unsupported: "This browser can't show notifications. Use Chrome on Android, or Safari on iPhone.",
};

export default function Notifications({ show }: { show: (msg: string, ok?: boolean) => void }) {
  const [state, setState] = useState<PushState | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { pushState().then(setState).catch(() => setState("unsupported")); }, []);

  const run = async (f: () => Promise<void>, msg: string) => {
    setBusy(true);
    try {
      await f();
      show(msg, true);
    } catch (e) {
      const m = (e as Error).message;
      show(/API key/i.test(m) ? "Save your API key first, in Connection at the bottom of this page" : m, false);
    } finally {
      setState(await pushState().catch(() => "unsupported" as const));
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <h2>Notifications</h2>
      <label className="setting">
        <span className="setting-text">
          <span className="strong">Tell me when a trade closes</span>
          <span className="muted small">One message per trade, India and US, with its profit or loss. No sound from 11 PM to 7 AM India time (Android).</span>
        </span>
        <input type="checkbox" className="switch" checked={state === "on"} disabled={busy || (state !== "on" && state !== "off")}
          onChange={(e) => (e.target.checked ? run(pushOn, "Notifications ON for this device") : run(pushOff, "Notifications OFF for this device"))} />
      </label>
      {state && HELP[state] && <p className="small warn-text">{HELP[state]}</p>}
      <button className="btn ghost wide" disabled={busy || state !== "on"} onClick={() => run(pushTest, "Test sent. It should arrive in a few seconds.")}>Send test</button>
    </section>
  );
}
