"""Neon terminal dashboards: one bot (`run`) or all bots competing (`arena`)."""
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from rich import box
from rich.console import Console
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .bots import Board, Bot, Market
from .fx import AMBER, CYAN, DIM, GREEN, RED, TEAL, WHITE, banner, blink, chart, gauge, hud_panel, pulse, tape

console = Console(style="white on black", highlight=False)
NEON = {"green": GREEN, "bold green": f"bold {GREEN}", "cyan": CYAN, "red": RED, "bold red": f"bold {RED}",
        "grey50": DIM, "white": WHITE}
IDLE = ("idle", "waiting", "starting", "waiting for candle", "warming up", "waiting for daily candle")
BOT_COLORS = {"day": CYAN, "hourly": "#5fafff", "dip": "#af87ff", "risky": RED, "trend": GREEN,
              "rotation": AMBER, "btc-trend": "#ffd75f", "momentum": "#ff5fd7", "momentum-2": "#ff87af",
              "momentum-20": "#d787ff", "rsi-revert": "#5fffd7", "blend": "#87ff5f", "blend-5": "#afff00",
              "super-blend": "#00ff87", "regime": "#00d7ff", "regime-max": "#5f87ff", "vs-btc": "#ffaf00",
              "volume-mom": "#ff875f", "trailing": "#d7ff5f", "crazy": "#ff0087", "lottery": "#ffff00", "lottery-fixed": "#87ffff"}


def px(v: float) -> str:
    return f"{v:,.2f}" if v >= 100 else f"{v:.4g}"


def _tape(mk: Market, bots: list[Bot], W: int) -> Text:
    pos = [p for bot in bots for p in bot.acct.positions()]
    if pos:
        items = [(p["symbol"].split("/")[0], f"${px(p['last'])}", (p["last"] / p["entry"] - 1) * 100) for p in pos]
    else:
        movers = sorted((m for m in mk.markets if m["tradable"]), key=lambda m: -abs(m["change_pct"]))[:20]
        items = [(m["base"], f"${px(m['last'])}", m["change_pct"]) for m in movers]
    return tape(items, W)


def _drain_feed_events(mk: Market) -> None:
    for ev, style in list(mk.feed.events):
        mk.b.log("MARKET", ev, style)
    mk.feed.events.clear()


def _log_text(entries, fit: int, tag: str | None = None) -> Text:
    t = Text()
    for e in list(entries)[-fit:]:
        ts, msg, style = e[:3]
        t.append(f"{ts} ", DIM)
        if tag is not None and len(e) > 3:
            t.append(f"{e[3].upper():<9}", f"bold {BOT_COLORS.get(e[3], WHITE)}")
        t.append("► ", TEAL)
        t.append(msg + "\n", NEON.get(style, style))
    return t


def _market_status(mk: Market) -> Text:
    t = Text()
    t.append_text(blink("■ LIVE ", RED) if mk.feed.connected else Text("■ RECONNECTING ", AMBER))
    t.append(f"{mk.feed.rate():,.0f} msg/s   ", WHITE)
    t.append(f"{len(mk.markets)} coins watched ► {len(mk.tradable)} tradable ► ready: ", CYAN)
    t.append("  ".join(f"{iv if iv < 1440 else '1d'}{'m' if iv < 1440 else ''} {mk.ready(iv)}" for iv in mk.intervals),
             WHITE)
    return t


# ---------------------------------------------------------------- one bot
def render(bot: Bot, mk: Market) -> Layout:
    W, H = console.size.width, console.size.height
    s, b, acct = bot.s, bot.b, bot.acct
    _drain_feed_events(mk)
    eq = acct.equity()
    pnl = eq - acct.start
    up = pnl >= 0
    st = acct.stats()
    pos = acct.positions()
    c = b.counts

    title = Text.assemble(banner("KRAKEN"), "\n", (f"BOT: {s.bot.upper()} // {s.tf().upper()}", f"bold {GREEN}"))
    stat = _market_status(mk)
    stat.append("\nEQUITY ", DIM)
    stat.append(f"${eq:,.2f}   ", f"bold {WHITE}")
    stat.append("P&L ", DIM)
    stat.append(f"{'▲' if up else '▼'} ${abs(pnl):,.2f} ({pnl / acct.start:+.2%})   ", f"bold {GREEN if up else RED}")
    stat.append("FEES ", DIM)
    stat.append(f"${acct.fees:,.2f}   ", AMBER)
    stat.append(f"TAKER {s.taker_fee_pct:.2f}% (tier {b.tier or 1})\n", f"bold {CYAN}")
    stat.append("SLOTS ", DIM)
    stat.append_text(gauge(len(pos) / s.max_positions, 10, CYAN))
    stat.append(f" {len(pos)}/{s.max_positions}   WINS ", DIM)
    stat.append(f"{st['wins']}/{st['n']}" + (f" ({st['wins'] / st['n']:.0%})" if st["n"] else ""), WHITE)
    stat.append("   FUNNEL ", DIM)
    stat.append(f"{c['checks']:,} checks ► {c['signals']} signals ► ", WHITE)
    stat.append(f"{c['vetoed']} vetoed ", RED)
    stat.append(f"► {c['buys']} buys", f"bold {GREEN}")

    fit = max(3, (H - 22) // 2 - 2)

    def bot_panel(name, role):
        busy = b.status[name] not in IDLE
        head = Text.assemble(pulse(busy), " ", (f"{name} BOT", f"bold {CYAN}"),
                             (f"  {b.status[name].upper()}", GREEN if busy else DIM))
        src = mk.b.logs["MARKET"] if name == "MARKET" else b.logs[name]
        return hud_panel(_log_text(src, fit), head, busy, role)

    tbl = Table(box=box.SIMPLE_HEAD, border_style=TEAL, header_style=f"bold {CYAN}", style="on black",
                expand=True, padding=(0, 1), show_edge=False)
    for col in ("COIN", "ENTRY", "NOW", "P&L", "STOP", "TARGET", "HELD"):
        tbl.add_column(col, justify="left" if col == "COIN" else "right")
    for p in pos:
        chg = (p["last"] / p["entry"] - 1) * 100
        tbl.add_row(Text(p["symbol"].split("/")[0], f"bold {WHITE}"), px(p["entry"]), px(p["last"]),
                    Text(f"{'▲' if chg >= 0 else '▼'}{abs(chg):.2f}%", GREEN if chg >= 0 else RED),
                    Text(px(p["stop"]) if p["stop"] else "-", CYAN if p["breakeven"] else RED),
                    Text(px(p["target"]) if p["target"] < 1e29 else "rule", GREEN),
                    f"{(time.time() - p['opened']) / 3600:.1f}h")
    if not pos:
        tbl.add_row(Text("none yet", DIM), *[""] * 6)

    tr = Text()
    for t in acct.trades(9):
        win = t["pnl"] > 0
        tr.append(f"{'▲' if win else '▼'} {t['symbol'].split('/')[0]:<7}", GREEN if win else RED)
        tr.append(f"{t['pnl_pct']:+6.2f}% ", GREEN if win else RED)
        tr.append(f"{t['reason']}\n", DIM)
    if not tr.plain:
        tr.append("no closed trades yet", DIM)

    lay = Layout()
    lay.split_column(Layout(name="top", size=7), Layout(_tape(mk, [bot], W), size=1), Layout(name="bots"),
                     Layout(name="bottom", size=13))
    lay["top"].split_row(Layout(hud_panel(title, "KRAKEN PAPER TRADER", subtitle="real data · fake money"), size=36),
                         Layout(hud_panel(stat, "ACCOUNT", up)))
    lay["bots"].split_row(Layout(name="l"), Layout(name="r"))
    lay["bots"]["l"].split_column(Layout(bot_panel("MARKET", "Kraken live feed + coin scanner")),
                                  Layout(bot_panel("STRATEGY", s.describe())))
    lay["bots"]["r"].split_column(Layout(bot_panel("RISK", "vetoes bad trades")),
                                  Layout(bot_panel("TRADER", "fills on real order book + exits")))
    lay["bottom"].split_row(
        Layout(hud_panel(chart(b.eq_hist or [eq], max(10, W * 2 // 7 - 14), 11), "EQUITY CURVE"), ratio=2),
        Layout(hud_panel(tbl, "OPEN TRADES"), ratio=3), Layout(hud_panel(tr, "CLOSED TRADES"), ratio=2))
    return lay


# ---------------------------------------------------------------- arena: all bots at once
try:
    TORONTO = ZoneInfo("America/Toronto")  # needs the "tzdata" package on Windows
except Exception:  # never let the clock crash the arena: fall back to Eastern Standard Time
    TORONTO = timezone(timedelta(hours=-5), "ET")
_RANKS: dict[str, tuple[int, float]] = {}   # bot -> (previous rank, time it changed)
_STARTED = time.time()


def _countdown() -> Text:
    """Kraken's daily candle closes at 00:00 UTC (7 or 8 pm Toronto): that's when the bots decide."""
    now = datetime.now(timezone.utc)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    left = int((nxt - now).total_seconds())
    local = nxt.astimezone(TORONTO)
    t = Text()
    t.append("NEXT DECISION ", "grey50")
    t.append(f"{left // 3600:02d}:{left // 60 % 60:02d}:{left % 60:02d}", f"bold {AMBER}")
    t.append(f"  ({local.strftime('%I:%M %p').lstrip('0')} Toronto)   ", "grey50")  # Windows-safe format
    t.append(f"{datetime.now(TORONTO):%a %b %d  %H:%M:%S}", f"bold {WHITE}")
    return t


def _regime(mk: Market) -> Text:
    """BTC versus the averages the bots use to switch between momentum and dip-buying."""
    t = Text()
    c = mk.feed.closed_candles("BTC/USD", 1440)
    q = mk.feed.quote("BTC/USD")
    if len(c) < 100 or not q:
        return Text("BTC regime: loading daily history...", "grey50")
    px_now = q["last"]
    t.append("BTC ", f"bold {WHITE}")
    t.append(f"${px_now:,.0f}  ", f"bold {CYAN}")
    for n, who in ((20, "LOTTERY"), (50, "REGIME-MAX/CRAZY/VS-BTC"), (100, "REGIME/VOLUME-MOM")):
        avg = sum(x[4] for x in c[-n:]) / n
        d = px_now / avg - 1
        up = d > 0
        t.append(f"{n}d avg ", "grey50")
        t.append(f"{'▲' if up else '▼'}{abs(d):.1%} ", f"bold {GREEN if up else RED}")
        t.append(f"{'MOMENTUM' if up else 'DIP-BUY'}  ", GREEN if up else AMBER)
    return t


def _holdings(bot: Bot) -> Text:
    pos = sorted(bot.acct.positions(), key=lambda p: -p["qty"] * p["last"])
    eq = bot.acct.equity() or 1
    if not pos:
        return Text("HOLDING: cash", "grey50")
    t = Text("HOLDING: ", "grey50")
    for p in pos[:3]:
        chg = p["last"] / p["entry"] - 1
        t.append(f"{p['symbol'].split('/')[0]} {p['qty'] * p['last'] / eq:.0%}", f"bold {WHITE}")
        t.append(f"({chg:+.1%}) ", GREEN if chg >= 0 else RED)
    if len(pos) > 3:
        t.append(f"+{len(pos) - 3}", "grey50")
    return t

import os as _os
import sys as _sys

FANCY = _sys.platform != "win32" or "WT_SESSION" in _os.environ  # old PowerShell can't draw ▁▂▃ bars
SPARK = "▁▂▃▄▅▆▇█" if FANCY else "·░▒▓█"  # shade blocks draw fine in the old PowerShell window
STYLE_TAG = {}
for _n in ("regime-max", "crazy", "vs-btc", "regime", "volume-mom", "momentum", "momentum-2", "momentum-20", "trailing",
           "adx-momentum", "supertrend", "adx-momentum-f", "resid-mom", "ath-breakout", "rocket"):
    STYLE_TAG[_n] = ("AGGRESSIVE", "#ff5f87")
for _n in ("super-blend", "blend", "blend-5", "rsi-revert", "btc-trend", "blend-f"):
    STYLE_TAG[_n] = ("STEADY", GREEN)
for _n in ("day", "hourly", "dip", "risky"):
    STYLE_TAG[_n] = ("DAY-TRADER", AMBER)
for _n in ("lottery", "lottery-fixed", "trend", "rotation"):
    STYLE_TAG[_n] = ("WILDCARD", "#ffff00")
TRADE_WORDS = ("BUY", "SELL", "PLAN", "FILLED", "MISSED", "30-day", "skip")


def _spark(vals: list[float], width: int = 12) -> Text:
    if len(vals) < 2:
        return Text("─" * width, "grey30")
    idx = [int(i * (len(vals) - 1) / max(1, width - 1)) for i in range(width)]
    pts = [vals[i] for i in idx]
    lo, hi = min(pts), max(pts)
    if hi - lo < max(abs(hi), 1) * 0.001:  # flat (less than 0.1% movement): draw a flat line
        return Text("─" * width, "grey50")
    span = hi - lo
    col = GREEN if pts[-1] >= pts[0] else RED
    return Text("".join(SPARK[int((p - lo) / span * (len(SPARK) - 1))] for p in pts), col)


def _short_holding(bot: Bot) -> Text:
    pos = sorted(bot.acct.positions(), key=lambda p: -p["qty"] * p["last"])
    if not pos:
        return Text("cash", "grey50")
    eq = bot.acct.equity() or 1
    top = pos[0]
    t = Text(f"{top['symbol'].split('/')[0]} {top['qty'] * top['last'] / eq:.0%}", f"bold {WHITE}")
    if len(pos) > 1:
        t.append(f" +{len(pos) - 1}", "grey50")
    return t


def render_arena_classic(bots: list[Bot], mk: Market) -> Layout:
    W, H = console.size.width, console.size.height
    _drain_feed_events(mk)
    rows = sorted(((bot.acct.equity(), bot) for bot in bots), key=lambda r: -r[0])
    leader = rows[0][1].s.bot if rows else None
    up_any = bool(rows) and rows[0][0] >= rows[0][1].acct.start
    now = time.time()

    # ---- header
    nxt = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    left = int((nxt - datetime.now(timezone.utc)).total_seconds())
    title = Text.assemble(banner("ARENA"), "\n", (f"{len(bots)} BOTS // REAL KRAKEN DATA\n", f"bold {GREEN}"),
                          ("NEXT TRADE ", "grey50"),
                          (f"{left // 3600:02d}:{left // 60 % 60:02d}:{left % 60:02d}",
                           f"bold {AMBER}" if left > 600 else ("bold #ff0000" if int(now * 2) % 2 else f"bold {AMBER}")))
    status = _market_status(mk)
    total_start = sum(b.acct.start for b in bots)
    total_eq = sum(eq for eq, _ in rows)
    status.append("\nALL BOTS ", "grey50")
    status.append(f"${total_eq:,.2f} ", f"bold {WHITE}")
    status.append(f"({total_eq / total_start - 1:+.2%})", GREEN if total_eq >= total_start else RED)
    if rows:
        status.append("   LEADER ", "grey50")
        status.append(f"♦ {rows[0][1].s.bot.upper()} ♦", "bold #ffd700" if int(now * 2) % 2 else "bold #b8860b")
    status.append("   Ctrl+C to stop\n", "grey50")
    status.append_text(_countdown())
    status.append("\n")
    status.append_text(_regime(mk))

    # ---- leaderboard (rank arrows: same logic as before)
    arrows = {}
    for rank, (_, bot) in enumerate(rows):
        prev = _RANKS.get(bot.s.bot)
        if prev is None or prev[0] != rank:
            moved = 0 if prev is None else prev[0] - rank
            _RANKS[bot.s.bot] = (rank, now if moved else (prev[1] if prev else 0))
            if moved and now - _STARTED > 600:
                arrows[bot.s.bot] = "▲" if moved > 0 else "▼"
                _RANKS[bot.s.bot + "_dir"] = (arrows[bot.s.bot], now)
        elif prev[1] and now - prev[1] < 3600:
            arrows[bot.s.bot] = _RANKS.get(bot.s.bot + "_dir", ("", 0))[0]
    lb = Table(box=box.SIMPLE_HEAD, border_style=TEAL, header_style=f"bold {CYAN}", style="on black",
               expand=True, padding=(0, 1), show_edge=False)
    for col in ("#", "BOT", "TYPE", "EQUITY", "P&L", "", "TREND", "7 DAYS", "MAX DROP", "HOLDING", "TRADES",
                "FEES", "TIER", "STATUS"):
        lb.add_column(col, justify="left" if col in ("BOT", "TYPE", "", "TREND", "HOLDING", "STATUS") else "right",
                      no_wrap=True, overflow="ellipsis")
    medals = ["►1", " 2", " 3"]
    for rank, (eq, bot) in enumerate(rows):
        st = bot.acct.stats()
        pnl = eq - bot.acct.start
        pct = pnl / bot.acct.start
        tag, tag_col = STYLE_TAG.get(bot.s.bot, ("", WHITE))
        arrow = arrows.get(bot.s.bot, "")
        busy = bot.b.status["TRADER"] not in IDLE
        lb.add_row(
            Text((medals[rank] if rank < 3 else f" {rank + 1}") + (arrow or " "),
                 f"bold {'#ffd700' if rank == 0 else (GREEN if arrow == '▲' else RED if arrow == '▼' else 'grey50')}"),
            Text(bot.s.bot.upper(), f"bold {BOT_COLORS.get(bot.s.bot, WHITE)}"), Text(tag, tag_col),
            Text(f"${eq:,.2f}", f"bold {WHITE}"),
            Text(f"{'▲' if pnl >= 0 else '▼'}{abs(pct):.2%}", GREEN if pnl >= 0 else RED),
            gauge(min(1, abs(pct) * 10), 8, GREEN if pnl >= 0 else RED),
            _spark(bot.b.eq_hist + [eq]),
            Text(f"{bot.b.stats.get('d7', 0):+.1%}", GREEN if bot.b.stats.get('d7', 0) >= 0 else RED),
            Text(f"{bot.b.stats.get('maxdd', 0):.1%}", RED),
            _short_holding(bot), str(st["n"]), Text(f"${bot.acct.fees:,.2f}", AMBER), str(bot.b.tier or 1),
            Text(bot.b.status["TRADER"] if bot.b.status["TRADER"] != "waiting" else bot.b.status["STRATEGY"],
                 GREEN if busy else "grey50"))
    bench = getattr(mk, "benchmark", None)
    q = mk.feed.quote("BTC/USD")
    if bench and q:
        b_pct = q["last"] / bench["btc"] - 1
        lb.add_row(Text("--", "grey50"), Text("HOLD BTC", f"bold {WHITE}"), Text("BENCHMARK", "grey50"),
                   Text(f"${1000 * (1 + b_pct):,.2f}", WHITE),
                   Text(f"{'▲' if b_pct >= 0 else '▼'}{abs(b_pct):.2%}", GREEN if b_pct >= 0 else RED),
                   gauge(min(1, abs(b_pct) * 10), 8, GREEN if b_pct >= 0 else RED), Text(""), "", "",
                   Text("BTC 100%", "grey50"), "", "", "", Text("the bar to beat", "grey50"))

    # ---- bottom: TOP 3 spotlight | LIVE TRADES (all bots) | MARKET FEED
    lb_h = len(rows) + 5
    bottom_h = max(8, H - 8 - 1 - lb_h)

    spot = Text()
    per = max(3, (bottom_h - 2) // 3)
    for rank, (eq, bot) in enumerate(rows[:3]):
        pnl = eq - bot.acct.start
        spot.append(f"{'♦' if rank == 0 else ' '}{rank + 1} {bot.s.bot.upper():<12}", f"bold {BOT_COLORS.get(bot.s.bot, WHITE)}")
        spot.append(f" ${eq:,.2f} ", WHITE)
        spot.append(f"{pnl / bot.acct.start:+.2%}\n", GREEN if pnl >= 0 else RED)
        spot.append_text(_holdings(bot))
        spot.append("\n")
        spot.append_text(chart(bot.b.eq_hist + [eq], max(10, W // 4 - 16), max(1, per - 2)))
        if rank < 2:
            spot.append("\n")

    feed = []
    for bot in bots:
        for e in list(bot.b.feed):
            if len(e) > 3 and e[1].startswith(TRADE_WORDS):
                feed.append((e[3], e[0], e[1], e[2], bot.s.bot))
    feed.sort()
    from .keys import PAGE, SCROLL
    lines = max(1, bottom_h - 2)
    PAGE["trades"] = lines
    max_off = max(0, len(feed) - lines)
    SCROLL["trades"] = min(SCROLL["trades"], max_off)
    off = SCROLL["trades"]
    trades = Text()
    for _, ts, msg, style, name in feed[max(0, len(feed) - lines - off):len(feed) - off]:
        trades.append(f"{ts} ", "grey50")
        trades.append(f"{name.upper():<12}", f"bold {BOT_COLORS.get(name, WHITE)}")
        trades.append(msg + "\n", NEON.get(style, style))
    if not trades.plain:
        trades.append("waiting for the first trades... (history loads in ~3 minutes)", "grey50")

    lay = Layout()
    lay.split_column(Layout(name="top", size=8), Layout(_tape(mk, bots, W), size=1),
                     Layout(hud_panel(lb, "LEADERBOARD", up_any, "who's winning · HOLD BTC is the bar to beat"),
                            size=lb_h),
                     Layout(name="bottom"))
    lay["top"].split_row(Layout(hud_panel(title, "BOT TOURNAMENT", subtitle="fake money · real fees"), size=36),
                         Layout(hud_panel(status, "MARKET")))
    # ---- BOT THOUGHTS: what each bot would do if the day ended right now
    think = Text()
    order = [b for _, b in rows]
    upd = max((b.b.thoughts_at for b in order), default=0)
    for bot in order:
        if not bot.b.thoughts:
            continue
        think.append(f"{bot.s.bot.upper():<12} ", f"bold {BOT_COLORS.get(bot.s.bot, WHITE)}")
        mode_line = bot.b.thoughts[0]
        mode = mode_line.split(" ")[0]
        think.append(mode_line[:len(mode)], f"bold {GREEN if mode in ('MOMENTUM', 'TRADING', 'HOLD') else AMBER}")
        think.append(mode_line[len(mode):] + "\n", "grey70")
        act = bot.b.thoughts[1]
        think.append(f"   {act}\n", WHITE if ("SELL" in act or "BUY" in act) else "grey50")
    if not think.plain:
        think.append("thinking... (first thoughts appear a minute after the history loads,\n"
                     "then every 5 minutes)", "grey50")
    think_sub = f"updated {time.strftime('%H:%M', time.localtime(upd))} · every 5 min" if upd else "every 5 min"

    market_h = 6
    lay["bottom"].split_row(Layout(hud_panel(spot, "TOP 3", True), ratio=2),
                            Layout(hud_panel(trades, "LIVE TRADES · ALL BOTS" if not off else
                                             f"TRADES · SCROLLED UP {off} LINES (End = live)", not off,
                                             subtitle=f"↑↓ PgUp PgDn Home End to scroll · {len(feed)} lines"), ratio=3),
                            Layout(name="right", ratio=3))
    lay["bottom"]["right"].split_column(
        Layout(hud_panel(think, "BOT THOUGHTS · IF THE DAY ENDED NOW", subtitle=think_sub)),
        Layout(hud_panel(_log_text(mk.b.logs["MARKET"], market_h - 2), "MARKET FEED"), size=market_h))
    return lay



# ---------------------------------------------------------------- arena v3: one clean card per bot
GOLD, MUTED = "#ffd700", "grey50"


def _money(v: float, pct: float) -> Text:
    up = v >= 0
    return Text(f"{'▲' if up else '▼'}{abs(pct):.2%}", f"bold {GREEN if up else RED}")


def _card(bot: Bot, rank: int, eq: float, leader: bool, width: int, height: int) -> Panel:
    s, b, acct = bot.s, bot.b, bot.acct
    pnl = eq - acct.start
    tag = STYLE_TAG.get(s.bot, ("", WHITE))[0]
    body = Text()
    # mode line (from BOT THOUGHTS)
    mode_line = b.thoughts[0] if b.thoughts else "thinking..."
    mode = mode_line.split(" ")[0]
    body.append(f"{tag} · ", MUTED)
    body.append(mode, f"bold {GREEN if mode in ('MOMENTUM', 'TRADING', 'HOLD') else WHITE}")
    body.append(" " + " ".join(mode_line.split()[1:])[: max(10, width - len(tag) - len(mode) - 8)] + "\n", MUTED)
    # mini chart
    chart_h = min(4, max(0, height - 8))
    if chart_h:
        body.append_text(chart(b.eq_hist + [eq], max(10, width - 14), chart_h))
        body.append("\n")
    # holdings
    pos = sorted(acct.positions(), key=lambda p: -p["qty"] * p["last"])
    body.append("holds  ", MUTED)
    if pos:
        for p in pos[:4]:
            chg = p["last"] / p["entry"] - 1
            body.append(f"{p['symbol'].split('/')[0]} {p['qty'] * p['last'] / eq:.0%}", f"bold {WHITE}")
            body.append(f"{'▲' if chg >= 0 else '▼'} ", GREEN if chg >= 0 else RED)
        if len(pos) > 4:
            body.append(f"+{len(pos) - 4}", MUTED)
    else:
        body.append("nothing (cash)", MUTED)
    body.append("\n")
    st = b.stats
    body.append(f"cash {acct.cash / eq:.0%} · fees ${acct.fees:,.2f} · 7d ", MUTED)
    d7 = st.get("d7", 0)
    body.append(f"{d7:+.1%}", GREEN if d7 >= 0 else RED)
    body.append(f" · max drop {st.get('maxdd', 0):.1%}\n", MUTED)
    # tonight's plan
    act = b.thoughts[1] if len(b.thoughts) > 1 else ""
    act = act.replace("→ if the day ended now: ", "").replace("→ ", "")
    busy = "SELL" in act or "BUY" in act
    body.append("tonight → ", f"bold {CYAN}")
    body.append((act or "waiting for the first thoughts")[: width - 16] + "\n", WHITE if busy else MUTED)
    # last trade
    last = next((e for e in reversed(b.feed) if e[1].startswith(("BUY", "SELL"))), None)
    body.append("last   ", MUTED)
    body.append(f"{last[0][:5]} {last[1][:width - 16]}" if last else "no trades yet", MUTED)
    title = Text.assemble((f"{'►' if leader else ' '}{rank} ", f"bold {GOLD if leader else MUTED}"),
                          (s.bot.upper(), f"bold {GOLD if leader else WHITE}"), (f"  ${eq:,.2f} ", WHITE),
                          _money(pnl, pnl / acct.start))
    border = (GOLD if int(time.time() * 2) % 2 else "#b8860b") if leader else TEAL
    return Panel(body, title=title, title_align="left", border_style=border, box=box.ROUNDED, style="on black",
                 padding=(0, 1))


def render_arena_cards(bots: list[Bot], mk: Market) -> Layout:
    W, H = console.size.width, console.size.height
    _drain_feed_events(mk)
    rows = sorted(((bot.acct.equity(), bot) for bot in bots), key=lambda r: -r[0])
    now = time.time()

    # ---- header: one compact panel
    total_start = sum(b.acct.start for b in bots)
    total_eq = sum(eq for eq, _ in rows)
    nxt = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    left = int((nxt - datetime.now(timezone.utc)).total_seconds())
    head = Text()
    head.append_text(blink("■ LIVE ", RED) if mk.feed.connected else Text("■ RECONNECTING ", AMBER))
    head.append(f"{len(bots)} bots · {len(mk.tradable)} coins · {mk.feed.rate():,.0f} updates/s     ", MUTED)
    head.append("ALL BOTS ", MUTED)
    head.append(f"${total_eq:,.2f} ", f"bold {WHITE}")
    head.append_text(_money(total_eq - total_start, total_eq / total_start - 1))
    bench = getattr(mk, "benchmark", None)
    q = mk.feed.quote("BTC/USD")
    if bench and q:
        b_pct = q["last"] / bench["btc"] - 1
        head.append("     HOLD BTC ", MUTED)
        head.append_text(_money(b_pct, b_pct))
    head.append("     NEXT TRADE ", MUTED)
    head.append(f"{left // 3600:02d}:{left // 60 % 60:02d}:{left % 60:02d}",
                f"bold {AMBER}" if left > 600 else ("bold #ff0000" if int(now * 2) % 2 else f"bold {AMBER}"))
    head.append(f"  ({datetime.now(TORONTO).strftime('%a %H:%M')})\n", MUTED)
    head.append_text(_regime(mk))
    title = banner("ARENA")

    # ---- grid of bot cards, in rank order
    n = len(rows)
    cols = 4 if W >= 200 else 3 if W >= 150 else 2
    grid_rows = (n + cols - 1) // cols
    bottom_h = 7
    grid_h = max(8 * grid_rows, H - 5 - 1 - bottom_h)
    card_h = max(8, grid_h // grid_rows)
    card_w = W // cols
    cards = [Layout(_card(bot, i + 1, eq, i == 0 and n > 1, card_w - 4, card_h)) for i, (eq, bot) in enumerate(rows)]
    grid = []
    for r in range(grid_rows):
        row = cards[r * cols:(r + 1) * cols]
        while len(row) < cols:
            row.append(Layout(Panel(Text(""), style="on black", border_style="black")))
        line = Layout(name=f"g{r}")
        line.split_row(*row)
        grid.append(line)

    # ---- bottom strip: latest trades (scrollable) + market
    feed = []
    for bot in bots:
        for e in list(bot.b.feed):
            if len(e) > 3 and e[1].startswith(("BUY", "SELL", "30-day", "MISSED")):
                feed.append((e[3], e[0], e[1], e[2], bot.s.bot))
    feed.sort()
    from .keys import PAGE, SCROLL
    lines = bottom_h - 2
    PAGE["trades"] = lines
    SCROLL["trades"] = min(SCROLL["trades"], max(0, len(feed) - lines))
    off = SCROLL["trades"]
    tr = Text()
    for _, ts, msg, style, name in feed[max(0, len(feed) - lines - off):len(feed) - off]:
        tr.append(f"{ts[:5]} ", MUTED)
        tr.append(f"{name.upper():<12}", f"bold {WHITE}")
        tr.append(msg + "\n", GREEN if msg.startswith("BUY") else (CYAN if msg.startswith("SELL") else MUTED))
    if not tr.plain:
        tr.append("no trades yet", MUTED)
    mkt = _log_text(mk.b.logs["MARKET"], lines)

    lay = Layout()
    lay.split_column(Layout(name="top", size=5), Layout(_tape(mk, bots, W), size=1), Layout(name="grid"),
                     Layout(name="bottom", size=bottom_h))
    lay["top"].split_row(Layout(Panel(title, border_style=TEAL, box=box.ROUNDED, style="on black", padding=(0, 1)),
                                size=24),
                         Layout(Panel(head, border_style=TEAL, box=box.ROUNDED, style="on black", padding=(0, 1))))
    lay["grid"].split_column(*grid)
    trades_title = "RECENT TRADES" if not off else f"RECENT TRADES · scrolled up {off} (End = live)"
    lay["bottom"].split_row(
        Layout(Panel(tr, title=Text(trades_title, f"bold {CYAN}"), title_align="left",
                     subtitle=Text("↑↓ PgUp PgDn to scroll · 'uv run main.py holdings' for every coin", MUTED),
                     subtitle_align="right", border_style=TEAL, box=box.ROUNDED, style="on black"), ratio=3),
        Layout(Panel(mkt, title=Text("MARKET", f"bold {CYAN}"), title_align="left", border_style=TEAL,
                     box=box.ROUNDED, style="on black"), ratio=2))
    return lay



# ---------------------------------------------------------------- arena: PRO trading desk (default)
LINE_SPARK = "▁▂▃▄▅▆▇█" if FANCY else "_.-~^"


def _pro_spark(vals: list[float], width: int = 10) -> Text:
    if len(vals) < 2:
        return Text("─" * width, "grey35")
    idx = [int(i * (len(vals) - 1) / max(1, width - 1)) for i in range(width)]
    pts = [vals[i] for i in idx]
    lo, hi = min(pts), max(pts)
    if hi - lo < max(abs(hi), 1) * 0.002:  # less than 0.2% of movement: flat
        return Text("─" * width, "grey35")
    return Text("".join(LINE_SPARK[int((p - lo) / (hi - lo) * (len(LINE_SPARK) - 1))] for p in pts),
                "green" if pts[-1] >= pts[0] else "red")


def _pct(v: float, digits: int = 2) -> Text:
    return Text(f"{v:+.{digits}%}", "green" if v > 0 else ("red" if v < 0 else "grey50"))


def _when(epoch: float) -> str:
    """'7:00 PM' for today, 'Sun 7:00 PM' for earlier days (Toronto time)."""
    try:
        d = datetime.fromtimestamp(epoch, TORONTO)
    except (TypeError, ValueError, OSError):
        return ""
    hm = d.strftime("%I:%M %p").lstrip("0")
    return hm if d.date() == datetime.now(TORONTO).date() else f"{d.strftime('%a')} {hm}"


def _last_trade(b) -> Text:
    """LAST TRADE column: 'Sun 7:00 PM  sold ENA' (one line per bot, from its trade feed)."""
    ev = [e for e in b.feed if len(e) > 3 and e[1].startswith(("BUY", "SELL"))]
    if not ev:
        return Text("no trades yet", "grey50")
    t0, side = ev[-1][3], ev[-1][1].split(" ")[0]
    same = [e for e in ev if e[1].startswith(side) and abs(e[3] - t0) < 120]   # the whole 7 pm batch
    coins = [e[1].split(" ")[1].split("/")[0].rstrip(":") for e in same]
    what = ("bought " if side == "BUY" else "sold ") + (coins[0] if len(coins) == 1 else f"{len(coins)} coins")
    return Text.assemble((f"{_when(t0)}  ", "grey50"), (what, "green" if side == "BUY" else "cyan"))


def render_arena(bots: list[Bot], mk: Market) -> Layout:
    W, H = console.size.width, console.size.height
    _drain_feed_events(mk)
    rows = sorted(((bot.acct.equity(), bot) for bot in bots), key=lambda r: -r[0])

    # ---- header: KRAKEN title | big countdown | the numbers that matter
    total_start = sum(b.acct.start for b in bots)
    total_eq = sum(eq for eq, _ in rows)
    nxt = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    left = int((nxt - datetime.now(timezone.utc)).total_seconds())
    clock = f"{left // 3600:02d}:{left // 60 % 60:02d}:{left % 60:02d}"
    soon = left <= 600
    title = Text.assemble(banner("KRAKEN"), "\n", (getattr(mk, "label", None) or "A R E N A  ·  paper trading",
                                                    "bold #ffb000" if getattr(mk, "label", None) else "grey50"))
    count = Text.assemble(banner(clock, ["#ffb000", "#ffc94d", "#ffd980"] if not soon else ["#ff5f5f"] * 3), "\n",
                          ("NEXT TRADE · 7 PM TORONTO" if not soon else "TRADING IN A FEW MINUTES", "grey50"))
    stats = Text()
    stats.append("ALL BOTS  ", "grey50")
    stats.append(f"${total_eq:,.2f}  ", "bold white")
    stats.append_text(_pct(total_eq / total_start - 1))
    bench = getattr(mk, "benchmark", None)
    q = mk.feed.quote("BTC/USD")
    if bench and q:
        stats.append("\nHOLD BTC  ", "grey50")
        stats.append_text(_pct(q["last"] / bench["btc"] - 1))
    stats.append("\n")
    c = mk.feed.closed_candles("BTC/USD", 1440)
    if q and len(c) >= 100:
        stats.append(f"BTC ${q['last']:,.0f}  ", "white")
        for n in (20, 50, 100):
            avg = sum(x[4] for x in c[-n:]) / n
            d = q["last"] / avg - 1
            stats.append(f"{n}d ", "grey50")
            stats.append(f"{d:+.0%} ", "green" if d > 0 else "red")
        # RSI(14) on daily closes, "if the day ended now" (same formula the dip-buyers use at 7 pm)
        try:
            import numpy as np
            from .lab import rsi
            closes = np.array([x[4] for x in c[-200:]] + [q["last"]], float)
            r = float(rsi(closes[:, None], 14)[-1, 0])
            stats.append("RSI ", "grey50")
            stats.append(f"{r:.0f}", "bold green" if r < 25 else "bold red" if r > 70 else "white")
            stats.append(" (buy<25 sell>70)", "grey50")
        except Exception:
            pass
        stats.append("\n")
    stats.append("● live" if mk.feed.connected else "● reconnecting", "green" if mk.feed.connected else AMBER)
    stats.append(f" · {len(mk.tradable)} coins · {datetime.now(TORONTO).strftime('%a %H:%M')}", "grey50")

    # ---- the desk: one row per bot
    t = Table(box=box.SIMPLE_HEAD, header_style="bold grey70", border_style="grey30", style="on black",
              expand=True, padding=(0, 1), show_edge=False)
    for col, just in (("#", "right"), ("BOT", "left"), ("TYPE", "left"), ("VALUE", "right"), ("P&L", "right"),
                      ("7D", "right"), ("MAX DD", "right"), ("TREND", "left"), ("MODE", "left"), ("HOLDS", "left"),
                      ("CASH", "right"), ("TONIGHT", "left"), ("FEES", "right"), ("LAST TRADE", "left")):
        widths = {"TONIGHT": 40, "HOLDS": 22, "LAST TRADE": 28}
        t.add_column(col, justify=just, no_wrap=True, overflow="ellipsis", max_width=widths.get(col),
                     ratio=1 if col == "TONIGHT" else None)
    for i, (eq, bot) in enumerate(rows):
        b, acct = bot.b, bot.acct
        pos = sorted(acct.positions(), key=lambda p: -p["qty"] * p["last"])
        holds = " ".join(p["symbol"].split("/")[0] for p in pos[:3]) + (f" +{len(pos) - 3}" if len(pos) > 3 else "")
        mode = (b.thoughts[0].split(" ")[0] if b.thoughts else "thinking").lower()
        act = (b.thoughts[1] if len(b.thoughts) > 1 else "").replace("→ if the day ended now: ", "").replace("→ ", "")
        act = act.split(" (best")[0]
        t.add_row(Text(str(i + 1), "bold #ffd700" if i == 0 else "grey50"),
                  Text(bot.s.bot.upper(), "bold #ffd700" if i == 0 else "bold white"),
                  Text(STYLE_TAG.get(bot.s.bot, ("", ""))[0].lower(), "grey50"),
                  Text(f"${eq:,.2f}", "white"), _pct(eq / acct.start - 1), _pct(b.stats.get("d7", 0), 1),
                  Text(f"{b.stats.get('maxdd', 0):.1%}", "grey50"), _pro_spark(b.eq_hist + [eq]),
                  Text(mode, "green" if mode in ("momentum", "trading", "hold") else "white"),
                  Text(holds or "—", "white" if pos else "grey50"), Text(f"{acct.cash / eq:.0%}", "grey50"),
                  Text(act or "planning (ready a few minutes after start)", "white" if ("SELL" in act or "BUY" in act) else "grey50"),
                  Text(f"${acct.fees:,.2f}", "grey50"),
                  _last_trade(b))
    if bench and q:
        b_pct = q["last"] / bench["btc"] - 1
        t.add_row(Text("—", "grey50"), Text("HOLD BTC", "grey70"), Text("benchmark", "grey50"),
                  Text(f"${1000 * (1 + b_pct):,.2f}", "grey70"), _pct(b_pct), "", "", "", Text("hold", "grey50"),
                  Text("BTC", "grey50"), Text("0%", "grey50"), Text("the bar to beat", "grey50"), "", "")

    # ---- recent trades + market log
    feed = []
    for bot in bots:
        for e in list(bot.b.feed):
            if len(e) > 3 and e[1].startswith(("BUY", "SELL", "30-day", "MISSED")):
                feed.append((e[3], e[0], e[1], bot.s.bot))
    feed.sort()
    # group a bot's buys (or sells) made in the same minute into ONE line
    groups = []
    for t_ep, ts, msg, name in feed:
        side = msg.split(" ")[0]
        coin = msg.split(" ")[1].split("/")[0].rstrip(":") if " " in msg else ""
        usd = None
        if side == "BUY" and " $" in msg:
            try:
                usd = float(msg.split(" $")[1].split(" ")[0].replace(",", ""))
            except ValueError:
                pass
        pnl = None
        if side == "SELL" and "P&L $" in msg:
            try:
                pnl = float(msg.split("P&L $")[1].replace(",", ""))
            except ValueError:
                pass
        g = groups[-1] if groups else None
        if g and g["name"] == name and g["side"] == side and g["ts"] == ts[:5] and side in ("BUY", "SELL"):
            g["coins"].append(coin); g["usd"].append(usd); g["pnl"].append(pnl); g["t"] = t_ep
        else:
            groups.append(dict(t=t_ep, ts=ts[:5], when=_when(t_ep), name=name, side=side, coins=[coin], usd=[usd], pnl=[pnl], msg=msg))
    table_h = len(rows) + 4
    bottom_h = max(6, H - 6 - table_h - 2 - (len(rows) + 4))
    from .keys import PAGE, SCROLL
    lines = bottom_h - 2
    PAGE["trades"] = lines
    SCROLL["trades"] = min(SCROLL["trades"], max(0, len(groups) - lines))
    off = SCROLL["trades"]
    tr = Text()
    for g in reversed(groups[max(0, len(groups) - lines - off):len(groups) - off]):  # newest first
        tr.append(f"{g['when']:>12}  ", "grey50")
        tr.append(f"{g['name'].upper():<14}", "white")
        n, coins = len(g["coins"]), g["coins"]
        shown = ", ".join(coins[:5]) + (f" +{n - 5}" if n > 5 else "")
        if g["side"] == "BUY":
            usd = [u for u in g["usd"] if u is not None]
            each = f" · ${usd[0]:,.0f} each" if usd and max(usd) - min(usd) < 1 else (f" · ${sum(usd):,.0f}" if usd else "")
            tr.append(f"bought {n} coin{'s' if n > 1 else ''}: {shown}{each}\n", "green")
        elif g["side"] == "SELL":
            pnl = [p for p in g["pnl"] if p is not None]
            tot = sum(pnl)
            tr.append(f"sold {n} coin{'s' if n > 1 else ''}: {shown}", "cyan")
            tr.append(f" · P&L ${tot:+,.2f}\n" if pnl else "\n", "green" if tot >= 0 else "red")
        else:
            tr.append(g["msg"] + "\n", "grey50")
    if not tr.plain:
        tr.append("no trades yet", "grey50")

    # ---- WHO'S WINNING: profit bar per bot around a zero line, with a ┆ marker where HOLD BTC is
    b_pct = (q["last"] / bench["btc"] - 1) if (bench and q) else None
    race_rows = sorted(((eq / bot.acct.start - 1, eq - bot.acct.start, bot.s.bot.upper()) for eq, bot in rows),
                       key=lambda r: -r[0])
    scale = max(0.01, max([abs(r[0]) for r in race_rows] + [abs(b_pct or 0)]) * 1.1)   # at least ±1%
    half = max(8, (W * 3 // 5 - 4 - 16 - 42) // 2)
    def pos(p):
        return max(-half, min(half, int(round(p / scale * half))))
    mark = pos(b_pct) if b_pct is not None else None
    race = Text()
    race.append(f"{'':<16}", "grey50")
    race.append(f"{'-' + format(scale, '.0%'):<{half}}", "grey42")
    race.append("0", "grey62")
    race.append(f"{'+' + format(scale, '.0%'):>{half}}", "grey42")
    race.append(f"   {'PROFIT':>9} {'':>8}  VS HOLD BTC\n", "grey50")
    def bar_line(p, color):
        n = pos(p)
        cells = []
        for x in range(-half, half + 1):
            if x == 0:
                cells.append(("│", "grey62"))
            elif (0 < x <= n) or (n <= x < 0):
                cells.append(("█", color))
            elif mark is not None and x == mark:
                cells.append(("┆", "#ffb000"))
            else:
                cells.append(("·" if x % 5 == 0 else " ", "grey19"))
        if mark is not None and mark != 0 and ((0 < mark <= n) or (n <= mark < 0)):
            cells[mark + half] = ("┆", "black on " + color)
        return cells
    for pct, usd, name in race_rows:
        color = "green" if pct > 0 else "red" if pct < 0 else "grey50"
        race.append(f"{name:<16}", "white")
        for ch, st in bar_line(pct, "green" if pct >= 0 else "red"):
            race.append(ch, st)
        race.append(f"   {'$' + format(usd, '+,.2f'):>9} {pct:>+7.2%}  ", color)
        if b_pct is not None:
            d = pct - b_pct
            race.append(f"{'▲ ahead' if d > 0 else '▼ behind'} by {abs(d):.2%}\n", "green" if d > 0 else "red")
        else:
            race.append("\n")
    if b_pct is not None:
        race.append(f"{'HOLD BTC':<16}", "#ffb000")
        for ch, st in bar_line(b_pct, "grey50"):
            race.append(ch, "#ffb000" if ch == "┆" else st)
        race.append(f"   {'$' + format(1000 * b_pct, '+,.2f'):>9} {b_pct:>+7.2%}  ", "grey70")
        race.append("┆ = the bar to beat\n", "#ffb000")

    # ---- right side: today's biggest movers (24h) + the last few market lines
    market = Text()
    trad = [x for x in mk.markets if x["tradable"]]
    held = {p["symbol"] for bot in bots for p in bot.acct.positions()}
    n_mv = 3
    for label, picks in (("BIGGEST GAINERS (24h)", sorted(trad, key=lambda x: -x["change_pct"])[:n_mv]),
                         ("BIGGEST LOSERS (24h)", sorted(trad, key=lambda x: x["change_pct"])[:n_mv])):
        market.append(label + "\n", "bold grey70")
        for x in picks:
            q = mk.feed.quote(x["symbol"])
            last = q["last"] if q else x["last"]
            market.append(f"  {x['base']:<9}", "bold white" if x["symbol"] in held else "white")
            market.append(f"{'$' + px(last):>12}  ", "grey70")
            market.append(f"{x['change_pct']:+6.1f}%", "green" if x["change_pct"] >= 0 else "red")
            market.append("  ◄ held by a bot\n" if x["symbol"] in held else "\n", "cyan")
        market.append("\n")
    if not trad:
        market.append("loading coin list...\n\n", "grey50")
    # what the bots own right now, all bots combined: coin, how many bots, money in it, up/down since bought
    own = {}
    for bot in bots:
        for p in bot.acct.positions():
            qq = mk.feed.quote(p["symbol"])
            price = qq["last"] if qq else (p["last"] or p["entry"])
            o = own.setdefault(p["symbol"], dict(n=0, cost=0.0, value=0.0))
            o["n"] += 1
            o["cost"] += p["cost"]
            o["value"] += p["qty"] * price
    market.append("WHAT THE BOTS OWN  ", "bold grey70")
    market.append("(all bots · since they bought, after fees)\n", "grey50")
    if own:
        market.append(f"  {'COIN':<9}{'BOTS':>5}{'INVESTED':>11}{'NOW':>11}{'P&L':>9}\n", "grey50")
        inner = H - 6 - 1 - (table_h + 1) - 2          # rows inside this panel
        room = max(3, inner - (2 * n_mv + 4) - 4 - 6)   # minus movers, header/total/more, log
        ranked = sorted(own.items(), key=lambda kv: -kv[1]["value"])
        for sym, o in ranked[:room]:
            pl = o["value"] / o["cost"] - 1 if o["cost"] else 0.0
            market.append(f"  {sym.split('/')[0]:<9}", "bold white")
            market.append(f"{o['n']:>5}{'$' + format(o['cost'], ',.0f'):>11}{'$' + format(o['value'], ',.0f'):>11}", "grey70")
            market.append(f"{pl:>+9.1%}\n", "green" if pl > 0 else "red" if pl < 0 else "grey50")
        if len(ranked) > room:
            market.append(f"  +{len(ranked) - room} more · see them all: uv run main.py holdings\n", "grey50")
        tot_c = sum(o["cost"] for o in own.values()); tot_v = sum(o["value"] for o in own.values())
        market.append(f"  {'TOTAL':<9}{'':>5}{'$' + format(tot_c, ',.0f'):>11}{'$' + format(tot_v, ',.0f'):>11}", "white")
        tp = tot_v / tot_c - 1 if tot_c else 0.0
        market.append(f"{tp:>+9.1%}\n", "green" if tp > 0 else "red" if tp < 0 else "grey50")
    else:
        market.append("  nothing yet: every bot is in cash\n", "grey50")
    market.append("\nLOG\n", "bold grey70")
    for ts, msg, style in list(mk.b.logs["MARKET"])[-3:]:
        market.append(f"  {ts[:5]}  ", "grey50")
        market.append(msg + "\n", "grey50")

    def frame(body, title):
        return Panel(body, title=Text(title, "bold grey70"), title_align="left", border_style="grey30",
                     box=box.SQUARE, style="on black", padding=(0, 1))

    lay = Layout()
    lay.split_column(Layout(name="head", size=6),
                     Layout(_tape(mk, bots, W), size=1),   # scrolling prices of the coins the bots hold
                     Layout(Panel(t, border_style="grey30", box=box.SQUARE, style="on black", padding=(0, 0)),
                            size=table_h + 1),
                     Layout(name="bottom"))
    lay["head"].split_row(
        Layout(Panel(title, border_style="grey30", box=box.SQUARE, style="on black", padding=(0, 1)), size=30),
        Layout(Panel(count, border_style="#ffb000" if soon else "grey30", box=box.SQUARE, style="on black",
                     padding=(0, 1)), size=38),
        Layout(Panel(stats, border_style="grey30", box=box.SQUARE, style="on black", padding=(0, 1))))
    lay["bottom"].split_row(Layout(name="left", ratio=3), Layout(name="right", ratio=2))
    lay["bottom"]["left"].split_column(
        Layout(frame(race, "WHO'S WINNING  (profit since the start · green = up, red = down · ┆ = just holding BTC)"),
               size=len(race_rows) + 2 + (2 if b_pct is not None else 1)),
        Layout(frame(tr, ("RECENT TRADES  (newest at the top)" if len(groups) <= lines else
                          "RECENT TRADES  (newest at the top · PgDn = see older trades)") if not off
                     else "RECENT TRADES  (looking at older trades · press End to go back)")))
    lay["bottom"]["right"].update(frame(market, "MARKET + HOLDINGS"))
    return lay
