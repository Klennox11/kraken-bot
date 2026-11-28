"""Run the exact live strategy over Kraken's recent candle history for every tradable coin.

Honest fills:
  TAKER mode: enter at the NEXT candle's open, pay half the spread + slippage + taker fee.
  MAKER mode: place a buy limit at the signal candle's close. It only fills if a later candle
              trades BELOW that price (price went through our level, so we surely got filled)
              within `entry_timeout_candles`; otherwise the trade is MISSED. Take profit is a
              resting sell limit (maker fee, fills only if price trades ABOVE the target).
              Stop loss / break-even / time limit are market orders (taker fee + spread).
If a candle touches both the stop and the target, we assume the stop hit first (pessimistic)."""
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


def backtest_coin(symbol: str, candles: list[tuple], spread_bps: float, s: Settings) -> tuple[list[BTrade], int]:
    """Returns (trades, missed_entries)."""
    candles = candles[:-1]  # last candle is still forming
    slip = (spread_bps / 2 + s.extra_slip_bps) / 1e4
    taker, maker = s.taker_fee_pct / 100, s.maker_fee_pct / 100
    maker_mode = s.mode == "maker"
    out, missed, i, cooldown_until = [], 0, warmup(s), 0
    while i < len(candles) - 1:
        if i < cooldown_until:
            i += 1
            continue
        sig = entry_signal(candles[: i + 1], s, spread_bps)
        if not sig:
            i += 1
            continue

        # ---- entry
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

        stop, target = levels(raw_entry, sig["atr"], s)
        be_trigger = raw_entry + s.breakeven_at_atr * sig["atr"]
        exit_px, reason, out_fee, j = None, "", taker, start
        first = True
        while j < len(candles):
            t, o, h, l, c, v = candles[j]
            if maker_mode and first:
                o = raw_entry  # we were filled during this candle; don't judge it by its open
            if l <= stop:
                exit_px, out_fee = min(o, stop) * (1 - slip), taker
                reason = "stop loss" if stop < raw_entry else "break-even stop"
            elif (h > target) if maker_mode else (h >= target):
                if maker_mode:
                    exit_px, out_fee = target, maker  # resting sell limit at the target
                else:
                    exit_px, out_fee = max(o, target) * (1 - slip), taker
                reason = "take profit"
            elif j - start + 1 >= s.max_hold_candles:
                exit_px, out_fee, reason = c * (1 - slip), taker, "time limit"
            if exit_px is not None:
                break
            if h >= be_trigger:
                stop = max(stop, raw_entry * (1 + in_fee + taker + 2 * slip))
            first = False
            j += 1
        if exit_px is None:
            break  # still open at the end of the data
        gross = (exit_px / raw_entry - 1) * 100 if reason == "take profit" and maker_mode else \
            ((exit_px / (1 - slip)) / raw_entry - 1) * 100
        net = ((exit_px * (1 - out_fee)) / (fill_in * (1 + in_fee)) - 1) * 100
        out.append(BTrade(symbol, candles[start][0], gross, net, reason, j - i))
        cooldown_until = j + s.cooldown_min // s.interval
        i = j + 1
    return out, missed
