"""Every number the bots use, in one place. Change these to experiment."""
from dataclasses import dataclass, field

# Stablecoins and fiat currencies: no point day-trading something pegged to $1.
NOT_TRADED = {"USDT", "USDC", "DAI", "PYUSD", "USDG", "USDE", "RLUSD", "TUSD", "USDS", "FDUSD", "USDQ", "USDR",
              "USD1", "EUROC", "EURC", "EURT", "EURQ", "EURR", "EUR", "GBP", "CAD", "AUD", "CHF", "JPY", "UST", "USTC",
              "BUSD", "GUSD", "LUSD", "FRAX", "USDP", "MIM", "SUSD", "CRVUSD", "GHO", "USDD", "AUSD", "USDF", "TGBP"}


# Kraken Pro spot fee tiers (from kraken.com/pro/fees, Nov 2026):
# (30-day volume in USD, maker %, taker %). Your tier depends on your last 30 days of trading.
FEE_TIERS = [
    (0, 0.40, 0.80), (2_500, 0.30, 0.60), (10_000, 0.22, 0.38), (25_000, 0.20, 0.35),
    (50_000, 0.15, 0.30), (100_000, 0.12, 0.25), (250_000, 0.10, 0.22), (500_000, 0.08, 0.20),
    (1_000_000, 0.06, 0.18), (2_500_000, 0.04, 0.15), (5_000_000, 0.02, 0.12), (10_000_000, 0.00, 0.10),
]


def fee_tier(volume_30d: float) -> tuple[int, float, float]:
    """Returns (tier number, maker %, taker %) for a 30-day volume."""
    tier = max(i for i, (v, _, _) in enumerate(FEE_TIERS) if volume_30d >= v)
    return tier + 1, FEE_TIERS[tier][1], FEE_TIERS[tier][2]


# The two bots. "day" = the original 5-minute day trader. "hourly" = 1-hour candles: fewer trades
# aiming for bigger moves, so the fee is a smaller share of each one. Anything not listed = default.
PROFILES = {
    "day": {},
    "hourly": dict(interval=60, breakout_lookback=24, max_hold_candles=24, cooldown_min=120,
                   entry_timeout_candles=1),
}


@dataclass
class Settings:
    bot: str = "day"
    # --- account (fake money)
    start_balance: float = 1_000.0
    position_pct: float = 0.05          # each trade uses 5% of equity
    max_positions: int = 10

    # --- which coins (the "universe")
    quote: str = "USD"
    min_volume_usd: float = 50_000      # 24h volume; lower = more coins but thinner order books
    max_spread_bps: float = 30          # 30 bps = 0.30% gap between best bid and best ask
    universe_refresh_s: int = 300
    not_traded: set = field(default_factory=lambda: set(NOT_TRADED))

    # --- strategy: volume breakout on 5-minute candles
    interval: int = 5                   # minutes per candle
    breakout_lookback: int = 12         # close above the highest high of the last 12 candles (1 hour)
    ema_len: int = 50                   # ...and above the 50-candle average (uptrend)
    vol_mult: float = 1.5               # ...on volume at least 1.5x normal
    vol_lookback: int = 20
    atr_len: int = 14                   # ATR = typical candle size, used for stops/targets
    min_atr_vs_cost: float = 1.0        # skip coins whose typical move is smaller than the round-trip cost

    # --- exits
    stop_atr: float = 1.0               # stop loss 1 ATR below entry
    target_atr: float = 2.0             # take profit 2 ATR above entry
    breakeven_at_atr: float = 1.0       # once up 1 ATR, move the stop to break-even (after fees)
    max_hold_candles: int = 24          # day trade: out after 2 hours no matter what

    # --- risk
    max_book_take: float = 0.25         # never take more than 25% of the visible order book
    daily_loss_limit: float = 0.03      # stop opening trades after a 3% loss today
    cooldown_min: int = 30              # wait 30 min before re-trading the same coin

    # --- order mode
    #   taker = market orders: always filled, pay the taker fee + cross the spread
    #   maker = limit orders that wait in the book: cheaper fee, no spread, but only filled if
    #           the price comes back to them (so some breakouts are missed). Stop losses and
    #           time-limit exits are ALWAYS market orders - you can't wait when a trade goes wrong.
    mode: str = "taker"
    entry_timeout_candles: int = 2      # maker: cancel the buy order if not filled within 10 min

    # --- Kraken Pro costs. Starts at Tier 1; in live paper trading the tier moves up automatically
    #     with the account's own 30-day volume (unless you force a fee with --fee / --maker-fee).
    taker_fee_pct: float = 0.80         # market orders pay the taker fee
    maker_fee_pct: float = 0.40         # resting limit orders pay the (lower) maker fee
    auto_tier: bool = True
    extra_slip_bps: float = 2.0         # backtest only: extra slippage on top of the spread

    def describe(self) -> str:
        hold_h = self.max_hold_candles * self.interval / 60
        return (f"{self.interval}-min candles, {self.breakout_lookback * self.interval / 60:g}h breakout, "
                f"max hold {hold_h:g}h")

    def round_trip_cost_pct(self, spread_bps: float) -> float:
        # Same filter in both modes (so they trade the same signals): losing trades exit with a
        # market order, so the worst-case cost is the taker round trip.
        return 2 * self.taker_fee_pct + spread_bps / 100


def for_bot(name: str) -> Settings:
    s = Settings(bot=name)
    for k, v in PROFILES[name].items():
        setattr(s, k, v)
    return s
