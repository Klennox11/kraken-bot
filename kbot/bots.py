"""The live bots.

One MARKET (shared by every bot): keeps the coin list fresh, streams live Kraken data, and
downloads candle history for each timeframe the bots need.

Each trading bot has its own STRATEGY, RISK and TRADER steps and its own fake account:
  STRATEGY  checks every coin each time one of its candles closes -> BUY signals (and rule exits)
  RISK      vetoes signals that break the rules
  TRADER    fills orders on the live order book, guards open trades (stop / target / time)
"""
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .config import Settings, fee_tier
from .kraken import KrakenFeed, KrakenREST
from .paper import PaperAccount, walk_book
from .strategy import exit_flags, signals, warmup

BOTS = ("MARKET", "STRATEGY", "RISK", "TRADER")


@dataclass
class Board:
    """A bot's whiteboard: what it's doing, for the dashboard."""
    name: str = ""
    logs: dict = field(default_factory=lambda: {b: deque(maxlen=40) for b in BOTS})
    feed: deque = field(default_factory=lambda: deque(maxlen=600))  # all of this bot's lines, newest last
    status: dict = field(default_factory=lambda: {"MARKET": "starting", "STRATEGY": "warming up",
                                                  "RISK": "idle", "TRADER": "waiting"})
    last_checked: dict = field(default_factory=dict)
    cooldown: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    counts: dict = field(default_factory=lambda: dict(checks=0, signals=0, vetoed=0, buys=0, missed=0))
    tier: int = 0
    eq_hist: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)       # long-run stats, refreshed every minute
    thoughts: list = field(default_factory=list)    # "if the day ended now" explanation (2 lines)
    thoughts_at: float = 0.0
    started: float = field(default_factory=time.time)

    def log(self, bot: str, msg: str, style: str = "white") -> None:
        if self.logs[bot] and self.logs[bot][-1][1] == msg:
            return
        entry = (time.strftime("%H:%M:%S"), msg, style)
        self.logs[bot].append(entry)
        if bot != "MARKET":
            self.feed.append(entry + (time.time(),))


class Market:
    def __init__(self, s: Settings, b: Board, intervals=(5,)):
        self.s, self.b = s, b
        self.intervals = tuple(sorted(set(intervals)))
        self.rest, self.hist_rest = KrakenREST(), KrakenREST()
        self.feed = KrakenFeed(self.intervals)
        self.history_q: deque = deque()
        self.markets: list = []
        self.tradable: dict = {}
        self.warmed: dict = {iv: set() for iv in self.intervals}
        self.extra: set = set()   # coins some bot holds or always needs, even if not "tradable"
        threading.Thread(target=self._history_worker, daemon=True).start()

    def refresh_universe(self, always: set = frozenset()) -> None:
        b, s = self.b, self.s
        b.status["MARKET"] = "scanning"
        markets = self.rest.markets(s)
        self.markets = markets
        self.mins = {m["symbol"]: (m.get("ordermin", 0), m.get("costmin", 0)) for m in markets}
        new = {m["symbol"]: m for m in markets if m["tradable"] or m["symbol"] in always}
        added = set(new) - set(self.tradable)
        removed = set(self.tradable) - set(new)
        self.tradable = new
        self.feed.set_symbols(set(new) | self.extra)
        for iv in self.intervals:  # fastest timeframe first, biggest coins first
            for sym in sorted(added, key=lambda x: -new[x]["vol_usd"]):
                if sym not in self.warmed[iv]:
                    self.history_q.append((sym, iv))
        if time.time() - getattr(self, "_last_scan_log", 0) >= 3600:  # routine re-scans: one line per hour
            self._last_scan_log = time.time()
            b.log("MARKET", f"scanned {len(markets)} USD coins -> {len(new)} tradable "
                            f"(+{len(added)} / -{len(removed)} since last check)", "cyan")
        b.status["MARKET"] = "streaming"

    def _history_worker(self) -> None:
        done = 0
        while True:
            if not self.history_q:
                time.sleep(0.5)
                continue
            sym, iv = self.history_q.popleft()
            try:
                # reuse a saved copy if it's younger than one candle (fast restarts)
                self.feed.load_history(sym, self.hist_rest.candles(sym, iv, max_age_s=iv * 60), iv)
                self.warmed[iv].add(sym)
                done += 1
                if not self.history_q:  # one line when finished (not one every 10 coins)
                    if done > 5:
                        self.b.log("MARKET", f"price history ready: {done} coin downloads", "grey50")
                    done = 0
            except Exception as e:
                self.b.log("MARKET", f"{sym} history failed ({type(e).__name__}), retrying", "red")
                self.history_q.append((sym, iv))
                time.sleep(5)

    def coins_for(self, s) -> list[str]:
        """The coins one bot may use: the arena watches the loosest list any bot needs, and each bot
        keeps its own volume/spread filter (so adding ATH-BREAKOUT doesn't change the other bots)."""
        out = []
        for c, rec in self.tradable.items():
            if c not in self.warmed.get(1440, set()):
                continue
            if c == "BTC/USD" or (rec.get("vol_usd", 0) >= s.min_volume_usd and rec.get("spread_bps", 1e9) <= s.max_spread_bps):
                out.append(c)
        return out

    def ready(self, iv: int) -> int:
        return len(self.warmed.get(iv, set()) & set(self.tradable))

    def spread_bps(self, sym: str) -> float:
        q = self.feed.quote(sym)
        if q and q["bid"] > 0:
            return (q["ask"] - q["bid"]) / ((q["ask"] + q["bid"]) / 2) * 1e4
        return self.tradable.get(sym, {}).get("spread_bps", 99.0)


class Bot:
    """One trading bot: its settings, its whiteboard and its own fake account."""

    def __init__(self, s: Settings, acct: PaperAccount, b: Board | None = None):
        self.s, self.acct = s, acct
        self.b = b or Board(name=s.bot)
        self.b.name = s.bot

    def load_trade_history(self, limit: int = 500) -> None:
        """Rebuild the LIVE TRADES lines from the saved account, so a restart doesn't blank the panel."""
        events = []
        for p in self.acct.positions():
            events.append((p["opened"], f"BUY {p['symbol']} ${p['cost']:,.0f} @ {p['entry']:.6g}", "bold green"))
        for t in self.acct.trades(limit):
            events.append((t["opened"], f"BUY {t['symbol']} ${t['cost']:,.0f} @ {t['entry']:.6g}", "bold green"))
            events.append((t["closed"], f"SELL {t['symbol']}: {t['reason']} -> P&L ${t['pnl']:+,.2f}",
                           "bold green" if t["pnl"] > 0 else "bold red"))
        for ts, msg, style in sorted(events)[-limit:]:
            self.b.feed.append((time.strftime("%H:%M:%S", time.localtime(ts)), msg, style, ts))

    def coins(self, mk: Market) -> list[str]:
        if self.s.only_coins:
            return [c for c in self.s.only_coins if c in mk.tradable]
        return list(mk.tradable)

    # ---------- fee tier follows this bot's own 30-day volume
    def update_tier(self) -> None:
        s, b = self.s, self.b
        if not s.auto_tier:
            return
        n, mk_fee, tk_fee = fee_tier(self.acct.volume_30d())
        if b.tier and n != b.tier:
            b.log("TRADER", f"30-day volume reached Kraken fee TIER {n}: maker {mk_fee:.2f}% / taker {tk_fee:.2f}%",
                  "bold green")
        s.maker_fee_pct, s.taker_fee_pct, b.tier = mk_fee, tk_fee, n

    # ---------- STRATEGY
    def strategy(self, mk: Market) -> list[tuple[str, dict]]:
        s, b = self.s, self.b
        if s.strategy == "lab":
            return self.lab_step(mk)
        b.status["STRATEGY"] = "analyzing"
        sigs, checked, closed = [], 0, set()
        held = {p["symbol"] for p in self.acct.positions()}
        for sym in self.coins(mk) + [h for h in held if h not in mk.tradable]:
            if sym not in mk.warmed[s.interval]:
                continue
            candles = mk.feed.closed_candles(sym, s.interval)
            if len(candles) < warmup(s) or b.last_checked.get(sym) == candles[-1][0]:
                continue
            b.last_checked[sym] = candles[-1][0]
            checked += 1
            # rule-based exits (trend / sma): sell at this close
            if sym in held and s.exit in ("channel", "sma") and exit_flags(candles, s)[-1]:
                closed.add(sym)
                self.sell_now(mk, sym, "trend over")
                continue
            sig = signals(candles, s, mk.spread_bps(sym))[-1]
            if sig:
                sigs.append((sym, sig))
        if s.strategy == "rotation" and checked:
            self.rotate(mk, sigs, held)
            sigs = []
        else:
            for sym, sig in sigs:
                b.log("STRATEGY", f"BUY {sym}: {sig['why']}", "green")
        if checked:
            b.counts["checks"] += checked
            b.counts["signals"] += len(sigs)
            if not sigs and s.strategy != "rotation" and checked >= 5:
                b.log("STRATEGY", f"{s.tf()} candle closed: checked {checked} coins, nothing yet", "grey50")
        b.status["STRATEGY"] = "waiting for candle"
        return sigs

    def lab_step(self, mk: Market) -> list[tuple[str, dict]]:
        """Strategy-lab bots: once per daily close, run the EXACT tested lab code on the live daily
        candles, get target weights, sell what's no longer wanted, and return the buys."""
        from .lab import market_from, weights_for
        s, b, acct = self.s, self.b, self.acct
        btc = mk.feed.closed_candles("BTC/USD", 1440)
        if not btc or b.last_checked.get("__day") == btc[-1][0]:
            b.status["STRATEGY"] = "waiting for daily candle"
            return []
        warm = [c for c in mk.tradable if c in mk.warmed.get(1440, set())]
        if "BTC/USD" not in warm or len(warm) < 0.8 * len(mk.tradable):
            b.status["STRATEGY"] = f"loading daily history {len(warm)}/{len(mk.tradable)}"
            return []
        coins = mk.coins_for(s)
        b.last_checked["__day"] = btc[-1][0]
        b.status["STRATEGY"] = "analyzing"
        held = {p["symbol"] for p in acct.positions()}
        if s.lab.get("kind") == "crowd":   # fresh Bitcoin futures data (premium + long/short) for the filter
            try:
                from .deriv import download
                download(["BTC/USD"], max_age_s=3 * 3600, say=lambda *_: None)
            except Exception as e:
                b.log("STRATEGY", f"futures data unavailable ({type(e).__name__}); filter uses the last saved data", "grey50")
        series = {c: mk.feed.closed_candles(c, 1440) for c in set(coins) | held}
        series = {c: v for c, v in series.items() if len(v) >= 30}
        m = market_from(series, {c: mk.spread_bps(c) for c in series})
        Wt = weights_for(m, s.lab)
        row = Wt[-1]
        target = {m.coins[j]: float(row[j]) for j in range(len(m.coins)) if row[j] > 1e-6}
        if not held and not acct.trades(1) and len(Wt) > 1:
            # a brand-new bot doesn't jump into trades its rules started days ago (at a worse price):
            # its first buys are only FRESH signals, coins its rules pick today but not yesterday
            fresh = {m.coins[j] for j in range(len(m.coins)) if row[j] > 1e-6 and Wt[-2][j] <= 1e-6}
            late = sorted(set(target) - fresh)
            if late:
                b.log("STRATEGY", "new bot: skipping trades already in progress (" +
                      ", ".join(x.split("/")[0] for x in late[:5]) + "); waiting for fresh signals", "grey50")
            target = {k: v for k, v in target.items() if k in fresh}
        b.counts["checks"] += len(series)
        for sym in sorted(held - set(target)):
            self.sell_now(mk, sym, "strategy exit")
        if target:
            b.log("STRATEGY", "PLAN: hold " + ", ".join(f"{k.split('/')[0]} {v:.0%}" for k, v in
                                                   sorted(target.items(), key=lambda kv: -kv[1])[:6]), "cyan")
        else:
            b.log("STRATEGY", "PLAN: hold nothing, stay in cash (no coin qualifies / BTC below its average)", "grey50")
        buys = [(sym, dict(weight=w, atr=0.0, stop_dist=None, target_dist=None, score=w, why="lab target"))
                for sym, w in target.items() if sym not in held]
        b.counts["signals"] += len(buys)
        b.status["STRATEGY"] = "waiting for daily candle"
        return buys

    def rotate(self, mk: Market, sigs: list, held: set) -> None:
        """Rotation bot: keep the top N by momentum; sell what drops out of the top 2N."""
        s, b = self.s, self.b
        ranked = sorted(sigs, key=lambda x: -x[1]["score"])
        top = [x for x, _ in ranked[:s.rotation_top]]
        keep = {x for x, _ in ranked[:2 * s.rotation_top]}
        for sym in held - keep:
            self.sell_now(mk, sym, "fell out of top")
        b.log("STRATEGY", "TOP: " + ", ".join(f"{x.split('/')[0]} {d['score']:+.0f}%" for x, d in ranked[:s.rotation_top])
              if ranked else "no coin has positive momentum: stay in cash", "cyan")
        self._rotation_buys = [(x, d) for x, d in ranked[:s.rotation_top] if x not in held]

    # ---------- RISK
    def risk(self, mk: Market, sigs) -> list[tuple[str, dict]]:
        s, b, acct = self.s, self.b, self.acct
        if s.strategy == "rotation":
            sigs, self._rotation_buys = getattr(self, "_rotation_buys", []), []
        if not sigs:
            return []
        b.status["RISK"] = "checking"
        ok = []
        held = {p["symbol"] for p in acct.positions()} | set(b.pending)
        equity = acct.equity()
        for sym, sig in sorted(sigs, key=lambda x: -x[1]["score"]):
            why = None
            if sym in held:
                why = "already holding it"
            elif len(held) + len(ok) >= s.max_positions:
                why = f"max {s.max_positions} positions"
            elif acct.today_pnl() <= -s.daily_loss_limit * acct.start:
                why = f"daily loss limit (-{s.daily_loss_limit:.0%}) hit"
            elif b.cooldown.get(sym, 0) > time.time():
                why = "cooldown"
            elif not mk.feed.connected:
                why = "live feed down"
            else:
                _, asks = mk.feed.book(sym)
                depth_usd = sum(p * q for p, q in asks)
                if not asks:
                    why = "no order book yet"
                elif equity * sig.get("weight", s.position_pct) > depth_usd * s.max_book_take:
                    why = f"book too thin (${depth_usd:,.0f} on offer)"
                elif mk.spread_bps(sym) > s.max_spread_bps:
                    why = f"spread widened to {mk.spread_bps(sym):.0f} bps"
            if why:
                b.counts["vetoed"] += 1
                b.log("RISK", f"VETO {sym}: {why}", "red")
            else:
                ok.append((sym, sig))
                b.log("RISK", f"OK {sym}: size {sig.get('weight', s.position_pct):.0%} of account", "green")
        b.status["RISK"] = "idle"
        return ok

    # ---------- TRADER
    def trade(self, mk: Market, approved) -> None:
        s, b, acct = self.s, self.b, self.acct
        maker = s.mode == "maker" and s.exit == "levels"
        fee_rate = (s.maker_fee_pct if maker else s.taker_fee_pct) / 100
        for sym, sig in approved:
            bids, asks = mk.feed.book(sym)
            reserved = sum(o["usd"] * (1 + fee_rate) for o in b.pending.values())
            usd = min(acct.equity() * sig.get("weight", s.position_pct), (acct.cash - reserved) / (1 + fee_rate))
            if usd < 2:  # never worth the fee (Kraken's real per-coin minimum is checked below)
                b.log("TRADER", f"skip {sym}: not enough cash", "red")
                continue
            if maker:
                if not bids:
                    continue
                limit = bids[0][0]
                b.pending[sym] = {"limit": limit, "usd": usd, "sig": sig,
                                  "expires": time.time() + s.entry_timeout_candles * s.interval * 60}
                b.log("TRADER", f"ORDER {sym}: limit buy ${usd:,.0f} @ {limit:.6g}", "cyan")
                continue
            omin, cmin = getattr(mk, "mins", {}).get(sym, (0, 0))
            if asks and (usd / asks[0][0] < omin or usd < max(cmin, 0.5)):
                b.log("TRADER", f"skip {sym}: ${usd:,.2f} is below Kraken's minimum order "
                                f"({omin:g} coins ≈ ${omin * asks[0][0]:,.2f})", "grey50")
                continue
            qty, spent, avg = walk_book(asks, usd=usd)
            if qty <= 0:
                continue
            fee = spent * fee_rate
            stop = avg - sig["stop_dist"] if sig.get("stop_dist") else 0.0
            target = avg + sig["target_dist"] if sig.get("target_dist") else 1e30
            acct.open(sym, qty, avg, spent, fee, stop, target, sig["atr"])
            b.counts["buys"] += 1
            b.log("TRADER", f"BUY {sym} ${spent:,.0f} @ {avg:.6g} (fee ${fee:.2f})", "bold green")
        self.guard(mk)

    def sell_now(self, mk: Market, sym: str, reason: str) -> None:
        p = next((p for p in self.acct.positions() if p["symbol"] == sym), None)
        bids, _ = mk.feed.book(sym)
        if p and bids:
            self._close(p, bids, bids[0][0], reason)

    def _close(self, p, bids, bid, reason) -> None:
        qty, got, avg = walk_book(bids, qty=p["qty"])
        if qty < p["qty"] * 0.999:  # book too thin: value the rest 5% worse
            got += (p["qty"] - qty) * bid * 0.95
            avg = got / p["qty"]
        fee = got * self.s.taker_fee_pct / 100
        pnl = self.acct.close(p, got, avg, fee, reason)
        self.b.cooldown[p["symbol"]] = time.time() + self.s.cooldown_min * 60
        self.b.log("TRADER", f"SELL {p['symbol']}: {reason} -> P&L ${pnl:+,.2f}",
                   "bold green" if pnl > 0 else "bold red")

    def check_pending(self, mk: Market) -> None:
        s, b, acct = self.s, self.b, self.acct
        now = time.time()
        for sym, o in list(b.pending.items()):
            bids, _ = mk.feed.book(sym)
            if bids and bids[0][0] < o["limit"]:
                fee = o["usd"] * s.maker_fee_pct / 100
                sig = o["sig"]
                acct.open(sym, o["usd"] / o["limit"], o["limit"], o["usd"], fee,
                          o["limit"] - sig["stop_dist"], o["limit"] + sig["target_dist"], sig["atr"])
                b.counts["buys"] += 1
                del b.pending[sym]
                b.log("TRADER", f"FILLED {sym} @ {o['limit']:.6g} (maker fee ${fee:.2f})", "bold green")
            elif now > o["expires"]:
                del b.pending[sym]
                b.counts["missed"] += 1
                b.log("TRADER", f"MISSED {sym}: price never came back", "grey50")

    def guard(self, mk: Market) -> None:
        s, b, acct = self.s, self.b, self.acct
        if b.pending:
            self.check_pending(mk)
        pos = acct.positions()
        st = [f"guarding {len(pos)}"] if pos else []
        if b.pending:
            st.append(f"{len(b.pending)} orders waiting")
        b.status["TRADER"] = ", ".join(st) or "waiting"
        maker = s.mode == "maker" and s.exit == "levels"
        now = time.time()
        for p in pos:
            bids, asks = mk.feed.book(p["symbol"])
            if not bids:
                continue
            bid = bids[0][0]
            acct.update(p["symbol"], last=bid)
            if s.exit != "levels":
                if p["stop"] and bid <= p["stop"]:
                    self._close(p, bids, bid, "stop loss")
                continue
            reason = None
            if bid <= p["stop"]:
                reason = "break-even stop" if p["breakeven"] else "stop loss"
            elif maker and asks and asks[0][0] > p["target"]:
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
            elif (not p["breakeven"] and s.breakeven_at_atr < 50
                  and bid >= p["entry"] + s.breakeven_at_atr * p["atr"]):
                be = p["entry"] * (1 + 2 * s.taker_fee_pct / 100)
                acct.update(p["symbol"], stop=max(p["stop"], be), breakeven=1)
                b.log("TRADER", f"{p['symbol']} moving up: stop moved to break-even", "cyan")
            if reason:
                self._close(p, bids, bid, reason)

    def refresh_stats(self) -> None:
        """Long-run numbers for the dashboard (from the saved equity history)."""
        acct, now = self.acct, time.time()
        hist = acct.history()
        eq = acct.equity()
        vals = [v for _, v in hist] + [eq]
        peak, dd = acct.start, 0.0
        for v in vals:
            peak = max(peak, v)
            dd = min(dd, v / peak - 1)
        week = [v for t, v in hist if t >= now - 7 * 86400]
        self.b.stats = dict(days=(now - acct.created()) / 86400, maxdd=dd,
                            d7=(eq / week[0] - 1) if week else 0.0)
        self.b.eq_hist = vals

    def step(self, mk: Market) -> None:
        approved = self.risk(mk, self.strategy(mk))
        self.trade(mk, approved)


# ---------------------------------------------------------------- bot thoughts (between decisions)
def explain_all(bots: list["Bot"], mk: Market) -> None:
    """For every lab bot: 'if the day ended right now, what would I do, and why?'
    Uses the same lab code as the real decision, on the closed daily candles + today's live price.
    Writes 2 lines per bot into bot.b.thoughts. Nothing is traded here."""
    import numpy as np

    from .lab import market_from, ret, sma, universe, weights_for
    coins = [c for c in mk.tradable if c in mk.warmed.get(1440, set())]
    held_all = {p["symbol"] for bot in bots for p in bot.acct.positions()}
    if "BTC/USD" not in coins:
        return
    series = {}
    for c in set(coins) | held_all:
        cs = mk.feed.closed_candles(c, 1440)
        q = mk.feed.quote(c)
        if len(cs) >= 30 and q:  # add today's candle-so-far at the live price ("if the day ended now")
            last = q["last"]
            cs = cs + [(cs[-1][0] + 86400, last, last, last, last, 0.0)]
            series[c] = cs
    if "BTC/USD" not in series:
        return
    full = market_from(series, {c: mk.spread_bps(c) for c in series})
    markets = {}

    def market_for(s):   # each bot sees its own coin list (same as its real 7 pm decision)
        mine = (set(mk.coins_for(s)) | held_all) & set(series)
        key = frozenset(mine)
        if key not in markets:
            markets[key] = full if len(mine) == len(series) else market_from(
                {c: series[c] for c in mine}, {c: mk.spread_bps(c) for c in mine})
        return markets[key]
    m = full
    C = m.C
    btc = m.idx("BTC/USD")
    px_btc = C[-1, btc]

    def btc_vs(n):
        avg = sma(C, n)[-1, btc]
        return px_btc / avg - 1, avg

    def short(sym):
        return sym.split("/")[0]

    for bot in bots:
        s = bot.s
        if s.strategy == "sma":  # BTC-TREND: same rule expressed as a lab spec, so it can explain itself
            spec = dict(kind="sma", univ="BTC+ETH", n=s.sma_len)
        elif s.strategy != "lab":
            continue
        else:
            spec = s.lab
        m = market_for(s)
        C = m.C
        crowd = None
        if spec["kind"] == "crowd":   # explain the base strategy, plus the futures filter's state
            from .deriv import crowd_gate
            try:
                crowd = bool(crowd_gate(m, spec.get("n", 90), spec.get("q", 0.9))[-1])
            except Exception:
                crowd = None
        k = spec["base"]["kind"] if spec["kind"] == "crowd" else spec["kind"]
        try:
            row = weights_for(m, spec)[-1]
        except Exception as e:  # never let an explanation crash the arena
            bot.b.thoughts = [f"(can't explain right now: {type(e).__name__}: {str(e)[:60]})", ""]
            continue
        if spec["kind"] == "crowd":
            spec = spec["base"]
        target = {m.coins[j] for j in range(len(m.coins)) if row[j] > 1e-6}
        held = {p["symbol"] for p in bot.acct.positions()}
        sell, buy, keep = sorted(held - target), sorted(target - held), held & target

        # line 1: the mode and why
        if k in ("regime", "ensemble", "score_rotation", "ind", "resid", "ath", "rocket") and spec.get("filt"):
            d, avg = btc_vs(spec["filt"])
            if k in ("score_rotation", "ath", "rocket"):
                mode = "TRADING" if d > 0 else "CASH"
                why = f"BTC {d:+.1%} vs {spec['filt']}d avg (${avg:,.0f})"
            else:
                mode = "MOMENTUM" if d > 0 else "DIP-BUY"
                why = f"BTC {d:+.1%} vs {spec['filt']}d avg (${avg:,.0f})"
        elif k == "sma":
            d, avg = btc_vs(spec["n"])
            mode, why = ("HOLD BTC/ETH" if d > 0 else "CASH"), f"BTC {d:+.1%} vs {spec['n']}d avg (${avg:,.0f})"
        elif k == "rsi":
            mode, why = "DIP-BUY", f"buys RSI<{spec['buy_below']}, sells RSI>{spec['sell_above']}"
        elif k == "blend":
            mode, why = "MIX", f"{len(spec['parts'])} strategies in one"
        else:
            mode, why = k.upper(), ""
        if crowd is not None:
            why += " · futures crowd: " + ("calm, buying allowed" if crowd else "OVERHEATED, no new buys")

        # line 2: what it would do now
        if sell or buy:
            parts = []
            if sell:
                parts.append("SELL " + ", ".join(short(x) for x in sell[:4]) + (f" +{len(sell) - 4}" if len(sell) > 4 else ""))
            if buy:
                parts.append("BUY " + ", ".join(short(x) for x in buy[:4]) + (f" +{len(buy) - 4}" if len(buy) > 4 else ""))
            if keep:
                parts.append(f"keep {len(keep)}")
            act = "→ if the day ended now: " + " · ".join(parts)
        elif held:
            act = f"→ if the day ended now: keep all {len(held)} (no change)"
        else:
            mom = spec.get("mom", spec) if k in ("regime", "score_rotation", "rotation", "ind", "resid") else None
            if mom and mom.get("lookback") and mom.get("univ"):
                r = np.where(universe(m, mom["univ"])[-1], ret(C, mom["lookback"])[-1], np.nan)
                if np.isfinite(r).any():
                    j = int(np.nanargmax(r))
                    if r[j] > 0:
                        act = (f"→ stays in cash · strongest coin: {short(m.coins[j])} {r[j]:+.0%} in "
                               f"{mom['lookback']}d (would buy once BTC recovers)")
                    else:
                        act = (f"→ stays in cash · no coin is rising (best: {short(m.coins[j])} {r[j]:+.0%} "
                               f"in {mom['lookback']}d)")
                else:
                    act = "→ stays in cash · no coin is rising"
            else:
                act = "→ stays in cash"
        bot.b.thoughts = [f"{mode:<12} {why}", act]
        bot.b.thoughts_at = time.time()
