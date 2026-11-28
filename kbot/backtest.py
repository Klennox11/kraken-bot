"""Run the exact live strategy over Kraken's recent candle history for every tradable coin.

Honest fills: enter at the NEXT candle's open, pay half the live spread + a little slippage
+ Kraken's taker fee on both sides. If a candle touches both the stop and the target, we assume
the stop hit first (the pessimistic choice)."""
from dataclasses import dataclass

from .config import Settings
from .strategy import entry_signal, levels, warmup


@dataclass
class BTrade:
    symbol: str
    entry_t: int
    gross_pct: float   # price move only
    net_pct: float     # after spread, slippage and fees
    reason: str
    bars: int


def backtest_coin(symbol: str, candles: list[tuple], spread_bps: float, s: Settings) -> list[BTrade]:
    candles = candles[:-1]  # last candle is still forming
    slip = (spread_bps / 2 + s.extra_slip_bps) / 1e4
    fee = s.taker_fee_pct / 100
    out, i, cooldown_until = [], warmup(s), 0
    while i < len(candles) - 1:
        if i < cooldown_until:
            i += 1
            continue
        sig = entry_signal(candles[: i + 1], s, spread_bps)
        if not sig:
            i += 1
            continue
        raw_entry = candles[i + 1][1]
        fill_in = raw_entry * (1 + slip)
        stop, target = levels(raw_entry, sig["atr"], s)
        be_trigger = raw_entry + s.breakeven_at_atr * sig["atr"]
        exit_px, reason, j = None, "", i + 1
        while j < len(candles):
            t, o, h, l, c, v = candles[j]
            if l <= stop:
                exit_px, reason = min(o, stop), "stop loss" if stop < raw_entry else "break-even stop"
            elif h >= target:
                exit_px, reason = max(o, target) if o >= target else target, "take profit"
            elif j - (i + 1) + 1 >= s.max_hold_candles:
                exit_px, reason = c, "time limit"
            if exit_px is not None:
                break
            if h >= be_trigger:  # move stop to break-even after costs for the next candles
                stop = max(stop, raw_entry * (1 + 2 * fee + 2 * slip))
            j += 1
        if exit_px is None:
            break  # still open at the end of the data
        fill_out = exit_px * (1 - slip)
        gross = (exit_px / raw_entry - 1) * 100
        net = ((fill_out * (1 - fee)) / (fill_in * (1 + fee)) - 1) * 100
        out.append(BTrade(symbol, candles[i + 1][0], gross, net, reason, j - i))
        cooldown_until = j + s.cooldown_min // s.interval
        i = j + 1
    return out
