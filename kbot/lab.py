"""STRATEGY LAB: test hundreds of daily strategies on real Kraken history, honestly.

Every strategy is a function that, at each daily close, decides how much of the account
to hold in each coin (a "weight", 0 to 1). The lab then:
  * applies those weights from that close to the next close,
  * charges Kraken's taker fee + half the spread on every change in weight,
  * splits history into TRAIN (first 60%) and TEST (last 40%, never used to pick settings),
  * reports monthly results: what % of months made money, worst month, biggest drop.

A strategy only "survives" if it makes money in BOTH train and test. With hundreds of variants,
some will look great by luck in one period; requiring both cuts most of the luck out.
"""
import itertools
import warnings
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

CACHE = Path(__file__).resolve().parent.parent / "data"
warnings.filterwarnings("ignore", category=RuntimeWarning)


# ---------------------------------------------------------------- data
@dataclass
class Market:
    dates: np.ndarray          # epoch seconds, one per day
    coins: list[str]
    O: np.ndarray              # [day, coin], NaN where the coin didn't trade yet
    H: np.ndarray
    L: np.ndarray
    C: np.ndarray
    V: np.ndarray              # volume in USD
    spread_bps: np.ndarray     # [coin]
    cache: dict = field(default_factory=dict, repr=False)  # per-market memo (universe masks)

    def idx(self, sym: str) -> int:
        return self.coins.index(sym)


def load_market(spreads: dict[str, float], min_days: int = 400, interval: int = 1440) -> Market:
    """Candles from the cache (daily by default, 10080 = weekly), aligned by date.
    Coins with fewer than min_days candles are dropped."""
    series = {}
    for f in CACHE.glob(f"{interval}_*.json"):
        sym = f.stem.split("_", 1)[1].replace("-", "/")
        rows = json.loads(f.read_text())[:-1]  # drop today's unfinished candle
        if len(rows) >= min_days and sym in spreads:
            series[sym] = rows
    return market_from(series, spreads)


def market_from(series: dict[str, list], spreads: dict[str, float]) -> Market:
    """Build a Market from {symbol: closed candles}. Used by the lab AND the live bots."""
    dates = sorted({r[0] for rows in series.values() for r in rows})
    di = {d: i for i, d in enumerate(dates)}
    coins = sorted(series, key=lambda s: (s not in ("BTC/USD", "ETH/USD"), s))
    shape = (len(dates), len(coins))
    O, H, L, C, V = (np.full(shape, np.nan) for _ in range(5))
    for j, sym in enumerate(coins):
        for t, o, h, l, c, v in series[sym]:
            i = di[t]
            O[i, j], H[i, j], L[i, j], C[i, j], V[i, j] = o, h, l, c, v * c
    return Market(np.array(dates), coins, O, H, L, C, V, np.array([spreads[c] for c in coins]))


# ---------------------------------------------------------------- indicators (column-wise, NaN-safe)
def sma(x, n):
    out = np.full_like(x, np.nan)
    if len(x) < n:
        return out
    cs = np.nancumsum(np.nan_to_num(x), axis=0)
    out[n - 1:] = (cs[n - 1:] - np.vstack([np.zeros((1,) + x.shape[1:]), cs[:-n]])) / n
    valid = np.isfinite(x).astype(float).cumsum(axis=0)
    cnt = valid.copy()
    cnt[n:] = valid[n:] - valid[:-n]
    out[cnt < n] = np.nan
    return out


def rolling(x, n, fn):
    out = np.full_like(x, np.nan)
    for i in range(n - 1, len(x)):
        w = x[i - n + 1:i + 1]
        with np.errstate(all="ignore"):
            out[i] = fn(w, axis=0)
    return out


def ret(x, n):
    out = np.full_like(x, np.nan)
    out[n:] = x[n:] / x[:-n] - 1
    return out


def rsi(c, n):
    d = np.diff(c, axis=0, prepend=np.nan)
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au, ad = np.full_like(c, np.nan), np.full_like(c, np.nan)
    for j in range(c.shape[1]):
        a, b, k = np.nan, np.nan, 0
        for i in range(len(c)):
            if not np.isfinite(d[i, j]):
                continue
            k += 1
            if k <= n:
                a = (0 if k == 1 else a) + up[i, j] / n
                b = (0 if k == 1 else b) + dn[i, j] / n
                if k == n:
                    au[i, j], ad[i, j] = a, b
            else:
                a = (a * (n - 1) + up[i, j]) / n
                b = (b * (n - 1) + dn[i, j]) / n
                au[i, j], ad[i, j] = a, b
    with np.errstate(all="ignore"):
        return 100 - 100 / (1 + au / ad)


# ---------------------------------------------------------------- simulation
@dataclass
class Result:
    name: str
    family: str
    params: dict
    equity: np.ndarray = field(repr=False)
    turnover: float = 0.0
    entries: int = 0
    exposure: float = 0.0
    stats: dict = field(default_factory=dict)


def simulate(m: Market, W: np.ndarray, fee_pct: float | None = None, capital: float = 1_000.0,
             maker: bool = False) -> tuple:
    """W[t, j] = weight held from close t to close t+1.
    Fees: if fee_pct is None, the REAL Kraken Pro tier is used each day, from the account's own
    dollar volume over the previous 30 days (Tier 1 0.80% taker, Tier 2 0.60%, Tier 3 0.38% ...;
    maker=True uses the maker column). Plus half the coin's spread + 0.02% slippage on every trade.
    Returns (daily returns, turnover, entries, exposure)."""
    from .config import fee_tier
    W = np.nan_to_num(W)
    W[~np.isfinite(m.C)] = 0
    tot = W.sum(axis=1, keepdims=True)
    W = np.where(tot > 1, W / np.maximum(tot, 1e-12), W)
    R = np.zeros_like(m.C)
    with np.errstate(all="ignore"):
        R[1:] = np.nan_to_num(m.C[1:] / m.C[:-1] - 1)
    gross = np.zeros(len(m.dates))
    gross[1:] = (W[:-1] * R[1:]).sum(axis=1)
    drift = np.zeros_like(W)
    drift[1:] = W[:-1] * (1 + R[1:])
    drift[1:] = drift[1:] / (1 + gross[1:, None])
    dw = np.abs(W - drift)
    spread_cost = (dw * (m.spread_bps / 2 / 1e4 + 2 / 1e4)).sum(axis=1)
    traded = dw.sum(axis=1)
    daily = np.zeros(len(m.dates))
    equity, fees_usd, tier, vol30 = capital, 0.0, 1, []
    for t in range(len(m.dates)):
        equity *= 1 + gross[t]
        if fee_pct is None:
            day = m.dates[t]
            while vol30 and vol30[0][0] < day - 30 * 86400:
                vol30.pop(0)
            tier, mk_fee, tk_fee = fee_tier(sum(v for _, v in vol30))
            rate = (mk_fee if maker else tk_fee) / 100
        else:
            rate = fee_pct / 100
        usd = traded[t] * equity
        cost = traded[t] * rate + spread_cost[t]
        fees_usd += traded[t] * rate * equity
        if usd > 0:
            vol30.append((m.dates[t], usd))
        daily[t] = (1 + gross[t]) * (1 - cost) - 1
        equity *= 1 - cost
    entries = int(((W > 0) & (drift <= 1e-9)).sum())
    # luck test: the same strategy, but its single most profitable coin earns nothing
    contrib = np.zeros_like(W)
    contrib[1:] = W[:-1] * R[1:]
    best = int(np.argmax(contrib.sum(axis=0)))
    ex_best = daily.copy()
    ex_best[1:] -= contrib[1:, best]
    simulate.last_ex_best = ex_best
    simulate.last_best_coin = m.coins[best]
    simulate.last_fees_usd = fees_usd
    simulate.last_tier = tier
    return daily, float(dw.sum()), entries, float((W.sum(axis=1) > 0).mean())


def monthly(dates, daily) -> list[tuple[str, float]]:
    out, cur, acc = [], None, 1.0
    for t, r in zip(dates, daily):
        k = datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m")
        if cur and k != cur:
            out.append((cur, acc - 1))
            acc = 1.0
        cur = k
        acc *= 1 + r
    if cur:
        out.append((cur, acc - 1))
    return out


def evaluate(m: Market, daily: np.ndarray, start: int, split: int) -> dict:
    def seg(a, b):
        d = daily[a:b]
        eq = np.cumprod(1 + d)
        peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
        dd = (eq / peak - 1).min() if len(eq) else 0
        days = max(1, b - a)
        total = eq[-1] - 1 if len(eq) else 0
        cagr = (1 + total) ** (365 / days) - 1 if total > -1 else -1
        sd = d.std()
        sharpe = d.mean() / sd * math.sqrt(365) if sd > 0 else 0
        return total, cagr, dd, sharpe
    tr = seg(start, split)
    te = seg(split, len(daily))
    full = seg(start, len(daily))
    mon = monthly(m.dates[start:], daily[start:])
    mon = mon[1:-1] if len(mon) > 3 else mon  # drop partial first/last month
    vals = [v for _, v in mon]
    last_year = float(np.prod(1 + daily[-365:]) - 1)
    return dict(last_year=last_year, train=tr[0], test=te[0], total=full[0], cagr=full[1], maxdd=full[2], sharpe=full[3],
                test_cagr=te[1], train_cagr=tr[1], months=len(vals),
                pos_months=sum(v > 0 for v in vals) / max(1, len(vals)),
                worst_month=min(vals) if vals else 0, best_month=max(vals) if vals else 0,
                avg_month=float(np.mean(vals)) if vals else 0, monthly=mon)


# ---------------------------------------------------------------- strategy families
_UNIV = {}


def universe(m: Market, name: str) -> np.ndarray:
    """Boolean [day, coin] mask. topN is rebuilt EVERY DAY from the previous 60 days of USD volume,
    so it only uses information you would actually have had on that day (no peeking ahead)."""
    # cached ON this market object (an id()-keyed global cache could hand a new market an old
    # market's mask once Python reuses the id -> wrong coins or a shape ValueError)
    if name in m.cache:
        return m.cache[name]
    mask = np.zeros(m.C.shape, bool)
    if name == "BTC":
        mask[:, m.idx("BTC/USD")] = True
    elif name == "ETH":
        mask[:, m.idx("ETH/USD")] = True
    elif name == "BTC+ETH":
        mask[:, [m.idx("BTC/USD"), m.idx("ETH/USD")]] = True
    else:
        n = int(name[3:])
        v = np.nan_to_num(m.V)
        cs = np.cumsum(v, axis=0)
        trail = np.zeros_like(v)
        w = 60 if len(m.dates) < 2 or (m.dates[1] - m.dates[0]) < 2 * 86400 else 9  # ~60 days of bars
        trail[w:] = cs[w - 1:-1] - cs[:-w]          # volume of the previous ~60 days
        for t in range(w, len(v)):
            ok = np.isfinite(m.C[t])
            row = np.where(ok, trail[t], -1)
            top = np.argsort(-row)[:n]
            mask[t, top[row[top] > 0]] = True
    m.cache[name] = mask
    return mask


def slots(W, mask):
    """Equal slot per coin in the universe (unused slots stay in cash)."""
    n = np.maximum(mask.sum(axis=1, keepdims=True), 1)
    return W * mask / n


def stateful(enter, exit_):
    """Hold from an `enter` day until an `exit_` day (per coin)."""
    W = np.zeros_like(enter, dtype=float)
    hold = np.zeros(enter.shape[1], bool)
    for i in range(len(enter)):
        hold = np.where(hold, ~exit_[i], enter[i])
        W[i] = hold
    return W


def w_rotation(m: Market, top=1, lookback=30, reb=1, filt=50, univ="top30", score="ret", buffer=0):
    """Momentum rotation: every `reb` days hold the `top` coins (of `univ`) with the best `lookback`-day
    return (or return / volatility if score="riskadj"), only while BTC is above its `filt`-day average.
    buffer=K: keep a held coin as long as it stays in the top `top+K` (less switching = fewer fees)."""
    C = m.C
    btc = m.idx("BTC/USD")
    mask = universe(m, univ)
    r = ret(C, lookback)
    if score == "riskadj":
        vol = rolling(np.diff(np.log(C), axis=0, prepend=np.nan), lookback, np.nanstd)
        with np.errstate(all="ignore"):
            r = np.where(r > 0, r / vol, r)
    r = np.where(mask, r, np.nan)
    W = np.zeros_like(C)
    cur = np.zeros(C.shape[1])
    days = (m.dates // 86400).astype(int)
    for i in range(len(C)):
        if days[i] % reb == 0:
            row = r[i]
            ok = np.isfinite(row) & (row > 0)
            order = [b for b in np.argsort(-np.where(ok, row, -np.inf)) if ok[b]]
            keep = set(order[:top + buffer])
            held = [j for j in np.nonzero(cur)[0] if j in keep]
            new = held + [b for b in order if b not in held][:max(0, top - len(held))]
            cur = np.zeros(C.shape[1])
            cur[new[:top]] = 1 / top
        W[i] = cur
    if filt:
        W = W * (C[:, btc] > sma(C, filt)[:, btc])[:, None]
    return W


RSI_SLOT_N = None   # EVERY COIN arena "option 2": each dip buy gets 1/RSI_SLOT_N of the money, as if the list were that long


def w_rsi(m: Market, univ="top10", rsi_len=14, buy_below=20, sell_above=70, trend=0):
    """RSI mean reversion: buy a coin when its RSI drops below `buy_below`, sell above `sell_above`.
    Each coin gets an equal slot of the shopping list (1/20 for the top 20)."""
    C = m.C
    rv = rsi(C, rsi_len)
    ok = (C > sma(C, trend)) if trend else np.ones_like(C, bool)
    W = stateful((rv < buy_below) & ok, rv > sell_above)
    if RSI_SLOT_N:
        return W * universe(m, univ) / RSI_SLOT_N
    return slots(W, universe(m, univ))


def w_sma(m: Market, univ="BTC+ETH", n=50):
    """Hold each coin of `univ` (equal slots) while it is above its n-day average."""
    return slots((m.C > sma(m.C, n)).astype(float), universe(m, univ))


def strategies(m: Market):
    """Yields (family, params, weight matrix). Hundreds of variants."""
    C, H, L, O = m.C, m.H, m.L, m.O
    univs = ["BTC", "ETH", "BTC+ETH", "top5", "top10"]
    sma_cache = {n: sma(C, n) for n in (5, 7, 10, 14, 20, 30, 50, 75, 100, 150, 200)}
    btc = m.idx("BTC/USD")
    vol20 = rolling(np.diff(np.log(C), axis=0, prepend=np.nan), 20, np.nanstd) * math.sqrt(365)

    # 1. price above its moving average (BTC-TREND generalised)
    for u, n in itertools.product(univs, (10, 20, 30, 50, 75, 100, 150, 200)):
        yield "sma_filter", dict(univ=u, n=n), slots((C > sma_cache[n]).astype(float), universe(m, u))

    # 2. moving-average crossover
    for u, (f, s) in itertools.product(univs, [(5, 20), (7, 30), (10, 50), (20, 50), (20, 100), (50, 200)]):
        yield "ma_cross", dict(univ=u, fast=f, slow=s), slots((sma_cache[f] > sma_cache[s]).astype(float), universe(m, u))

    # 3. Donchian channel breakout (Turtle)
    for u, (n, x) in itertools.product(univs, [(10, 5), (20, 10), (30, 10), (55, 20), (20, 5)]):
        hi = np.full_like(C, np.nan)
        lo = np.full_like(C, np.nan)
        hi[1:] = rolling(H, n, np.nanmax)[:-1]
        lo[1:] = rolling(L, x, np.nanmin)[:-1]
        yield "donchian", dict(univ=u, entry=n, exit=x), slots(stateful(C > hi, C < lo), universe(m, u))

    # 4. time-series momentum: hold if the last L days are up
    for u, lb in itertools.product(univs, (7, 14, 30, 60, 90)):
        yield "tsmom", dict(univ=u, lookback=lb), slots((ret(C, lb) > 0).astype(float), universe(m, u))

    # 5. volatility-targeted trend: SMA filter, position sized so the coin's risk is ~constant
    for u, n, tv in itertools.product(["BTC", "BTC+ETH", "top5"], (20, 50, 100), (0.4, 0.6)):
        with np.errstate(all="ignore"):
            size = np.nan_to_num(np.clip(tv / vol20, 0, 1))
        yield "voltarget", dict(univ=u, n=n, target_vol=tv), slots((C > sma_cache[n]) * size, universe(m, u))

    # 6. ensemble vote: fraction of 3 trend filters that are bullish
    for u, combo in itertools.product(univs, [(20, 50, 100), (10, 30, 100), (50, 100, 200)]):
        vote = sum((C > sma_cache[n]).astype(float) for n in combo) / 3
        yield "ensemble", dict(univ=u, smas=combo), slots(vote, universe(m, u))

    # 7. BTC/ETH dual momentum: hold whichever is stronger over L days, cash if both negative
    e = m.idx("ETH/USD")
    for lb in (7, 14, 30, 60):
        r = ret(C, lb)
        W = np.zeros_like(C)
        pick_btc = (r[:, btc] >= r[:, e]) & (r[:, btc] > 0)
        pick_eth = (r[:, e] > r[:, btc]) & (r[:, e] > 0)
        W[pick_btc, btc] = 1
        W[pick_eth, e] = 1
        yield "dual_mom", dict(lookback=lb), W

    # 8. cross-sectional momentum (rotation), rebalanced every R days, optional BTC trend filter
    for (top, lb, reb, filt, uni) in itertools.product((1, 3, 5), (7, 14, 30), (1, 7), (0, 50), ("top10", "top30")):
        yield "rotation", dict(top=top, lookback=lb, rebalance=reb, btc_filter=filt, univ=uni), \
            w_rotation(m, top, lb, reb, filt, uni)
    # 8b. more momentum ideas: risk-adjusted score, longer lookbacks, other BTC filters, a "stay while
    #     still near the top" buffer to cut switching fees, and 2-coin versions
    for (top, lb, reb, filt, uni, sc, buf) in itertools.product(
            (1, 2), (21, 30, 45, 60), (1, 3), (20, 50, 100), ("top20", "top30", "top50"), ("ret", "riskadj"), (0, 2)):
        yield "momentum+", dict(top=top, lookback=lb, rebalance=reb, btc_filter=filt, univ=uni, score=sc,
                                buffer=buf), w_rotation(m, top, lb, reb, filt, uni, sc, buf)

    # 9. RSI mean reversion, optionally only in an uptrend (price > 200-day average)
    r2, r14 = rsi(C, 2), rsi(C, 14)
    for u, (rl, rv), (lo_, hi_), trend in itertools.product(
            ["BTC", "ETH", "BTC+ETH", "top5", "top10"], [(2, r2), (14, r14)], [(10, 60), (20, 70), (30, 50)],
            (0, 100, 200)):
        if rl == 14 and lo_ == 10:
            continue
        ok = (C > sma_cache[trend]) if trend else np.ones_like(C, bool)
        yield "rsi_revert", dict(univ=u, rsi=rl, buy_below=lo_, sell_above=hi_, trend=trend), \
            slots(stateful((rv < lo_) & ok, rv > hi_), universe(m, u))

    # 9b. RSI reversion, wider grid on liquid coins, with a BTC safety switch
    for u, lo_, hi_, f in itertools.product(["top5", "top10", "top20"], (15, 20, 25), (60, 70, 80), (0, 50, 100)):
        W = w_rsi(m, u, 14, lo_, hi_, 0)
        if f:
            W = W * (C[:, btc] > sma_cache[f][:, btc])[:, None]
        yield "rsi_revert+", dict(univ=u, buy_below=lo_, sell_above=hi_, btc_filter=f), W

    # 10. buy the dip inside an uptrend, hold a fixed number of days (made up)
    for u, tn, drop, hold in itertools.product(["BTC", "BTC+ETH", "top5", "top10"], (50, 100),
                                               (0.05, 0.10, 0.15), (3, 5, 10)):
        trig = (ret(C, 3) < -drop) & (C > sma_cache[tn])
        W = np.zeros_like(C)
        for k in range(hold):
            W[k:] = np.maximum(W[k:], trig[:len(C) - k])
        yield "dip_uptrend", dict(univ=u, trend=tn, drop=drop, hold=hold), slots(W, universe(m, u))

    # 11. "fear recovery" (made up): after a 30-day drop > X%, buy when price retakes its 10-day
    #     average, sell when it loses it again
    dd30 = C / rolling(H, 30, np.nanmax) - 1
    for u, x in itertools.product(["BTC", "BTC+ETH", "top5", "top10"], (0.15, 0.25, 0.35)):
        yield "fear_recovery", dict(univ=u, drop=x), \
            slots(stateful((dd30 < -x) & (C > sma_cache[10]), C < sma_cache[10]), universe(m, u))

    # 12. day-of-week & turn-of-month seasonality on BTC (made up / folklore)
    dow = np.array([datetime.fromtimestamp(int(t), timezone.utc).weekday() for t in m.dates])
    dom = np.array([datetime.fromtimestamp(int(t), timezone.utc).day for t in m.dates])
    for d in range(7):
        W = np.zeros_like(C)
        W[dow == d, btc] = 1  # held from that day's close to the next
        yield "weekday", dict(hold_after=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][d]), W
    W = np.zeros_like(C)
    W[(dom >= 27) | (dom <= 3), btc] = 1
    yield "turn_of_month", dict(coin="BTC"), W

    # 13. ETH/BTC ratio trend, only when BTC itself is in an uptrend
    for n, f in itertools.product((20, 50), (50, 100)):
        ratio = C[:, e] / C[:, btc]
        rs = sma(ratio[:, None], n)[:, 0]
        up = C[:, btc] > sma_cache[f][:, btc]
        W = np.zeros_like(C)
        W[up & (ratio > rs), e] = 1
        W[up & ~(ratio > rs), btc] = 1
        yield "ethbtc_trend", dict(ratio_sma=n, btc_sma=f), W

    # 14. BTC regime filter + trend on alts (alts only when BTC is above its average)
    for n, u in itertools.product((20, 50), ("top5", "top10", "top30")):
        reg = (C[:, btc] > sma_cache[n][:, btc])[:, None]
        yield "btc_regime_alts", dict(btc_sma=n, univ=u), slots(((C > sma_cache[20]) & reg).astype(float), universe(m, u))


def volatility_breakout(m: Market, fee_pct: float):
    """Larry Williams: buy intraday when price rises k * yesterday's range above the open, sell at the
    close. Needs its own return math (entry is inside the day)."""
    C, H, L, O = m.C, m.H, m.L, m.O
    sma50 = sma(C, 50)
    for u, k, filt in itertools.product(["BTC", "ETH", "BTC+ETH", "top5"], (0.3, 0.5, 0.7), (0, 50)):
        mask = universe(m, u)
        rng = np.full_like(C, np.nan)
        rng[1:] = (H - L)[:-1]
        entry = O + k * rng
        hit = (H >= entry) & np.isfinite(entry) & mask
        if filt:
            prev_ok = np.zeros_like(C, bool)
            prev_ok[1:] = (C > sma50)[:-1]
            hit &= prev_ok
        cost = 2 * (fee_pct / 100 + m.spread_bps / 2 / 1e4 + 2 / 1e4)
        with np.errstate(all="ignore"):
            r = np.where(hit, C / entry - 1 - cost, 0.0)
        daily = np.nan_to_num(r).sum(axis=1) / np.maximum(mask.sum(axis=1), 1)
        yield "vol_breakout", dict(univ=u, k=k, filter=filt), daily, int(hit.sum())


def run_lab(m: Market, fee_pct: float | None = None, warm: int = 200, maker: bool = False):
    start = warm
    split = start + int((len(m.dates) - start) * 0.6)
    results = []
    for fam, params, W in itertools.chain(strategies(m), strategies_v2(m)):
        daily, turnover, entries, expo = simulate(m, W, fee_pct, maker=maker)
        r = Result(f"{fam} {params}", fam, params, np.cumprod(1 + daily[start:]), turnover, entries, expo)
        r.stats = evaluate(m, daily, start, split)
        ex = np.cumprod(1 + simulate.last_ex_best[start:])
        r.stats["ex_best"] = ex[-1] - 1
        r.stats["best_coin"] = simulate.last_best_coin.split("/")[0]
        r.stats["fees_usd"], r.stats["tier"] = simulate.last_fees_usd, simulate.last_tier
        results.append(r)
    for fam, params, daily, n in volatility_breakout(m, fee_pct or 0.80):
        r = Result(f"{fam} {params}", fam, params, np.cumprod(1 + daily[start:]), 0, n, 0)
        r.stats = evaluate(m, daily, start, split)
        r.stats["ex_best"], r.stats["best_coin"] = r.stats["total"], "-"
        results.append(r)
    # benchmarks
    for u in ("BTC", "BTC+ETH", "top10"):
        W = slots(np.ones_like(m.C), universe(m, u))
        daily, *_ = simulate(m, W, fee_pct, maker=maker)
        r = Result(f"HOLD {u}", "benchmark", dict(univ=u), np.cumprod(1 + daily[start:]))
        r.stats = evaluate(m, daily, start, split)
        r.stats["ex_best"], r.stats["best_coin"] = r.stats["total"], "-"
        results.append(r)
    return results, start, split


def yearly(dates, daily) -> dict[int, float]:
    out = {}
    for t, r in zip(dates, daily):
        y = datetime.fromtimestamp(int(t), timezone.utc).year
        out[y] = out.get(y, 1.0) * (1 + r)
    return {y: v - 1 for y, v in out.items()}


def weights_for(m: Market, spec: dict) -> np.ndarray:
    """The tested strategies, by name, so live bots run exactly the same code as the lab."""
    k = spec["kind"]
    if k == "crowd":   # round 6: a tested strategy + "don't buy when the futures crowd is overheated"
        from .deriv import apply_entry_gate, crowd_gate
        return apply_entry_gate(weights_for(m, spec["base"]), crowd_gate(m, spec.get("n", 90), spec.get("q", 0.9)))
    if k == "rotation":
        return w_rotation(m, spec["top"], spec["lookback"], spec["reb"], spec["filt"], spec["univ"],
                          spec.get("score", "ret"), spec.get("buffer", 0))
    if k == "rsi":
        return w_rsi(m, spec["univ"], 14, spec["buy_below"], spec["sell_above"], 0)
    if k == "sma":
        return w_sma(m, spec["univ"], spec["n"])
    if k == "blend":
        return sum(weights_for(m, p) for p in spec["parts"]) / len(spec["parts"])
    if k == "score_rotation":
        return _rotate(m, score_of(m, spec["score"], spec["lookback"]), spec["top"], spec.get("reb", 1),
                       spec["filt"], spec["univ"], trail=spec.get("trail", 0.0))
    if k == "regime":
        return w_regime(m, spec["mom"], spec["rsi"], spec["filt"], spec.get("breadth", 0.0))
    if k == "conviction":
        return w_conviction(m, spec["lookback"], spec["univ"], spec["filt"], spec["ratio"], spec.get("rsi"))
    if k == "crash":
        return w_crash(m, spec["coin"], spec["drop"], spec["rebound"], spec["max_days"])
    if k == "reversal":
        return w_reversal(m, spec["top"], spec["univ"], spec["filt"])
    if k == "squeeze":
        return w_squeeze(m, spec["univ"], spec["q"], spec["filt"])
    if k == "leadlag":
        return w_leadlag(m, spec["top"], spec["univ"], spec["hold_sma"])
    if k == "riskmom":
        return w_riskmom(m, spec["top"], spec["lookback"], spec["filt"], spec["univ"], spec["target"])
    if k == "ind":
        return w_ind(m, spec)
    if k == "rocket":
        return w_rocket(m, spec)
    if k == "ath":
        return w_ath(m, spec.get("liq", 100_000), spec.get("top", 3), spec.get("filt", 50), spec.get("exit", 20),
                     spec.get("max_spread", 100), spec.get("bar_days", 1))
    if k == "resid":
        return w_resid(m, spec["univ"], spec["top"], spec["lookback"], spec["filt"], spec.get("beta_n", 60))
    if k == "ensemble":
        return w_ensemble(m, tuple(spec["lookbacks"]), spec["top"], spec["univ"], spec.get("buffer", 0),
                          spec["filt"], spec.get("vol_brake", 0), spec.get("rsi"))
    raise ValueError(k)


# ================================================================ NEW IDEAS (round 2)
def _btc_up(m: Market, n: int) -> np.ndarray:
    b = m.idx("BTC/USD")
    return m.C[:, b] > sma(m.C, n)[:, b] if n else np.ones(len(m.C), bool)


def _rotate(m: Market, score: np.ndarray, top=1, reb=1, filt=100, univ="top30", buffer=0, trail=0.0):
    """Generic rotation: every `reb` days hold the `top` coins with the highest positive `score`
    (inside `univ`), only while BTC is above its `filt`-day average. trail=0.2: also sell a coin
    early if it falls 20% from its best price since we bought it (re-buy only after a new pick)."""
    C = m.C
    sc = np.where(universe(m, univ), score, np.nan)
    W = np.zeros_like(C)
    cur = np.zeros(C.shape[1])
    peak = np.zeros(C.shape[1])
    stopped = set()
    days = (m.dates // 86400).astype(int)
    for i in range(len(C)):
        if days[i] % reb == 0:
            row = sc[i]
            ok = np.isfinite(row) & (row > 0)
            order = [b for b in np.argsort(-np.where(ok, row, -np.inf)) if ok[b]]
            keep = set(order[:top + buffer])
            held = [j for j in np.nonzero(cur)[0] if j in keep]
            new = held + [b for b in order if b not in held and b not in stopped][:max(0, top - len(held))]
            stopped &= set(order[:top + buffer])  # a stopped coin can come back once it drops out and returns
            nxt = np.zeros(C.shape[1])
            nxt[new[:top]] = 1 / top
            for j in np.nonzero(nxt)[0]:
                if cur[j] == 0:
                    peak[j] = C[i, j]
            cur = nxt
        if trail:
            for j in np.nonzero(cur)[0]:
                peak[j] = max(peak[j], C[i, j]) if np.isfinite(C[i, j]) else peak[j]
                if np.isfinite(C[i, j]) and C[i, j] < peak[j] * (1 - trail):
                    cur[j] = 0
                    stopped.add(j)
        W[i] = cur
    return W * _btc_up(m, filt)[:, None]


def score_of(m: Market, kind: str, lb: int = 30) -> np.ndarray:
    C, H, V = m.C, m.H, m.V
    if kind == "ret":
        return ret(C, lb)
    if kind == "riskadj":     # return per unit of volatility: steadier climbers rank higher
        vol = rolling(np.diff(np.log(C), axis=0, prepend=np.nan), lb, np.nanstd)
        r = ret(C, lb)
        with np.errstate(all="ignore"):
            return np.where(r > 0, r / vol, np.nan)
    if kind == "accel":       # recent half of the window beat the older half: the rise is speeding up
        h = max(2, lb // 2)
        r_new = ret(C, h)
        r_old = np.full_like(C, np.nan)
        r_old[h:] = ret(C, h)[:-h]
        return np.where(r_new > 0, r_new - r_old, np.nan)
    if kind == "high":        # close to its lb-day high (and up over the window)
        hi = rolling(H, lb, np.nanmax)
        return np.where(ret(C, lb) > 0, C / hi, np.nan)
    if kind == "volsurge":    # up over the window on rising volume
        v_short = sma(np.nan_to_num(V), max(2, lb // 4))
        v_long = sma(np.nan_to_num(V), lb)
        with np.errstate(all="ignore"):
            return np.where(ret(C, lb) > 0, ret(C, lb) * (v_short / v_long), np.nan)
    if kind == "vsbtc":       # beat BTC over the window
        r = ret(C, lb)
        return r - r[:, [m.idx("BTC/USD")]]
    if kind == "vote":        # average rank across 7/14/30/60-day returns
        ranks = []
        for n in (7, 14, 30, 60):
            r = ret(C, n)
            rk = np.argsort(np.argsort(np.where(np.isfinite(r), r, -np.inf), axis=1), axis=1).astype(float)
            ranks.append(np.where(np.isfinite(r), rk, np.nan))
        avg = np.nanmean(ranks, axis=0)
        return np.where(ret(C, 30) > 0, avg + 1, np.nan)
    if kind.startswith("confirm"):  # 30-day run, but only for coins also in the top K by 7-day run
        k = int(kind[7:] or 5)
        r7 = np.where(np.isfinite(ret(C, 7)), ret(C, 7), -np.inf)
        rank = np.argsort(np.argsort(-r7, axis=1), axis=1)
        return np.where(rank < k, ret(C, lb), np.nan)
    if kind.startswith("timed_"):   # e.g. "timed_ret": base score, but only if also up over the last 3 bars
        base = score_of(m, kind[6:], lb)
        return np.where(ret(C, 3) > 0, base, np.nan)
    if kind == "newlisting":  # momentum, but only coins listed in the last ~6 months
        first = np.argmax(np.isfinite(C), axis=0)
        age = np.arange(len(C))[:, None] - first[None, :]
        return np.where((age <= 180) & (age >= 14), ret(C, lb), np.nan)
    raise ValueError(kind)


def breadth_up(m: Market, need: float, univ="top30") -> np.ndarray:
    """True on days when at least `need` (e.g. 0.6) of the liquid coins are above their 20-day average."""
    mask = universe(m, univ)
    above = (m.C > sma(m.C, 20)) & mask
    with np.errstate(all="ignore"):
        return above.sum(axis=1) / np.maximum(mask.sum(axis=1), 1) >= need


def w_regime(m: Market, mom: dict, rsi_spec: dict, filt=100, breadth=0.0):
    """Momentum while BTC is above its average (and, if breadth>0, enough coins are rising);
    the RSI dip-buyer otherwise (never idle)."""
    up = _btc_up(m, filt)
    if breadth:
        up = up & breadth_up(m, breadth)
    up = up[:, None]
    wm = weights_for(m, dict(mom, filt=0))
    wr = weights_for(m, rsi_spec)
    return np.where(up, wm, wr)


def w_crash(m: Market, coin="BTC/USD", drop=0.25, rebound=0.20, max_days=60):
    """Buy after a crash of `drop` from the 30-day high; sell after a `rebound` gain or `max_days`."""
    j = m.idx(coin)
    c, h = m.C[:, j], rolling(m.H[:, [j]], 30, np.nanmax)[:, 0]
    W = np.zeros_like(m.C)
    entry, held_for = None, 0
    for i in range(len(c)):
        if entry is None and np.isfinite(c[i]) and c[i] < h[i] * (1 - drop):
            entry, held_for = c[i], 0
        elif entry is not None:
            held_for += 1
            if c[i] >= entry * (1 + rebound) or held_for >= max_days:
                entry = None
        W[i, j] = 1.0 if entry is not None else 0.0
    return W


def w_reversal(m: Market, top=3, univ="top10", filt=100):
    """Buy yesterday's biggest losers among liquid coins, hold one day."""
    loss = -ret(m.C, 1)
    W = np.zeros_like(m.C)
    sc = np.where(universe(m, univ), loss, np.nan)
    for i in range(len(m.C)):
        row = sc[i]
        ok = np.isfinite(row) & (row > 0)
        best = [b for b in np.argsort(-np.where(ok, row, -np.inf))[:top] if ok[b]]
        W[i, best] = 1 / top
    return W * _btc_up(m, filt)[:, None]


def w_squeeze(m: Market, univ="top20", q=0.2, filt=0):
    """Volatility squeeze: when a coin's Bollinger band width is in its lowest `q` of the last 120 days
    and price breaks above the upper band, buy; sell when it closes back below its 20-day average."""
    C = m.C
    mid = sma(C, 20)
    sd = rolling(C, 20, np.nanstd)
    with np.errstate(all="ignore"):
        bw = 2 * sd / mid
    lo = rolling(bw, 120, lambda w, axis: np.nanquantile(w, q, axis=axis))
    squeezed = np.zeros_like(C, bool)
    squeezed[1:] = (bw <= lo)[:-1]
    sq_recent = rolling(squeezed.astype(float), 5, np.nanmax) > 0
    W = slots(stateful(sq_recent & (C > mid + 2 * sd), C < mid), universe(m, univ))
    return W * _btc_up(m, filt)[:, None]


def w_leadlag(m: Market, top=3, univ="top30", hold_sma=20):
    """When BTC breaks a 20-day high, hold the `top` coins that historically move the most with BTC
    (highest beta), until BTC closes below its 20-day average."""
    C = m.C
    b = m.idx("BTC/USD")
    lr = np.diff(np.log(C), axis=0, prepend=np.nan)
    beta = np.full_like(C, np.nan)
    for i in range(60, len(C)):
        x = lr[i - 59:i + 1, b]
        Y = lr[i - 59:i + 1]
        okx = np.isfinite(x)
        xv = x[okx] - x[okx].mean()
        if xv.var() == 0:
            continue
        Yv = Y[okx]
        with np.errstate(all="ignore"):
            beta[i] = np.nanmean((Yv - np.nanmean(Yv, axis=0)) * xv[:, None], axis=0) / xv.var()
    hi = np.full(len(C), np.nan)
    hi[1:] = rolling(m.H[:, [b]], 20, np.nanmax)[:-1, 0]
    on = stateful((C[:, b] > hi)[:, None], (C[:, b] < sma(C, hold_sma)[:, b])[:, None])[:, 0] > 0
    sc = np.where(universe(m, univ), beta, np.nan)
    sc[:, b] = np.nan
    W = np.zeros_like(C)
    for i in range(len(C)):
        if on[i]:
            row = sc[i]
            ok = np.isfinite(row) & (row > 0)
            best = [k for k in np.argsort(-np.where(ok, row, -np.inf))[:top] if ok[k]]
            W[i, best] = 1 / top
    return W


def w_riskmom(m: Market, top=3, lb=30, filt=100, univ="top30", target=0.6):
    """Momentum, but each pick is sized so a wild coin gets less money (target yearly volatility)."""
    W = _rotate(m, score_of(m, "ret", lb), top, 1, filt, univ)
    vol = rolling(np.diff(np.log(m.C), axis=0, prepend=np.nan), 20, np.nanstd) * math.sqrt(365)
    with np.errstate(all="ignore"):
        size = np.nan_to_num(np.clip(target / vol, 0, 1))
    return W * size


def strategies_v2(m: Market):
    """Round 2: the new ideas. Kept to modest grids (more tries = more luck sneaking in)."""
    for kind, top, lb, filt, univ, trail in itertools.product(
            ("accel", "high", "volsurge", "vsbtc", "vote"), (1, 2, 3), (14, 30, 60), (50, 100), ("top20", "top30"),
            (0.0, 0.2)):
        if kind == "vote" and lb != 30:
            continue
        yield f"mom_{kind}", dict(top=top, lookback=lb, btc_filter=filt, univ=univ, trail=trail), \
            _rotate(m, score_of(m, kind, lb), top, 1, filt, univ, trail=trail)
    for top, lb, filt, trail in itertools.product((1, 2, 3), (14, 30), (50, 100), (0.0, 0.2)):
        yield "mom_newlisting", dict(top=top, lookback=lb, btc_filter=filt, trail=trail), \
            _rotate(m, score_of(m, "newlisting", lb), top, 1, filt, "top50", trail=trail)
    for top, lb, univ, trail in itertools.product((1, 2), (21, 30), ("top20", "top30"), (0.15, 0.25)):
        yield "mom_trailing", dict(top=top, lookback=lb, univ=univ, trail=trail), \
            _rotate(m, score_of(m, "ret", lb), top, 1, 100, univ, trail=trail)
    for top, lb, filt, (buy, sell) in itertools.product((1, 2), (21, 30), (50, 100), ((25, 70), (30, 60))):
        mom = dict(kind="rotation", top=top, lookback=lb, reb=1, filt=0, univ="top30")
        rs = dict(kind="rsi", univ="top20", buy_below=buy, sell_above=sell)
        yield "regime_switch", dict(top=top, lookback=lb, btc_filter=filt, rsi=(buy, sell)), w_regime(m, mom, rs, filt)
    for coin, drop, reb_, md in itertools.product(("BTC/USD", "ETH/USD"), (0.2, 0.3), (0.1, 0.2, 0.3), (30, 60)):
        yield "crash_ladder", dict(coin=coin, drop=drop, rebound=reb_, max_days=md), w_crash(m, coin, drop, reb_, md)
    for top, univ, filt in itertools.product((1, 3, 5), ("top10", "top20"), (0, 50, 100)):
        yield "reversal_1d", dict(top=top, univ=univ, btc_filter=filt), w_reversal(m, top, univ, filt)
    for univ, q, filt in itertools.product(("top10", "top20", "top30"), (0.1, 0.2), (0, 100)):
        yield "squeeze", dict(univ=univ, q=q, btc_filter=filt), w_squeeze(m, univ, q, filt)
    for top, univ, hs in itertools.product((2, 3, 5), ("top20", "top30"), (10, 20)):
        yield "lead_lag", dict(top=top, univ=univ, hold_sma=hs), w_leadlag(m, top, univ, hs)
    for top, lb, filt, tv in itertools.product((2, 3, 5), (21, 30), (50, 100), (0.6, 1.0)):
        yield "risk_sized_mom", dict(top=top, lookback=lb, btc_filter=filt, target_vol=tv), \
            w_riskmom(m, top, lb, filt, "top30", tv)


def w_ensemble(m: Market, lookbacks=(3, 7, 14, 30), top=2, univ="top30", buffer=0, filt=50, vol_brake=0.8,
               rsi_spec=None):
    """LOTTERY-FIXED: average the momentum picks of several lookbacks (no knife edge), spread over
    `top` coins, RSI dip-buying when BTC is below its `filt`-day average, and a volatility brake that
    bets smaller when the strategy's own last 20 days were wild (annualised vol above `vol_brake`)."""
    W = np.mean([_rotate(m, score_of(m, "ret", lb), top, 1, 0, univ, buffer=buffer) for lb in lookbacks], axis=0)
    W = np.where(_btc_up(m, filt)[:, None], W, weights_for(m, rsi_spec) if rsi_spec else 0)
    if vol_brake:
        base, *_ = simulate(m, W, None)
        vol = np.array([base[max(0, i - 20):i].std() * math.sqrt(365) if i > 5 else np.nan for i in range(len(base))])
        with np.errstate(all="ignore"):
            W = W * np.nan_to_num(np.clip(vol_brake / vol, 0, 1), nan=1.0)[:, None]
    return W



def w_conviction(m: Market, lookback=30, univ="top30", filt=50, ratio=1.5, rsi_spec=None):
    """Conviction sizing: 100% in the leader when its run is `ratio`x the runner-up's, else split
    across the top 3. RSI dip-buying when BTC is below its `filt`-day average."""
    r = np.where(universe(m, univ), ret(m.C, lookback), np.nan)
    W = np.zeros_like(m.C)
    for i in range(len(m.C)):
        row = r[i]
        ok = np.isfinite(row) & (row > 0)
        order = [j for j in np.argsort(-np.where(ok, row, -np.inf)) if ok[j]][:3]
        if not order:
            continue
        if len(order) == 1 or row[order[0]] >= ratio * row[order[1]]:
            W[i, order[0]] = 1.0
        else:
            W[i, order] = 1 / len(order)
    return np.where(_btc_up(m, filt)[:, None], W, weights_for(m, rsi_spec) if rsi_spec else 0)


# ================================================================ ROUND 5: classic technical indicators
def _col_ema(x: np.ndarray, n: int) -> np.ndarray:
    """EMA per column, starting at each column's first value (NaN before)."""
    out = np.full_like(x, np.nan)
    k = 2 / (n + 1)
    for j in range(x.shape[1]):
        e = np.nan
        for i in range(len(x)):
            v = x[i, j]
            if not np.isfinite(v):
                continue
            e = v if not np.isfinite(e) else v * k + e * (1 - k)
            out[i, j] = e
    return out


def _col_atr(m: Market, n: int = 14) -> np.ndarray:
    H, L, C = m.H, m.L, m.C
    pc = np.full_like(C, np.nan)
    pc[1:] = C[:-1]
    with np.errstate(all="ignore"):
        tr = np.nanmax(np.stack([H - L, np.abs(H - pc), np.abs(L - pc)]), axis=0)
    tr[~np.isfinite(C)] = np.nan
    return sma(tr, n)


def ind_macd(m: Market, fast=12, slow=26, sig=9) -> np.ndarray:
    """MACD line above its signal line (and above zero) = uptrend."""
    macd = _col_ema(m.C, fast) - _col_ema(m.C, slow)
    signal = _col_ema(macd, sig)
    return (macd > signal) & (macd > 0)


def ind_supertrend(m: Market, n=10, mult=3.0) -> np.ndarray:
    """Supertrend: an ATR band that trails price; long while price stays above it."""
    C, H, L = m.C, m.H, m.L
    atr = _col_atr(m, n)
    mid = (H + L) / 2
    up_b, dn_b = mid - mult * atr, mid + mult * atr
    out = np.zeros_like(C, bool)
    for j in range(C.shape[1]):
        trend, fu, fd = 1, np.nan, np.nan
        for i in range(len(C)):
            if not (np.isfinite(C[i, j]) and np.isfinite(atr[i, j])):
                continue
            fu = up_b[i, j] if not np.isfinite(fu) or C[i - 1, j] < fu else max(up_b[i, j], fu)
            fd = dn_b[i, j] if not np.isfinite(fd) or C[i - 1, j] > fd else min(dn_b[i, j], fd)
            if trend == 1 and C[i, j] < fu:
                trend = -1
            elif trend == -1 and C[i, j] > fd:
                trend = 1
            out[i, j] = trend == 1
    return out


def ind_adx(m: Market, n=14) -> np.ndarray:
    """ADX: trend STRENGTH (0-100, no direction). Above ~25 = a real trend."""
    H, L, C = m.H, m.L, m.C
    up = np.zeros_like(C)
    dn = np.zeros_like(C)
    up[1:] = H[1:] - H[:-1]
    dn[1:] = L[:-1] - L[1:]
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    atr = _col_atr(m, n)
    with np.errstate(all="ignore"):
        pdi = 100 * sma(np.nan_to_num(pdm), n) / atr
        ndi = 100 * sma(np.nan_to_num(ndm), n) / atr
        dx = 100 * np.abs(pdi - ndi) / (pdi + ndi)
    return sma(np.nan_to_num(dx), n)


def ind_ichimoku(m: Market) -> np.ndarray:
    """Ichimoku: price above the cloud and the fast line (tenkan) above the slow line (kijun)."""
    H, L, C = m.H, m.L, m.C
    hi = lambda n: rolling(H, n, np.nanmax)
    lo = lambda n: rolling(L, n, np.nanmin)
    tenkan = (hi(9) + lo(9)) / 2
    kijun = (hi(26) + lo(26)) / 2
    span_a = np.full_like(C, np.nan)
    span_b = np.full_like(C, np.nan)
    span_a[26:] = ((tenkan + kijun) / 2)[:-26]
    span_b[26:] = ((hi(52) + lo(52)) / 2)[:-26]
    with np.errstate(all="ignore"):
        return (C > np.fmax(span_a, span_b)) & (tenkan > kijun)


def ind_keltner(m: Market, n=20, mult=2.0) -> np.ndarray:
    """Keltner breakout: buy a close above EMA + 2 ATR, hold until it closes back below the EMA."""
    mid = _col_ema(m.C, n)
    atr = _col_atr(m, n)
    with np.errstate(all="ignore"):
        return stateful(m.C > mid + mult * atr, m.C < mid) > 0


def ind_heikin(m: Market, confirm=2) -> np.ndarray:
    """Heikin-Ashi: smoothed candles; long after `confirm` green candles in a row, out on a red one."""
    O, H, L, C = m.O, m.H, m.L, m.C
    hc = (O + H + L + C) / 4
    ho = np.full_like(C, np.nan)
    for j in range(C.shape[1]):
        prev_o, prev_c = np.nan, np.nan
        for i in range(len(C)):
            if not np.isfinite(hc[i, j]):
                continue
            ho[i, j] = (O[i, j] + C[i, j]) / 2 if not np.isfinite(prev_o) else (prev_o + prev_c) / 2
            prev_o, prev_c = ho[i, j], hc[i, j]
    green = hc > ho
    run = np.ones_like(C, bool)
    for k in range(confirm):
        g = np.zeros_like(green)
        g[k:] = green[:len(green) - k] if k else green
        run &= g
    return stateful(run, ~green) > 0


def ind_psar(m: Market, step=0.02, cap=0.2) -> np.ndarray:
    """Parabolic SAR: a stop that speeds up as the trend runs; long while price is above it."""
    H, L, C = m.H, m.L, m.C
    out = np.zeros_like(C, bool)
    for j in range(C.shape[1]):
        idx = np.nonzero(np.isfinite(C[:, j]))[0]
        if len(idx) < 3:
            continue
        i0 = idx[0]
        long_, af, ep, sar = True, step, H[i0, j], L[i0, j]
        for i in idx[1:]:
            sar = sar + af * (ep - sar)
            if long_:
                sar = min(sar, L[i - 1, j]) if np.isfinite(L[i - 1, j]) else sar
                if L[i, j] < sar:
                    long_, sar, ep, af = False, ep, L[i, j], step
                elif H[i, j] > ep:
                    ep, af = H[i, j], min(cap, af + step)
            else:
                sar = max(sar, H[i - 1, j]) if np.isfinite(H[i - 1, j]) else sar
                if H[i, j] > sar:
                    long_, sar, ep, af = True, ep, H[i, j], step
                elif L[i, j] < ep:
                    ep, af = L[i, j], min(cap, af + step)
            out[i, j] = long_
    return out


def indicator(m: Market, name: str, **kw) -> np.ndarray:
    """Bullish? [day, coin] for a named indicator (cached on the market)."""
    key = ("ind", name, tuple(sorted(kw.items())))
    if key in m.cache:
        return m.cache[key]
    if name == "adx":
        v = ind_adx(m, kw.get("n", 14)) > kw.get("thr", 25)
    else:
        fn = {"macd": ind_macd, "supertrend": ind_supertrend, "ichimoku": ind_ichimoku, "keltner": ind_keltner,
              "heikin": ind_heikin, "psar": ind_psar}[name]
        v = fn(m, **{k: x for k, x in kw.items() if k not in ("thr",)})
    m.cache[key] = v
    return v


def w_ind(m: Market, spec: dict) -> np.ndarray:
    """Round 5 strategies:
      use="trend"   hold every coin of `univ` (equal slots) while the indicator is bullish
      use="confirm" CRAZY-style rotation (top `top` by `lookback` run, trailing stop) but only coins the
                    indicator also calls bullish; RSI dip-buying when BTC is below its `filt`-day average
      use="switch"  regime bot whose momentum/dip-buy switch is the indicator ON BTC (not an average)"""
    ind = indicator(m, spec["ind"], **spec.get("params", {}))
    rsi_spec = dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)
    use = spec["use"]
    if use == "trend":
        return slots(ind.astype(float), universe(m, spec["univ"]))
    score = np.where(ind, ret(m.C, spec["lookback"]), np.nan) if use == "confirm" else ret(m.C, spec["lookback"])
    W = _rotate(m, score, spec["top"], 1, 0, spec["univ"], trail=spec.get("trail", 0.0))
    up = _btc_up(m, spec["filt"]) if use == "confirm" else ind[:, m.idx("BTC/USD")]
    return np.where(up[:, None], W, weights_for(m, rsi_spec))


# ================================================================ round 7: residual momentum
def w_resid(m: Market, univ="top20", top=3, lookback=21, filt=100, beta_n=60) -> np.ndarray:
    """RESIDUAL MOMENTUM: strip out the part of each coin's move that is just Bitcoin moving
    (60-day beta), then hold the `top` coins whose OWN run over `lookback` days is the strongest and
    steadiest (sum / volatility of the leftover returns). RSI dip-buying when BTC < its `filt`-day avg.
    Round 7 (Nov 30, 2026): coin-dropout 12 mo typical +59%, bad case +29%, worst drop -37%, 19/20 runs."""
    C = m.C
    lr = np.diff(np.log(C), axis=0, prepend=np.nan)
    rb = lr[:, m.idx("BTC/USD")]
    beta = np.full(C.shape, np.nan)
    for t in range(beta_n, len(C)):
        x = rb[t - beta_n + 1:t + 1]
        y = lr[t - beta_n + 1:t + 1]
        vx = np.nanvar(x)
        if vx > 0:
            beta[t] = np.nanmean((y - np.nanmean(y, axis=0)) * (x - np.nanmean(x))[:, None], axis=0) / vx
    resid = lr - beta * rb[:, None]
    score = rolling(resid, lookback, np.nansum) / (rolling(resid, lookback, np.nanstd) * np.sqrt(lookback))
    W = _rotate(m, np.where(ret(C, lookback) > 0, score, np.nan), top, 1, 0, univ)
    dip = weights_for(m, dict(kind="rsi", univ="top20", buy_below=25, sell_above=70))
    return np.where(_btc_up(m, filt)[:, None], W, dip)


def weekly_spec(spec: dict) -> dict:
    """Translate a daily strategy spec to weekly bars (7 days = 1 week), for the 13-year checks/replays."""
    spec = dict(spec)
    k = spec["kind"]
    if k == "crowd":                     # no futures data before 2022: run the base strategy
        return weekly_spec(spec["base"])
    if k in ("rotation", "score_rotation"):
        spec.update(lookback=max(2, round(spec["lookback"] / 7)),
                    filt=max(2, round(spec["filt"] / 7)) if spec["filt"] else 0, reb=1)
    elif k == "regime":
        spec.update(mom=weekly_spec(spec["mom"]), rsi=weekly_spec(spec["rsi"]), filt=max(2, round(spec["filt"] / 7)))
    elif k == "ind":
        spec.update(lookback=max(2, round(spec["lookback"] / 7)), filt=max(2, round(spec["filt"] / 7)))
    elif k == "resid":
        spec.update(lookback=max(2, round(spec["lookback"] / 7)), filt=max(2, round(spec["filt"] / 7)),
                    beta_n=max(4, round(spec.get("beta_n", 60) / 7)))
    elif k == "ath":
        spec.update(bar_days=7)
    elif k == "rocket":
        spec.update(lb=max(2, round(spec["lb"] / 7)), filt=max(2, round(spec["filt"] / 7)))
    elif k == "sma":
        spec["n"] = max(2, round(spec["n"] / 7))
    elif k == "rsi":
        spec.update(buy_below=30, sell_above=70)
    elif k == "blend":
        spec["parts"] = [weekly_spec(p) for p in spec["parts"]]
    return spec


def every_coin_spec(spec: dict) -> dict:
    """The same strategy, but its shopping list is EVERY coin instead of the top 20-30 most traded."""
    import copy
    spec = copy.deepcopy(spec)

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("univ"), str) and x["univ"].startswith("top"):
                x["univ"] = "top1000"
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(spec)
    return spec


# ================================================================ round 8: new all-time highs
def w_ath(m: Market, liq=100_000, top=3, filt=50, exit_n=20, max_spread=100, bar_days=1) -> np.ndarray:
    """ATH BREAKOUT: buy a coin the day it closes at a new all-time high (highest close in its Kraken
    history), if it trades at least `liq` dollars a day (30-day average) and its spread is under
    `max_spread` bps. Up to `top` coins, 1/top of the money each. Sell when it closes below its
    `exit_n`-day average. Only buys while BTC is above its `filt`-day average.
    Round 8 (Nov 30, 2026): daily +337% total / +166% last 12 months, coin-dropout 10/10 profitable
    (typical +180%); 13-year weekly check +48% a year since 2018, worst year -18%."""
    C = m.C
    n30 = max(2, round(30 / bar_days))
    usd_day = rolling(np.nan_to_num(m.V), n30, np.nanmean) / bar_days
    age = np.cumsum(np.isfinite(C), axis=0)
    hi = np.fmax.accumulate(np.nan_to_num(C, nan=0), axis=0)
    ok = (usd_day >= liq) & (m.spread_bps[None, :] <= max_spread) & (age >= max(2, round(30 / bar_days)))
    entry = ok & (C >= hi * 0.999)
    W = np.minimum(stateful(entry, C < sma(C, max(2, round(exit_n / bar_days)))), 1) / top
    W = W * _btc_up(m, max(2, round(filt / bar_days)) if filt else 0)[:, None]
    tot = W.sum(axis=1, keepdims=True)
    return np.where(tot > 1, W / np.maximum(tot, 1e-12), W)   # more than `top` breakouts: share the money


# ================================================================ 6,000-bot generator winner
def w_rocket(m: Market, spec: dict) -> np.ndarray:
    """ROCKET (found by testing 6,000 randomly built bots, Dec 3, 2026): all-in on ONE coin.
    Shopping list: coins trading `liq`+ dollars a day (30-day avg), spread < 1%, no single-day jump over
    `pump` in the last 10 days, daily volatility under `maxvol`. Buy: a coin whose `lb`-day run is in the
    top 10% of that list (strongest 30-day run first), only while BTC is above its `filt`-day average.
    Sell: when it falls `trail` from its best price since buying. Daily: 9-10x over ~17 months,
    coin-dropout typical 10x but bad case 1.7x, worst drop -58%: a high-risk bot."""
    C = m.C
    V = np.nan_to_num(m.V)
    lr = np.diff(np.log(C), axis=0, prepend=np.nan)
    usd = rolling(V, 30, np.nanmean)
    age = np.cumsum(np.isfinite(C), axis=0)
    ok = ((usd >= spec["liq"]) & (m.spread_bps[None, :] <= 100) & (age >= 30)
          & (rolling(lr, 10, np.nanmax) < np.log(1 + spec["pump"])) & (rolling(lr, 30, np.nanstd) < spec["maxvol"]))
    r = ret(C, spec["lb"])
    with np.errstate(all="ignore"):
        p90 = np.nanpercentile(np.where(ok, r, np.nan), 90, axis=1, keepdims=True)
    ent = ok & np.nan_to_num(r > p90).astype(bool)
    rank = ret(C, 30)
    btc_ok = _btc_up(m, spec["filt"]) if spec["filt"] else np.ones(len(C), bool)
    T, N = C.shape
    top = spec.get("top", 1)
    W = np.zeros((T, N))
    held = {}
    for t in range(T):
        for j in list(held):
            c = C[t, j]
            if not np.isfinite(c):
                held.pop(j)
                continue
            held[j] = max(held[j], c)
            if c < held[j] * (1 - spec["trail"]):
                held.pop(j)
        if btc_ok[t] and len(held) < top:
            cand = [j for j in np.nonzero(ent[t])[0] if j not in held]
            cand.sort(key=lambda j: -(rank[t, j] if np.isfinite(rank[t, j]) else -1e18))
            for j in cand[:top - len(held)]:
                held[j] = C[t, j]
        for j in held:
            W[t, j] = 1 / top
    return W
