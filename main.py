"""KRAKEN-BOT: crypto trading bots on live Kraken data (no account, no real money).

    uv run main.py scan                  every Kraken USD coin, and which ones the bots trade
    uv run main.py tournament            backtest ALL bots on real history and rank them
    uv run main.py backtest --bot dip    backtest one bot in detail
    uv run main.py arena                 run ALL bots live at once, with a leaderboard
    uv run main.py run --bot day         run one bot live with its own dashboard
    uv run main.py compare               paper results of every bot so far
    uv run main.py holdings              what every bot owns right now
    uv run main.py trades                every buy and sell (add --csv to save a spreadsheet)
    uv run main.py report --bot day      one bot's paper results
    uv run main.py reset --bot day       wipe one bot's paper account (--bot all = every bot)

Bots: day, hourly, dip, risky, trend, rotation, btc-trend,
      strategy-lab winners: momentum, momentum-2, momentum-20, rsi-revert, blend, blend-5,
      round 2: super-blend, regime, regime-max, vs-btc, volume-mom, trailing, crazy, lottery,
      round 5: adx-momentum, supertrend, lottery-fixed
    uv run main.py lab --months          test ~1,100 strategy variants with honesty checks
    uv run main.py history               13-year weekly check of the lab winners, year by year
    uv run main.py trust                 4-part trust test (4 checks, max drop, costs, setting nudges)
    uv run main.py robust                coin-dropout test (does it survive missing coins?)
"""
import argparse
import statistics
import time

from rich import box
from rich.live import Live
from rich.table import Table
from rich.text import Text

from kbot.config import ARENA_DEFAULT, FEE_TIERS, PROFILES, Settings, fee_tier, for_bot
from kbot.fx import AMBER, CYAN, DIM, GREEN, RED, TEAL, WHITE, hud_panel
from kbot.hud import BOT_COLORS, console

CACHE_S = 1800  # backtests reuse downloaded candles for 30 minutes


def settings(a, bot: str | None = None) -> Settings:
    s = for_bot(bot or getattr(a, "bot", None) or "day")
    if getattr(a, "min_volume", None) is not None:
        s.min_volume_usd = a.min_volume
    if getattr(a, "max_spread", None) is not None:
        s.max_spread_bps = a.max_spread
    if getattr(a, "fee", None) is not None:
        s.taker_fee_pct, s.auto_tier = a.fee, False
    if getattr(a, "maker_fee", None) is not None:
        s.maker_fee_pct, s.auto_tier = a.maker_fee, False
    if getattr(a, "tier", None):
        _, s.maker_fee_pct, s.taker_fee_pct = FEE_TIERS[a.tier - 1]
        s.auto_tier = False
    if getattr(a, "mode", None):
        s.mode = a.mode
    if getattr(a, "balance", None):
        s.start_balance = a.balance
    return s


def table(*cols) -> Table:
    t = Table(box=box.SIMPLE_HEAD, border_style=TEAL, header_style=f"bold {CYAN}", style="on black")
    for c in cols:
        t.add_column(c, justify="left" if c in ("Coin", "Metric", "Exit type", "Bot", "Strategy", "#") else "right")
    return t


def colored(v: float, txt: str) -> Text:
    return Text(txt, GREEN if v > 0 else RED if v < 0 else WHITE)


# ---------------------------------------------------------------- scan
def cmd_scan(a) -> None:
    from kbot.kraken import KrakenREST
    s = settings(a)
    with console.status("[bold cyan]Asking Kraken for every coin...[/]"):
        m = KrakenREST().markets(s)
    tr = [x for x in m if x["tradable"]]
    t = table("#", "Coin", "24h volume", "Spread", "24h change")
    for i, x in enumerate(tr, 1):
        t.add_row(str(i), Text(x["base"], f"bold {WHITE}"), f"${x['vol_usd']:,.0f}", f"{x['spread_bps']:.1f} bps",
                  colored(x["change_pct"], f"{x['change_pct']:+.2f}%"))
    console.print(hud_panel(t, f"TRADABLE COINS: {len(tr)} of {len(m)} on Kraken"))
    console.print(Text(f"Rule: 24h volume >= ${s.min_volume_usd:,.0f} and spread <= {s.max_spread_bps:.0f} bps, "
                       f"no stablecoins. Change with --min-volume and --max-spread.", DIM))


# ---------------------------------------------------------------- data for backtests
def load_data(a, intervals: set[int], only: set[str] | None = None) -> tuple[dict, list]:
    """{interval: {symbol: (closed candles, spread_bps)}} for every tradable coin."""
    from kbot.kraken import KrakenREST
    rest = KrakenREST()
    base = settings(a)
    with console.status("[bold cyan]Getting the coin list...[/]"):
        coins = [x for x in rest.markets(base) if x["tradable"] or (only and x["symbol"] in only)]
    coins = coins[: getattr(a, "limit", None) or 10_000]
    data = {iv: {} for iv in intervals}
    jobs = [(iv, m) for iv in sorted(intervals) for m in coins]
    with console.status("") as status:
        for k, (iv, m) in enumerate(jobs, 1):
            tf = {5: "5-min", 60: "1-hour", 1440: "daily"}.get(iv, iv)
            status.update(f"[bold cyan]Downloading {tf} history: {m['base']} ({k}/{len(jobs)}) "
                          f"- first time ~1 s per coin, then cached for 30 min[/]")
            try:
                candles = rest.candles(m["symbol"], iv, max_age_s=CACHE_S)[:-1]  # drop the forming candle
            except Exception as e:
                console.print(f"[red]skip {m['symbol']}: {e}[/]")
                continue
            data[iv][m["symbol"]] = (candles, m["spread_bps"])
    return data, coins


# ---------------------------------------------------------------- tournament
def lab_result(daily_data: dict, s: Settings):
    """Run a strategy-lab bot through the lab engine (same code the live bot uses)."""
    import numpy as np

    from kbot.backtest import PResult
    from kbot.lab import market_from, simulate, weights_for
    series = {k: v[0] for k, v in daily_data.items() if len(v[0]) >= 400}
    m = market_from(series, {k: daily_data[k][1] for k in series})
    W = weights_for(m, s.lab)
    fee = None if s.auto_tier else s.taker_fee_pct
    daily, _, entries, _ = simulate(m, W, fee, capital=s.start_balance)
    start = 200
    r = PResult(s.bot, s.start_balance)
    eq = s.start_balance * np.cumprod(1 + daily[start:])
    r.equity = list(zip(m.dates[start:], eq))
    r.fees, r.tier, r.n_trades = simulate.last_fees_usd, simulate.last_tier, entries
    holds = []
    for j in range(len(m.coins)):  # each coin: first price in the window -> last price
        col = m.C[start:, j]
        ok = np.isfinite(col)
        if ok.sum() > 1:
            holds.append(col[ok][-1] / col[ok][0] - 1)
    r.bh_pct = float(np.mean(holds)) * 100 if holds else 0.0
    r.days = (m.dates[-1] - m.dates[start]) / 86400
    return r


def cmd_tournament(a) -> None:
    from kbot.backtest import portfolio
    names = a.bots or list(PROFILES)
    bots = {n: settings(a, n) for n in names}
    data, coins = load_data(a, {s.interval for s in bots.values()} | {1440},
                            {c for s in bots.values() for c in s.only_coins})
    results = []
    with console.status("") as status:
        for n, s in bots.items():
            status.update(f"[bold cyan]Simulating {n.upper()} bot on {len(data[s.interval])} coins...[/]")
            results.append(lab_result(data[1440], s) if s.strategy == "lab"
                           else portfolio(data[s.interval], s, s.start_balance))
    results.sort(key=lambda r: -r.per_month)

    t = table("#", "Bot", "Strategy", "History", "Trades", "Win", "Fees", "Tier", "Max drop",
              "Result", "Per month", "Coins held")
    for i, r in enumerate(results, 1):
        s = bots[r.bot]
        wins = sum(x["pnl"] > 0 for x in r.trades)
        n_tr = getattr(r, "n_trades", len(r.trades))
        t.add_row(Text("►1" if i == 1 else str(i), f"bold {GREEN}" if i == 1 else DIM),
                  Text(r.bot.upper(), f"bold {BOT_COLORS.get(r.bot, WHITE)}"), Text(s.describe(), DIM),
                  f"{r.days:.0f} days", str(n_tr), f"{wins / len(r.trades):.0%}" if r.trades else "-",
                  Text(f"${r.fees:,.0f}", AMBER), str(r.tier), Text(f"{r.max_dd:.0f}%", RED),
                  colored(r.ret_pct, f"{r.ret_pct:+.1f}%  ${r.final:,.0f}"),
                  colored(r.per_month, f"{r.per_month:+.1f}%"), colored(r.bh_pct, f"{r.bh_pct:+.1f}%"))
    console.print(hud_panel(t, f"TOURNAMENT: {len(results)} BOTS, $1,000 EACH, REAL KRAKEN DATA + REAL FEES", True))
    console.print(Text(
        "Ranked by result per month, because each bot is tested on all the history Kraken gives for its "
        "candle size (5-min: 2.5 days, 1-hour: 30 days, daily: ~2 years). 'Coins held' = what you'd have made "
        "just holding the same coins (equal split) over the same period. Fee tiers drop automatically "
        "as each bot's 30-day volume grows.", DIM))
    console.print(Text(
        "Caveat: daily bots only see coins Kraken lists TODAY; coins that died in the last 2 years are "
        "missing, which flatters those results a bit (survivorship bias).", DIM))
    best = results[0]
    if best.per_month > 0:
        msg = (f"{best.bot.upper()} wins with {best.per_month:+.1f}% per month after fees. "
               f"Next step: run it live in the arena to see if it holds up.")
        col = GREEN
    else:
        msg = "No bot made money after fees. The least-bad was " + best.bot.upper() + "."
        col = AMBER
    console.print(hud_panel(Text(msg, f"bold {col}"), "VERDICT", True))


# ---------------------------------------------------------------- strategy lab
def cmd_lab(a) -> None:
    from datetime import datetime, timezone

    from kbot.kraken import KrakenREST
    from kbot.lab import load_market, run_lab
    rest = KrakenREST()
    base = settings(a)
    with console.status("[bold cyan]Getting coins + spreads from Kraken...[/]"):
        mk = [x for x in rest.markets(base) if x["tradable"]]
    spreads = {x["symbol"]: x["spread_bps"] for x in mk}
    with console.status("") as status:
        for k, x in enumerate(mk, 1):
            status.update(f"[bold cyan]Daily history {x['base']} ({k}/{len(mk)}), cached 30 min[/]")
            try:
                rest.candles(x["symbol"], 1440, max_age_s=CACHE_S)
            except Exception as e:
                console.print(f"[red]skip {x['symbol']}: {e}[/]")
    fee = base.taker_fee_pct if not base.auto_tier else a.lab_fee  # None = real Kraken tiers
    with console.status("[bold cyan]Testing hundreds of strategies...[/]"):
        m = load_market(spreads)
        results, start, split = run_lab(m, fee)
    day = lambda i: datetime.fromtimestamp(int(m.dates[i]), timezone.utc).strftime("%b %Y")
    fee_txt = "real Kraken Pro taker tiers" if fee is None else f"fee {fee:.2f}%"
    console.print(Text(f"{len(results)} strategy variants on {len(m.coins)} coins | {fee_txt} + spread | "
                       f"TRAIN {day(start)} - {day(split - 1)} | TEST {day(split)} - {day(len(m.dates) - 1)}",
                       f"bold {GREEN}"))
    bench = {r.name: r for r in results if r.family == "benchmark"}
    survivors = [r for r in results if r.family != "benchmark" and r.stats["train"] > 0 and r.stats["test"] > 0
                 and r.stats["ex_best"] > 0 and r.stats["last_year"] > 0]
    survivors.sort(key=lambda r: -min(r.stats["train_cagr"], r.stats["test_cagr"]))

    def row_for(t, r, i):
        st = r.stats
        t.add_row(str(i), Text(r.family, f"bold {WHITE}"),
                  Text(", ".join(f"{k}={v}" for k, v in r.params.items()), DIM),
                  colored(st["train"], f"{st['train']:+.0%}"), colored(st["test"], f"{st['test']:+.0%}"),
                  colored(st["total"], f"{st['total']:+.0%}"), colored(st["cagr"], f"{st['cagr']:+.0%}"),
                  colored(st["avg_month"], f"{st['avg_month']:+.1%}"),
                  Text(f"{st['pos_months']:.0%}", GREEN if st["pos_months"] >= 0.6 else WHITE),
                  colored(st["worst_month"], f"{st['worst_month']:+.0%}"), Text(f"{st['maxdd']:.0%}", RED),
                  f"{st['sharpe']:.2f}", str(r.entries),
                  colored(st["ex_best"], f"{st['ex_best']:+.0%} ({st['best_coin']})"))

    cols = ("#", "Family", "Settings", "Train", "Test", "Total", "Per yr", "Avg month", "Months +", "Worst mo",
            "Max drop", "Sharpe", "Buys", "Without luckiest coin")
    t = table(*cols)
    for i, r in enumerate(survivors[: a.top], 1):
        row_for(t, r, i)
    for name in ("HOLD BTC", "HOLD BTC+ETH", "HOLD top10"):
        row_for(t, bench[name], "-")
    console.print(hud_panel(t, f"SURVIVORS: {len(survivors)} of {len(results) - 3} made money in train AND unseen test AND "
                               f"the last 12 months AND without their luckiest coin", True))

    fams = {}
    for r in results:
        if r.family != "benchmark":
            fams.setdefault(r.family, []).append(r)
    f = table("Family", "Variants", "Survived", "Best test", "Median test")
    for fam, rs in sorted(fams.items(), key=lambda kv: -max(x.stats["test"] for x in kv[1])):
        tests = sorted(x.stats["test"] for x in rs)
        surv = sum(x.stats["train"] > 0 and x.stats["test"] > 0 and x.stats["ex_best"] > 0
                   and x.stats["last_year"] > 0 for x in rs)
        f.add_row(fam, str(len(rs)), Text(str(surv), GREEN if surv else RED),
                  colored(tests[-1], f"{tests[-1]:+.0%}"), colored(tests[len(tests) // 2], f"{tests[len(tests) // 2]:+.0%}"))
    console.print(hud_panel(f, "BY FAMILY"))

    if survivors and a.months:
        mt = table("Month", *(f"#{i}" for i in range(1, min(5, len(survivors)) + 1)), "HOLD BTC")
        picks = survivors[:5] + [bench["HOLD BTC"]]
        for k, (mon, _) in enumerate(picks[0].stats["monthly"]):
            mt.add_row(mon, *(colored(p.stats["monthly"][k][1], f"{p.stats['monthly'][k][1]:+.1%}")
                              if k < len(p.stats["monthly"]) else Text("-") for p in picks))
        console.print(hud_panel(mt, "MONTH BY MONTH: TOP 5 SURVIVORS"))


# ---------------------------------------------------------------- 5-part trust test
def _nudges(spec: dict) -> list[dict]:
    """Copies of a strategy with each main setting moved one step (a robust strategy survives all)."""
    import copy
    out = []

    def walk(s, path):
        k = s.get("kind")
        if k == "blend":
            for i, p in enumerate(s["parts"]):
                walk(p, path + [("parts", i)])
            return
        if k in ("regime", "ensemble"):
            if k == "regime":
                walk(s["mom"], path + [("mom", None)])
            else:
                out.append((path + [("top", None)], s["top"] + 1))
            for f in (max(10, s["filt"] - 20), s["filt"] + 20):
                out.append((path + [("filt", None)], f))
            return
        if k in ("rotation", "score_rotation"):
            for lb in (max(3, int(s["lookback"] * 0.7)), int(s["lookback"] * 1.3) + 1):
                out.append((path + [("lookback", None)], lb))
            if s.get("filt"):
                for f in (max(10, s["filt"] - 20), s["filt"] + 20):
                    out.append((path + [("filt", None)], f))
            out.append((path + [("top", None)], s["top"] + 1))
        if k == "rsi":
            for b in (s["buy_below"] - 5, s["buy_below"] + 5):
                out.append((path + [("buy_below", None)], b))
        if k == "sma":
            for n in (int(s["n"] * 0.7), int(s["n"] * 1.3)):
                out.append((path + [("n", None)], n))

    walk(spec, [])
    res = []
    for path, val in out:
        s = copy.deepcopy(spec)
        node = s
        for key, idx in path[:-1]:
            node = node[key] if idx is None else node[key][idx]
        node[path[-1][0]] = val
        res.append(s)
    return res


def cmd_trust(a) -> None:
    import numpy as np

    from kbot import lab
    from kbot.kraken import KrakenREST
    from kbot.lab import evaluate, load_market, simulate, weights_for
    rest = KrakenREST()
    with console.status("[bold cyan]Getting coins + daily history...[/]"):
        mk = [x for x in rest.markets(settings(a)) if x["tradable"]]
        for x in mk:
            try:
                rest.candles(x["symbol"], 1440, max_age_s=CACHE_S)
            except Exception:
                pass
    m = load_market({x["symbol"]: x["spread_bps"] for x in mk})
    start = 200
    split = start + int((len(m.dates) - start) * 0.6)
    yrs = (m.dates[-1] - m.dates[start]) / 86400 / 365

    def metr(W, fee=None):
        d, *_ = simulate(m, W, fee)
        st = evaluate(m, d, start, split)
        st["ex_best"] = float(np.prod(1 + lab.simulate.last_ex_best[start:]) - 1)
        v = sorted(x for _, x in st["monthly"])
        st["no_best2"] = float(np.prod([1 + x for x in v[:-2]]) - 1)
        st["per_year"] = (1 + st["total"]) ** (1 / yrs) - 1
        return st

    names = a.bots or [n for n in PROFILES if for_bot(n).strategy == "lab"]
    t = table("Bot", "Per year", "1: 4 checks", "2: max drop", "3: +1% costs", "4: worst nudge", "Score",
              "w/o best 2 mo (info)")
    with console.status("") as status:
        for n in names:
            status.update(f"[bold cyan]Trust-testing {n.upper()}...[/]")
            spec = for_bot(n).lab
            W = weights_for(m, spec)
            st = metr(W)
            cost = metr(W, 0.8 + 1.0)["total"]
            nb = [metr(weights_for(m, s))["total"] for s in _nudges(spec)] or [st["total"]]
            ok4 = st["train"] > 0 and st["test"] > 0 and st["ex_best"] > 0 and st["last_year"] > 0
            checks = [ok4, st["maxdd"] > -0.5, cost > 0, min(nb) > 0]
            mark = lambda ok, txt: Text(txt, GREEN if ok else RED)
            t.add_row(Text(n.upper(), f"bold {BOT_COLORS.get(n, WHITE)}"), colored(st["per_year"], f"{st['per_year']:+.0%}"),
                      mark(checks[0], "pass" if ok4 else "fail"), mark(checks[1], f"{st['maxdd']:.0%}"),
                      mark(checks[2], f"{cost:+.0%}"), mark(checks[3], f"{min(nb):+.0%}"),
                      Text(f"{sum(checks)}/4", GREEN if sum(checks) == 4 else AMBER if sum(checks) == 3 else RED),
                      colored(st["no_best2"], f"{st['no_best2']:+.0%}"))
    console.print(hud_panel(t, "TRUST TEST: 1) the 4 checks, 2) biggest drop better than -50%, 3) still profitable at "
                               "+1% cost per trade, 4) still profitable when every setting is nudged", True))


# ---------------------------------------------------------------- coin-dropout robustness test
def cmd_robust(a) -> None:
    """Run each bot many times, each time with a random share of coins missing (never BTC/ETH).
    A strategy whose result depends on one or two lucky coins being in the list falls apart here."""
    import json

    import numpy as np

    from kbot.kraken import KrakenREST
    from kbot.lab import CACHE, market_from, simulate, weights_for
    rest = KrakenREST()
    with console.status("[bold cyan]Getting coins + daily history...[/]"):
        mk = rest.markets(settings(a))
        sp = {x["symbol"]: x["spread_bps"] for x in mk if not x["stable"] and x["spread_bps"] <= 60}
        for sym in sp:
            try:
                rest.candles(sym, 1440, max_age_s=CACHE_S * 48)
            except Exception:
                pass
    series = {}
    for f in CACHE.glob("1440_*.json"):
        sym = f.stem.split("_", 1)[1].replace("-", "/")
        rows = json.loads(f.read_text())[:-1]
        if len(rows) >= 400 and sym in sp:
            series[sym] = rows
    coins = sorted(series)
    rng = np.random.default_rng(7)
    pool = [c for c in coins if c not in ("BTC/USD", "ETH/USD")]
    k = max(1, int(len(coins) * a.drop))
    drops = [set(rng.choice(pool, size=k, replace=False)) for _ in range(a.runs)]
    names = a.bots or [n for n in ARENA_DEFAULT if for_bot(n).strategy in ("lab", "sma")]
    specs = {n: (dict(kind="sma", univ="BTC+ETH", n=50) if for_bot(n).strategy == "sma" else for_bot(n).lab) for n in names}
    res = {n: [] for n in names}
    with console.status("") as status:
        for i, drop in enumerate(drops, 1):
            status.update(f"[bold cyan]Run {i}/{len(drops)}: {len(coins) - k} of {len(coins)} coins...[/]")
            m = market_from({c: v for c, v in series.items() if c not in drop}, sp)
            i12 = np.searchsorted(m.dates, m.dates[-1] - 365 * 86400)
            for n, spec in specs.items():
                d, *_ = simulate(m, weights_for(m, spec), None)
                eq = np.cumprod(1 + d[1:])
                res[n].append((np.prod(1 + d[i12 + 1:]) - 1, eq[-1] - 1, (eq / np.maximum.accumulate(eq) - 1).min()))
    t = table("Bot", "12 mo typical", "12 mo bad case", "Full typical", "Worst drop", "Profitable runs (12 mo)")
    rows = []
    for n, r in res.items():
        r12 = np.array([x[0] for x in r]); rf = np.array([x[1] for x in r]); dd = np.array([x[2] for x in r])
        rows.append((float(np.median(r12)), n, float(np.percentile(r12, 10)), float(np.median(rf)),
                     float(np.median(dd)), int((r12 > 0).sum())))
    for med, n, p10, mf, dd, pos in sorted(rows, reverse=True):
        t.add_row(Text(n.upper(), f"bold {WHITE}"), colored(med, f"{med:+.0%}"), colored(p10, f"{p10:+.0%}"),
                  colored(mf, f"{mf:+.0%}"), Text(f"{dd:.0%}", RED),
                  Text(f"{pos}/{len(drops)}", GREEN if pos >= 0.75 * len(drops) else AMBER if pos >= 0.5 * len(drops) else RED))
    console.print(hud_panel(t, f"COIN-DROPOUT TEST: {a.runs} runs, each missing a random {a.drop:.0%} of {len(coins)} coins", True))
    console.print(Text("Typical = the median run; bad case = the 10th-percentile run. A strategy whose backtest "
                       "relied on one or two lucky coins being listed collapses here.", DIM))


# ---------------------------------------------------------------- 13-year check
def cmd_history(a) -> None:
    import numpy as np

    from kbot.kraken import KrakenREST
    from kbot.lab import load_market, simulate, slots, universe, weights_for, yearly
    rest = KrakenREST()
    with console.status("[bold cyan]Getting coins + spreads from Kraken...[/]"):
        mk = [x for x in rest.markets(settings(a)) if x["tradable"]]
    with console.status("") as status:
        for k, x in enumerate(mk, 1):
            status.update(f"[bold cyan]Weekly history {x['base']} ({k}/{len(mk)}), cached 3 days[/]")
            try:
                rest.candles(x["symbol"], 10080, max_age_s=3 * 86400)
            except Exception:
                pass
    w = load_market({x["symbol"]: x["spread_bps"] for x in mk}, min_days=20, interval=10080)

    def weekly(spec):  # translate daily settings to weekly bars (7 days = 1 week)
        spec = dict(spec)
        if spec["kind"] in ("rotation", "score_rotation"):
            spec.update(lookback=max(2, round(spec["lookback"] / 7)),
                        filt=max(2, round(spec["filt"] / 7)) if spec["filt"] else 0, reb=1)
        elif spec["kind"] == "regime":
            spec.update(mom=weekly(spec["mom"]), rsi=weekly(spec["rsi"]), filt=max(2, round(spec["filt"] / 7)))
        elif spec["kind"] == "resid":
            spec.update(lookback=max(2, round(spec["lookback"] / 7)), filt=max(2, round(spec["filt"] / 7)),
                        beta_n=max(4, round(spec.get("beta_n", 60) / 7)))
        elif spec["kind"] == "ind":   # indicators are computed on the weekly bars themselves
            spec.update(lookback=max(2, round(spec["lookback"] / 7)), filt=max(2, round(spec["filt"] / 7)))
        elif spec["kind"] == "sma":
            spec["n"] = max(2, round(spec["n"] / 7))
        elif spec["kind"] == "rsi":
            spec.update(buy_below=30, sell_above=70)
        elif spec["kind"] == "blend":
            spec["parts"] = [weekly(p) for p in spec["parts"]]
        return spec

    lineup = {"HOLD BTC": None, "btc-trend": dict(kind="sma", univ="BTC+ETH", n=50)}
    lineup.update({n: for_bot(n).lab for n in (a.bots or ARENA_DEFAULT) if for_bot(n).strategy == "lab"})
    years = list(range(2014, 2027))
    t = table("Bot", *(str(y) for y in years), "Years +", "Worst")
    for name, spec in lineup.items():
        W = slots(np.ones_like(w.C), universe(w, "BTC")) if spec is None else weights_for(w, weekly(spec))
        daily, *_ = simulate(w, W, None)
        yr = yearly(w.dates, daily)
        vals = [yr.get(y) for y in years]
        pos = sum(v > 0 for v in vals if v is not None)
        n = sum(v is not None for v in vals)
        t.add_row(Text(name.upper(), f"bold {BOT_COLORS.get(name, WHITE)}"),
                  *(colored(v, f"{v:+.0%}") if v is not None else Text("-") for v in vals),
                  Text(f"{pos}/{n}", GREEN if pos >= 0.7 * n else WHITE), colored(min(vals), f"{min(vals):+.0%}"))
    console.print(hud_panel(t, "13 YEARS, YEAR BY YEAR (weekly candles, real Kraken fee tiers)", True))
    console.print(Text("Weekly versions of each bot's rules (e.g. 50 days -> 7 weeks). Early years had only a few "
                       "coins on Kraken; coins that died are missing (survivorship bias).", DIM))


# ---------------------------------------------------------------- one bot, in detail
def cmd_backtest(a) -> None:
    from dataclasses import replace

    from kbot.backtest import backtest_coin, portfolio
    base = settings(a)
    data, _ = load_data(a, {base.interval}, set(base.only_coins))
    d = data[base.interval]
    console.print(Text(f"BOT: {base.bot.upper()} ({base.describe()})", f"bold {GREEN}"))
    r = portfolio(d, base, base.start_balance)
    t = table("Metric", "Value")
    wins = sum(x["pnl"] > 0 for x in r.trades)
    for k, v in [("History", f"{r.days:.1f} days, {len(d)} coins"), ("Trades", str(len(r.trades))),
                 ("Win rate", f"{wins / len(r.trades):.0%}" if r.trades else "-"),
                 ("Fees paid", f"${r.fees:,.2f}"), ("Final fee tier", str(r.tier)),
                 ("Biggest drop from a peak", f"{r.max_dd:.1f}%")]:
        t.add_row(k, v)
    t.add_row("Result ($1,000 start)", colored(r.ret_pct, f"${r.final:,.2f} ({r.ret_pct:+.1f}%)"))
    t.add_row("Per month", colored(r.per_month, f"{r.per_month:+.1f}%"))
    t.add_row("Just holding the same coins", colored(r.bh_pct, f"{r.bh_pct:+.1f}%"))
    console.print(hud_panel(t, f"BACKTEST: {base.bot.upper()} BOT, ONE ACCOUNT TRADING ALL COINS"))
    by = {}
    for x in r.trades:
        by.setdefault(x["reason"], []).append(x["pnl"])
    if by:
        e = table("Exit type", "Trades", "Total P&L")
        for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])):
            e.add_row(k, str(len(v)), colored(sum(v), f"${sum(v):+,.2f}"))
        console.print(hud_panel(e, "HOW TRADES ENDED"))

    if base.exit != "levels":
        return
    # taker vs maker on the same signals
    res = {}
    for mode in ("taker", "maker"):
        s = replace(base, mode=mode)
        trades, missed = [], 0
        for sym, (candles, spread) in d.items():
            tr, mi = backtest_coin(sym, candles, spread, s)
            trades += tr
            missed += mi
        res[mode] = (trades, missed)
    m = table("Metric", "TAKER (market orders)", "MAKER (cheaper fee)")
    m.add_row("Fees", f"{base.taker_fee_pct:.2f}% / {base.taker_fee_pct:.2f}%",
              f"{base.maker_fee_pct:.2f}% in / at target*")
    m.add_row("Trades (missed)", str(len(res["taker"][0])), f"{len(res['maker'][0])} ({res['maker'][1]})")
    for label, fn in (("Avg move before costs", lambda tr: statistics.mean(x.gross_pct for x in tr)),
                      ("Avg result after costs", lambda tr: statistics.mean(x.net_pct for x in tr))):
        m.add_row(label, *(colored(fn(res[k][0]), f"{fn(res[k][0]):+.3f}%") if res[k][0] else Text("-")
                           for k in ("taker", "maker")))
    console.print(hud_panel(m, "ORDER TYPE: TAKER vs MAKER (per coin, fixed fee tier)"))
    console.print(Text("* stop losses and time limits always pay the taker fee + spread", DIM))


# ---------------------------------------------------------------- live
def _live(bots_settings: list[Settings], arena: bool, minutes: float | None, style: str = "pro") -> None:
    from kbot.bots import Board, Bot, Market
    from kbot.hud import render, render_arena, render_arena_cards, render_arena_classic
    from kbot.paper import PaperAccount, db_for
    market_board = Board(name="market")
    bots = [Bot(s, PaperAccount(s.start_balance, db_for(s.bot)), None if arena else market_board)
            for s in bots_settings]
    always = {c for s in bots_settings for c in s.only_coins}
    import copy as _copy
    watch = _copy.copy(bots_settings[0])   # watch the loosest coin list any bot needs; each bot filters its own
    watch.min_volume_usd = min(s.min_volume_usd for s in bots_settings)
    watch.max_spread_bps = max(s.max_spread_bps for s in bots_settings)
    mk = Market(watch, market_board, {s.interval for s in bots_settings})
    last = dict(universe=0.0, strat=0.0, eq=0.0, tier=0.0, stats=0.0, beat=time.time(), think=0.0)
    from kbot.paper import ROOT
    import json as _json
    from kbot import paper as _paper
    bench_f = ROOT / f"arena_benchmark{_paper.TAG}.json"   # BTC price when the arena first started
    mk.label = "EVERY COIN · paper" if _paper.TAG else None
    for bot in bots:
        bot.refresh_stats()
        bot.load_trade_history()  # LIVE TRADES survives restarts
    stop_at = time.time() + minutes * 60 if minutes else None
    arena_view = {"pro": render_arena, "cards": render_arena_cards, "classic": render_arena_classic}[style]
    view = (lambda: arena_view(bots, mk)) if arena else (lambda: render(bots[0], mk))
    # screen=True draws on a separate full screen (no flicker on Windows); 4 refreshes a second keeps
    # the ticker tape moving smoothly
    from kbot import keys
    key_stop = keys.start() if arena else None   # arrow keys / PgUp / PgDn scroll LIVE TRADES
    with Live(console=console, refresh_per_second=4, get_renderable=view, screen=True) as live:
        size = console.size
        try:
            while stop_at is None or time.time() < stop_at:
                now = time.time()
                if console.size != size:      # window resized / font changed: redraw the whole screen
                    size = console.size
                    console.clear()
                    live.refresh()
                try:
                    if now - last["universe"] >= bots_settings[0].universe_refresh_s:
                        last["universe"] = now
                        mk.extra = {p["symbol"] for bot in bots for p in bot.acct.positions()} | always
                        mk.refresh_universe(always)
                    if now - last["tier"] >= 30:
                        last["tier"] = now
                        for bot in bots:
                            bot.update_tier()
                    if now - last["strat"] >= 1:
                        last["strat"] = now
                        for bot in bots:
                            bot.step(mk)
                    else:
                        for bot in bots:
                            bot.guard(mk)
                except Exception as e:
                    market_board.log("MARKET", f"error: {type(e).__name__}: {str(e)[:70]}", "red")
                    last["universe"] = min(last["universe"], now - bots_settings[0].universe_refresh_s + 30)
                if now - last["eq"] >= 600:  # save every bot's value every 10 min (charts survive restarts)
                    last["eq"] = now
                    for bot in bots:
                        bot.acct.snapshot(bot.acct.equity())
                if arena and now - last["think"] >= (300 if last["think"] else 5):  # thoughts: asap, then every 5 min
                    from kbot.bots import explain_all
                    if all(b.b.last_checked.get("__day") for b in bots if b.s.strategy == "lab"):
                        last["think"] = now
                        explain_all(bots, mk)
                if now - last["beat"] >= 900:  # heartbeat every 15 min, so a quiet screen clearly isn't frozen
                    last["beat"] = now
                    left = 86400 - int(now) % 86400
                    total = sum(bot.acct.equity() for bot in bots)
                    market_board.log("MARKET", f"♥ alive: watching {len(mk.tradable)} coins · all bots ${total:,.2f} · "
                                               f"next trade in {left // 3600}h{left // 60 % 60:02d}m", "cyan")
                if now - last["stats"] >= 60:
                    last["stats"] = now
                    for bot in bots:
                        bot.refresh_stats()
                    q = mk.feed.quote("BTC/USD")
                    if q and not bench_f.exists():
                        bench_f.write_text(_json.dumps({"btc": q["last"], "since": now}))
                    if bench_f.exists():
                        mk.benchmark = _json.loads(bench_f.read_text())
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
        finally:
            if key_stop:
                key_stop.set()
    console.print(f"[bold {CYAN}]Stopped. Every bot's account and open trades are saved. "
                  f"'uv run main.py compare' to see who's winning.[/]")


def cmd_run(a) -> None:
    _live([settings(a)], arena=False, minutes=a.minutes)


def cmd_arena(a) -> None:
    names = a.bots or (list(PROFILES) if a.all else ARENA_DEFAULT)
    ss = [settings(a, n) for n in names]
    if a.every_coin:   # just for fun: same bots + rules, but every Kraken coin is allowed
        from kbot.lab import every_coin_spec
        for s in ss:
            s.min_volume_usd, s.max_spread_bps = 0, 1e9
            if s.lab:
                s.lab = every_coin_spec(s.lab)
    _live(ss, arena=True, minutes=a.minutes, style=a.style)


# ---------------------------------------------------------------- results
def cmd_compare(a) -> None:
    from kbot.paper import PaperAccount, db_for
    t = table("#", "Bot", "Value", "P&L", "Trades", "Win", "Fees", "Tier", "Open")
    rows = []
    for n in PROFILES:
        acct = PaperAccount(Settings().start_balance, db_for(n))
        value = acct.cash + sum(p["qty"] * p["last"] for p in acct.positions())
        rows.append((value, n, acct))
    rows.sort(key=lambda r: -r[0])
    for i, (value, n, acct) in enumerate(rows, 1):
        st = acct.stats()
        pnl = value - acct.start
        t.add_row("►1" if i == 1 else str(i), Text(n.upper(), f"bold {BOT_COLORS.get(n, WHITE)}"),
                  f"${value:,.2f}", colored(pnl, f"${pnl:+,.2f} ({pnl / acct.start:+.1%})"),
                  str(st["n"]), f"{st['wins'] / st['n']:.0%}" if st["n"] else "-",
                  Text(f"${acct.fees:,.2f}", AMBER), str(fee_tier(acct.volume_30d())[0]), str(len(acct.positions())))
    console.print(hud_panel(t, "LIVE PAPER RESULTS: ALL BOTS"))


def cmd_holdings(a) -> None:
    """What every bot owns right now: coin, dollars, share of the account, price paid, latest price, P&L."""
    from kbot.paper import PaperAccount, db_for
    names = [a.bot] if a.bot != "all" else list(PROFILES)
    shown = 0
    for n in names:
        f = db_for(n)
        if not f.exists():
            continue
        acct = PaperAccount(Settings().start_balance, f)
        pos = sorted(acct.positions(), key=lambda p: -p["qty"] * p["last"])
        eq = acct.equity()
        t = table("Coin", "Value", "% of account", "Paid", "Latest", "P&L")
        for p in pos:
            val = p["qty"] * p["last"]
            pnl = val - p["cost"]
            t.add_row(Text(p["symbol"].split("/")[0], f"bold {WHITE}"), f"${val:,.2f}", f"{val / eq:.0%}",
                      f"{p['entry']:.6g}", f"{p['last']:.6g}", colored(pnl, f"${pnl:+,.2f} ({pnl / p['cost']:+.1%})"))
        t.add_row(Text("cash", DIM), f"${acct.cash:,.2f}", f"{acct.cash / eq:.0%}", "", "", "")
        console.print(hud_panel(t, f"{n.upper()} · ${eq:,.2f} · {len(pos)} coins"))
        shown += 1
    if not shown:
        console.print(Text("No bot accounts yet: start the arena first.", AMBER))
    console.print(Text("Latest = the last price the arena saw (it updates while the arena runs).", DIM))


def cmd_trades(a) -> None:
    """Every buy and sell of every bot (or one bot), oldest first. Use --csv to save a spreadsheet."""
    import csv
    from datetime import datetime

    from kbot.paper import ROOT, PaperAccount, db_for
    names = [a.bot] if a.bot != "all" else list(PROFILES)
    rows = []
    for n in names:
        f = db_for(n)
        if not f.exists():
            continue
        acct = PaperAccount(Settings().start_balance, f)
        for p in acct.positions():
            rows.append((p["opened"], n, "BUY", p["symbol"], p["cost"], p["entry"], None, "still holding"))
        for t in acct.trades(100_000):
            rows.append((t["opened"], n, "BUY", t["symbol"], t["cost"], t["entry"], None, ""))
            rows.append((t["closed"], n, "SELL", t["symbol"], t["proceeds"], t["exit"], t["pnl"], t["reason"]))
    rows.sort()
    if a.csv:
        out = ROOT / "trades.csv"
        with open(out, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time", "bot", "side", "coin", "usd", "price", "pnl_usd", "note"])
            for ts, n, side, sym, usd, px, pnl, note in rows:
                w.writerow([datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"), n, side, sym, round(usd, 2),
                            px, "" if pnl is None else round(pnl, 2), note])
        console.print(f"[bold {GREEN}]Saved {len(rows)} rows to {out} (open it with Excel)[/]")
        return
    t = table("Time", "Bot", "Side", "Coin", "USD", "Price", "P&L", "Note")
    for ts, n, side, sym, usd, px, pnl, note in rows:
        t.add_row(datetime.fromtimestamp(ts).strftime("%b %d %H:%M"), Text(n.upper(), f"bold {BOT_COLORS.get(n, WHITE)}"),
                  Text(side, GREEN if side == "BUY" else CYAN), sym.split("/")[0], f"${usd:,.2f}", f"{px:.6g}",
                  colored(pnl, f"${pnl:+,.2f}") if pnl is not None else Text(""), Text(note, DIM))
    console.print(hud_panel(t, f"ALL TRADES ({len(rows)} rows) · scroll up in this window to see older ones"))


def cmd_report(a) -> None:
    from kbot.paper import PaperAccount, db_for
    acct = PaperAccount(Settings().start_balance, db_for(a.bot))
    st = acct.stats()
    t = table("Metric", "Value")
    value = acct.cash + sum(p["qty"] * p["last"] for p in acct.positions())
    for k, v in [("Starting balance", f"${acct.start:,.2f}"), ("Value now", f"${value:,.2f}"),
                 ("Closed trades", str(st["n"])), ("Win rate", f"{st['wins'] / st['n']:.0%}" if st["n"] else "-"),
                 ("Realized P&L", f"${st['pnl']:+,.2f}"), ("Fees paid to Kraken", f"${acct.fees:,.2f}"),
                 ("Best / worst", f"{st['best']:+.2f}% / {st['worst']:+.2f}%" if st["n"] else "-"),
                 ("Open trades", str(len(acct.positions()))),
                 ("30-day volume / fee tier", f"${acct.volume_30d():,.0f} / tier {fee_tier(acct.volume_30d())[0]}")]:
        t.add_row(k, v)
    console.print(hud_panel(t, f"PAPER TRADING REPORT: {a.bot.upper()} BOT"))


def cmd_replay(a) -> None:
    from kbot import replay
    from kbot.kraken import KrakenREST
    rest = KrakenREST()
    with console.status("[bold cyan]Getting the coin list from Kraken...[/]"):
        mk = rest.markets(settings(a))
    replay.run(console, rest, mk, a.period, a.speed)


def cmd_reset(a) -> None:
    from kbot.paper import PaperAccount, db_for
    for n in (PROFILES if a.bot == "all" else [a.bot]):
        PaperAccount(Settings().start_balance, db_for(n)).reset()
    if a.bot == "all":  # also restart the HOLD BTC benchmark
        from kbot.paper import ROOT
        from kbot import paper as _paper
        (ROOT / f"arena_benchmark{_paper.TAG}.json").unlink(missing_ok=True)
    console.print(f"[bold {GREEN}]Wiped: {a.bot}. Next run starts fresh at $1,000.[/]")


def main() -> None:
    p = argparse.ArgumentParser(prog="kraken-bot", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    bot_names = list(PROFILES)

    def common(x, one_bot=True):
        if one_bot:
            x.add_argument("--bot", choices=bot_names, default="day", help="which bot (default: day)")
        x.add_argument("--min-volume", type=float, help="min 24h volume in USD (default 50000)")
        x.add_argument("--max-spread", type=float, help="max spread in bps (default 30)")
        x.add_argument("--fee", type=float, help="force a taker fee in %% (default: real tiers, auto)")
        x.add_argument("--maker-fee", type=float, help="force a maker fee in %%")
        x.add_argument("--tier", type=int, choices=range(1, 13), help="force a Kraken fee tier")

    x = sub.add_parser("scan", help="list tradable coins")
    common(x)
    x.set_defaults(func=cmd_scan)
    x = sub.add_parser("tournament", help="backtest every bot and rank them")
    common(x, one_bot=False)
    x.add_argument("--bots", nargs="+", choices=bot_names, help="only these bots")
    x.add_argument("--limit", type=int, help="only the N biggest coins")
    x.set_defaults(func=cmd_tournament)
    x = sub.add_parser("lab", help="test hundreds of daily strategies (train/test split)")
    common(x, one_bot=False)
    x.add_argument("--top", type=int, default=25, help="how many survivors to show")
    x.add_argument("--lab-fee", type=float, default=None, help="fixed fee per trade in %% (default: real Kraken tiers)")
    x.add_argument("--months", action="store_true", help="show month-by-month results for the top 5")
    x.set_defaults(func=cmd_lab)
    x = sub.add_parser("trust", help="4-part trust test of the lab bots")
    common(x, one_bot=False)
    x.add_argument("--bots", nargs="+", choices=bot_names, help="only these bots")
    x.set_defaults(func=cmd_trust)
    x = sub.add_parser("robust", help="coin-dropout test: each bot many times with random coins missing")
    common(x, one_bot=False)
    x.add_argument("--bots", nargs="+", choices=bot_names, help="only these bots")
    x.add_argument("--runs", type=int, default=40)
    x.add_argument("--drop", type=float, default=0.15, help="share of coins removed per run (default 0.15)")
    x.set_defaults(func=cmd_robust)
    x = sub.add_parser("history", help="13-year year-by-year check of the lab winners (weekly candles)")
    common(x, one_bot=False)
    x.add_argument("--bots", nargs="+", choices=bot_names, help="only these bots")
    x.set_defaults(func=cmd_history)
    x = sub.add_parser("backtest", help="backtest one bot in detail")
    common(x)
    x.add_argument("--limit", type=int, help="only the N biggest coins")
    x.set_defaults(func=cmd_backtest)
    x = sub.add_parser("run", help="one bot live + dashboard")
    common(x)
    x.add_argument("--mode", choices=["taker", "maker"], default="taker", help="maker = cheaper-fee limit orders")
    x.add_argument("--balance", type=float, help="starting balance for a NEW account (default 1000)")
    x.add_argument("--minutes", type=float, help="stop after N minutes")
    x.set_defaults(func=cmd_run)
    x = sub.add_parser("arena", help="ALL bots live at once with a leaderboard")
    x.add_argument("--every-coin", action="store_true", help="the separate EVERY COIN arena (all Kraken coins, own accounts)")
    common(x, one_bot=False)
    x.add_argument("--bots", nargs="+", choices=bot_names, help="only these bots")
    x.add_argument("--all", action="store_true", help="every bot (default: top 6 + lottery + 4 steady bots)")
    x.add_argument("--style", choices=["pro", "cards", "classic"], default="pro",
                   help="pro = trading-desk table (default), cards = one card per bot, classic = neon arcade")
    x.add_argument("--minutes", type=float, help="stop after N minutes")
    x.set_defaults(func=cmd_arena)
    x = sub.add_parser("compare", help="live paper results of every bot")
    x.add_argument("--every-coin", action="store_true", help="the EVERY COIN arena's accounts")
    x.set_defaults(func=cmd_compare)
    x = sub.add_parser("holdings", help="what every bot owns right now")
    x.add_argument("--every-coin", action="store_true", help="the separate EVERY COIN arena (all Kraken coins, own accounts)")
    x.add_argument("--bot", choices=bot_names + ["all"], default="all")
    x.set_defaults(func=cmd_holdings)
    x = sub.add_parser("trades", help="every buy and sell (scrollable), or --csv for Excel")
    x.add_argument("--every-coin", action="store_true", help="the separate EVERY COIN arena (all Kraken coins, own accounts)")
    x.add_argument("--bot", choices=bot_names + ["all"], default="all")
    x.add_argument("--csv", action="store_true", help="save to trades.csv")
    x.set_defaults(func=cmd_trades)
    x = sub.add_parser("report", help="one bot's live paper results")
    x.add_argument("--bot", choices=bot_names, default="day")
    x.set_defaults(func=cmd_report)
    x = sub.add_parser("replay", help="watch the bots race through a past market at high speed")
    x.add_argument("period", nargs="?", help="2017, 2018, 2020-21, 2022, 2023-24 or last-year (default: a menu)")
    x.add_argument("--speed", type=float, help="frames per second (default 2 for weekly, 6 for daily)")
    x.set_defaults(func=cmd_replay)
    x = sub.add_parser("reset", help="wipe a paper account")
    x.add_argument("--every-coin", action="store_true", help="the separate EVERY COIN arena (all Kraken coins, own accounts)")
    x.add_argument("--bot", choices=bot_names + ["all"], default="day")
    x.set_defaults(func=cmd_reset)
    a = p.parse_args()
    if getattr(a, "every_coin", False):
        from kbot import paper
        paper.TAG = "-everycoin"
    a.func(a)


if __name__ == "__main__":
    main()
