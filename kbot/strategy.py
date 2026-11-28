"""Every bot's trading rules, shared by the backtest and the live bots so they behave identically.

Candles are tuples (time, open, high, low, close, volume), oldest first, CLOSED candles only.
`signals()` returns, for every candle index i, either None or a trade plan decided at the close of i:
    {"atr", "atr_pct", "stop_dist", "target_dist" (None = no fixed target), "why", "score"}
`exit_flags()` returns, for strategies that exit on a rule instead of a fixed target, whether
a held position should be sold at the close of candle i.

BREAKOUT  close > highest high of the last N candles, above the 50-candle EMA, on 1.5x volume,
          and the typical move (ATR) must be bigger than the round-trip cost.
DIP       RSI < 25 and close 2.5 standard deviations below its 20-candle average.
          Target: back to the average. The expected bounce must be bigger than the cost.
RISKY     +3% over the last 3 candles on 3x volume. No trend or cost filter.
TREND     close at a new 20-day high (Turtle system). Exit: close below the 10-day low.
SMA       close crosses above the 50-day average. Exit: close below it.
ROTATION  score = 7-day return, only if above the 20-day average; the engine holds the top 5.
"""
import math

from .config import Settings


def warmup(s: Settings) -> int:
    need = {
        "breakout": max(s.ema_len, s.breakout_lookback, s.vol_lookback, s.atr_len),
        "dip": max(s.rsi_len + 1, s.bb_len, s.atr_len),
        "risky": max(s.vol_lookback, s.pump_candles, s.atr_len),
        "trend": max(s.breakout_lookback, s.exit_lookback, s.atr_len),
        "sma": max(s.sma_len, s.atr_len),
        "rotation": max(s.momentum_lookback, 20, s.atr_len),
    }[s.strategy]
    return need + 2


def _atr(h, l, c, n):
    out = [math.nan] * len(c)
    trs = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    run = 0.0
    for i, tr in enumerate(trs):
        run += tr
        if i >= n:
            run -= trs[i - n]
        if i >= n - 1:
            out[i] = run / n
    return out


def _ema(c, n):
    out = [math.nan] * len(c)
    if len(c) < n:
        return out
    k = 2 / (n + 1)
    e = sum(c[:n]) / n
    out[n - 1] = e
    for i in range(n, len(c)):
        e = c[i] * k + e * (1 - k)
        out[i] = e
    return out


def _sma_std(c, n):
    sma, std = [math.nan] * len(c), [math.nan] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1:i + 1]
        m = sum(w) / n
        sma[i] = m
        std[i] = math.sqrt(sum((x - m) ** 2 for x in w) / n)
    return sma, std


def _rsi(c, n):
    out = [math.nan] * len(c)
    if len(c) <= n:
        return out
    gains = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    losses = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(c)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def signals(candles: list[tuple], s: Settings, spread_bps: float) -> list[dict | None]:
    n = len(candles)
    out: list[dict | None] = [None] * n
    w = warmup(s)
    if n < w:
        return out
    h = [x[2] for x in candles]
    l = [x[3] for x in candles]
    c = [x[4] for x in candles]
    v = [x[5] for x in candles]
    atr = _atr(h, l, c, s.atr_len)
    cost = s.round_trip_cost_pct(spread_bps)
    st = s.strategy

    if st == "breakout":
        ema = _ema(c, s.ema_len)
    elif st == "dip":
        rsi = _rsi(c, s.rsi_len)
        sma, std = _sma_std(c, s.bb_len)
    elif st == "sma":
        sma, _ = _sma_std(c, s.sma_len)
    elif st == "rotation":
        sma20, _ = _sma_std(c, 20)

    for i in range(w, n):
        a = atr[i]
        if not a or math.isnan(a) or c[i] <= 0:
            continue
        atr_pct = a / c[i] * 100
        plan = None
        if st == "breakout":
            if (c[i] > max(h[i - s.breakout_lookback:i]) and c[i] > ema[i]
                    and atr_pct >= s.min_atr_vs_cost * cost):
                avg_v = sum(v[i - s.vol_lookback:i]) / s.vol_lookback
                if avg_v > 0 and v[i] >= s.vol_mult * avg_v:
                    plan = dict(stop_dist=s.stop_atr * a, target_dist=s.target_atr * a, score=v[i] / avg_v,
                                why=f"{s.breakout_lookback * s.interval / 60:g}h breakout, volume {v[i] / avg_v:.1f}x")
        elif st == "dip":
            if rsi[i] < s.rsi_max and c[i] < sma[i] - s.bb_k * std[i]:
                bounce = sma[i] - c[i]
                if bounce / c[i] * 100 >= s.min_atr_vs_cost * cost:
                    plan = dict(stop_dist=s.stop_atr * a, target_dist=bounce, score=s.rsi_max - rsi[i],
                                why=f"crash: RSI {rsi[i]:.0f}, {bounce / c[i] * 100:.1f}% below average")
        elif st == "risky":
            ret = c[i] / c[i - s.pump_candles] - 1
            avg_v = sum(v[i - s.vol_lookback:i]) / s.vol_lookback
            if ret * 100 >= s.pump_pct and avg_v > 0 and v[i] >= s.pump_vol_mult * avg_v:
                plan = dict(stop_dist=s.stop_atr * a, target_dist=s.target_atr * a, score=ret * 100,
                            why=f"PUMP +{ret * 100:.1f}% on {v[i] / avg_v:.0f}x volume")
        elif st == "trend":
            if c[i] > max(h[i - s.breakout_lookback:i]):
                plan = dict(stop_dist=s.stop_atr * a, target_dist=None, score=atr_pct,
                            why=f"new {s.breakout_lookback}-day high")
        elif st == "sma":
            if c[i] > sma[i] and c[i - 1] <= sma[i - 1]:
                plan = dict(stop_dist=s.stop_atr * a, target_dist=None, score=1.0,
                            why=f"crossed above {s.sma_len}-day average")
        elif st == "rotation":
            mom = c[i] / c[i - s.momentum_lookback] - 1
            if mom > 0 and c[i] > sma20[i]:
                plan = dict(stop_dist=None, target_dist=None, score=mom * 100,
                            why=f"{s.momentum_lookback}-day momentum {mom * 100:+.1f}%")
        if plan:
            plan.update(atr=a, atr_pct=atr_pct)
            out[i] = plan
    return out


def exit_flags(candles: list[tuple], s: Settings) -> list[bool]:
    """For rule-based exits: True at index i means 'sell at this close'."""
    n = len(candles)
    out = [False] * n
    c = [x[4] for x in candles]
    l = [x[3] for x in candles]
    if s.exit == "channel":
        for i in range(s.exit_lookback, n):
            out[i] = c[i] < min(l[i - s.exit_lookback:i])
    elif s.exit == "sma":
        sma, _ = _sma_std(c, s.sma_len)
        for i in range(s.sma_len, n):
            out[i] = c[i] < sma[i]
    return out
