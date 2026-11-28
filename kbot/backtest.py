"""Backtests on Kraken's real candle history.

portfolio()      ONE account trading ALL coins at once, candle by candle, exactly like the live bot:
                 position limits, cash, cooldowns, and Kraken fee tiers that drop as the account's
                 30-day volume grows. Used by `tournament` and `backtest`.
backtest_coin()  one coin at a time, taker vs maker orders (the fee-mode comparison).

Honest fills: enter at the NEXT candle's open + half the spread + slippage + taker fee; exit with
the same costs. If a candle touches both the stop and the target, the stop is assumed first.
"""
from collections import defaultdict, deque
from dataclasses import dataclass, field

from .config import Settings, fee_tier
from .strategy import exit_flags, signals, warmup


# ---------------------------------------------------------------- portfolio engine
@dataclass
class PResult:
    bot: str
    start: float
    equity: list = field(default_factory=list)     # [(time, equity)]
    trades: list = field(default_factory=list)     # dicts
    fees: float = 0.0
    tier: int = 1
    volume: float = 0.0
    bh_pct: float = 0.0
    days: float = 0.0

    @property
    def final(self) -> float:
        return self.equity[-1][1] if self.equity else self.start

    @property
    def ret_pct(self) -> float:
        return (self.final / self.start - 1) * 100

    @property
    def max_dd(self) -> float:
        peak, dd = self.start, 0.0
        for _, e in self.equity:
            peak = max(peak, e)
            dd = min(dd, e / peak - 1)
        return dd * 100

    @property
    def per_month(self) -> float:
        if self.days <= 0 or self.final <= 0:
            return 0.0
        return ((self.final / self.start) ** (30 / self.days) - 1) * 100


def portfolio(data: dict, s: Settings, start: float = 1_000.0) -> PResult:
    """data: {symbol: (closed candles, spread_bps)}"""
    syms = [x for x in data if not s.only_coins or x in s.only_coins]
    sigs = {x: signals(data[x][0], s, data[x][1]) for x in syms}
    exits = {x: exit_flags(data[x][0], s) for x in syms} if s.exit in ("channel", "sma") else {}
    at = defaultdict(list)
    for x in syms:
        for i, cnd in enumerate(data[x][0]):
            at[cnd[0]].append((x, i))
    times = sorted(at)
    r = PResult(s.bot, start)
    if not times:
        return r

    cash = start
    pos: dict = {}
    pending: dict = {}
    cooldown: dict = {}
    last: dict = {}
    vol: deque = deque()   # (time, usd) for the rolling 30-day volume
    vol_sum = [0.0]
    fixed_fee = None if s.auto_tier else s.taker_fee_pct

    def taker(t) -> float:
        while vol and vol[0][0] < t - 30 * 86400:
            vol_sum[0] -= vol.popleft()[1]
        if fixed_fee is not None:
            return fixed_fee / 100
        tier, _, tk = fee_tier(vol_sum[0])
        r.tier = tier
        return tk / 100

    def add_vol(t, usd):
        vol.append((t, usd))
        vol_sum[0] += usd
        r.volume += usd

    def equity() -> float:
        return cash + sum(p["qty"] * last.get(x, p["entry"]) for x, p in pos.items())

    def slip(x) -> float:
        return (data[x][1] / 2 + s.extra_slip_bps) / 1e4

    def sell(x, px_raw, t, reason):
        nonlocal cash
        p = pos.pop(x)
        got = p["qty"] * px_raw * (1 - slip(x))
        fee = got * taker(t)
        cash += got - fee
        r.fees += fee
        add_vol(t, got)
        pnl = got - fee - p["cost"]
        r.trades.append(dict(symbol=x, pnl=pnl, pnl_pct=pnl / p["cost"] * 100, reason=reason,
                             opened=p["t0"], closed=t))
        cooldown[x] = t + s.cooldown_min * 60

    for t in times:
        for x, i in at[t]:
            _, o, h, l, c, _ = data[x][0][i]
            # 1) a signal from the previous candle -> buy at this candle's open
            if x in pending:
                plan = pending.pop(x)
                if len(pos) < s.max_positions:
                    fr = taker(t)
                    usd = min(equity() * s.position_pct, cash / (1 + fr))
                    if usd >= 10:
                        px = o * (1 + slip(x))
                        fee = usd * fr
                        cash -= usd + fee
                        r.fees += fee
                        add_vol(t, usd)
                        pos[x] = dict(qty=usd / px, entry=px, raw=o, cost=usd + fee, atr=plan["atr"], i0=i, t0=t,
                                      stop=o - plan["stop_dist"] if plan["stop_dist"] else None,
                                      target=o + plan["target_dist"] if plan["target_dist"] else None, be=False)
            # 2) exits
            if x in pos:
                p = pos[x]
                if p["stop"] is not None and l <= p["stop"]:
                    sell(x, min(o, p["stop"]), t, "break-even stop" if p["be"] else "stop loss")
                elif p["target"] is not None and h >= p["target"]:
                    sell(x, max(o, p["target"]), t, "take profit")
                elif s.exit == "levels" and i - p["i0"] + 1 >= s.max_hold_candles:
                    sell(x, c, t, "time limit")
                elif exits and exits[x][i]:
                    sell(x, c, t, "trend over")
                elif (s.exit == "levels" and not p["be"] and s.breakeven_at_atr < 50
                      and h >= p["raw"] + s.breakeven_at_atr * p["atr"]):
                    p["stop"] = max(p["stop"] or 0, p["entry"] * (1 + 2 * taker(t)))
                    p["be"] = True
            last[x] = c
            # 3) new signal -> buy at the next candle's open
            sig = sigs[x][i]
            if (s.strategy != "rotation" and sig and x not in pos and x not in pending
                    and cooldown.get(x, 0) <= t):
                pending[x] = sig

        if s.strategy == "rotation":
            ranked = sorted(((sigs[x][i]["score"], x) for x, i in at[t] if sigs[x][i]), reverse=True)
            top = [x for _, x in ranked[:s.rotation_top]]
            keep = {x for _, x in ranked[:2 * s.rotation_top]}  # buffer: don't churn on small rank changes
            here = {x for x, _ in at[t]}
            for x in list(pos):
                if x in here and x not in keep:
                    sell(x, last[x], t, "fell out of top")
            for x in top:
                if x not in pos and x not in pending:
                    pending[x] = sigs[x][dict(at[t])[x]]

        r.equity.append((t, equity()))

    # value what's still open at the last price, minus what it would cost to sell
    if pos:
        t = times[-1]
        final = cash + sum(p["qty"] * last[x] * (1 - slip(x)) * (1 - taker(t)) for x, p in pos.items())
        r.equity[-1] = (t, final)
    firsts = [data[x][0][warmup(s)][1] for x in syms if len(data[x][0]) > warmup(s)]
    lasts = [data[x][0][-1][4] for x in syms if len(data[x][0]) > warmup(s)]
    if firsts:
        r.bh_pct = sum(b / a - 1 for a, b in zip(firsts, lasts)) / len(firsts) * 100
    t0 = times[min(warmup(s), len(times) - 1)]
    r.days = (times[-1] - t0) / 86400
    return r


# ---------------------------------------------------------------- one coin, taker vs maker
@dataclass
class BTrade:
    symbol: str
    entry_t: int
    gross_pct: float
    net_pct: float
    reason: str
    bars: int


def backtest_coin(symbol: str, candles: list[tuple], spread_bps: float, s: Settings) -> tuple[list[BTrade], int]:
    """Only for bots with stop/target exits. Returns (trades, missed maker entries)."""
    sigs = signals(candles, s, spread_bps)
    slip = (spread_bps / 2 + s.extra_slip_bps) / 1e4
    taker, maker = s.taker_fee_pct / 100, s.maker_fee_pct / 100
    maker_mode = s.mode == "maker"
    out, missed, i, cooldown_until = [], 0, warmup(s), 0
    while i < len(candles) - 1:
        sig = sigs[i]
        if i < cooldown_until or not sig:
            i += 1
            continue
        if maker_mode:
            limit = candles[i][4]
            k = next((k for k in range(i + 1, min(i + 1 + s.entry_timeout_candles, len(candles)))
                      if candles[k][3] < limit), None)
            if k is None:
                missed += 1
                i += 1 + s.entry_timeout_candles
                continue
            raw_entry, fill_in, in_fee, start = limit, limit, maker, k
        else:
            raw_entry = candles[i + 1][1]
            fill_in, in_fee, start = raw_entry * (1 + slip), taker, i + 1
        stop = raw_entry - sig["stop_dist"]
        target = raw_entry + sig["target_dist"]
        be_trigger = raw_entry + s.breakeven_at_atr * sig["atr"]
        exit_px, reason, out_fee, j, first = None, "", taker, start, True
        while j < len(candles):
            t, o, h, l, c, v = candles[j]
            if maker_mode and first:
                o = raw_entry
            if l <= stop:
                exit_px, out_fee = min(o, stop) * (1 - slip), taker
                reason = "stop loss" if stop < raw_entry else "break-even stop"
            elif (h > target) if maker_mode else (h >= target):
                exit_px, out_fee = (target, maker) if maker_mode else (max(o, target) * (1 - slip), taker)
                reason = "take profit"
            elif j - start + 1 >= s.max_hold_candles:
                exit_px, out_fee, reason = c * (1 - slip), taker, "time limit"
            if exit_px is not None:
                break
            if h >= be_trigger and s.breakeven_at_atr < 50:
                stop = max(stop, raw_entry * (1 + in_fee + taker + 2 * slip))
            first = False
            j += 1
        if exit_px is None:
            break
        gross = (exit_px / raw_entry - 1) * 100 if reason == "take profit" and maker_mode else \
            ((exit_px / (1 - slip)) / raw_entry - 1) * 100
        net = ((exit_px * (1 - out_fee)) / (fill_in * (1 + in_fee)) - 1) * 100
        out.append(BTrade(symbol, candles[start][0], gross, net, reason, j - i))
        cooldown_until = j + max(1, s.cooldown_min // s.interval)
        i = j + 1
    return out, missed
