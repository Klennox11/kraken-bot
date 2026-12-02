"""Fake Kraken account. Orders are filled by walking the REAL live order book,
so a big order on a thin coin gets the worse prices it really would. Saved in SQLite."""
import sqlite3
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "paper_kraken.db"


TAG = ""   # "-everycoin" for the separate EVERY COIN arena (its own accounts, nothing shared)


def db_for(bot: str) -> Path:
    """Each bot has its own fake account file (a separate set for the EVERY COIN arena)."""
    return ROOT / f"paper_{bot}{TAG}.db"


def walk_book(levels: list[tuple[float, float]], usd: float | None = None, qty: float | None = None):
    """Fill against book levels [(price, qty), ...] best first.
    Give usd (to buy) or qty (to sell). Returns (qty_filled, usd_value, avg_price)."""
    got_q = got_usd = 0.0
    for px, q in levels:
        if usd is not None:
            take = min(q, (usd - got_usd) / px)
        else:
            take = min(q, qty - got_q)
        if take <= 0:
            break
        got_q += take
        got_usd += take * px
    return got_q, got_usd, (got_usd / got_q if got_q else 0.0)


class PaperAccount:
    def __init__(self, start: float, db: Path = DB):
        self.lock = threading.RLock()
        self.con = sqlite3.connect(db, check_same_thread=False)
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value REAL);
            CREATE TABLE IF NOT EXISTS positions (symbol TEXT PRIMARY KEY, qty REAL, entry REAL, cost REAL,
                opened REAL, stop REAL, target REAL, atr REAL, last REAL, breakeven INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY, symbol TEXT, entry REAL, exit REAL,
                cost REAL, proceeds REAL, fees REAL, pnl REAL, pnl_pct REAL, reason TEXT, opened REAL, closed REAL);
            CREATE TABLE IF NOT EXISTS equity (ts REAL PRIMARY KEY, value REAL);
        """)
        if self.get("cash") is None:
            self.put("cash", start)
            self.put("start", start)
            self.put("fees", 0.0)
            self.put("created", time.time())
        self.con.commit()

    def get(self, k):
        with self.lock:
            r = self.con.execute("SELECT value FROM kv WHERE key=?", (k,)).fetchone()
            return r[0] if r else None

    def put(self, k, v):
        with self.lock:
            self.con.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, v))

    def _rows(self, sql, *args) -> list[dict]:
        with self.lock:
            cur = self.con.execute(sql, args)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    @property
    def cash(self) -> float:
        return self.get("cash")

    @property
    def start(self) -> float:
        return self.get("start")

    @property
    def fees(self) -> float:
        return self.get("fees")

    def positions(self) -> list[dict]:
        return self._rows("SELECT * FROM positions ORDER BY opened")

    def trades(self, limit: int = 10) -> list[dict]:
        return self._rows("SELECT * FROM trades ORDER BY id DESC LIMIT ?", limit)

    def stats(self) -> dict:
        r = self._rows("SELECT COUNT(*) n, COALESCE(SUM(pnl>0),0) wins, COALESCE(SUM(pnl),0) pnl, "
                       "MAX(pnl_pct) best, MIN(pnl_pct) worst FROM trades")[0]
        return r

    def volume_30d(self) -> float:
        """Buy + sell value traded in the last 30 days (what Kraken uses for your fee tier)."""
        since = time.time() - 30 * 86400
        closed = self._rows("SELECT COALESCE(SUM(cost + proceeds),0) v FROM trades WHERE closed>=?", since)[0]["v"]
        open_ = self._rows("SELECT COALESCE(SUM(cost),0) v FROM positions WHERE opened>=?", since)[0]["v"]
        return closed + open_

    def equity(self) -> float:
        return self.cash + sum(p["qty"] * p["last"] for p in self.positions())

    def today_pnl(self) -> float:
        midnight = time.time() - time.time() % 86400
        return self._rows("SELECT COALESCE(SUM(pnl),0) p FROM trades WHERE closed>=?", midnight)[0]["p"]

    def open(self, symbol, qty, avg, usd, fee, stop, target, a) -> None:
        with self.lock:
            self.put("cash", self.cash - usd - fee)
            self.put("fees", self.fees + fee)
            self.con.execute("INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,0)",
                             (symbol, qty, avg, usd + fee, time.time(), stop, target, a, avg))
            self.con.commit()

    def update(self, symbol, **kw) -> None:
        with self.lock:
            sets = ", ".join(f"{k}=?" for k in kw)
            self.con.execute(f"UPDATE positions SET {sets} WHERE symbol=?", (*kw.values(), symbol))
            self.con.commit()

    def close(self, pos: dict, usd: float, avg: float, fee: float, reason: str) -> float:
        with self.lock:
            proceeds = usd - fee
            pnl = proceeds - pos["cost"]
            entry_fee = pos["cost"] - pos["qty"] * pos["entry"]
            self.put("cash", self.cash + proceeds)
            self.put("fees", self.fees + fee)
            self.con.execute("DELETE FROM positions WHERE symbol=?", (pos["symbol"],))
            self.con.execute("INSERT INTO trades (symbol,entry,exit,cost,proceeds,fees,pnl,pnl_pct,reason,opened,closed) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (pos["symbol"], pos["entry"], avg, pos["cost"], proceeds, fee + entry_fee, pnl,
                              pnl / pos["cost"] * 100, reason, pos["opened"], time.time()))
            self.con.commit()
            return pnl

    # ---- long-run tracking (survives restarts)
    def snapshot(self, value: float) -> None:
        with self.lock:
            self.con.execute("INSERT OR REPLACE INTO equity VALUES (?,?)", (time.time(), value))
            self.con.commit()

    def history(self, since: float = 0) -> list[tuple[float, float]]:
        with self.lock:
            return self.con.execute("SELECT ts, value FROM equity WHERE ts>=? ORDER BY ts", (since,)).fetchall()

    def created(self) -> float:
        c = self.get("created")
        if c is None:  # older account files: use the first trade or now
            r = self._rows("SELECT MIN(opened) t FROM trades")[0]["t"]
            c = r or time.time()
            self.put("created", c)
        return c

    def reset(self) -> None:
        with self.lock:
            self.con.executescript("DELETE FROM kv; DELETE FROM positions; DELETE FROM trades; DELETE FROM equity;")
            self.con.commit()
