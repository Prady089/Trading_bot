"""Phone notifications: one message per closed trade, from both markets, sent with Web Push (no app store, no third service).

A thread looks for newly closed trades every few seconds and remembers the last one it handled in SQLite, so a restart
neither repeats nor loses a message.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

from app.config import IST
from app.derivatives.structures import SPECS
from app.storage.db import Store

log = logging.getLogger("push")

# The browser makers' own push servers. Anything else is refused, so the server cannot be told to call other addresses.
PUSH_HOSTS = ("fcm.googleapis.com", "jmt17.google.com", ".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")
CONTACT = os.getenv("VAPID_CONTACT", "mailto:admin@example.com")    # required by the push standard; no real address needed
QUIET = (23, 7)                         # no sound from 11 PM to 7 AM India time
TOO_OLD = timedelta(hours=24)
MAX_DEVICES = 10

TYPES = {"long_future": "Futures BUY", "short_future": "Futures SELL", "long_call": "Call BUY", "long_put": "Put BUY",
         "short_call": "Call SELL", "short_put": "Put SELL"}
REASONS = {"stop-loss": "stop loss", "take-profit": "target", "intraday square-off": "end of day", "sold before the close": "end of day",
           "manual close": "closed by you", "sold by you": "closed by you"}


def _amount(v: float, symbol: str, digits: int) -> str:
    n = f"{abs(v):,.{digits}f}"
    if symbol == "₹":                   # 1,23,456 grouping
        head, tail = n.replace(",", "")[:-3], n.replace(",", "")[-3:]
        parts = []
        while head:
            parts.insert(0, head[-2:])
            head = head[:-2]
        n = ",".join([*parts, tail])
    zero = not float(n.replace(",", ""))
    return f"{'' if zero else '+' if v > 0 else '−'}{symbol}{n}"


def message(t: dict, now: datetime) -> dict:
    """The notification for one closed trade. `t["market"]` is "us" or "in"."""
    us, mark = t["market"] == "us", "✅" if t["net_pnl"] > 0 else "❌"
    at = datetime.fromisoformat(t["exit_ts"]).astimezone(IST).strftime("%I:%M %p").lstrip("0")
    reason = REASONS.get(t["exit_reason"], t["exit_reason"]).replace("time exit (", "time limit (")
    a, b = abs(t["entry_price"]), abs(t["exit_price"])
    if us:
        name, kind = t["symbol"], {"200-day": "200-day bot", "manual": "Your trade"}.get(t["source"], "Breakout")
        size = f"Bought {t['qty']:g} share{'' if t['qty'] == 1 else 's'}  ${a:,.2f} → ${b:,.2f}"
        pnl, url = _amount(t["net_pnl"], "$", 2), f"/us#t-{quote(t['key'], safe='')}"
    else:
        name, kind = t["underlying"], TYPES.get(t["strategy"]) or SPECS[t["strategy"]].title
        fut = SPECS[t["strategy"]].group == "futures"
        size = f"{t['lots']} lot{'' if t['lots'] == 1 else 's'}  " + (f"{a:,.0f} → {b:,.0f}" if fut else f"{a:,.2f} → {b:,.2f}")
        pnl, url = _amount(t["net_pnl"], "₹", 0), f"/portfolio#t-{t['key']}"
        if t["source"] == "manual":
            kind += " (yours)"
    local = now.astimezone(IST)
    return {"title": f"{mark} {name} · {kind}  {pnl}", "body": f"{size}\nClosed: {reason} · {at}", "url": url, "tag": f"trade-{t['key']}",
            "silent": local.hour >= QUIET[0] or local.hour < QUIET[1]}


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def new_keys() -> dict:
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    k = ec.generate_private_key(ec.SECP256R1())
    return {"private": _b64(k.private_numbers().private_value.to_bytes(32, "big")),
            "public": _b64(k.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))}


def deliver(sub: dict, payload: str, private_key: str) -> int:
    """HTTP status from the push server."""
    from pywebpush import WebPushException, webpush

    try:
        r = webpush(sub, payload, vapid_private_key=private_key, vapid_claims={"sub": CONTACT}, ttl=12 * 3600,
                    timeout=10, headers={"Urgency": "high"})
        return r.status_code
    except WebPushException as e:
        if e.response is None:
            raise
        return e.response.status_code


class Notifier:
    EVERY = 5.0
    RETRY_WAIT = 2.0

    def __init__(self, store: Store, trend_trades, clock=lambda: datetime.now(IST), send=deliver):
        self.store, self.trend_trades, self.clock, self.send = store, trend_trades, clock, send
        self.lock = threading.Lock()
        self.keys = store.kv_get("push_keys") or new_keys()
        store.kv_set("push_keys", self.keys)
        self.subs: list[dict] = store.kv_get("push_subs", [])
        self._stop = threading.Event()
        self.cursor = store.kv_get("push_cursor")
        if not self.cursor:              # first start: only trades closed from now on
            self.cursor = {"id": store.last_trade_id(), "trend": []}
            store.kv_set("push_cursor", self.cursor)

    # ---------- phones ----------
    def subscribe(self, sub: dict) -> None:
        url = urlsplit(str(sub.get("endpoint", "")))
        host, keys = url.hostname or "", sub.get("keys") or {}
        if url.scheme != "https" or url.port not in (None, 443) or not any(host == h or (h[0] == "." and host.endswith(h)) for h in PUSH_HOSTS):
            raise ValueError("This browser's notification service is not supported")
        if not all(isinstance(keys.get(k), str) and 0 < len(keys[k]) < 200 for k in ("p256dh", "auth")) or len(sub["endpoint"]) > 2000:
            raise ValueError("Incomplete notification sign-up")
        clean = {"endpoint": sub["endpoint"], "keys": {k: keys[k] for k in ("p256dh", "auth")}}
        with self.lock:
            others = [s for s in self.subs if s["endpoint"] != clean["endpoint"]]
            self.subs = [*others, clean][-MAX_DEVICES:]
            self.store.kv_set("push_subs", self.subs)

    def unsubscribe(self, endpoint: str) -> None:
        with self.lock:
            self.subs = [s for s in self.subs if s["endpoint"] != endpoint]
            self.store.kv_set("push_subs", self.subs)

    def _send_one(self, sub: dict, msg: dict) -> bool:
        for attempt in range(3):
            try:
                code = self.send(sub, json.dumps(msg), self.keys["private"])
            except Exception as e:  # noqa: BLE001
                log.warning("push failed: %s", type(e).__name__)
                code = 0
            if 200 <= code < 300:
                return True
            if code in (404, 410):       # the phone turned notifications off or removed the app
                self.unsubscribe(sub["endpoint"])
                return False
            if 400 <= code < 500 and code != 429:
                log.warning("push refused: %s", code)
                return False
            if attempt < 2:
                time.sleep(self.RETRY_WAIT * (attempt + 1))
        return False

    def test(self, endpoint: str) -> bool:
        sub = next((s for s in self.subs if s["endpoint"] == endpoint), None)
        if not sub:
            raise ValueError("Turn notifications on for this device first")
        return self._send_one(sub, {"title": "✅ AAPL · Breakout  +$9.40", "url": "/us", "tag": "test", "silent": False,
                                    "body": "Bought 14 shares  $342.10 → $342.77\nThis is only a test, not a real trade"})

    # ---------- closed trades ----------
    def check(self) -> int:
        """Send every newly closed trade. Returns how many trades were new."""
        rows = self.store.closed_after(self.cursor["id"])
        new = [{**r, "market": "us" if r["kind"] == "us_paper" else "in", "key": f"{'b' if r['kind'] == 'us_paper' else ''}{r['id']}"} for r in rows]
        seen = set(self.cursor["trend"])
        slow = [{**t, "market": "us", "key": t["symbol"] + t["exit_ts"]} for t in self.trend_trades()]
        slow = [t for t in slow if t["key"] not in seen]
        if not new and not slow:
            return 0
        now = self.clock()
        # Remember first, then send: after a crash one message may be missing, but none is ever sent twice.
        self.cursor = {"id": rows[-1]["id"] if rows else self.cursor["id"], "trend": [*self.cursor["trend"], *(t["key"] for t in slow)]}
        self.store.kv_set("push_cursor", self.cursor)
        for t in sorted([*new, *slow], key=lambda t: datetime.fromisoformat(t["exit_ts"])):
            if now - datetime.fromisoformat(t["exit_ts"]) > TOO_OLD:
                continue
            try:
                msg = message(t, now)
            except Exception:  # noqa: BLE001
                log.exception("could not write the message for trade %s", t["key"])
                continue
            for sub in list(self.subs):
                self._send_one(sub, msg)
        return len(new) + len(slow)

    def start(self) -> None:
        threading.Thread(target=self._loop, name="push", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.EVERY):
            try:
                self.check()
            except Exception:  # noqa: BLE001
                log.exception("notification check failed")
