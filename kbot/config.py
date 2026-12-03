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

    # ---- winners of the strategy lab (passed: train, unseen test, last 12 months, without luckiest coin)
    # momentum: hold the coin (of the 30 most traded) with the best risk-adjusted 30-day run, re-checked
    # every 3 days, only while BTC is above its 100-day average
    "momentum": dict(strategy="lab", interval=1440, exit="weights", max_positions=1,
                     lab=dict(kind="rotation", top=1, lookback=30, reb=3, filt=100, univ="top30", score="riskadj")),
    # same idea with 2 coins, 21-day run, checked daily (less concentrated)
    "momentum-2": dict(strategy="lab", interval=1440, exit="weights", max_positions=2,
                       lab=dict(kind="rotation", top=2, lookback=21, reb=1, filt=100, univ="top30")),
    # same idea on the 20 most traded coins
    "momentum-20": dict(strategy="lab", interval=1440, exit="weights", max_positions=1,
                        lab=dict(kind="rotation", top=1, lookback=30, reb=1, filt=100, univ="top20", score="riskadj")),
    # RSI dip buyer: the 20 most traded coins, buy RSI < 25, sell RSI > 70 (steadiest)
    "rsi-revert": dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                       lab=dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)),
    # 1/3 each: BTC-TREND + MOMENTUM-2 + RSI-REVERT
    "blend": dict(strategy="lab", interval=1440, exit="weights", max_positions=25,
                  lab=dict(kind="blend", parts=[
                      dict(kind="sma", univ="BTC+ETH", n=50),
                      dict(kind="rotation", top=2, lookback=21, reb=1, filt=100, univ="top30"),
                      dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)])),
    # 1/5 each of the five lab winners
    "blend-5": dict(strategy="lab", interval=1440, exit="weights", max_positions=26,
                    lab=dict(kind="blend", parts=[
                        dict(kind="sma", univ="BTC+ETH", n=50),
                        dict(kind="rotation", top=1, lookback=30, reb=3, filt=100, univ="top30", score="riskadj"),
                        dict(kind="rotation", top=2, lookback=21, reb=1, filt=100, univ="top30"),
                        dict(kind="rotation", top=1, lookback=30, reb=1, filt=100, univ="top20", score="riskadj"),
                        dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)])),

    # ---- round 2 winners (new ideas)
    # momentum when BTC is strong, RSI dip-buying when BTC is weak, so the money is never idle
    "regime": dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                   lab=dict(kind="regime", mom=dict(kind="rotation", top=2, lookback=30, reb=1, filt=0, univ="top30"),
                            rsi=dict(kind="rsi", univ="top20", buy_below=25, sell_above=70), filt=100)),
    # same, all-in on 1 coin, faster BTC switch (bigger swings)
    "regime-max": dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                       lab=dict(kind="regime", mom=dict(kind="rotation", top=1, lookback=30, reb=1, filt=0,
                                                         univ="top30"),
                                rsi=dict(kind="rsi", univ="top20", buy_below=25, sell_above=70), filt=50)),
    # the coin beating BTC by the most over 30 days, 20% trailing stop
    "vs-btc": dict(strategy="lab", interval=1440, exit="weights", max_positions=1,
                   lab=dict(kind="score_rotation", score="vsbtc", top=1, lookback=30, filt=50, univ="top20",
                            trail=0.2)),
    # up over 30 days on surging volume, 20% trailing stop
    "volume-mom": dict(strategy="lab", interval=1440, exit="weights", max_positions=1,
                       lab=dict(kind="score_rotation", score="volsurge", top=1, lookback=30, filt=100, univ="top20",
                                trail=0.2)),
    # top 2 by 30-day momentum, sell any that falls 25% from its peak
    "trailing": dict(strategy="lab", interval=1440, exit="weights", max_positions=2,
                     lab=dict(kind="score_rotation", score="ret", top=2, lookback=30, filt=100, univ="top30",
                              trail=0.25)),
}
# CRAZY: closest to 20%/month that still passes every check (~11%/month in the backtest).
# All-in on the single strongest coin of the 30 most traded (30-day run), sold if it falls 25%
# from its peak; when BTC drops below its 50-day average, switch to RSI dip-buying instead.
PROFILES["crazy"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                         lab=dict(kind="regime", filt=50,
                                  mom=dict(kind="score_rotation", score="ret", top=1, lookback=30, filt=0,
                                           univ="top30", trail=0.25),
                                  rsi=dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)))
# LOTTERY (round 3): the 500%+/year backtest. All-in on the coin with the biggest 3-day rise among
# the 100 most traded, 10% trailing stop, only while BTC > 20-day average, else RSI dip-buying.
# Passes the 4 checks but FAILS robustness: 3-day lookback = +4,826%, 4-day = +82%, 5-day = -53%;
# without its best 2 months +87%; 1% worse fills per trade turn it to -59%. Max drop -86%.
PROFILES["lottery"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                           lab=dict(kind="regime", filt=20,
                                    mom=dict(kind="score_rotation", score="ret", top=1, lookback=3, filt=0,
                                             univ="top100", trail=0.10),
                                    rsi=dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)))
# LOTTERY-FIXED: LOTTERY's flaws fixed by design (several lookbacks averaged, 2 coins, liquid
# top-30 only, volatility brake). Backtest: ~+120%/yr, max drop -23%. Fixing the flaws removed the
# 500%: what was left looks like the other momentum bots, and its volatility brake trades so often
# that +1% cost per trade turns it to -67% (trust score 3/5), so it is NOT in the arena lineup.
PROFILES["lottery-fixed"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                                 lab=dict(kind="ensemble", lookbacks=[3, 7, 14, 30], top=2, univ="top30", buffer=0,
                                          filt=50, vol_brake=0.8,
                                          rsi=dict(kind="rsi", univ="top20", buy_below=25, sell_above=70)))
# ---- round 5 (classic indicators): passed the 4 checks, the trust test AND the coin-dropout test
# ADX-MOMENTUM: top 2 coins by 21-day run, but only coins in a STRONG trend (ADX > 25); 25% trailing
# stop; RSI dip-buying when BTC is below its 100-day average. Dropout test: profitable in 36/40 runs.
PROFILES["adx-momentum"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                                lab=dict(kind="ind", ind="adx", params={"thr": 25}, use="confirm", lookback=21,
                                         top=2, filt=100, trail=0.25, univ="top30"))
# SUPERTREND: top 2 coins by 21-day run that are above their Supertrend line; RSI dip-buying when
# BTC is below its 50-day average. Dropout test: profitable in 30/40 runs.
PROFILES["supertrend"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                              lab=dict(kind="ind", ind="supertrend", params={"n": 14, "mult": 2.5}, use="confirm",
                                       lookback=21, top=2, filt=50, trail=0.0, univ="top30"))
PROFILES["super-blend"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=30,
                               lab=dict(kind="blend", parts=[PROFILES[k]["lab"] for k in
                                                             ("regime", "vs-btc", "volume-mom", "trailing")]
                                        + [PROFILES["rsi-revert"]["lab"]]))
# ---- round 6 (Kraken Futures data): the same bots + "don't open new positions when Bitcoin's futures
# crowd is overheated" (perp premium or long/short ratio in the top 10% of the last 90 days, 1-day delay).
# Last 12 months: ADX-MOMENTUM +129% -> +216%, BLEND +38% -> +59%; better in 20/20 coin-dropout runs.
for _b in ("adx-momentum", "blend"):
    PROFILES[f"{_b}-f"] = dict(PROFILES[_b], lab=dict(kind="crowd", base=PROFILES[_b]["lab"], n=90, q=0.9))
# ---- round 7: RESIDUAL-MOM, the best new strategy (most robust bad case of the strong bots)
PROFILES["resid-mom"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=20,
                             lab=dict(kind="resid", univ="top20", top=3, lookback=21, filt=100))
# ---- round 8 (wild theories on every coin): ATH-BREAKOUT, buy coins making new all-time highs
PROFILES["ath-breakout"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=10,
                                min_volume_usd=10_000, max_spread_bps=100,   # needs the wider coin list it was tested on
                                lab=dict(kind="ath", liq=100_000, top=3, filt=50, exit=20, max_spread=100))
# ---- 6,000-bot generator winner: ROCKET, all-in on one hot coin with a 30% trailing stop (high risk)
PROFILES["rocket"] = dict(strategy="lab", interval=1440, exit="weights", max_positions=1,
                          min_volume_usd=10_000, max_spread_bps=100,
                          lab=dict(kind="rocket", liq=10_000, lb=14, filt=20, pump=0.2, maxvol=0.08, trail=0.3, top=1))

# the arena's default lineup: the top 6 by the average of last-12-months return and
# full-23.5-months yearly return (Nov 28, 2026, real Kraken fee tiers), the LOTTERY wildcard,
# and the 4 steadiest bots for comparison
ARENA_DEFAULT = ["regime-max", "crazy", "vs-btc", "regime", "super-blend", "volume-mom", "lottery",
                 # the steady ones (smaller returns, smaller drops)
                 "blend", "blend-5", "rsi-revert", "btc-trend",
                 # round 5: the two that also survived the coin-dropout test
                 "adx-momentum", "supertrend",
                 # round 6: the same two bots with the futures "crowd too excited" filter
                 "adx-momentum-f", "blend-f",
                 # round 7: residual momentum (coins rising on their own, not just with Bitcoin)
                 "resid-mom",
                 # round 8: buys coins closing at a new all-time high
                 "ath-breakout",
                 # the 6,000-bot generator's winner: one hot coin at a time (high risk, an experiment)
                 "rocket"]


@dataclass
class Settings:
    bot: str = "day"
    strategy: str = "breakout"          # breakout | dip | risky | trend | rotation | sma | lab
    lab: dict = field(default_factory=dict)  # strategy-lab spec (see kbot/lab.py weights_for)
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
            "lab": self._lab_desc(self.lab),
        }[self.strategy]

    @staticmethod
    def _lab_desc(spec: dict) -> str:
        k = spec.get("kind")
        if k == "rotation":
            return (f"daily, best {spec['top']} of {spec['univ']} by {spec['lookback']}d "
                    f"{'risk-adj ' if spec.get('score') == 'riskadj' else ''}momentum, BTC>{spec['filt']}d avg")
        if k == "rsi":
            return f"daily, {spec['univ']}: buy RSI<{spec['buy_below']}, sell RSI>{spec['sell_above']}"
        if k == "sma":
            return f"daily, {spec['univ']} above {spec['n']}-day average"
        if k == "blend":
            return f"daily, equal blend of {len(spec['parts'])} lab strategies"
        if k == "regime":
            trail = spec["mom"].get("trail")
            mom = spec["mom"]
            return (f"daily, BTC>{spec['filt']}d: best {mom['top']} of {mom['univ']} by {mom['lookback']}d run"
                    f"{f', {trail:.0%} trail' if trail else ''}; else RSI dip-buying")
        if k == "ind":
            return (f"daily, best {spec['top']} by {spec['lookback']}d run confirmed by {spec['ind'].upper()}, "
                    f"BTC>{spec['filt']}d; else RSI dip-buying")
        if k == "rocket":
            return (f"daily, ALL-IN on 1 hot coin (top 10% {spec['lb']}d run, no pumps), sell {spec['trail']:.0%} "
                    f"off its high, only while BTC>{spec['filt']}d")
        if k == "ath":
            return (f"daily, coins closing at a new all-time high (${spec['liq'] / 1000:,.0f}k+/day), best {spec['top']}, "
                    f"sell below {spec['exit']}d avg, only while BTC>{spec['filt']}d")
        if k == "resid":
            return (f"daily, best {spec['top']} of {spec['univ']} by their OWN {spec['lookback']}d run "
                    f"(Bitcoin's part removed), BTC>{spec['filt']}d; else RSI dip-buying")
        if k == "crowd":
            return Settings._lab_desc(spec["base"]) + "; no new buys when BTC futures are overheated"
        if k == "ensemble":
            return (f"daily, best {spec['top']} of {spec['univ']} by {'/'.join(map(str, spec['lookbacks']))}d runs, "
                    f"vol brake; else RSI dip-buying")
        if k == "score_rotation":
            name = {"vsbtc": "beat-BTC", "volsurge": "volume-surge", "ret": "plain"}.get(spec["score"], spec["score"])
            return (f"daily, best {spec['top']} {name} momentum {spec['lookback']}d, "
                    f"{spec['trail']:.0%} trailing stop, BTC>{spec['filt']}d")
        return "lab strategy"

    def round_trip_cost_pct(self, spread_bps: float) -> float:
        # Same filter in both modes (so they trade the same signals): losing trades exit with a
        # market order, so the worst-case cost is the taker round trip.
        return 2 * self.taker_fee_pct + spread_bps / 100


def for_bot(name: str) -> Settings:
    s = Settings(bot=name)
    for k, v in PROFILES[name].items():
        setattr(s, k, v)
    return s
