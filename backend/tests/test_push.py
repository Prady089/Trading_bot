import base64
import json
from datetime import datetime, timedelta

import pytest

from app.config import IST
from app.models import Trade
from app.push import Notifier, deliver, message, new_keys
from app.storage.db import Store

NOON = datetime(2026, 12, 23, 12, 0, tzinfo=IST)
SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "k", "auth": "a"}}
IN = {"market": "in", "key": "7", "underlying": "NIFTY", "strategy": "short_future", "lots": 1, "source": "auto", "entry_price": 25460.4,
      "exit_price": 25425.1, "net_pnl": 1850.2, "exit_reason": "time exit (60 min)", "exit_ts": "2026-12-23T11:32:00+05:30"}
US = {"market": "us", "key": "b9", "symbol": "AAPL", "qty": 14, "source": "auto", "entry_price": 342.1, "exit_price": 342.77,
      "net_pnl": 9.4, "exit_reason": "sold before the close", "exit_ts": "2026-12-23T14:55:00-05:00"}


def test_layout():
    m = message(IN, NOON)
    assert m["title"] == "✅ NIFTY · Futures SELL  +₹1,850"
    assert m["body"] == "1 lot  25,460 → 25,425\nClosed: time limit (60 min) · 11:32 AM"
    m = message(US, NOON)
    assert m["title"] == "✅ AAPL · Breakout  +$9.40"
    assert m["body"] == "Bought 14 shares  $342.10 → $342.77\nClosed: end of day · 1:25 AM"
    m = message({**IN, "strategy": "bull_put_spread", "lots": 2, "entry_price": -52.5, "exit_price": -61, "net_pnl": -123456.4,
                 "exit_reason": "stop-loss", "source": "manual"}, NOON)
    assert m["title"] == "❌ NIFTY · Bull put spread (yours)  −₹1,23,456" and m["body"].startswith("2 lots  52.50 → 61.00\nClosed: stop loss")
    m = message({**US, "source": "200-day", "qty": 6.829, "key": "SPY2026-12-23T14:55:00-05:00"}, NOON)
    assert "200-day bot" in m["title"] and "6.829 shares" in m["body"] and "+" not in m["url"] and ":" not in m["url"]


def test_quiet_at_night():
    quiet = lambda h: message(US, NOON.replace(hour=h))["silent"]
    assert quiet(23) and quiet(2) and quiet(6) and not quiet(7) and not quiet(22)


@pytest.fixture
def n(tmp_path):
    store, sent, slow = Store(str(tmp_path / "p.db")), [], []
    codes = []
    note = Notifier(store, lambda: slow, clock=lambda: NOON, send=lambda s, p, k: sent.append((s["endpoint"], json.loads(p))) or (codes.pop(0) if codes else 201))
    note.RETRY_WAIT = 0
    note.sent, note.codes, note.slow = sent, codes, slow
    return note


def add(store, kind, pnl=5.0, ago=1):
    run = store.latest_run(kind)
    rid = run["id"] if run else store.create_run(kind, "x", [], "5m", None, {}, 1, "running")
    ts = NOON - timedelta(hours=ago)
    store.add_trades(rid, [Trade("AAPL", 1, 2, ts, 10, ts, 11, pnl, 0, pnl, "", "target", "auto")])


def test_each_closed_trade_once_even_after_restart(n):
    n.subscribe(SUB)
    n.subscribe(SUB)
    add(n.store, "us_paper")
    add(n.store, "us_paper", -3)
    add(n.store, "backtest")                                    # backtests are not real trades
    assert n.check() == 2 and len(n.sent) == 2 and n.check() == 0
    n.slow.append({**US, "source": "200-day", "symbol": "SPY", "exit_ts": (NOON - timedelta(hours=1)).isoformat()})
    assert n.check() == 1
    again = Notifier(n.store, lambda: n.slow, clock=lambda: NOON, send=n.send)
    assert again.check() == 0 and len(again.subs) == 1 and again.keys == n.keys and len(n.sent) == 3


def test_old_and_unsubscribed_trades_are_not_sent_later(n):
    add(n.store, "us_paper")
    n.check()
    n.subscribe(SUB)
    add(n.store, "us_paper", ago=30)
    assert n.check() == 1 and n.sent == []


def test_retry_and_dead_phone(n):
    n.subscribe(SUB)
    n.codes += [500, 201]
    add(n.store, "us_paper")
    n.check()
    assert len(n.sent) == 2 and n.subs
    n.codes += [410]
    add(n.store, "us_paper")
    n.check()
    assert not n.subs and not n.store.kv_get("push_subs")
    with pytest.raises(ValueError):
        n.test(SUB["endpoint"])


def test_only_real_push_services(n):
    for bad in ("http://fcm.googleapis.com/x", "https://evil.com/", "https://fcm.googleapis.com.evil.com/", "https://localhost/", "https://evilpush.apple.com/",
                "https://fcm.googleapis.com:8443/x", ""):
        with pytest.raises(ValueError):
            n.subscribe({**SUB, "endpoint": bad})
    with pytest.raises(ValueError):
        n.subscribe({"endpoint": SUB["endpoint"], "keys": {}})
    n.subscribe({**SUB, "endpoint": "https://web.push.apple.com/abc"})


def test_message_really_encrypts_and_signs(monkeypatch):
    """The real library with real keys: only the network call is replaced."""
    import requests
    phone, got = new_keys(), {}
    raw = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    class R:
        status_code, text, reason = 201, "", ""
    monkeypatch.setattr(requests, "post", lambda url, **kw: got.update(url=url, **kw) or R())
    server, auth = new_keys(), base64.urlsafe_b64encode(b"0" * 16).decode().rstrip("=")
    assert deliver({"endpoint": SUB["endpoint"], "keys": {"p256dh": phone["public"], "auth": auth}}, "hello ₹", server["private"]) == 201
    import http_ece
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.derive_private_key(int.from_bytes(raw(phone["private"]), "big"), ec.SECP256R1())
    assert http_ece.decrypt(got["data"], private_key=key, auth_secret=b"0" * 16, version="aes128gcm").decode() == "hello ₹"
    assert server["public"] in {k.lower(): v for k, v in got["headers"].items()}["authorization"]
