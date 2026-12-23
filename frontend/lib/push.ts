import { api } from "@/lib/api";

export type PushState = "on" | "off" | "blocked" | "needs-install" | "unsupported";

const isIos = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const supported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

const bytes = (b64: string) => {
  const s = atob((b64 + "=".repeat((4 - (b64.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
};
const flag = (v?: boolean) => {
  try {
    if (v === undefined) return localStorage.getItem("push") === "on";
    localStorage.setItem("push", v ? "on" : "off");
  } catch {}
  return false;
};
const current = async () => (await (await navigator.serviceWorker.getRegistration())?.pushManager.getSubscription()) ?? null;
const register = (sub: PushSubscription) => api("/api/push/subscribe", { method: "POST", body: JSON.stringify(sub.toJSON()) });

export async function pushState(): Promise<PushState> {
  if (!supported()) return isIos() ? "needs-install" : "unsupported";
  if (Notification.permission === "denied") return "blocked";
  return Notification.permission === "granted" && flag() && (await current()) ? "on" : "off";
}

export async function pushOn(): Promise<void> {
  // Ask first: phones only allow the question directly after a tap.
  if ((await Notification.requestPermission()) !== "granted") throw new Error("Notifications were not allowed on this device");
  const { key } = await api<{ key: string }>("/api/push/key");
  const reg = await navigator.serviceWorker.ready;
  const old = await reg.pushManager.getSubscription();
  if (old) await old.unsubscribe();
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(key) });
  try {
    await register(sub);
  } catch (e) {
    await sub.unsubscribe();
    throw e;
  }
  flag(true);
}

export async function pushOff(): Promise<void> {
  flag(false);
  const sub = await current();
  if (!sub) return;
  await sub.unsubscribe();                 // stops messages on this phone even if the next line fails
  await api("/api/push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint: sub.endpoint }) }).catch(() => {});
}

export async function pushTest(): Promise<void> {
  const sub = await current();
  if (!sub) throw new Error("Turn notifications on first");
  const r = await api<{ sent: boolean }>("/api/push/test", { method: "POST", body: JSON.stringify({ endpoint: sub.endpoint }) });
  if (!r.sent) throw new Error("The phone service did not accept the message. Turn notifications off and on, then try again.");
}

/** On app start: tell the server again, in case the phone renewed its address or the server lost it. */
export async function pushRefresh(): Promise<void> {
  if (!supported() || !flag() || Notification.permission !== "granted") return;
  const sub = await current();
  if (sub) await register(sub);
}
