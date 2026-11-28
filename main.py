"""KRAKEN-BOT: crypto day-trading paper bot on live Kraken data (no account, no real money).

    uv run main.py scan          list every Kraken USD coin and which ones the bot will trade
    uv run main.py backtest      test the strategy on the last 2.5 days of every tradable coin
    uv run main.py run           start the 4 bots + live dashboard
    uv run main.py report        results of your paper trading so far
    uv run main.py reset         wipe the paper account
"""
import argparse
import statistics
import time

from rich import box
from rich.live import Live
from rich.table import Table
from rich.text import Text

from kbot.config import Settings
from kbot.fx import AMBER, CYAN, DIM, GREEN, RED, TEAL, WHITE, hud_panel
from kbot.hud import console


def settings(a) -> Settings:
    s = Settings()
    if getattr(a, "min_volume", None) is not None:
        s.min_volume_usd = a.min_volume
    if getattr(a, "max_spread", None) is not None:
        s.max_spread_bps = a.max_spread
    if getattr(a, "fee", None) is not None:
        s.taker_fee_pct = a.fee
    return s


def table(*cols) -> Table:
    t = Table(box=box.SIMPLE_HEAD, border_style=TEAL, header_style=f"bold {CYAN}", style="on black")
    for c in cols:
        t.add_column(c, justify="left" if c in ("Coin", "Metric", "Exit type") else "right")
    return t


def cmd_scan(a) -> None:
    from kbot.kraken import KrakenREST
    s = settings(a)
    with console.status("[bold cyan]Asking Kraken for every coin...[/]"):
        m = KrakenREST().markets(s)
    tr = [x for x in m if x["tradable"]]
    t = table("#", "Coin", "24h volume", "Spread", "24h change")
    for i, x in enumerate(tr, 1):
        t.add_row(str(i), Text(x["base"], f"bold {WHITE}"), f"${x['vol_usd']:,.0f}", f"{x['spread_bps']:.1f} bps",
                  Text(f"{x['change_pct']:+.2f}%", GREEN if x["change_pct"] >= 0 else RED))
    console.print(hud_panel(t, f"TRADABLE COINS: {len(tr)} of {len(m)} on Kraken"))
    console.print(Text(f"Rule: 24h volume >= ${s.min_volume_usd:,.0f} and spread <= {s.max_spread_bps:.0f} bps, "
                       f"no stablecoins. Change with --min-volume and --max-spread.", DIM))


def cmd_backtest(a) -> None:
    from kbot.backtest import backtest_coin
    from kbot.kraken import KrakenREST
    s = settings(a)
    rest = KrakenREST()
    with console.status("[bold cyan]Getting the coin list...[/]"):
        coins = [x for x in rest.markets(s) if x["tradable"]][: a.limit]
    trades, holds = [], []
    with console.status("") as status:
        for i, m in enumerate(coins, 1):
            status.update(f"[bold cyan]Backtesting {m['base']} ({i}/{len(coins)})... about 1 second per coin[/]")
            try:
                candles = rest.candles(m["symbol"], s.interval)
            except Exception as e:
                console.print(f"[red]skip {m['symbol']}: {e}[/]")
                continue
            trades += backtest_coin(m["symbol"], candles, m["spread_bps"], s)
            holds.append((candles[-2][4] / candles[0][1] - 1) * 100)
    days = 720 * s.interval / 1440
    if not trades:
        console.print(hud_panel(Text("No trades triggered. Try more coins or looser settings.", AMBER), "RESULT"))
        return
    n = len(trades)
    wins = sum(t.net_pct > 0 for t in trades)
    gross = statistics.mean(t.gross_pct for t in trades)
    net = statistics.mean(t.net_pct for t in trades)
    cost = gross - net
    # equity if every trade used 5% of the account, one after another
    total_net = sum(t.net_pct for t in trades) * s.position_pct
    total_gross = sum(t.gross_pct for t in trades) * s.position_pct
    t = table("Metric", "Value")
    for k, v, col in [
        ("Coins tested", f"{len(holds)}", WHITE), ("History", f"last {days:.1f} days of 5-min candles", WHITE),
        ("Trades", f"{n}", WHITE), ("Win rate (after costs)", f"{wins / n:.0%}", WHITE),
        ("Avg move per trade (before costs)", f"{gross:+.3f}%", GREEN if gross > 0 else RED),
        ("Avg cost per trade (fees + spread + slip)", f"-{cost:.3f}%", AMBER),
        ("Avg result per trade (after costs)", f"{net:+.3f}%", GREEN if net > 0 else RED),
        ("Account result, 5% per trade, BEFORE costs", f"{total_gross:+.2f}%", GREEN if total_gross > 0 else RED),
        ("Account result, 5% per trade, AFTER costs", f"{total_net:+.2f}%", GREEN if total_net > 0 else RED),
        ("Avg coin buy & hold, same period", f"{statistics.mean(holds):+.2f}%", WHITE),
    ]:
        t.add_row(k, Text(v, col))
    console.print(hud_panel(t, "BACKTEST: VOLUME BREAKOUT ON KRAKEN"))

    by = {}
    for tr in trades:
        by.setdefault(tr.reason, []).append(tr.net_pct)
    r = table("Exit type", "Trades", "Avg after costs")
    for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])):
        r.add_row(k, str(len(v)), Text(f"{statistics.mean(v):+.2f}%", GREEN if statistics.mean(v) > 0 else RED))
    console.print(hud_panel(r, "HOW TRADES ENDED"))

    if net > 0:
        verdict, col = "Positive after costs on this sample. Promising, but 2.5 days is short: paper-trade it live.", GREEN
    elif gross > 0:
        verdict, col = (f"The strategy finds real moves (+{gross:.2f}%/trade) but fees and spread eat more than that. "
                        f"No edge after costs.", AMBER)
    else:
        verdict, col = "Loses even before fees on this sample: no edge right now.", RED
    console.print(hud_panel(Text(verdict, f"bold {col}"), "VERDICT", True))


def cmd_run(a) -> None:
    from kbot.bots import Board, Market, risk, strategy, trade
    from kbot.hud import render
    from kbot.paper import PaperAccount
    s = settings(a)
    acct = PaperAccount(s.start_balance)
    b = Board()
    mk = Market(s, b)
    eq_hist: list[float] = []
    last = dict(universe=0.0, strat=0.0, eq=0.0)
    stop_at = time.time() + a.minutes * 60 if a.minutes else None
    with Live(console=console, refresh_per_second=2, get_renderable=lambda: render(acct, mk, b, s, eq_hist)):
        try:
            while stop_at is None or time.time() < stop_at:
                now = time.time()
                try:
                    if now - last["universe"] >= s.universe_refresh_s:
                        last["universe"] = now
                        mk.refresh_universe()
                    if now - last["strat"] >= 2:
                        last["strat"] = now
                        approved = risk(strategy(mk, s, b), mk, acct, s, b)
                        trade(approved, mk, acct, s, b)
                except Exception as e:
                    b.log("MARKET", f"error: {type(e).__name__}: {str(e)[:70]}", "red")
                    last["universe"] = min(last["universe"], now - s.universe_refresh_s + 30)  # retry soon
                if now - last["eq"] >= 10:
                    last["eq"] = now
                    eq_hist.append(acct.equity())
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
    console.print(f"[bold {CYAN}]Stopped. Open trades are saved and will be guarded again next run. "
                  f"'uv run main.py report' for results.[/]")


def cmd_report(a) -> None:
    from kbot.paper import PaperAccount
    acct = PaperAccount(Settings().start_balance)
    st = acct.stats()
    t = table("Metric", "Value")
    eq = acct.cash + sum(p["cost"] for p in acct.positions())
    rows = [("Starting balance", f"${acct.start:,.2f}"), ("Cash + open trades (at cost)", f"${eq:,.2f}"),
            ("Closed trades", str(st["n"])), ("Win rate", f"{st['wins'] / st['n']:.0%}" if st["n"] else "-"),
            ("Realized P&L", f"${st['pnl']:+,.2f}"), ("Fees paid to Kraken", f"${acct.fees:,.2f}"),
            ("Best / worst", f"{st['best']:+.2f}% / {st['worst']:+.2f}%" if st["n"] else "-"),
            ("Open trades", str(len(acct.positions())))]
    for k, v in rows:
        t.add_row(k, v)
    console.print(hud_panel(t, "PAPER TRADING REPORT"))
    by = {}
    for tr in acct.trades(100_000):
        by.setdefault(tr["reason"], []).append(tr["pnl"])
    if by:
        r = table("Exit type", "Trades", "Total P&L")
        for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])):
            r.add_row(k, str(len(v)), Text(f"${sum(v):+,.2f}", GREEN if sum(v) > 0 else RED))
        console.print(hud_panel(r, "HOW TRADES ENDED"))


def cmd_reset(a) -> None:
    from kbot.paper import PaperAccount
    PaperAccount(Settings().start_balance).reset()
    console.print(f"[bold {GREEN}]Paper account wiped. Next run starts with $10,000.[/]")


def main() -> None:
    p = argparse.ArgumentParser(prog="kraken-bot")
    sub = p.add_subparsers(dest="cmd", required=True)

    def coin_args(x):
        x.add_argument("--min-volume", type=float, help="min 24h volume in USD (default 50000)")
        x.add_argument("--max-spread", type=float, help="max spread in bps (default 30)")
        x.add_argument("--fee", type=float, help="your Kraken taker fee in %% (default 0.40)")

    sc = sub.add_parser("scan", help="list tradable coins")
    coin_args(sc)
    sc.set_defaults(func=cmd_scan)
    bt = sub.add_parser("backtest", help="test the strategy on recent history")
    coin_args(bt)
    bt.add_argument("--limit", type=int, default=1000, help="only the N biggest coins")
    bt.set_defaults(func=cmd_backtest)
    r = sub.add_parser("run", help="live paper trading + dashboard")
    coin_args(r)
    r.add_argument("--minutes", type=float, help="stop after N minutes")
    r.set_defaults(func=cmd_run)
    sub.add_parser("report", help="paper trading results").set_defaults(func=cmd_report)
    sub.add_parser("reset", help="wipe paper account").set_defaults(func=cmd_reset)
    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
