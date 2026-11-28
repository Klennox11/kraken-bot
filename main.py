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

from kbot.config import PROFILES, Settings, for_bot
from kbot.fx import AMBER, CYAN, DIM, GREEN, RED, TEAL, WHITE, hud_panel
from kbot.hud import console


def settings(a) -> Settings:
    s = for_bot(getattr(a, "bot", None) or "day")
    if getattr(a, "min_volume", None) is not None:
        s.min_volume_usd = a.min_volume
    if getattr(a, "max_spread", None) is not None:
        s.max_spread_bps = a.max_spread
    if getattr(a, "fee", None) is not None:
        s.taker_fee_pct, s.auto_tier = a.fee, False
    if getattr(a, "maker_fee", None) is not None:
        s.maker_fee_pct, s.auto_tier = a.maker_fee, False
    if getattr(a, "mode", None):
        s.mode = a.mode
    if getattr(a, "tier", None):
        from kbot.config import FEE_TIERS
        _, s.maker_fee_pct, s.taker_fee_pct = FEE_TIERS[a.tier - 1]
        s.auto_tier = False
    if getattr(a, "balance", None):
        s.start_balance = a.balance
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


def summarize(trades) -> dict:
    n = len(trades)
    if not n:
        return dict(n=0)
    gross = statistics.mean(t.gross_pct for t in trades)
    net = statistics.mean(t.net_pct for t in trades)
    by = {}
    for t in trades:
        by.setdefault(t.reason, []).append(t.net_pct)
    return dict(n=n, wins=sum(t.net_pct > 0 for t in trades) / n, gross=gross, net=net, cost=gross - net,
                acct=sum(t.net_pct for t in trades), by=by)


def cmd_backtest(a) -> None:
    from dataclasses import replace

    from kbot.backtest import backtest_coin
    from kbot.kraken import KrakenREST
    base = settings(a)
    rest = KrakenREST()
    with console.status("[bold cyan]Getting the coin list...[/]"):
        coins = [x for x in rest.markets(base) if x["tradable"]][: a.limit]
    modes = {"taker": replace(base, mode="taker"), "maker": replace(base, mode="maker")}
    res = {m: ([], 0) for m in modes}
    holds = []
    with console.status("") as status:
        for i, m in enumerate(coins, 1):
            status.update(f"[bold cyan]Backtesting {m['base']} ({i}/{len(coins)})... about 1 second per coin[/]")
            try:
                candles = rest.candles(m["symbol"], base.interval)
            except Exception as e:
                console.print(f"[red]skip {m['symbol']}: {e}[/]")
                continue
            holds.append((candles[-2][4] / candles[0][1] - 1) * 100)
            for mode, s in modes.items():
                tr, missed = backtest_coin(m["symbol"], candles, m["spread_bps"], s)
                res[mode] = (res[mode][0] + tr, res[mode][1] + missed)

    S = {m: summarize(res[m][0]) for m in modes}
    days = 720 * base.interval / 1440
    console.print(Text(f"BOT: {base.bot.upper()} ({base.describe()})", f"bold {GREEN}"))
    pos = base.position_pct

    def cell(m, key, fmt, color=True):
        d = S[m]
        if not d["n"]:
            return Text("-", DIM)
        v = d[key]
        txt = fmt(v)
        return Text(txt, (GREEN if v > 0 else RED) if color else WHITE)

    t = table("Metric", "TAKER (market orders)", "MAKER (cheaper fee)")
    t.add_row("Fees", f"{base.taker_fee_pct:.2f}% in / {base.taker_fee_pct:.2f}% out",
              f"{base.maker_fee_pct:.2f}% in / {base.maker_fee_pct:.2f}% at target*")
    t.add_row("Trades", *(Text(str(S[m]["n"]), WHITE) for m in modes))
    t.add_row("Missed (price never came back)", Text("0", WHITE), Text(str(res["maker"][1]), AMBER))
    t.add_row("Win rate (after costs)", *(cell(m, "wins", lambda v: f"{v:.0%}", False) for m in modes))
    t.add_row("Avg move per trade (before costs)", *(cell(m, "gross", lambda v: f"{v:+.3f}%") for m in modes))
    t.add_row("Avg cost per trade", *(Text(f"-{S[m]['cost']:.3f}%" if S[m]["n"] else "-", AMBER) for m in modes))
    t.add_row("Avg result per trade (after costs)", *(cell(m, "net", lambda v: f"{v:+.3f}%") for m in modes))
    t.add_row(f"Account result ({pos:.0%} per trade)", *(cell(m, "acct", lambda v: f"{v * pos:+.2f}%") for m in modes))
    t.add_row("Avg coin buy & hold", *(Text(f"{statistics.mean(holds):+.2f}%", WHITE) for _ in modes))
    console.print(hud_panel(t, f"BACKTEST: {len(holds)} COINS, LAST {days:.1f} DAYS OF {base.interval}-MIN CANDLES"))
    console.print(Text("* stop losses and time-limit exits always pay the taker fee + spread, in both modes", DIM))

    for m in modes:
        if not S[m]["n"]:
            continue
        r = table("Exit type", "Trades", "Avg after costs")
        for k, v in sorted(S[m]["by"].items(), key=lambda kv: -len(kv[1])):
            avg = statistics.mean(v)
            r.add_row(k, str(len(v)), Text(f"{avg:+.2f}%", GREEN if avg > 0 else RED))
        console.print(hud_panel(r, f"HOW {m.upper()} TRADES ENDED"))

    best = max((m for m in modes if S[m]["n"]), key=lambda m: S[m]["net"], default=None)
    if best is None:
        verdict, col = "No trades triggered.", AMBER
    elif S[best]["net"] > 0:
        verdict, col = (f"{best.upper()} mode is positive after costs ({S[best]['net']:+.2f}%/trade) on this sample. "
                        f"Promising, but 2.5 days is short: paper-trade it live with --mode {best}."), GREEN
    elif S["maker"]["n"] and S["maker"]["net"] > S["taker"].get("net", -99):
        verdict, col = (f"Cheaper fees help ({S['taker'].get('net', 0):+.2f}% -> {S['maker']['net']:+.2f}% per trade) "
                        f"but it's still negative: no edge after costs yet."), AMBER
    else:
        verdict, col = "Neither mode makes money after costs on this sample: no edge right now.", RED
    console.print(hud_panel(Text(verdict, f"bold {col}"), "VERDICT", True))


def cmd_run(a) -> None:
    from kbot.bots import Board, Market, guard, risk, strategy, trade
    from kbot.hud import render
    from kbot.paper import PaperAccount, db_for
    s = settings(a)
    acct = PaperAccount(s.start_balance, db_for(s.bot))
    b = Board()
    mk = Market(s, b)
    eq_hist: list[float] = []
    last = dict(universe=0.0, strat=0.0, eq=0.0, tier=0.0)

    def update_tier() -> None:
        from kbot.config import fee_tier
        if not s.auto_tier:
            return
        n, mk_fee, tk_fee = fee_tier(acct.volume_30d())
        if (mk_fee, tk_fee) != (s.maker_fee_pct, s.taker_fee_pct) and b.tier:
            b.log("TRADER", f"30-day volume reached Kraken fee TIER {n}: maker {mk_fee:.2f}% / taker {tk_fee:.2f}%",
                  "bold green")
        s.maker_fee_pct, s.taker_fee_pct, b.tier = mk_fee, tk_fee, n
    stop_at = time.time() + a.minutes * 60 if a.minutes else None
    with Live(console=console, refresh_per_second=2, get_renderable=lambda: render(acct, mk, b, s, eq_hist)):
        try:
            while stop_at is None or time.time() < stop_at:
                now = time.time()
                try:
                    if now - last["universe"] >= s.universe_refresh_s:
                        last["universe"] = now
                        mk.refresh_universe()
                    if now - last["strat"] >= 1:  # look for newly closed candles every second
                        last["strat"] = now
                        approved = risk(strategy(mk, s, b), mk, acct, s, b)
                        trade(approved, mk, acct, s, b)
                    else:
                        guard(mk, acct, s, b)  # stops / targets / waiting orders: 4x per second
                except Exception as e:
                    b.log("MARKET", f"error: {type(e).__name__}: {str(e)[:70]}", "red")
                    last["universe"] = min(last["universe"], now - s.universe_refresh_s + 30)  # retry soon
                if now - last["tier"] >= 30:
                    last["tier"] = now
                    update_tier()
                if now - last["eq"] >= 10:
                    last["eq"] = now
                    eq_hist.append(acct.equity())
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
    console.print(f"[bold {CYAN}]Stopped. Open trades are saved and will be guarded again next run. "
                  f"'uv run main.py report' for results.[/]")


def cmd_report(a) -> None:
    from kbot.config import fee_tier
    from kbot.paper import PaperAccount, db_for
    acct = PaperAccount(Settings().start_balance, db_for(a.bot))
    st = acct.stats()
    t = table("Metric", "Value")
    eq = acct.cash + sum(p["cost"] for p in acct.positions())
    rows = [("Starting balance", f"${acct.start:,.2f}"), ("Cash + open trades (at cost)", f"${eq:,.2f}"),
            ("Closed trades", str(st["n"])), ("Win rate", f"{st['wins'] / st['n']:.0%}" if st["n"] else "-"),
            ("Realized P&L", f"${st['pnl']:+,.2f}"), ("Fees paid to Kraken", f"${acct.fees:,.2f}"),
            ("Best / worst", f"{st['best']:+.2f}% / {st['worst']:+.2f}%" if st["n"] else "-"),
            ("Open trades", str(len(acct.positions()))),
            ("30-day volume / Kraken fee tier", f"${acct.volume_30d():,.0f} / tier {fee_tier(acct.volume_30d())[0]}")]
    for k, v in rows:
        t.add_row(k, v)
    console.print(hud_panel(t, f"PAPER TRADING REPORT: {a.bot.upper()} BOT"))
    by = {}
    for tr in acct.trades(100_000):
        by.setdefault(tr["reason"], []).append(tr["pnl"])
    if by:
        r = table("Exit type", "Trades", "Total P&L")
        for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])):
            r.add_row(k, str(len(v)), Text(f"${sum(v):+,.2f}", GREEN if sum(v) > 0 else RED))
        console.print(hud_panel(r, "HOW TRADES ENDED"))


def compare_bots(a) -> None:
    from kbot.config import fee_tier
    from kbot.paper import PaperAccount, db_for
    t = table("Metric", *(f"{n.upper()} BOT" for n in PROFILES))
    accts = {n: PaperAccount(Settings().start_balance, db_for(n)) for n in PROFILES}
    rows = {n: (acct, acct.stats(), acct.cash + sum(p["cost"] for p in acct.positions())) for n, acct in accts.items()}

    def col(v, good=None):
        return Text(v, WHITE if good is None else (GREEN if good else RED))
    t.add_row("Strategy", *(col(for_bot(n).describe()) for n in PROFILES))
    t.add_row("Value (open trades at cost)", *(col(f"${eq:,.2f}", eq >= ac.start) for ac, st, eq in rows.values()))
    t.add_row("Profit / loss", *(col(f"${eq - ac.start:+,.2f} ({eq / ac.start - 1:+.1%})", eq >= ac.start)
                                 for ac, st, eq in rows.values()))
    t.add_row("Closed trades", *(col(str(st["n"])) for ac, st, eq in rows.values()))
    t.add_row("Win rate", *(col(f"{st['wins'] / st['n']:.0%}" if st["n"] else "-") for ac, st, eq in rows.values()))
    t.add_row("Fees paid to Kraken", *(Text(f"${ac.fees:,.2f}", AMBER) for ac, st, eq in rows.values()))
    t.add_row("Fee tier", *(col(f"tier {fee_tier(ac.volume_30d())[0]}") for ac, st, eq in rows.values()))
    t.add_row("Open trades", *(col(str(len(ac.positions()))) for ac, st, eq in rows.values()))
    console.print(hud_panel(t, "BOT vs BOT"))


def cmd_reset(a) -> None:
    from kbot.paper import PaperAccount, db_for
    PaperAccount(Settings().start_balance, db_for(a.bot)).reset()  # next 'run' creates a new account
    console.print(f"[bold {GREEN}]{a.bot.upper()} bot's paper account wiped. Next run starts fresh.[/]")


def main() -> None:
    p = argparse.ArgumentParser(prog="kraken-bot")
    sub = p.add_subparsers(dest="cmd", required=True)

    def coin_args(x):
        x.add_argument("--bot", choices=list(PROFILES), default="day",
                       help="day = 5-min candles (default), hourly = 1-hour candles")
        x.add_argument("--min-volume", type=float, help="min 24h volume in USD (default 50000)")
        x.add_argument("--max-spread", type=float, help="max spread in bps (default 30)")
        x.add_argument("--fee", type=float, help="force a taker fee in %% (default: Kraken tier 1 = 0.80, auto tiers)")
        x.add_argument("--maker-fee", type=float, help="force a maker fee in %% (default: tier 1 = 0.40, auto tiers)")

    sc = sub.add_parser("scan", help="list tradable coins")
    coin_args(sc)
    sc.set_defaults(func=cmd_scan)
    bt = sub.add_parser("backtest", help="test the strategy on recent history")
    coin_args(bt)
    bt.add_argument("--limit", type=int, default=1000, help="only the N biggest coins")
    bt.add_argument("--tier", type=int, choices=range(1, 13), help="use a Kraken Pro fee tier (default 1)")
    bt.set_defaults(func=cmd_backtest)
    r = sub.add_parser("run", help="live paper trading + dashboard")
    coin_args(r)
    r.add_argument("--minutes", type=float, help="stop after N minutes")
    r.add_argument("--balance", type=float, help="starting fake balance for a NEW account (default 1000)")
    r.add_argument("--mode", choices=["taker", "maker"], default="taker",
                   help="taker = market orders (default); maker = cheaper-fee limit orders")
    r.set_defaults(func=cmd_run)
    for name, fn, hlp in (("report", cmd_report, "paper trading results"), ("reset", cmd_reset, "wipe paper account")):
        x = sub.add_parser(name, help=hlp)
        x.add_argument("--bot", choices=list(PROFILES), default="day")
        x.set_defaults(func=fn)
    sub.add_parser("compare", help="both bots side by side").set_defaults(func=compare_bots)
    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
