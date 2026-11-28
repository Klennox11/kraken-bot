"""The four bots.

  MARKET    keeps the coin list fresh, streams live Kraken data, downloads candle history
  STRATEGY  checks every coin each time a 5-minute candle closes -> BUY signals
  RISK      vetoes signals that break the rules
  TRADER    fills buys against the live order book, and guards open trades (stop / target / time)
"""
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .config import Settings
from .kraken import KrakenFeed, KrakenREST
from .paper import PaperAccount, walk_book
from .strategy import entry_signal, levels, warmup

BOTS = ("MARKET", "STRATEGY", "RISK", "TRADER")


@dataclass
class Board:
    logs: dict = field(default_factory=lambda: {b: deque(maxlen=40) for b in BOTS})
    status: dict = field(default_factory=lambda: {"MARKET": "starting", "STRATEGY": "warming up",
                                                  "RISK": "idle", "TRADER": "waiting"})
    markets: list = field(default_factory=list)       # all USD coins from the last refresh
    tradable: dict = field(default_factory=dict)      # symbol -> market dict
    warmed: set = field(default_factory=set)
    last_checked: dict = field(default_factory=dict)  # symbol -> last closed candle time evaluated
    cooldown: dict = field(default_factory=dict)      # symbol -> time we may trade it again
    pending: dict = field(default_factory=dict)       # maker mode: symbol -> waiting buy order
    tier: int = 0                                     # current Kraken fee tier (0 = not computed yet)
    counts: dict = field(default_factory=lambda: dict(checks=0, signals=0, vetoed=0, buys=0, missed=0))
    started: float = field(default_factory=time.time)

    def log(self, bot: str, msg: str, style: str = "white") -> None:
        if self.logs[bot] and self.logs[bot][-1][1] == msg:
            return
        self.logs[bot].append((time.strftime("%H:%M:%S"), msg, style))


class Market:
    def __init__(self, s: Settings, b: Board):
        self.s, self.b = s, b
        self.rest, self.hist_rest = KrakenREST(), KrakenREST()
        self.feed = KrakenFeed(s.interval)
        self.history_q: deque = deque()
        self._held: set = set()
        threading.Thread(target=self._history_worker, daemon=True).start()

    def refresh_universe(self) -> None:
        b, s = self.b, self.s
        b.status["MARKET"] = "scanning"
        markets = self.rest.markets(s)
        b.markets = markets
        new = {m["symbol"]: m for m in markets if m["tradable"]}
        added = set(new) - set(b.tradable)
        removed = set(b.tradable) - set(new)
        b.tradable = new
        self.feed.set_symbols(set(new) | self._held)
        for sym in sorted(added, key=lambda x: -new[x]["vol_usd"]):
            if sym not in b.warmed:
                self.history_q.append(sym)
        b.log("MARKET", f"scanned {len(markets)} USD coins -> {len(new)} tradable "
                        f"(+{len(added)} / -{len(removed)})", "cyan")
        b.status["MARKET"] = "streaming"

    def _history_worker(self) -> None:
        while True:
            if not self.history_q:
                time.sleep(0.5)
                continue
            sym = self.history_q.popleft()
            try:
                self.feed.load_history(sym, self.hist_rest.candles(sym, self.s.interval))
                self.b.warmed.add(sym)
                left = len(self.history_q)
                if left % 10 == 0:
                    self.b.log("MARKET", f"history loaded: {len(self.b.warmed)} coins ready, {left} to go", "grey50")
            except Exception as e:
                self.b.log("MARKET", f"{sym} history failed ({type(e).__name__}), retrying later", "red")
                self.history_q.append(sym)
                time.sleep(5)

    def spread_bps(self, sym: str) -> float:
        q = self.feed.quote(sym)
        if q and q["bid"] > 0:
            return (q["ask"] - q["bid"]) / ((q["ask"] + q["bid"]) / 2) * 1e4
        return self.b.tradable.get(sym, {}).get("spread_bps", 99.0)


def strategy(mk: Market, s: Settings, b: Board) -> list[tuple[str, dict]]:
    """Evaluate each coin once per newly closed candle."""
    b.status["STRATEGY"] = "analyzing"
    sigs, checked = [], 0
    for sym in list(b.tradable):
        if sym not in b.warmed:
            continue
        candles = mk.feed.closed_candles(sym)
        if len(candles) < warmup(s) or b.last_checked.get(sym) == candles[-1][0]:
            continue
        b.last_checked[sym] = candles[-1][0]
        checked += 1
        sig = entry_signal(candles, s, mk.spread_bps(sym))
        if sig:
            sigs.append((sym, sig))
            b.log("STRATEGY", f"BUY {sym}: {s.breakout_lookback * s.interval / 60:g}h breakout, volume {sig['vol_x']:.1f}x, move size {sig['atr_pct']:.2f}%",
                  "green")
    if checked:
        b.counts["checks"] += checked
        b.counts["signals"] += len(sigs)
        if not sigs:
            b.log("STRATEGY", f"candle closed: checked {checked} coins, no breakouts", "grey50")
    b.status["STRATEGY"] = "waiting for candle"
    return sigs


def risk(sigs, mk: Market, acct: PaperAccount, s: Settings, b: Board) -> list[tuple[str, dict]]:
    if not sigs:
        return []
    b.status["RISK"] = "checking"
    ok = []
    held = {p["symbol"] for p in acct.positions()} | set(b.pending)
    equity = acct.equity()
    for sym, sig in sorted(sigs, key=lambda x: -x[1]["vol_x"]):  # strongest volume first
        why = None
        if sym in held:
            why = "already holding it (or order waiting)"
        elif len(held) + len(ok) >= s.max_positions:
            why = f"max {s.max_positions} positions"
        elif acct.today_pnl() <= -s.daily_loss_limit * acct.start:
            why = f"daily loss limit (-{s.daily_loss_limit:.0%}) hit"
        elif b.cooldown.get(sym, 0) > time.time():
            why = f"cooldown {s.cooldown_min} min"
        elif not mk.feed.connected:
            why = "live feed down"
        else:
            bids, asks = mk.feed.book(sym)
            depth_usd = sum(p * q for p, q in asks)
            size = equity * s.position_pct
            if not asks:
                why = "no order book yet"
            elif size > depth_usd * s.max_book_take:
                why = f"book too thin (${depth_usd:,.0f} on offer)"
            elif mk.spread_bps(sym) > s.max_spread_bps:
                why = f"spread widened to {mk.spread_bps(sym):.0f} bps"
        if why:
            b.counts["vetoed"] += 1
            b.log("RISK", f"VETO {sym}: {why}", "red")
        else:
            ok.append((sym, sig))
            b.log("RISK", f"OK {sym}: size {s.position_pct:.0%} of account", "green")
    b.status["RISK"] = "idle"
    return ok


def trade(approved, mk: Market, acct: PaperAccount, s: Settings, b: Board) -> None:
    maker = s.mode == "maker"
    fee_rate = (s.maker_fee_pct if maker else s.taker_fee_pct) / 100
    for sym, sig in approved:
        bids, asks = mk.feed.book(sym)
        reserved = sum(o["usd"] * (1 + fee_rate) for o in b.pending.values())
        usd = min(acct.equity() * s.position_pct, (acct.cash - reserved) / (1 + fee_rate))
        if usd < 10:
            b.log("TRADER", "not enough cash", "red")
            break
        if maker:
            if not bids:
                continue
            limit = bids[0][0]  # join the best bid: we pay no spread, but must wait for a seller
            b.pending[sym] = {"limit": limit, "usd": usd, "sig": sig, "placed": time.time(),
                              "expires": time.time() + s.entry_timeout_candles * s.interval * 60}
            b.log("TRADER", f"ORDER {sym}: limit buy ${usd:,.0f} @ {limit:.6g}, waits up to "
                            f"{s.entry_timeout_candles * s.interval} min", "cyan")
            continue
        qty, spent, avg = walk_book(asks, usd=usd)
        if qty <= 0:
            continue
        fee = spent * fee_rate
        stop, target = levels(avg, sig["atr"], s)
        acct.open(sym, qty, avg, spent, fee, stop, target, sig["atr"])
        b.counts["buys"] += 1
        b.log("TRADER", f"BUY {sym} ${spent:,.0f} @ {avg:.6g} (fee ${fee:.2f}) stop {stop:.6g} target {target:.6g}",
              "bold green")
    guard(mk, acct, s, b)


def check_pending(mk: Market, acct: PaperAccount, s: Settings, b: Board) -> None:
    """Maker mode: a waiting buy fills only once the price trades BELOW our limit
    (then every order at our price, including ours, has surely been filled)."""
    now = time.time()
    for sym, o in list(b.pending.items()):
        bids, _ = mk.feed.book(sym)
        if bids and bids[0][0] < o["limit"]:
            fee = o["usd"] * s.maker_fee_pct / 100
            stop, target = levels(o["limit"], o["sig"]["atr"], s)
            acct.open(sym, o["usd"] / o["limit"], o["limit"], o["usd"], fee, stop, target, o["sig"]["atr"])
            b.counts["buys"] += 1
            del b.pending[sym]
            b.log("TRADER", f"FILLED {sym} ${o['usd']:,.0f} @ {o['limit']:.6g} (maker fee ${fee:.2f})", "bold green")
        elif now > o["expires"]:
            del b.pending[sym]
            b.counts["missed"] += 1
            b.log("TRADER", f"MISSED {sym}: price never came back to {o['limit']:.6g}, order cancelled", "grey50")


def guard(mk: Market, acct: PaperAccount, s: Settings, b: Board) -> None:
    """Watch open trades on the live bid price."""
    if b.pending:
        check_pending(mk, acct, s, b)
    pos = acct.positions()
    mk._held = {p["symbol"] for p in pos} | set(b.pending)
    st = []
    if pos:
        st.append(f"guarding {len(pos)}")
    if b.pending:
        st.append(f"{len(b.pending)} orders waiting")
    b.status["TRADER"] = ", ".join(st) or "waiting"
    maker = s.mode == "maker"
    fee_rate = s.taker_fee_pct / 100
    now = time.time()
    for p in pos:
        bids, _ = mk.feed.book(p["symbol"])
        q = mk.feed.quote(p["symbol"])
        if not bids or not q:
            continue
        bid = bids[0][0]
        _, asks = mk.feed.book(p["symbol"])
        acct.update(p["symbol"], last=bid)
        reason = None
        if bid <= p["stop"]:
            reason = "break-even stop" if p["breakeven"] else "stop loss"
        elif maker and asks and asks[0][0] > p["target"]:
            # our resting sell limit at the target: price traded through it, so we were filled there
            got = p["qty"] * p["target"]
            fee = got * s.maker_fee_pct / 100
            pnl = acct.close(p, got, p["target"], fee, "take profit")
            b.cooldown[p["symbol"]] = now + s.cooldown_min * 60
            b.log("TRADER", f"SELL {p['symbol']}: take profit (maker) -> P&L ${pnl:+,.2f}",
                  "bold green" if pnl > 0 else "bold red")
            continue
        elif not maker and bid >= p["target"]:
            reason = "take profit"
        elif now - p["opened"] >= s.max_hold_candles * s.interval * 60:
            reason = "time limit"
        elif not p["breakeven"] and bid >= p["entry"] + s.breakeven_at_atr * p["atr"]:
            be = p["entry"] * (1 + fee_rate + (s.maker_fee_pct if maker else s.taker_fee_pct) / 100)
            acct.update(p["symbol"], stop=max(p["stop"], be), breakeven=1)
            b.log("TRADER", f"{p['symbol']} up 1 ATR: stop moved to break-even", "cyan")
        if reason:
            qty, got, avg = walk_book(bids, qty=p["qty"])
            if qty < p["qty"] * 0.999:  # book too thin right now: value the rest at 5% worse
                rest = p["qty"] - qty
                got += rest * bid * 0.95
                avg = got / p["qty"]
            fee = got * fee_rate
            pnl = acct.close(p, got, avg, fee, reason)
            b.cooldown[p["symbol"]] = now + s.cooldown_min * 60
            b.log("TRADER", f"SELL {p['symbol']}: {reason} -> P&L ${pnl:+,.2f}", "bold green" if pnl > 0 else "bold red")
