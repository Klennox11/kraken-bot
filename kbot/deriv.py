"""Kraken Futures data (free, public) for the strategy lab: open interest, funding, liquidations, etc.

Daily history from futures.kraken.com, one file per coin in data/deriv/:
    oi        open interest (contracts = coins), daily close          since 2023-03
    liq_a/b   liquidation volume (the two numbers Kraken reports)       since 2022-03
    agg_a/b   aggressor differential (taker buy vs sell pressure)       since 2022-03
    ls        long/short ratio of accounts                              since 2023-05
    basis     perp price vs spot (premium)                              since 2022-03
    vol       futures trade volume                                      since 2022-03
    funding   daily sum of hourly funding rates                         last ~12 months only
"""
import json
import time
from pathlib import Path

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parent.parent / "data" / "deriv"
BASE = "https://futures.kraken.com"
ALIAS = {"BTC": "XBT"}


def perp(sym: str) -> str:
    base = sym.split("/")[0]
    return f"PF_{ALIAS.get(base, base)}USD"


def perps_listed(client: httpx.Client) -> set[str]:
    r = client.get(f"{BASE}/derivatives/api/v3/tickers", timeout=30)
    return {t["symbol"] for t in r.json()["tickers"] if t["symbol"].startswith("PF_")}


def _series(client, p, kind):
    r = client.get(f"{BASE}/api/charts/v1/analytics/{p}/{kind}", params=dict(interval=86400, since=1500000000), timeout=30)
    if r.status_code != 200:
        return {}
    res = r.json().get("result") or {}
    ts, d = res.get("timestamp", []), res.get("data")
    out = {}
    for i, t in enumerate(ts):
        try:
            v = d["basis"][i] if isinstance(d, dict) and "basis" in d else (
                d["ratio"][i] if isinstance(d, dict) else d[i])
            out[int(t)] = [float(x) for x in v] if isinstance(v, list) else [float(v)]
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    return out


def download(symbols: list[str], max_age_s: float = 20 * 3600, say=print) -> dict:
    ROOT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers={"User-Agent": "kraken-paper-bot"}) as c:
        listed = perps_listed(c)
        got = {}
        for n, sym in enumerate(symbols):
            p = perp(sym)
            if p not in listed:
                continue
            f = ROOT / f"{p}.json"
            if f.exists() and time.time() - f.stat().st_mtime < max_age_s:
                got[sym] = json.loads(f.read_text())
                continue
            say(f"{n + 1}/{len(symbols)} {p}")
            row = {}
            for kind in ("open-interest", "liquidation-volume", "aggressor-differential", "long-short-info",
                         "future-basis", "trade-volume"):
                row[kind] = _series(c, p, kind)
                time.sleep(0.15)
            fr = c.get(f"{BASE}/derivatives/api/v4/historicalfundingrates", params=dict(symbol=p), timeout=30)
            day = {}
            for x in (fr.json().get("rates", []) if fr.status_code == 200 else []):
                t = int(time.mktime(time.strptime(x["timestamp"][:10], "%Y-%m-%d"))) - time.timezone
                day[t] = day.get(t, 0.0) + float(x["relativeFundingRate"])
            row["funding"] = {t: [v] for t, v in day.items()}
            row = {k: {str(t): v for t, v in s.items()} for k, s in row.items()}
            f.write_text(json.dumps(row))
            got[sym] = row
    return got


FIELDS = {"oi": ("open-interest", 3), "liq_a": ("liquidation-volume", 0), "liq_b": ("liquidation-volume", 1),
          "agg_a": ("aggressor-differential", 0), "agg_b": ("aggressor-differential", 1),
          "ls": ("long-short-info", 0), "basis": ("future-basis", 0), "fvol": ("trade-volume", 0),
          "funding": ("funding", 0)}


def attach(m, raw: dict | None = None) -> dict:
    """Matrices [day, coin] aligned to the lab Market (NaN where there's no futures data). Cached on m."""
    if "deriv" in m.cache:
        return m.cache["deriv"]
    if raw is None:
        raw = {}
        for sym in m.coins:
            f = ROOT / f"{perp(sym)}.json"
            if f.exists():
                raw[sym] = json.loads(f.read_text())
    day = (m.dates // 86400).astype(np.int64)
    pos = {int(d): i for i, d in enumerate(day)}
    out = {k: np.full(m.C.shape, np.nan) for k in FIELDS}
    for j, sym in enumerate(m.coins):
        r = raw.get(sym)
        if not r:
            continue
        for k, (kind, col) in FIELDS.items():
            for t, v in r.get(kind, {}).items():
                i = pos.get(int(t) // 86400)
                if i is not None and len(v) > col:
                    out[k][i, j] = v[col]
    m.cache["deriv"] = out
    return out


# ---------------------------------------------------------------- round 6: the "crowd too excited" filter
def _roll_rank(x: np.ndarray, n: int) -> np.ndarray:
    """Percentile (0..1) of each day's value within the trailing n days; 0.5 where there's no data."""
    out = np.full(len(x), 0.5)
    for t in range(n, len(x)):
        w = x[t - n:t + 1]
        if np.isfinite(x[t]) and np.isfinite(w).sum() > n // 2:
            out[t] = (w[np.isfinite(w)] < x[t]).sum() / max(np.isfinite(w).sum() - 1, 1)
    return out


def crowd_gate(m, n: int = 90, q: float = 0.9) -> np.ndarray:
    """True = OK to open new positions. False when, YESTERDAY (1-day delay, no peeking), Bitcoin's
    futures were overheated: 7-day avg perp premium (basis) or the long/short account ratio was in
    the top (1-q) of the last n days. Tested in round 6 (Nov 30, 2026)."""
    key = ("crowd", n, q)
    if key in m.cache:
        return m.cache[key]
    f = ROOT / f"{perp('BTC/USD')}.json"
    raw = json.loads(f.read_text()) if f.exists() else {}
    day = (m.dates // 86400).astype(np.int64)
    pos = {int(d): i for i, d in enumerate(day)}
    basis = np.full(len(day), np.nan)
    ls = np.full(len(day), np.nan)
    for kind, arr in (("future-basis", basis), ("long-short-info", ls)):
        for t, v in raw.get(kind, {}).items():
            i = pos.get(int(t) // 86400)
            if i is not None and v:
                arr[i] = v[0]
    for t in range(1, len(ls)):            # long/short: carry the last value over gaps
        if not np.isfinite(ls[t]):
            ls[t] = ls[t - 1]
    b7 = np.full(len(day), np.nan)
    for t in range(6, len(day)):
        w = basis[t - 6:t + 1]
        if np.isfinite(w).sum() >= 4:
            b7[t] = np.nanmean(w)
    ok = (_roll_rank(b7, n) <= q) & (_roll_rank(ls, n) <= q)
    gate = np.ones(len(day), bool)
    gate[1:] = ok[:-1]                     # 1-day delay
    m.cache[key] = gate
    return gate


def apply_entry_gate(W: np.ndarray, gate: np.ndarray) -> np.ndarray:
    """Keep coins already held; only block NEW positions on days the gate is closed."""
    out = np.zeros_like(W)
    for t in range(len(W)):
        held = out[t - 1] > 0 if t else np.zeros(W.shape[1], bool)
        out[t] = np.where((W[t] > 0) & (held | gate[t]), W[t], 0)
    return out
