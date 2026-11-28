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
    volume_30d = max(0.0, volume_30d)  # guard against tiny negative rounding errors
    tier = max(i for i, (v, _, _) in enumerate(FEE_TIERS) if volume_30d >= v)
    return tier + 1, FEE_TIERS[tier][1], FEE_TIERS[tier][2]


# The bots. Anything not listed uses the Settings defaults below.
PROFILES = {
    # 5-min breakout day trader (the original)
    "day": dict(strategy="breakout"),
    # 1-hour breakout: fewer, bigger moves
    "hourly": dict(strategy="breakout", interval=60, breakout_lookback=24, max_hold_candles=24,
                   cooldown_min=120, entry_timeout_candles=1),
    # mean reversion: buy a sharp drop (RSI < 25 and far below its 20-hour average), sell at the average
    "dip": dict(strategy="dip", interval=60, stop_atr=1.5, breakeven_at_atr=99, max_hold_candles=24,
                cooldown_min=120, entry_timeout_candles=1),
    # pump chaser: +3% in 15 min on 3x volume, 15% bets, wide stops. High risk, high variance.
    "risky": dict(strategy="risky", position_pct=0.15, max_positions=5, stop_atr=2.0, target_atr=4.0,
                  breakeven_at_atr=2.0, max_hold_candles=12, daily_loss_limit=0.10, cooldown_min=15),
    # Turtle trend following on daily candles: buy a 20-day high, sell on a 10-day low
    "trend": dict(strategy="trend", interval=1440, exit="channel", breakout_lookback=20, exit_lookback=10,
                  stop_atr=2.0, position_pct=0.10, cooldown_min=1440),
    # cross-sectional momentum: hold the 5 coins with the best 7-day return, re-checked daily
    "rotation": dict(strategy="rotation", interval=1440, exit="rotation", rotation_top=5,
                     momentum_lookback=7, position_pct=0.19, max_positions=5),
    # BTC + ETH only, held while above the 50-day average
    "btc-trend": dict(strategy="sma", interval=1440, exit="sma", sma_len=50, position_pct=0.49,
                      max_positions=2, only_coins=("BTC/USD", "ETH/USD"), stop_atr=99, cooldown_min=1440),
}


@dataclass
class Settings:
    bot: str = "day"
    strategy: str = "breakout"          # breakout | dip | risky | trend | rotation | sma
    exit: str = "levels"                # levels (stop/target/time) | channel | sma | rotation
    only_coins: tuple = ()              # limit a bot to these coins (empty = all tradable)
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

    # --- dip (mean reversion)
    rsi_len: int = 14
    rsi_max: float = 25.0
    bb_len: int = 20
    bb_k: float = 2.5                   # close at least 2.5 standard deviations below the average
    # --- risky (pump chaser)
    pump_candles: int = 3
    pump_pct: float = 3.0
    pump_vol_mult: float = 3.0
    # --- trend / sma / rotation (daily candles)
    exit_lookback: int = 10             # trend: sell when price closes below the lowest low of 10 days
    sma_len: int = 50
    momentum_lookback: int = 7
    rotation_top: int = 5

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

    def tf(self) -> str:
        return {5: "5-min", 60: "1-hour", 1440: "daily"}.get(self.interval, f"{self.interval}-min")

    def describe(self) -> str:
        hold_h = self.max_hold_candles * self.interval / 60
        return {
            "breakout": f"{self.tf()} candles, {self.breakout_lookback * self.interval / 60:g}h breakout, "
                        f"max hold {hold_h:g}h",
            "dip": f"{self.tf()} candles, buy RSI<{self.rsi_max:g} crash, sell at the average",
            "risky": f"{self.tf()} candles, chase +{self.pump_pct:g}% pumps, {self.position_pct:.0%} bets",
            "trend": f"daily, buy {self.breakout_lookback}-day high, sell {self.exit_lookback}-day low",
            "rotation": f"daily, hold top {self.rotation_top} by {self.momentum_lookback}-day momentum",
            "sma": f"daily, BTC+ETH above {self.sma_len}-day average",
        }[self.strategy]

    def round_trip_cost_pct(self, spread_bps: float) -> float:
        # Same filter in both modes (so they trade the same signals): losing trades exit with a
        # market order, so the worst-case cost is the taker round trip.
        return 2 * self.taker_fee_pct + spread_bps / 100


def for_bot(name: str) -> Settings:
    s = Settings(bot=name)
    for k, v in PROFILES[name].items():
        setattr(s, k, v)
    return s
