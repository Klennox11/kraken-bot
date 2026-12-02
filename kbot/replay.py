"""REPLAY MODE: watch the arena's bots race through a past market at high speed.

Same strategy code as the live bots and the backtests (kbot.lab), same real Kraken fee tiers.
Weekly candles for the big historical periods (Kraken history goes back to 2013), daily candles
for the last 12 months. $1,000 per bot at the start of the period, HOLD BTC as the bar to beat.
Nothing here touches the live paper accounts.
"""
import json
import time
from datetime import datetime, timedelta, timezone

import numpy as np
from rich import box
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .config import ARENA_DEFAULT, for_bot
from .fx import AMBER, CYAN, GREEN, RED, banner
from .lab import CACHE, load_market, market_from, simulate, sma, weekly_spec, weights_for

PRESETS = [
    ("2017", "2017 MANIA", "crypto's wildest bull run: Bitcoin +1,240%", "W", "2017-01-01", "2017-12-31"),
    ("2018", "2018 CRASH", "the bubble pops: Bitcoin -74%", "W", "2018-01-01", "2018-12-31"),
    ("2020-21", "2020-21 BULL RUN", "COVID crash to all-time highs", "W", "2020-01-01", "2021-11-15"),
    ("2022", "2022 CRASH", "Luna and FTX collapse: Bitcoin -61%", "W", "2022-01-01", "2022-12-31"),
    ("2023-24", "2023-24 COMEBACK", "recovery and the ETF rally", "W", "2023-01-01", "2024-12-31"),
    ("last-year", "LAST 12 MONTHS", "day by day, the market your live bots are trading", "D", None, None),
]


def _ts(d: str) -> int:
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def _day(t: float) -> datetime:
    return datetime.fromtimestamp(int(t), timezone.utc)


def load(preset: tuple, rest, mk: list, status) -> dict:
    """Fetch/cached candles, run every arena bot over the period, precompute every frame."""
    key, title, sub, kind, start, end = preset
    mk = [x for x in mk if x["tradable"]]
    spreads = {x["symbol"]: x["spread_bps"] for x in mk}
    interval = 10080 if kind == "W" else 1440
    for k, x in enumerate(mk, 1):
        status.update(f"[bold cyan]{'Weekly' if kind == 'W' else 'Daily'} history {x['base']} ({k}/{len(mk)}), "
                      f"cached after the first time[/]")
        try:
            rest.candles(x["symbol"], interval, max_age_s=3 * 86400 if kind == "W" else 6 * 3600)
        except Exception:
            pass
    status.update("[bold cyan]Running every bot through the period...[/]")
    if kind == "W":
        m = load_market(spreads, min_days=20, interval=10080)
        s, e = int(np.searchsorted(m.dates, _ts(start))), int(np.searchsorted(m.dates, _ts(end), "right")) - 1
    else:
        series = {}
        for f in CACHE.glob("1440_*.json"):
            sym = f.stem.split("_", 1)[1].replace("-", "/")
            rows = json.loads(f.read_text())[:-1]
            if len(rows) >= 400 and sym in spreads and spreads[sym] <= 60:
                series[sym] = rows
        m = market_from(series, spreads)
        e = len(m.dates) - 1
        s = max(1, int(np.searchsorted(m.dates, m.dates[-1] - 365 * 86400)))
    btc = m.idx("BTC/USD")
    names = [n for n in ARENA_DEFAULT if not n.endswith("-f")]   # the "-f" twins need futures data (2022+)
    bots = {}
    for n in names:
        s_ = for_bot(n)
        spec = dict(kind="sma", univ="BTC+ETH", n=s_.sma_len) if s_.strategy == "sma" else s_.lab
        if not spec:
            continue
        W = weights_for(m, weekly_spec(spec) if kind == "W" else spec)
        d, *_ = simulate(m, W, None)
        W = np.nan_to_num(W)
        W[~np.isfinite(m.C)] = 0
        tot = W.sum(axis=1, keepdims=True)
        W = np.where(tot > 1, W / np.maximum(tot, 1e-12), W)
        eq = 1000 * np.cumprod(1 + np.concatenate([[0.0], d[s + 1:e + 1]]))
        bots[n] = dict(W=W, eq=eq)
    bench = 1000 * m.C[s:e + 1, btc] / m.C[s, btc]
    avg = sma(m.C, 14 if kind == "W" else 100)[:, btc]
    return dict(key=key, title=title, sub=sub, kind=kind, m=m, s=s, e=e, bots=bots, bench=bench, btc=btc, avg=avg)


def _events(R: dict, i: int, entry: dict) -> list[tuple]:
    """Trades (and big market moves) at frame i, with P&L for sells."""
    m, t = R["m"], R["s"] + i
    out = []
    for n, b in R["bots"].items():
        now = {j for j in np.nonzero(b["W"][t] > 1e-6)[0]}
        before = set() if i == 0 else {j for j in np.nonzero(b["W"][t - 1] > 1e-6)[0]}
        for j in sorted(now - before):
            entry[(n, j)] = m.C[t, j]
        sells = []
        for j in sorted(before - now):
            p0 = entry.pop((n, j), None)
            chg = (m.C[t, j] / p0 - 1) if p0 and np.isfinite(m.C[t, j]) else None
            sells.append((m.coins[j].split("/")[0], chg))
        buys = [m.coins[j].split("/")[0] for j in sorted(now - before)]
        if buys:
            out.append(("buy", n, buys))
        if sells:
            out.append(("sell", n, sells))
    if i > 0:
        mv = m.C[t, R["btc"]] / m.C[t - 1, R["btc"]] - 1
        if abs(mv) >= (0.10 if R["kind"] == "W" else 0.05):
            out.append(("market", "BTC", mv))
    return out


def render(R: dict, i: int, feed: list, W_: int, H_: int, speed: float) -> Layout:
    m, t = R["m"], R["s"] + i
    n_frames = R["e"] - R["s"] + 1
    when = _day(m.dates[t])
    btc_px = m.C[t, R["btc"]]
    bench = R["bench"][i]
    rows = []
    for n, b in R["bots"].items():
        eq = b["eq"][: i + 1]
        dd = float((eq / np.maximum.accumulate(eq) - 1).min())
        held = [j for j in np.argsort(-b["W"][t]) if b["W"][t, j] > 1e-6]
        rows.append((eq[-1], n, dd, held, float(b["W"][t].sum())))
    rows.sort(key=lambda r: -r[0])

    # header
    title = Text.assemble(banner("REPLAY"), "\n", (R["title"], "bold #ffb000"))
    date_txt = Text.assemble(banner(str(when.year), ["#ffb000", "#ffc94d", "#ffd980"]), "\n",
                             (when.strftime("%b %d").upper() + "   ", "bold white"))
    done = (i + 1) / n_frames
    bar_w = 22
    date_txt.append("█" * int(done * bar_w), CYAN)
    date_txt.append("░" * (bar_w - int(done * bar_w)), "grey30")
    date_txt.append(f" {done:.0%}", "grey50")
    mood_up = btc_px > R["avg"][t]
    stats = Text()
    stats.append("BITCOIN  ", "grey50")
    stats.append(f"${btc_px:,.0f}  ", "bold white")
    stats.append(f"{bench / 1000 - 1:+.0%} since start\n", GREEN if bench >= 1000 else RED)
    stats.append("MARKET   ", "grey50")
    stats.append("▲ BULL (BTC above its average)\n" if mood_up else "▼ BEAR (BTC below its average)\n",
                 GREEN if mood_up else RED)
    stats.append(R["sub"] + "\n", "grey62")
    stats.append(f"{'week' if R['kind'] == 'W' else 'day'} {i + 1}/{n_frames} · {speed:g}/sec · Ctrl+C to stop", "grey50")

    # leaderboard
    tb = Table(box=box.SIMPLE_HEAD, header_style="bold grey70", style="on black", expand=True, padding=(0, 1),
               show_edge=False)
    for col, just in (("#", "right"), ("BOT", "left"), ("VALUE", "right"), ("P&L", "right"), ("WORST DROP", "right"),
                      ("HOLDS", "left"), ("CASH", "right")):
        tb.add_column(col, justify=just, no_wrap=True)
    for k, (eq, n, dd, held, inv) in enumerate(rows):
        pnl = eq / 1000 - 1
        tb.add_row(Text(str(k + 1), "bold #ffd700" if k == 0 else "grey50"),
                   Text(n.upper(), "bold #ffd700" if k == 0 else "bold white"),
                   Text(f"${eq:,.0f}", "white"), Text(f"{pnl:+.0%}", GREEN if pnl > 0 else RED if pnl < 0 else "grey50"),
                   Text(f"{dd:.0%}", "grey50"),
                   Text(" ".join(m.coins[j].split("/")[0] for j in held[:4]) + (f" +{len(held) - 4}" if len(held) > 4 else "")
                        or "cash", "white" if held else "grey50"),
                   Text(f"{max(0.0, 1 - inv):.0%}", "grey50"))
    tb.add_row(Text("—", "grey50"), Text("HOLD BTC", "#ffb000"), Text(f"${bench:,.0f}", "grey70"),
               Text(f"{bench / 1000 - 1:+.0%}", GREEN if bench >= 1000 else RED), "", Text("BTC", "grey50"), Text("0%", "grey50"))

    # race: bars around a zero line, HOLD BTC marker
    vals = [(eq / 1000 - 1, n.upper()) for eq, n, *_ in rows]
    b_pct = bench / 1000 - 1
    scale = max(0.1, max(abs(v) for v, _ in vals + [(b_pct, "")]) * 1.05)
    left_w = W_ * 3 // 5
    neg = max(0.0, -min([v for v, _ in vals] + [b_pct]))
    pos_ = max(0.0, max([v for v, _ in vals] + [b_pct]))
    total = max(1e-9, neg + pos_)
    span = max(16, left_w - 4 - 15 - 10)
    zero = int(round(span * neg / total))
    race = Text()
    def col_of(v):
        return max(0, min(span, zero + int(round(v / total * span))))
    mark = col_of(b_pct)
    for v, n in vals:
        race.append(f"{n:<15}", "white")
        c = col_of(v)
        for x in range(span + 1):
            if x == zero:
                race.append("│", "grey62")
            elif min(c, zero) <= x < max(c, zero) or (c > zero and x == c):
                race.append("█", "black on " + AMBER if x == mark else (GREEN if v > 0 else RED))
            elif x == mark:
                race.append("┆", AMBER)
            else:
                race.append(" ")
        race.append(f" {v:+.0%}\n", GREEN if v > 0 else RED if v < 0 else "grey50")
    race.append(f"{'HOLD BTC':<15}", AMBER)
    race.append(" " * mark + "┆", AMBER)
    race.append(" " * max(0, span - mark), "")
    race.append(f" {b_pct:+.0%}", AMBER)

    # feed
    lines = max(4, H_ - 6 - (len(rows) + 4) - 2)
    fd = Text()
    for d, kind, n, what in feed[:lines]:
        fd.append(f"{d}  ", "grey50")
        if kind == "market":
            fd.append(f"BITCOIN {what:+.0%} in a {'week' if R['kind'] == 'W' else 'day'}\n", f"bold {GREEN if what > 0 else RED}")
            continue
        fd.append(f"{n.upper():<13}", "white")
        if kind == "buy":
            fd.append(f"bought {', '.join(what[:4])}{' +%d' % (len(what) - 4) if len(what) > 4 else ''}\n", GREEN)
        else:
            fd.append("sold ", CYAN)
            for k, (c, chg) in enumerate(what[:3]):
                fd.append(c, CYAN)
                if chg is not None:
                    fd.append(f" {chg:+.0%}", GREEN if chg > 0 else RED)
                fd.append(", " if k < min(3, len(what)) - 1 else "", "grey50")
            fd.append(f" +{len(what) - 3} more\n" if len(what) > 3 else "\n", "grey50")
    if not fd.plain:
        fd.append("trades appear here as the bots buy and sell", "grey50")

    def frame(body, t_):
        return Panel(body, title=Text(t_, "bold grey70"), title_align="left", border_style="grey30",
                     box=box.SQUARE, style="on black", padding=(0, 1))

    lay = Layout()
    lay.split_column(Layout(name="head", size=6), Layout(Panel(tb, border_style="grey30", box=box.SQUARE,
                                                               style="on black", padding=(0, 0)), size=len(rows) + 5),
                     Layout(name="bottom"))
    lay["head"].split_row(
        Layout(Panel(title, border_style="grey30", box=box.SQUARE, style="on black", padding=(0, 1)), size=36),
        Layout(Panel(date_txt, border_style="#ffb000", box=box.SQUARE, style="on black", padding=(0, 1)), size=40),
        Layout(Panel(stats, border_style="grey30", box=box.SQUARE, style="on black", padding=(0, 1))))
    lay["bottom"].split_row(Layout(frame(race, "WHO'S WINNING  (┆ = just holding Bitcoin)"), ratio=3),
                            Layout(frame(fd, "TRADES  (newest at the top · sells show the coin's move since the buy)"), ratio=2))
    return lay


def run(console, rest, mk: list, preset_key: str | None, speed: float | None) -> None:
    from rich.prompt import Prompt
    if preset_key is None:
        console.print("\n[bold #ffb000]REPLAY MODE[/]: watch the bots race through a past market (fake money, real prices)\n")
        for k, p in enumerate(PRESETS, 1):
            console.print(f"  [bold cyan]{k}[/]  {p[1]:<18} [grey62]{p[2]}[/]")
        pick = Prompt.ask("\nPick a number", choices=[str(k) for k in range(1, len(PRESETS) + 1)], default="3")
        preset = PRESETS[int(pick) - 1]
    else:
        preset = next((p for p in PRESETS if p[0] == preset_key), None)
        if not preset:
            console.print(f"[red]Unknown period '{preset_key}'. Options: {', '.join(p[0] for p in PRESETS)}[/]")
            return
    with console.status("") as status:
        R = load(preset, rest, mk, status)
    speed = speed or (2.0 if R["kind"] == "W" else 6.0)
    n_frames = R["e"] - R["s"] + 1
    feed, entry = [], {}
    try:
        with Live(console=console, screen=True, auto_refresh=False) as live:
            for i in range(n_frames):
                d = _day(R["m"].dates[R["s"] + i]).strftime("%Y-%m-%d")
                for ev in _events(R, i, entry):
                    feed.insert(0, (d, ev[0], ev[1], ev[2]))
                del feed[200:]
                live.update(render(R, i, feed, console.size.width, console.size.height, speed), refresh=True)
                time.sleep(1 / speed)
            time.sleep(3)
    except KeyboardInterrupt:
        pass
    # final standings, printed normally so they stay on screen
    i = n_frames - 1 if "i" not in locals() else i
    res = sorted(((b["eq"][i], n) for n, b in R["bots"].items()), reverse=True)
    console.print(f"\n[bold #ffb000]{R['title']}[/] [grey62]({_day(R['m'].dates[R['s']]).date()} → "
                  f"{_day(R['m'].dates[R['s'] + i]).date()})[/]")
    for k, (eq, n) in enumerate(res, 1):
        c = "green" if eq >= 1000 else "red"
        console.print(f"  {k:>2}. {n.upper():<14} [{c}]${eq:>10,.0f}  {eq / 1000 - 1:+.0%}[/]")
    b = R["bench"][i]
    console.print(f"   —  {'HOLD BTC':<14} [#ffb000]${b:>10,.0f}  {b / 1000 - 1:+.0%}[/]\n")
