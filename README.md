# KRAKEN-BOT

**Crypto trading bots on live Kraken data, plus a strategy lab that tested ~1,100 strategies
honestly.** Real order books, real Kraken Pro fee tiers, 130+ coins, fake money. No account or
API key needed.

```powershell
.\run_arena.ps1                # the top 6 bots + LOTTERY, live for weeks/months, auto-restarts
uv run main.py arena           # same, without auto-restart (Ctrl+C to stop)
uv run main.py tournament      # backtest bots on real Kraken history and rank them
uv run main.py history         # 13-year, year-by-year check (weekly candles)
uv run main.py arena --every-coin   # just for fun: same bots + rules, every Kraken coin, separate accounts
uv run main.py replay          # watch the bots race through a past market (2017, 2018, 2020-21, 2022, 2023-24, last-year)
uv run main.py lab --months    # re-run the whole strategy search
uv run main.py compare         # live paper results so far
```

## The strategy lab (Nov 29, 2026)
~1,100 variants of 17 strategy families (trend, momentum, rotation, RSI, dips, breakouts,
volatility breakout, seasonality, made-up ones...) on ~100 coins, with **real Kraken Pro taker
fee tiers** (0.80% at tier 1, dropping with 30-day volume) + each coin's real spread.

A strategy **survives** only if it made money in all four:
1. the training period (Jun 2025 - May 2026), where settings were chosen
2. the unseen test period (May - Nov 2026)
3. the last 12 months
4. with its single luckiest coin removed (so it isn't one lucky pump)

101 survived, but 87 of those are variations of one idea (momentum + a BTC safety switch).
The picks, last ~17 months (daily, real fees):

| Bot | Rule | Result | Max drop | Months up | Worst month |
|---|---|---|---|---|---|
| `momentum` | hold the coin (of the 30 most traded) with the best risk-adjusted 30-day run, only while BTC > 100-day average | +412% | -43% | 31% | -27% |
| `momentum-2` | best 2 coins by 21-day run, same BTC switch | +222% | -40% | 38% | -38% |
| `momentum-20` | best coin of the 20 most traded | +159% | -49% | 38% | -42% |
| `rsi-revert` | buy any top-20 coin when RSI < 25, sell when RSI > 70 | +11% | -11% | 56% | -7% |
| `btc-trend` | BTC + ETH while above their 50-day average | +24% | -32% | 31% | -12% |
| `blend` | 1/3 each: btc-trend + momentum-2 + rsi-revert | +70% | **-18%** | 44% | -16% |
| `blend-5` | 1/5 each of the five above | +164% | -26% | 50% | -23% |

## Round 2: new ideas (~1,550 variants total, 180 survivors)
New families: regime switch, acceleration / near-the-high / volume-surge / beat-BTC / vote momentum,
trailing stops, new-listing momentum, crash ladder, 1-day reversal, volatility squeeze, lead-lag,
risk-sized momentum. Not testable here: leverage/margin and futures (not available in Canada),
on-chain and sentiment data (not on Kraken), the 4-year halving cycle (only 3 cycles ever).

| Bot | Rule | Last 12 mo | ~17 mo total | Months up | Worst month | Max drop | Years up (of 13) |
|---|---|---|---|---|---|---|---|
| `super-blend` | 1/5 each: regime, vs-btc, volume-mom, trailing, rsi-revert | +98% | +252% | 56% | -21% | **-25%** | 10 |
| `regime` | BTC > 100d avg: top-2 momentum; else RSI dip-buying | **+125%** | +289% | **69%** | -24% | -37% | 10 |
| `regime-max` | BTC > 50d avg: top-1 momentum; else RSI dip-buying | +108% | **+526%** | 50% | -35% | -47% | 8 |
| `vs-btc` | coin beating BTC most over 30d, 20% trailing stop | **+156%** | +374% | 38% | -25% | -53% | 7 |
| `volume-mom` | up 30d on surging volume, 20% trailing stop | +76% | +328% | 38% | -27% | -39% | 7 |
| `trailing` | top-2 by 30d momentum, 25% trailing stop | +96% | +228% | 44% | -30% | -33% | 10 |

The arena runs these 6 + blend-5, momentum, rsi-revert and btc-trend, with a HOLD BTC
benchmark row. Every bot saves its value every 10 minutes, so charts and stats survive restarts.

## Final ranking (Nov 28, 2026): last 12 months + full 23.5 months, daily, real Kraken fee tiers
| # | Bot | Last 12 mo | Full 23.5 mo | 23.5 mo per year | Average per year | Max drop |
|---|---|---|---|---|---|---|
| 1 | regime-max | +108% | +687% | +185% | **+147%** | -49% |
| 2 | **crazy** | **+156%** | +434% | +134% | +145% | -44% |
| 3 | vs-btc | +155% | +306% | +104% | +129% | -53% |
| 4 | regime | +114% | +328% | +109% | +112% | -37% |
| 5 | super-blend | +94% | +241% | +86% | +90% | **-25%** |
| 6 | volume-mom | +76% | +304% | +103% | +90% | -39% |
| 7 | momentum | +50% | +405% | +128% | +89% | -48% |
| - | HOLD BTC | -34% | -41% | -23% | -29% | -53% |

**CRAZY** came from a 3,024-variant aggressive search for 20%+ a month. Nothing reached 20%: the
best of all 3,024 (even ones failing the checks) was ~11.2% a month. CRAZY (~11.1% a month, passes
all checks): all-in on the strongest of the 30 most-traded coins by 30-day run, 25% trailing stop,
RSI dip-buying when BTC is below its 50-day average. The top 6 above run in the arena.

## Round 3: hunting for 500% a year (5,888 daily + 1,080 four-hour variants)
26 daily variants show 500%+ a year AND pass the 4 checks. Almost all are one recipe (**LOTTERY**):
all-in on the coin with the biggest 3-day rise among the 100 most traded, 10% trailing stop, only
while BTC is above its 20-day average. Best: +1,219%/yr (+4,826% total). Robustness tests:

| Test | Result |
|---|---|
| Max drop | **-86%** ($1,000 -> ~$140 at the worst point) |
| Without its best month (Sep 2026: +612%) | +592% total |
| Without its best 2 months | **+87%** total |
| 3-day lookback / 4-day / 5-day | +4,826% / **+82%** / **-53%** (a knife edge) |
| Trades cost 1% more (thin small coins) | **-59%** |

Verdict: it fits the past, it is not a reliable edge. It runs in the arena as a labelled wildcard
so live results can settle it. The 4-hour search (only ~4 months of data) looked great in training
(+406%) but made +10% in its unseen test period, so nothing from it was added.

## Can LOTTERY be fixed? (`uv run main.py trust`)
Each flaw was fixed by design (several lookbacks averaged instead of one, 2 coins instead of 1, only
the 30 most traded coins, a volatility brake), and a pass bar was set BEFORE testing: the 4 checks,
max drop better than -50%, +100% without the best 2 months, still profitable at +1% cost per trade,
still profitable when every setting is nudged one step.

| Bot | Per year (~17 mo) | Max drop | Without best 2 months | +1% cost per trade | Worst nudge | Score |
|---|---|---|---|---|---|---|
| REGIME-MAX | +274% | -47% | +48% | +49% | +116% | 4/5 |
| CRAZY | +256% | -46% | +46% | +28% | +99% | 4/5 |
| SUPER-BLEND | +135% | **-25%** | +38% | +41% | **+180%** | 4/5 |
| LOTTERY | +450% | -87% | -61% | **-90%** | **-50%** | **1/5** |
| LOTTERY-FIXED | +113% | -28% | +32% | -67% | +53% | 3/5 |

LOTTERY's yearly figure fell from +1,232% to +450% after ONE more day of data: that fragility is the
clearest sign it was luck. Fixing its flaws removed the 500% (what's left looks like the existing
bots), and the fixed version's volatility brake trades too often to survive costs. No bot scores
5/5: crypto momentum profits come from a few big months. LOTTERY stays in the arena only as a
labelled wildcard.

## Round 4: hunting for +350% in BOTH the last 12 and 23.5 months, passing every rule
115 new designs (double confirmation, conviction sizing, robust CRAZY averaged over 9 settings,
market-breadth filter). None reached +350% in the last 12 months (best +125%) and none passed all 5
trust rules (best "without best 2 months": +17%). The best new one (breadth filter: +118% / +567%,
4/5) did not beat CRAZY (+156% / +434%, 4/5), so the lineup is unchanged.

## Trust test, final rules (`uv run main.py trust`)
Scored out of 4: 1) the 4 checks, 2) biggest drop better than -50%, 3) still profitable at +1% cost
per trade, 4) still profitable when every setting is nudged. ("+100% without the best 2 months" is
shown for information only.) Nov 29, 2026: REGIME-MAX, CRAZY, REGIME, SUPER-BLEND, VOLUME-MOM 4/4;
VS-BTC 3/4 (max drop -54%); LOTTERY 1/4.

## Round 5: classic indicators + the coin-dropout test (`uv run main.py robust`)
329 variants of MACD, Supertrend, ADX, Ichimoku, Keltner, Heikin-Ashi and Parabolic SAR (on their
own, as a confirmation for momentum picks, and as the BTC switch). Then a new, harder test: run each
bot 40 times, each time with a random 15% of the coins missing.

**The big finding:** the all-in, one-coin bots were fragile. CRAZY read anywhere from -59% to +173% over
the last 12 months depending on whether one or two small coins happened to be in the list, and was
profitable in only 3 of 40 dropout runs (typical -76%). Their great backtests were mostly luck in
which coins made the list. Strategies that spread over 2+ coins and only buy confirmed trends held up:

| Bot | 12 mo typical | 12 mo bad case | Profitable runs |
|---|---|---|---|
| ADX-MOMENTUM (new) | +46% | +3% | 36/40 |
| SUPERTREND (new) | +40% | -15% | 30/40 |
| BLEND | +14% | +1% | 37/40 |
| BTC-TREND | +8% | +8% | 40/40 |
| RSI-REVERT | +3% | -1% | 34/40 |
| CRAZY | -76% | -87% | 3/40 |
| REGIME-MAX | -80% | -87% | 3/40 |

(On an even wider set of 296 coins the numbers drop further; BLEND stays positive in every run.)
ADX-MOMENTUM and SUPERTREND were added to the arena; the original 11 keep running as the live test.

## Round 6: Kraken Futures data (Nov 30, 2026)
Free public data from futures.kraken.com for 139 coins: open interest, funding rates, liquidations,
long/short ratio, perp premium (basis), taker buy/sell pressure. Tested as filters on the existing bots
(2,646 filter x bot tests, 1-day delayed data, same train/test split, coin-dropout test).

* **Didn't help:** funding rates, liquidation spikes, open interest (market-wide or per coin).
* **Helped:** "don't open NEW positions when Bitcoin's futures crowd is overheated" — the 7-day perp
  premium or the long/short account ratio in the top 10% of the last 90 days (closed ~20% of days).
  Beat the original in train, test and last 12 months in ~50% of settings (luck alone: ~11%).

| Bot | Last 12 mo | With filter | Max drop | Dropout runs better |
|---|---|---|---|---|
| ADX-MOMENTUM | +130% | **+216%** | -41% -> -32% | 20/20 |
| BLEND | +37% | **+58%** | -24% -> -19% | 20/20 |

Caveats: only ~2 years of overlapping data (futures history starts 2022-23); it hurt BTC-TREND and
deepened SUPERTREND's worst drop. So the arena runs `adx-momentum-f` and `blend-f` NEXT TO the originals.

## Round 7: research ideas + outside data (Nov 30, 2026)
~1,300 tests on 2 years of daily data (290 coins) AND 13 years of weekly data.

* **Rejected:** Fear & Greed index (buy fear / avoid greed), Nasdaq trend, US dollar, VIX, 10-year yield,
  stablecoin supply growth, equity-curve / circuit-breaker / volatility-target overlays (only 1% of
  filter tests beat the original bots), skip-week momentum, low-volatility, pullbacks, breadth thrust.
* **Added: `resid-mom` (RESIDUAL MOMENTUM)**: remove Bitcoin's part of each coin's move (60-day beta),
  hold the 3 coins of the top 20 with the strongest, steadiest OWN 21-day run; RSI dip-buying when
  BTC < its 100-day average. Coin-dropout: 12 mo typical +59%, bad case **+29%** (best of the strong
  bots), worst drop -37%, profitable 19/20 runs. 13-year weekly check: up 10 of 13 years.
  Caution: 30-day lookback or top-30 universe were clearly worse, so it's somewhat setting-sensitive.

## Round 8: wild theories on every coin (Dec 2, 2026)
~550 ideas on all ~590 Kraken coins with real fees, spreads and ~$5 minimum orders: 1-day reversals,
volume breakouts, BTC lead-lag, squeezes, RSI(3) snaps, fallen angels, quiet accumulation, calendar
effects, band rides, capitulation, all-in rotation. Winner: **`ath-breakout`**: buy coins closing at a
new all-time high ($100k+/day volume, spread < 1%), up to 3 at a time, sell below the 20-day average,
only while BTC > its 50-day average. Daily: +476% total / +395% last 12 months on the arena's coin list,
coin-dropout 10/10 profitable; 13-year weekly check +48% a year since 2018, worst year -18%
(2018 -12%, 2022 -9%). The arena now watches ~300 coins (the loosest list any bot needs); every other
bot keeps its own volume/spread filter, so their decisions don't change.

## The 6,000-bot generator (Dec 3, 2026)
6,000 bots assembled at random from building blocks (entries: new highs, momentum rank, RSI dips,
volume surges, MA crosses, acceleration; filters: liquidity, BTC trend, pump and volatility caps; exits:
moving average, trailing stop, time, RSI; 1-5 coins), all Kraken coins, real fees, $5 minimum orders.
Median bot -52%, best 17x, none 30x+. Picking the best on the first 60% of days gave a median -20% on
the unseen last 40%: most "winners" are luck. Added the most robust all-in bot as **`rocket`**: 1 hot
coin (top 10% 14-day run, no recent pumps, calm volatility), 30% trailing stop, only while BTC > its
20-day average. About 10x over ~17 months, coin-dropout typical 10x but bad case 1.7x, worst drop -58%.

## 13 years, year by year (`uv run main.py history`, weekly candles, real fee tiers)
| Bot | 2014 | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 | Years up |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| HOLD BTC | -58% | +35% | +164% | +1240% | -74% | +85% | +414% | +18% | -61% | +154% | +120% | -7% | -31% | 8/13 |
| BTC-TREND | -22% | +37% | +397% | +2699% | -48% | +8% | +480% | +72% | -56% | +73% | +61% | +36% | +19% | 10/13 |
| MOMENTUM | -32% | +74% | +1235% | +1208% | -67% | +31% | +141% | -26% | -28% | -14% | +27% | -47% | -11% | 6/13 |
| MOMENTUM-2 | -25% | +37% | +475% | +2525% | -72% | -3% | +141% | +1724% | -23% | +29% | +44% | +35% | +28% | 9/13 |
| RSI-REVERT | +0% | +257% | +11% | +66% | +10% | +40% | +22% | +7% | -6% | +28% | +2% | -0% | -5% | 9/13 |
| BLEND | -16% | +115% | +240% | +1172% | -43% | +17% | +183% | +323% | -29% | +50% | +42% | +33% | +19% | 10/13 |
| BLEND-5 | -23% | +109% | +525% | +1460% | -53% | +26% | +204% | +155% | -26% | +28% | +87% | +23% | +9% | 10/13 |

**Honest conclusions:** nothing makes money every month or every year. The momentum bots made
the most recently but have lost 47-72% in bad years. RSI-REVERT is the steadiest but small. The
blends are the best balance. Caveats: picking winners from 1,100 tries flatters them; coins that
died are missing from the data (survivorship bias); live fills will differ a little.

## All bots
| Bot | Candles | Idea |
|---|---|---|
| `day` | 5 min | breakout above the last hour's high on 1.5x volume, out within 2 hours |
| `hourly` | 1 hour | breakout above the last day's high, out within 24 hours |
| `dip` | 1 hour | mean reversion: buy a crash (RSI < 25, 2.5 std devs below average), sell at the average |
| `risky` | 5 min | pump chaser: +3% in 15 min on 3x volume, 15% bets, wide stops |
| `trend` | daily | Turtle trend following: buy a 20-day high, sell on a 10-day low |
| `rotation` | daily | cross-sectional momentum: hold the 5 coins with the best 7-day return |
| `btc-trend` | daily | BTC + ETH only, held while above their 50-day average, else cash |
| `momentum`, `momentum-2`, `momentum-20`, `rsi-revert`, `blend`, `blend-5` | daily | strategy-lab winners (above); live bots run the exact lab code |

Not included, on purpose: market making (needs near-zero maker fees), funding-rate arbitrage and
other futures strategies (not available in Canada), exchange arbitrage (won by professional firms
in milliseconds).

## Tournament (Nov 28, 2026; 133 coins; $1,000 each; real fees with auto tiers)
| # | Bot | History | Trades | Fees | Max drop | Result | Per month | Just holding |
|---|---|---|---|---|---|---|---|---|
| 1 | **BTC-TREND** | 667 days | 30 | $263 | -32% | **+50.1%** | **+1.8%** | -43.4% |
| 2 | TREND | 697 days | 307 | $348 | -83% | -40.5% | -2.2% | -34.2% |
| 3 | ROTATION | 697 days | 763 | $798 | -93% | -82.9% | -7.3% | -34.2% |
| 4 | DAY | 2 days | 10 | $8 | -1% | -0.6% | (too short) | -1.4% |
| 5 | DIP | 29 days | 200 | $98 | -13% | -12.7% | -13.1% | -20.1% |
| 6 | HOURLY | 28 days | 256 | $115 | -16% | -15.4% | -16.5% | -20.8% |
| 7 | RISKY | 2 days | 51 | $82 | -10% | -10.1% | (too short) | -2.1% |

**Only the slowest bot made money:** 30 trades in almost 2 years, sitting in cash through the
crashes while BTC and ETH fell ~43%. Every faster bot lost to fees and a falling market. Caveats:
30 trades is a small sample, and daily bots only see coins listed today (survivorship bias).

## Why paper first
Kraken has no practice account for spot trading. So this bot reads Kraken's live data and fills
every pretend order the way Kraken really would: by walking the live order book (big orders get
worse prices) and charging Kraken's taker fee. If the results are good after a few weeks, the
next step is a tiny real-money test.

## The 4 bots
| Bot | Job |
|---|---|
| **MARKET** | Scans every Kraken USD coin every 5 min, streams live ticker + order book + 5-min candles over WebSocket for the tradable ones, downloads candle history |
| **STRATEGY** | Each time a 5-min candle closes, checks every coin for a **volume breakout** |
| **RISK** | Vetoes: max 10 trades open, 3% daily loss limit, 30-min cooldown per coin, order book too thin, spread too wide, feed down |
| **TRADER** | Buys by walking the live order book; guards open trades on the live bid: stop loss, take profit, break-even stop, 2-hour time limit |

## The strategy: volume breakout (5-minute candles)
Buy when **all** are true on a just-closed candle:
1. Price closes above the highest high of the last hour (breakout)
2. Price is above its 50-candle average (uptrend)
3. Volume is at least 1.5x normal (real buying)
4. The coin's typical candle size (ATR) is at least the round-trip cost (fees + spread), so a win can pay for itself

Exit: stop loss 1 ATR below entry, take profit 2 ATR above, stop moves to break-even after +1 ATR,
and every trade closes within 2 hours (a day trade).

## Which coins
All Kraken USD coins with **24h volume >= $50k** and **spread <= 0.30%**, excluding stablecoins
(about 130 coins). Change it with `--min-volume` and `--max-spread`.

## Costs
- Kraken Pro fees depend on your 30-day volume. **Tier 1: 0.40% maker / 0.80% taker**; Tier 2 ($2.5k+):
  0.30/0.60; Tier 3 ($10k+): 0.22/0.38 ... The live bot tracks its own 30-day volume and moves up the
  tiers automatically. Backtest a tier with `--tier 3`, or force fees with `--fee` / `--maker-fee`.
- Spread and order-book depth: from the live order book
- A round trip (buy + sell) costs about **0.8-1.0%**. Most short-term moves are smaller than that.

## Two order modes
| | TAKER (default) | MAKER (`--mode maker`) |
|---|---|---|
| Entry | market buy, filled at once | limit buy at the best bid, waits up to 10 min |
| Entry fee | 0.40% + spread | 0.25%, no spread |
| Take profit | market sell | resting limit sell at the target, 0.25% |
| Stop loss / time limit | market sell, 0.40% + spread | market sell, 0.40% + spread (can't wait when losing) |
| Catch | none | only filled if the price comes BACK down, so runners are missed |

Fills are counted conservatively: a waiting buy only counts as filled once the price trades
*below* it, and a waiting sell only once the price trades *above* it.

## Two bots
| Bot | Candles | Breakout | Max hold | Own account file |
|---|---|---|---|---|
| `day` (default) | 5 min | 1 hour high | 2 hours | `paper_day.db` |
| `hourly` | 1 hour | 24 hour high | 24 hours | `paper_hourly.db` |

Run each in its own PowerShell window (`--bot day` / `--bot hourly`), then `uv run main.py compare`.

## Run it (Windows PowerShell)
```powershell
uv run main.py scan        # which coins it will trade
uv run main.py backtest    # both modes on the last 2.5 days of every coin, after costs
uv run main.py run         # live paper trading + dashboard (Ctrl+C to stop)
uv run main.py run --mode maker   # same, with cheaper-fee limit orders
uv run main.py report      # your paper results
uv run main.py reset --bot day   # start one bot over (--bot all = every bot)
```

## First backtest (Nov 28, 2026; 132 coins, 2.5 days)
63 trades: **+0.03% per trade before costs, -0.94% after.** The strategy finds moves, but Kraken's
fees and spread eat all of them. The live paper run over several weeks is the real test.

## Maker vs taker backtest (Nov 28, 2026; 133 coins, same signals)
| | Taker | Maker |
|---|---|---|
| Trades | 54 | 49 (+6 missed) |
| Avg move before costs | -0.04% | **-0.76%** |
| Avg cost | -0.95% | -0.71% |
| Avg result after costs | -1.00% | **-1.47%** |

**Cheaper fees made it worse.** That's *adverse selection*: a waiting buy order after a breakout
only fills if the price falls back, which mostly happens when the breakout is failing. The
breakouts that kept going never came back to fill the order. Saving 0.25% in fees cost about 0.7%
in worse trades. This is a well-known effect, and it's why "just use limit orders" doesn't fix a
strategy that has no edge.

## Real Kraken Pro fees (Nov 28, 2026)
| | Tier 1 (0.80% taker) | Tier 3 (0.38% taker) |
|---|---|---|
| Trades in 2.5 days | 8 | 55 |
| Avg move before costs (taker) | **+1.76%** | +0.08% |
| Avg result after costs (taker / maker) | **-0.07% / +0.04%** | -0.86% / -0.93% |

The fee filter (only trade coins whose typical move is bigger than the round-trip cost) gets much
stricter at Tier 1, so the bot only takes the biggest breakouts, and those nearly pay for the
fees. With cheaper fees, the filter lets in many small moves that don't. Lesson: **bigger moves
are what matter.** Only 8 trades is far too few to trust, but it points toward longer candles.

## Hourly bot, 30-day backtest (Nov 28, 2026; 132 coins)
| | Tier 1 taker | Tier 1 maker | Tier 3 taker |
|---|---|---|---|
| Trades | 262 | 252 | 775 |
| Avg result per trade after costs | -1.98% | -1.82% | -0.88% |
| Account result (5% per trade) | **-25.9%** | -22.9% | -34.1% |
| Avg coin buy & hold | -19.9% | -19.9% | -19.9% |

A falling month (the average coin lost 20%): breakouts kept failing, and 153 of 262 trades hit the
stop loss. Even before fees the trades lost money (-0.23% avg). Long-only breakout buying does
badly when the whole market is going down.
