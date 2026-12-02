"""Talking to Kraken. Public market data only: no account, no API key.

REST  (https://api.kraken.com/0/public/...)  coin list, 24h stats for every coin, candle history
WS v2 (wss://ws.kraken.com/v2)               live ticker, order book (top 10 levels), 5-min candles
"""
import asyncio
import json
from pathlib import Path
import threading
import time
from collections import deque
from datetime import datetime, timezone

import httpx
import websockets

from .config import Settings

REST = "https://api.kraken.com/0/public"
CACHE = Path(__file__).resolve().parent.parent / "data"
WS = "wss://ws.kraken.com/v2"


def _v2(wsname: str) -> str:
    """Kraken's older names use XBT and XDG; the v2 live feed uses BTC and DOGE."""
    return wsname.replace("XBT/", "BTC/").replace("XDG/", "DOGE/")


def _epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso[:19]).replace(tzinfo=timezone.utc).timestamp())


class KrakenREST:
    def __init__(self):
        self.http = httpx.Client(timeout=30, headers={"User-Agent": "kraken-paper-bot/0.1"})
        self.last_call = 0.0

    def _get(self, path: str, **params) -> dict:
        wait = 1.05 - (time.time() - self.last_call)  # public API: about 1 request per second
        if wait > 0:
            time.sleep(wait)
        self.last_call = time.time()
        r = self.http.get(f"{REST}/{path}", params=params)
        r.raise_for_status()
        d = r.json()
        if d.get("error"):
            raise RuntimeError(f"Kraken: {d['error']}")
        return d["result"]

    def markets(self, s: Settings) -> list[dict]:
        """Every online USD coin with 24h volume (USD) and current spread, biggest first."""
        pairs = self._get("AssetPairs")
        names = {k: _v2(v["wsname"]) for k, v in pairs.items()
                 if v.get("wsname") and v.get("status", "online") == "online"}
        mins = {k: (float(v.get("ordermin") or 0), float(v.get("costmin") or 0)) for k, v in pairs.items()}
        tick = self._get("Ticker")
        out = []
        for k, t in tick.items():
            sym = names.get(k)
            if not sym or not sym.endswith("/" + s.quote):
                continue
            base = sym.split("/")[0]
            bid, ask, last = float(t["b"][0]), float(t["a"][0]), float(t["c"][0])
            if bid <= 0 or ask <= 0 or last <= 0:
                continue
            vol_usd = float(t["v"][1]) * float(t["p"][1])
            open_ = float(t["o"]) or last
            hi, lo = float(t["h"][1]), float(t["l"][1])
            pegged = 0.97 < last < 1.03 and (hi - lo) / last < 0.01  # sits at $1 all day = stablecoin
            out.append({
                "symbol": sym, "base": base, "last": last, "vol_usd": vol_usd,
                "spread_bps": (ask - bid) / ((ask + bid) / 2) * 1e4,
                "change_pct": (last / open_ - 1) * 100,
                "stable": base in s.not_traded or pegged,
                # Kraken's real minimum order: at least `ordermin` coins AND at least `costmin` dollars
                "ordermin": mins.get(k, (0, 0))[0], "costmin": mins.get(k, (0, 0))[1],
            })
        out.sort(key=lambda m: -m["vol_usd"])
        for m in out:
            m["tradable"] = (not m["stable"] and m["vol_usd"] >= s.min_volume_usd
                             and m["spread_bps"] <= s.max_spread_bps)
        return out

    def candles(self, symbol: str, interval: int = 5, max_age_s: float | None = None) -> list[tuple]:
        """Up to 720 recent candles (5-min: 2.5 days, 1-hour: 30 days, daily: ~2 years).
        The last one is still forming. With max_age_s, a saved copy younger than that is reused."""
        f = CACHE / f"{interval}_{symbol.replace('/', '-')}.json"
        if max_age_s and f.exists() and time.time() - f.stat().st_mtime < max_age_s:
            return [tuple(r) for r in json.loads(f.read_text())]
        res = self._get("OHLC", pair=symbol, interval=interval)
        rows = next(v for k, v in res.items() if k != "last")
        out = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[6])) for r in rows]
        if max_age_s:
            CACHE.mkdir(exist_ok=True)
            f.write_text(json.dumps(out))
        return out


class KrakenFeed:
    """Live WebSocket feed in a background thread. The bots read the latest data from it."""

    def __init__(self, intervals=(5,), depth: int = 10):
        self.intervals, self.depth = tuple(sorted(set(intervals))), depth
        self.lock = threading.RLock()
        self.symbols: set[str] = set()
        self.ticker: dict[str, dict] = {}
        self.books: dict[str, dict] = {}       # symbol -> {"bids": {price: qty}, "asks": {...}}
        self.candles: dict[tuple, dict] = {}   # (symbol, interval) -> {begin_epoch: [o, h, l, c, v]}
        self.connected = False
        self.msgs = deque(maxlen=2000)          # timestamps, for messages/second
        self.events = deque(maxlen=50)          # (text, style) for the MARKET bot panel
        self._loop = None
        self._ws = None
        threading.Thread(target=self._run, daemon=True).start()

    # ---------- called from the bots (main thread)
    def set_symbols(self, wanted: set[str]) -> None:
        with self.lock:
            add, drop = wanted - self.symbols, self.symbols - wanted
            self.symbols = set(wanted)
            for d in drop:
                self.books.pop(d, None)
        if self._loop and self.connected:
            asyncio.run_coroutine_threadsafe(self._subscribe(sorted(add), sorted(drop)), self._loop)

    def load_history(self, symbol: str, rows: list[tuple], interval: int) -> None:
        with self.lock:
            c = self.candles.setdefault((symbol, interval), {})
            for t, o, h, l, cl, v in rows:
                c.setdefault(t, [o, h, l, cl, v])  # live data wins over history

    def closed_candles(self, symbol: str, interval: int) -> list[tuple]:
        """Candles whose time is over (by the clock, so quiet coins aren't missed)."""
        now = time.time()
        with self.lock:
            c = self.candles.get((symbol, interval), {})
            keys = [k for k in sorted(c) if k + interval * 60 <= now]
            return [(k, *c[k]) for k in keys[-300:]]

    def book(self, symbol: str) -> tuple[list, list]:
        with self.lock:
            b = self.books.get(symbol)
            if not b:
                return [], []
            return sorted(b["bids"].items(), reverse=True), sorted(b["asks"].items())

    def quote(self, symbol: str) -> dict | None:
        with self.lock:
            return self.ticker.get(symbol)

    def rate(self) -> float:
        now = time.time()
        return sum(1 for t in list(self.msgs) if now - t < 5) / 5

    # ---------- background thread
    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        backoff = 2
        while True:
            try:
                async with websockets.connect(WS, max_size=2 ** 24, ping_interval=20) as ws:
                    self._ws, self.connected, backoff = ws, True, 2
                    self.events.append(("connected to Kraken live feed", "green"))
                    with self.lock:
                        syms = sorted(self.symbols)
                    await self._subscribe(syms, [])
                    async for raw in ws:
                        self.msgs.append(time.time())
                        self._handle(json.loads(raw))
            except Exception as e:
                self.connected = False
                self.events.append((f"feed dropped ({type(e).__name__}), reconnecting in {backoff}s", "red"))
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _subscribe(self, add: list[str], drop: list[str]) -> None:
        ws = self._ws
        if ws is None:
            return
        for i in range(0, len(add), 50):
            chunk = add[i:i + 50]
            for params in ({"channel": "ticker", "symbol": chunk},
                           {"channel": "book", "symbol": chunk, "depth": self.depth},
                           *({"channel": "ohlc", "symbol": chunk, "interval": iv} for iv in self.intervals)):
                await ws.send(json.dumps({"method": "subscribe", "params": params}))
        for i in range(0, len(drop), 50):
            chunk = drop[i:i + 50]
            for params in ({"channel": "ticker", "symbol": chunk},
                           {"channel": "book", "symbol": chunk, "depth": self.depth},
                           *({"channel": "ohlc", "symbol": chunk, "interval": iv} for iv in self.intervals)):
                await ws.send(json.dumps({"method": "unsubscribe", "params": params}))
        if len(add) > 20:  # only the big initial subscribe, not the few coins that come and go
            self.events.append((f"subscribed live data for {len(add)} coins", "cyan"))

    def _handle(self, m: dict) -> None:
        ch = m.get("channel")
        if m.get("method") == "subscribe" and not m.get("success"):
            self.events.append((f"subscribe failed: {str(m.get('error'))[:60]}", "red"))
            return
        data = m.get("data")
        if not data or ch not in ("ticker", "book", "ohlc"):
            return
        with self.lock:
            for d in data:
                sym = d.get("symbol")
                if sym not in self.symbols:
                    continue
                if ch == "ticker":
                    self.ticker[sym] = {"bid": d["bid"], "ask": d["ask"], "last": d["last"],
                                        "change_pct": d.get("change_pct", 0.0), "t": time.time()}
                elif ch == "book":
                    if m.get("type") == "snapshot" or sym not in self.books:
                        self.books[sym] = {"bids": {}, "asks": {}}
                    b = self.books[sym]
                    for side in ("bids", "asks"):
                        for lvl in d.get(side, []):
                            if lvl["qty"] == 0:
                                b[side].pop(lvl["price"], None)
                            else:
                                b[side][lvl["price"]] = lvl["qty"]
                        # keep only the best `depth` levels
                        keep = sorted(b[side], reverse=(side == "bids"))[:self.depth]
                        b[side] = {p: b[side][p] for p in keep}
                elif ch == "ohlc":
                    c = self.candles.setdefault((sym, d.get("interval", self.intervals[0])), {})
                    c[_epoch(d["interval_begin"])] = [d["open"], d["high"], d["low"], d["close"], d["volume"]]
                    if len(c) > 900:
                        for k in sorted(c)[:-800]:
                            del c[k]
