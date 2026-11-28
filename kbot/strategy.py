"""The trading rule, shared by the backtest and the live bot so they behave identically.

Candles are tuples: (time, open, high, low, close, volume), oldest first, CLOSED candles only.

ENTRY (volume breakout, all must be true on the last closed candle):
  1. close > highest high of the previous 12 candles     -> price breaking out
  2. close > 50-candle EMA                               -> in an uptrend
  3. volume > 1.5 x average of the previous 20 candles    -> real buying, not noise
  4. ATR% (typical candle size) >= round-trip cost        -> the move can pay for the fees

EXIT (checked constantly):
  stop loss 1 ATR below entry | take profit 2 ATR above | stop to break-even after +1 ATR | 2-hour time limit
"""
from .config import Settings


def ema(values: list[float], n: int) -> float:
    k = 2 / (n + 1)
    e = sum(values[:n]) / n
    for v in values[n:]:
        e = v * k + e * (1 - k)
    return e


def atr(candles: list[tuple], n: int) -> float:
    trs = []
    for i in range(len(candles) - n, len(candles)):
        _, _, h, l, _, _ = candles[i]
        pc = candles[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / n


def warmup(s: Settings) -> int:
    return max(s.ema_len, s.breakout_lookback, s.vol_lookback, s.atr_len) + 2


def entry_signal(candles: list[tuple], s: Settings, spread_bps: float) -> dict | None:
    """Return trade plan if the last closed candle triggers an entry, else None."""
    if len(candles) < warmup(s):
        return None
    *_, close, vol = candles[-1]
    prev = candles[-1 - s.breakout_lookback:-1]
    if close <= max(c[2] for c in prev):
        return None
    if close <= ema([c[4] for c in candles], s.ema_len):
        return None
    avg_vol = sum(c[5] for c in candles[-1 - s.vol_lookback:-1]) / s.vol_lookback
    if avg_vol <= 0 or vol < s.vol_mult * avg_vol:
        return None
    a = atr(candles, s.atr_len)
    atr_pct = a / close * 100
    if atr_pct < s.min_atr_vs_cost * s.round_trip_cost_pct(spread_bps):
        return None
    return {"atr": a, "atr_pct": atr_pct, "vol_x": vol / avg_vol, "ref": close}


def levels(entry: float, a: float, s: Settings) -> tuple[float, float]:
    return entry - s.stop_atr * a, entry + s.target_atr * a
