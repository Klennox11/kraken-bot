"""Neon terminal dashboards: one bot (`run`) or all bots competing (`arena`)."""
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from rich import box
from rich.console import Console
from rich.layout import Layout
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

def render_arena(bots: list[Bot], mk: Market) -> Layout:
    W, H = console.size.width, console.size.height
    _drain_feed_events(mk)
    rows = []
    for bot in bots:
        eq = bot.acct.equity()
        rows.append((eq, bot))
    rows.sort(key=lambda r: -r[0])
    leader_eq = rows[0][0] if rows else 0
    up_any = leader_eq >= (rows[0][1].acct.start if rows else 0)

    title = Text.assemble(banner("ARENA"), "\n", (f"{len(bots)} BOTS // REAL KRAKEN DATA", f"bold {GREEN}"))
    status = _market_status(mk)
    total_start = sum(b.acct.start for b in bots)
    total_eq = sum(eq for eq, _ in rows)
    status.append("\nALL BOTS ", DIM)
    status.append(f"${total_eq:,.2f} ", f"bold {WHITE}")
    status.append(f"({total_eq / total_start - 1:+.2%})", GREEN if total_eq >= total_start else RED)
    status.append("   LEADER ", DIM)
    if rows:
        status.append(rows[0][1].s.bot.upper(), f"bold {BOT_COLORS.get(rows[0][1].s.bot, WHITE)}")
    status.append("   Ctrl+C to stop\n", DIM)
    status.append_text(_countdown())
    status.append("\n")
    status.append_text(_regime(mk))

    # leaderboard
    lb = Table(box=box.SIMPLE_HEAD, border_style=TEAL, header_style=f"bold {CYAN}", style="on black",
               expand=True, padding=(0, 1), show_edge=False)
    for col in ("#", "BOT", "STRATEGY", "EQUITY", "P&L", "", "7 DAYS", "MAX DROP", "TRADES", "WIN", "FEES", "TIER",
                "OPEN", "DAYS", "STATUS"):
        lb.add_column(col, justify="left" if col in ("BOT", "STRATEGY", "", "STATUS") else "right",
                      no_wrap=True, overflow="ellipsis")
    medals = ["►1", " 2", " 3"]
    now = time.time()
    arrows = {}
    for rank, (_, bot) in enumerate(rows):
        prev = _RANKS.get(bot.s.bot)
        if prev is None or prev[0] != rank:
            moved = 0 if prev is None else prev[0] - rank
            _RANKS[bot.s.bot] = (rank, now if moved else (prev[1] if prev else 0))
            if moved and now - _STARTED > 600:  # ignore the shuffle in the first 10 minutes
                arrows[bot.s.bot] = "▲" if moved > 0 else "▼"
        elif now - prev[1] < 3600 and prev[1]:  # show the arrow for an hour after a rank change
            arrows[bot.s.bot] = _RANKS.get(bot.s.bot + "_dir", ("", 0))[0]
        if bot.s.bot in arrows and arrows[bot.s.bot]:
            _RANKS[bot.s.bot + "_dir"] = (arrows[bot.s.bot], now)
    for rank, (eq, bot) in enumerate(rows):
        st = bot.acct.stats()
        pnl = eq - bot.acct.start
        pct = pnl / bot.acct.start
        col = BOT_COLORS.get(bot.s.bot, WHITE)
        bar = gauge(min(1, abs(pct) * 10), 10, GREEN if pnl >= 0 else RED)  # full bar = 10%
        arrow = arrows.get(bot.s.bot, "")
        lb.add_row(Text((medals[rank] if rank < 3 else f" {rank + 1}") + (arrow or " "),
                        f"bold {'#ffd700' if rank == 0 else (GREEN if arrow == '▲' else RED if arrow == '▼' else DIM)}"),
                   Text(bot.s.bot.upper(), f"bold {col}"), Text(bot.s.describe(), DIM),
                   Text(f"${eq:,.2f}", f"bold {WHITE}"),
                   Text(f"{'▲' if pnl >= 0 else '▼'}{abs(pct):.2%}", GREEN if pnl >= 0 else RED), bar,
                   Text(f"{bot.b.stats.get('d7', 0):+.1%}", GREEN if bot.b.stats.get('d7', 0) >= 0 else RED),
                   Text(f"{bot.b.stats.get('maxdd', 0):.1%}", RED),
                   str(st["n"]), f"{st['wins'] / st['n']:.0%}" if st["n"] else "-",
                   Text(f"${bot.acct.fees:,.2f}", AMBER), str(bot.b.tier or 1), str(len(bot.acct.positions())),
                   f"{bot.b.stats.get('days', 0):.1f}",
                   Text(bot.b.status["TRADER"] if bot.b.status["TRADER"] != "waiting" else bot.b.status["STRATEGY"],
                        GREEN if bot.b.status["TRADER"] not in IDLE else DIM))

    bench = getattr(mk, "benchmark", None)
    q = mk.feed.quote("BTC/USD")
    if bench and q:
        b_pct = q["last"] / bench["btc"] - 1
        days = (time.time() - bench["since"]) / 86400
        lb.add_row(Text("--", DIM), Text("HOLD BTC", f"bold {WHITE}"), Text("benchmark: buy BTC on day 1, do nothing", DIM),
                   Text(f"${1000 * (1 + b_pct):,.2f}", WHITE),
                   Text(f"{'▲' if b_pct >= 0 else '▼'}{abs(b_pct):.2%}", GREEN if b_pct >= 0 else RED),
                   gauge(min(1, abs(b_pct) * 10), 10, GREEN if b_pct >= 0 else RED), "", "", "", "", "", "", "",
                   f"{days:.1f}", Text("the bar to beat", DIM))

    # each bot: equity sparkline-chart + its latest lines
    n = len(bots)
    cols = 2 if W < 170 else 3
    grid_rows = (n + cols - 1) // cols
    avail = max(8, H - 8 - 1 - (n + 5) - 8)
    cell_h = max(6, avail // grid_rows)
    cell_w = W // cols

    leader = rows[0][1].s.bot if rows else None

    def cell(bot: Bot):
        eq = bot.acct.equity()
        pnl = eq - bot.acct.start
        body = Text()
        ch_h = 3
        body.append_text(_holdings(bot))
        body.append("\n")
        body.append_text(chart(bot.b.eq_hist or [eq], max(8, cell_w - 18), ch_h))
        body.append("\n")
        body.append_text(_log_text(bot.b.feed, max(1, cell_h - ch_h - 4)))
        col = BOT_COLORS.get(bot.s.bot, WHITE)
        crown = bot.s.bot == leader and len(rows) > 1
        head = Text.assemble(pulse(bot.b.status["TRADER"] not in IDLE), " ",
                             ("♦ LEADER ♦ " if crown else "", "bold #ffd700"), (bot.s.bot.upper(), f"bold {col}"),
                             (f"  ${eq:,.2f} ", WHITE), (f"{pnl / bot.acct.start:+.2%}", GREEN if pnl >= 0 else RED))
        p = hud_panel(body, head, pnl > 0)
        if crown:  # the leader glows gold (pulses)
            p.border_style = "#ffd700" if int(time.time() * 2) % 2 else "#b8860b"
        return p

    lay = Layout()
    lay.split_column(Layout(name="top", size=8), Layout(_tape(mk, bots, W), size=1),
                     Layout(hud_panel(lb, "LEADERBOARD", up_any, "who's winning"), size=n + 5),
                     Layout(name="grid"), Layout(name="market", size=6))
    lay["top"].split_row(Layout(hud_panel(title, "BOT TOURNAMENT", subtitle="fake money · real fees"), size=36),
                         Layout(hud_panel(status, "MARKET")))
    grid_rows_l = []
    for r in range(grid_rows):
        row = Layout(name=f"r{r}")
        cells = [Layout(cell(bot)) for bot in bots[r * cols:(r + 1) * cols]]
        while len(cells) < cols:
            cells.append(Layout(Text(" ", style="on black")))
        row.split_row(*cells)
        grid_rows_l.append(row)
    lay["grid"].split_column(*grid_rows_l)
    lay["market"].update(hud_panel(_log_text(mk.b.logs["MARKET"], 4), "MARKET FEED"))
    return lay
