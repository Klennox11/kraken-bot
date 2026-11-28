"""Neon terminal dashboard."""
import time

from rich import box
from rich.console import Console
from rich.layout import Layout
from rich.table import Table
from rich.text import Text

from .bots import Board, Market
from .config import Settings
from .fx import AMBER, CYAN, DIM, GREEN, RED, TEAL, WHITE, banner, blink, chart, gauge, hud_panel, pulse, tape
from .paper import PaperAccount

console = Console(style="white on black", highlight=False)
NEON = {"green": GREEN, "bold green": f"bold {GREEN}", "cyan": CYAN, "red": RED, "bold red": f"bold {RED}",
        "grey50": DIM, "white": WHITE}
ROLES = {"MARKET": "Kraken live feed + coin scanner", "STRATEGY": "volume breakout, 5-min candles",
         "RISK": "vetoes bad trades", "TRADER": "fills on real order book + exits"}


def px(v: float) -> str:
    return f"{v:,.2f}" if v >= 100 else f"{v:.4g}"


def render(acct: PaperAccount, mk: Market, b: Board, s: Settings, eq_hist: list[float]) -> Layout:
    W, H = console.size.width, console.size.height
    eq = acct.equity()
    pnl = eq - acct.start
    up = pnl >= 0
    st = acct.stats()
    pos = acct.positions()
    c = b.counts
    t_up = int(time.time() - b.started)

    title = Text.assemble(banner("KRAKEN"), "\n", (f"BOT: {s.bot.upper()} // {s.interval}-MIN CANDLES", f"bold {GREEN}"))

    stat = Text()
    stat.append_text(blink("■ LIVE ", RED) if mk.feed.connected else Text("■ RECONNECTING ", AMBER))
    stat.append(f"{mk.feed.rate():,.0f} msg/s   uptime {t_up // 3600}h{t_up // 60 % 60:02d}m   ", WHITE)
    stat.append("Ctrl+C to stop\n", DIM)
    stat.append("EQUITY ", DIM)
    stat.append(f"${eq:,.2f}   ", f"bold {WHITE}")
    stat.append("P&L ", DIM)
    stat.append(f"{'▲' if up else '▼'} ${abs(pnl):,.2f} ({pnl / acct.start:+.2%})   ", f"bold {GREEN if up else RED}")
    stat.append("FEES PAID ", DIM)
    stat.append(f"${acct.fees:,.2f}   ", AMBER)
    stat.append("MODE ", DIM)
    stat.append(f"MAKER {s.maker_fee_pct:.2f}%" if s.mode == "maker" else f"TAKER {s.taker_fee_pct:.2f}%",
                f"bold {GREEN if s.mode == 'maker' else CYAN}")
    stat.append(f"  (Kraken tier {b.tier})\n" if b.tier else "\n", DIM)
    stat.append("SLOTS ", DIM)
    stat.append_text(gauge(len(pos) / s.max_positions, 10, CYAN))
    stat.append(f" {len(pos)}/{s.max_positions}   WINS ", DIM)
    stat.append(f"{st['wins']}/{st['n']}" + (f" ({st['wins'] / st['n']:.0%})" if st["n"] else ""), WHITE)
    stat.append("   COINS ", DIM)
    stat.append(f"{len(b.markets)} watched ► {len(b.tradable)} tradable ► {len(b.warmed & set(b.tradable))} ready\n", CYAN)
    stat.append("FUNNEL ", DIM)
    stat.append(f"{c['checks']:,} checks ► {c['signals']} signals ► ", WHITE)
    stat.append(f"{c['vetoed']} vetoed ", RED)
    stat.append(f"► {c['buys']} buys", f"bold {GREEN}")
    if s.mode == "maker":
        stat.append(f"   {c['missed']} missed", AMBER)

    if pos:
        items = [(p["symbol"].split("/")[0], f"${px(p['last'])}", (p["last"] / p["entry"] - 1) * 100) for p in pos]
    else:
        movers = sorted((m for m in b.markets if m["tradable"]), key=lambda m: -abs(m["change_pct"]))[:20]
        items = [(m["base"], f"${px(m['last'])}", m["change_pct"]) for m in movers]

    fit = max(3, (H - 22) // 2 - 2)
    for ev, style in list(mk.feed.events):  # merge feed events into MARKET log once
        b.log("MARKET", ev, style)
    mk.feed.events.clear()

    def bot(name):
        t = Text()
        for ts, msg, style in list(b.logs[name])[-fit:]:
            t.append(f"{ts} ", DIM)
            t.append("► ", TEAL)
            t.append(msg + "\n", NEON.get(style, style))
        busy = b.status[name] not in ("idle", "waiting", "starting", "waiting for candle")
        head = Text.assemble(pulse(busy), " ", (f"{name} BOT", f"bold {CYAN}"),
                             (f"  {b.status[name].upper()}", GREEN if busy else DIM))
        return hud_panel(t, head, busy, ROLES[name])

    tbl = Table(box=box.SIMPLE_HEAD, border_style=TEAL, header_style=f"bold {CYAN}", style="on black",
                expand=True, padding=(0, 1), show_edge=False)
    for col in ("COIN", "ENTRY", "NOW", "P&L", "STOP", "TARGET", "HELD"):
        tbl.add_column(col, justify="left" if col == "COIN" else "right")
    for p in pos:
        chg = (p["last"] / p["entry"] - 1) * 100
        tbl.add_row(Text(p["symbol"].split("/")[0], f"bold {WHITE}"), px(p["entry"]), px(p["last"]),
                    Text(f"{'▲' if chg >= 0 else '▼'}{abs(chg):.2f}%", GREEN if chg >= 0 else RED),
                    Text(px(p["stop"]), CYAN if p["breakeven"] else RED), Text(px(p["target"]), GREEN),
                    f"{(time.time() - p['opened']) / 60:.0f}m")
    for sym, o in list(b.pending.items()):
        q = mk.feed.quote(sym)
        tbl.add_row(Text(sym.split("/")[0], AMBER), Text(f"limit {px(o['limit'])}", AMBER),
                    px(q["bid"]) if q else "-", Text("waiting", AMBER), "", "",
                    f"{max(0, o['expires'] - time.time()) / 60:.0f}m left")
    if not pos and not b.pending:
        tbl.add_row(Text("none yet", DIM), *[""] * 6)

    tr = Text()
    for t in acct.trades(9):
        win = t["pnl"] > 0
        tr.append(f"{'▲' if win else '▼'} ", GREEN if win else RED)
        tr.append(f"{t['symbol'].split('/')[0]:<7}", WHITE)
        tr.append(f"{t['pnl_pct']:+6.2f}% ", GREEN if win else RED)
        tr.append(f"{t['reason']}\n", DIM)
    if not tr.plain:
        tr.append("no closed trades yet", DIM)

    bottom_h = 13
    lay = Layout()
    lay.split_column(Layout(name="top", size=7), Layout(tape(items, W), size=1), Layout(name="bots"),
                     Layout(name="bottom", size=bottom_h))
    lay["top"].split_row(Layout(hud_panel(title, "KRAKEN PAPER TRADER", subtitle="real data · fake money"), size=36),
                         Layout(hud_panel(stat, "ACCOUNT", up)))
    lay["bots"].split_row(Layout(name="l"), Layout(name="r"))
    lay["bots"]["l"].split_column(Layout(bot("MARKET")), Layout(bot("STRATEGY")))
    lay["bots"]["r"].split_column(Layout(bot("RISK")), Layout(bot("TRADER")))
    lay["bottom"].split_row(
        Layout(hud_panel(chart(eq_hist or [eq], max(10, W * 2 // 7 - 14), bottom_h - 2), "EQUITY CURVE"), ratio=2),
        Layout(hud_panel(tbl, "OPEN TRADES"), ratio=3), Layout(hud_panel(tr, "CLOSED TRADES"), ratio=2))
    return lay
