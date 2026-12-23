"""Real NSE option prices through the free, unofficial "Indian Option MCP" (npm indian-option-mcp).

The MCP server is a local Node program that reads NSE's public website. NSE can be slow or refuse it, so
a background thread keeps the latest chain per index and the rest of the app only ever reads that copy.
When there is no fresh chain, prices fall back to the India VIX estimate (see derivatives/pricing.py).
For testing only: swap this for a paid broker feed by providing the same `get(underlying)`.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from app.config import IST, UNDERLYINGS
from app.derivatives.pricing import next_expiry

log = logging.getLogger("option_chain")
DEFAULT_JS = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TradeBot" / "options-mcp" / "node_modules" / \
    "indian-option-mcp" / "dist" / "bundle.mjs"


@dataclass(frozen=True)
class Chain:
    underlying: str
    spot: float
    expiry: date
    ts: datetime                                      # NSE's own time stamp
    prices: dict[tuple[str, float], float] = field(default_factory=dict)   # (CE|PE, strike) -> last traded price


_CELL = re.compile(r"[+-]?[\d.,]+(?:\s(?:K|L|Cr))?(?=\s|$)|-(?=\s|$)")


def _date(s: str) -> date:
    return date.fromisoformat(s) if s[:4].isdigit() else datetime.strptime(s, "%d-%b-%Y").date()


def parse_chain(text: str, underlying: str) -> Chain:
    """Read the MCP tool's text table. Raises ValueError if anything essential is missing."""
    def find(pattern: str) -> str:
        m = re.search(pattern, text)
        if not m:
            raise ValueError(f"Unexpected option chain format: {text[:120]!r}")
        return m.group(1)

    spot = float(find(r"Spot: ₹([\d,.]+)").replace(",", ""))
    expiry = _date(find(r"Expiry: (\S+)"))
    m = re.search(r"Last Updated: (\d{1,2}-[A-Za-z]{3}-\d{4}|\d{4}-\d\d-\d\d)(?:[ T](\d\d:\d\d))?", text)
    if not m:
        raise ValueError("Option chain has no time stamp")
    hh, mm = (int(x) for x in (m.group(2) or "15:30").split(":"))
    d = _date(m.group(1))
    prices: dict[tuple[str, float], float] = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) != 3 or not re.fullmatch(r"→?\s*\d+(\.\d+)?", parts[1].strip()):
            continue
        strike = float(parts[1].replace("→", ""))
        # calls: OI, change, volume, IV, price.  puts: price, IV, volume, change, OI
        for kind, cells, px, vol in (("CE", _CELL.findall(parts[0]), 4, 2), ("PE", _CELL.findall(parts[2]), 0, 2)):
            if len(cells) != 5 or cells[vol] in ("0", "-") or cells[px] == "-":
                continue   # not listed, or never traded today: the last price would be stale
            price = float(cells[px].replace(",", ""))
            if price > 0:
                prices[kind, strike] = price
    if not prices or spot <= 0:
        raise ValueError("Option chain is empty")
    return Chain(underlying, spot, expiry, datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST), prices)


class McpClient:
    """Minimal MCP client over stdin/stdout. One call at a time; restarts the server if it died."""

    def __init__(self, js: Path, cache_dir: Path):
        self.js, self.cache_dir = js, cache_dir
        self._p: subprocess.Popen | None = None
        self._out: queue.Queue = queue.Queue()
        self._id = 0

    def _start(self) -> None:
        node = shutil.which("node")
        if not node or not self.js.exists():
            raise RuntimeError("Indian Option MCP is not installed (start.bat installs it)")
        # Third-party code: give it only what Node needs, never the app's own keys or settings.
        env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE") if k in os.environ}
        env.update(DATA_PROVIDER="nse", INDIAN_OPTION_MCP_CACHE_DIR=str(self.cache_dir))
        self._out = out = queue.Queue()
        self._p = p = subprocess.Popen([node, str(self.js)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env, cwd=str(self.js.parent), text=True,
                                       encoding="utf-8", bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        def read() -> None:
            for line in p.stdout:
                out.put(line)
            out.put(None)
        threading.Thread(target=read, daemon=True, name="option-mcp-reader").start()
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "paper-trader", "version": "1"}}, 30)
        self._send({"method": "notifications/initialized"})

    def _send(self, msg: dict) -> None:
        self._p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self._p.stdin.flush()

    def _rpc(self, method: str, params: dict, timeout: float) -> dict:
        self._id += 1
        self._send({"id": self._id, "method": method, "params": params})
        end = time.monotonic() + timeout
        while True:
            try:
                line = self._out.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                raise TimeoutError(f"NSE did not answer within {timeout:.0f}s") from None
            if line is None:
                raise RuntimeError("Indian Option MCP stopped")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "MCP error"))
                return msg["result"]

    def call(self, tool: str, args: dict, timeout: float) -> str:
        if self._p is None or self._p.poll() is not None:
            self._start()
        r = self._rpc("tools/call", {"name": tool, "arguments": args}, timeout)
        text = "\n".join(c.get("text", "") for c in r.get("content", []))
        if r.get("isError"):
            raise RuntimeError(text[:200])
        return text

    def close(self) -> None:
        p, self._p = self._p, None
        if p and p.poll() is None:
            p.kill()


class OptionChainFeed:
    EVERY = 60            # seconds between refreshes in market hours
    CLOSED_EVERY = 1800   # and outside them (NSE then serves the closing prices)
    TIMEOUT = 240         # NSE sometimes needs minutes; nothing waits for this thread
    STRIKES = 40          # each side of the money

    def __init__(self, js: Path | None = None, client: McpClient | None = None):
        js = js or Path(os.getenv("OPTION_MCP_JS") or DEFAULT_JS)
        self.client = client or McpClient(js, js.parents[3] / "cache")
        self.clock = lambda: datetime.now(IST)
        self.error: str | None = None
        self._chains: dict[str, Chain] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def get(self, underlying: str) -> Chain | None:
        return self._chains.get(underlying)

    def refresh(self) -> bool:
        ok = True
        for u in UNDERLYINGS:
            if self._stop.is_set():
                break
            try:
                exp = next_expiry(u, self.clock())
                text = self.client.call("get_option_chain", {"symbol": u, "expiry": exp.isoformat(),
                                                             "strike_range": self.STRIKES}, self.TIMEOUT)
                chain = parse_chain(text, u)
                if chain.expiry != exp:
                    raise ValueError(f"asked for expiry {exp}, got {chain.expiry}")
                self._chains[u], self.error = chain, None
            except Exception as e:  # noqa: BLE001
                ok, self.error = False, f"{u}: {e}"
                log.warning("option chain %s", self.error)
                if isinstance(e, (TimeoutError, OSError)):
                    self.client.close()   # start clean next time
        return ok

    def _loop(self) -> None:
        fails = 0
        while not self._stop.is_set():
            fails = 0 if self.refresh() else fails + 1
            now = self.clock()
            busy = now.weekday() < 5 and "09:15" <= now.strftime("%H:%M") < "15:35"
            wait = self.EVERY if busy else self.CLOSED_EVERY
            if fails:
                wait = min(600, 60 * 2 ** (fails - 1))   # back off: don't hammer NSE when it says no
            self._stop.wait(wait)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="option-chain")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.client.close()
