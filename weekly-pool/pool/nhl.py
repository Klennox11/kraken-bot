"""The NHL's free public stats feed (the same one nhl.com uses), with a small disk cache.

    api-web.nhle.com/v1/schedule/<date>     the week's games (Mon..Sun) from that date
    api-web.nhle.com/v1/score/<date>        every game that day: live score + every goal
                                            (scorer, assists, period type OT/SO, strength sh/pp/ev)
    api.nhle.com/stats/rest/en/skater/...   season and date-range player stats (for the tiers)
"""
import hashlib
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache"
UA = {"User-Agent": "weekly-hockey-pool/0.1 (personal)"}
_mem: dict = {}


def _get(url: str, ttl: float) -> dict:
    """GET json. ttl seconds of caching (in memory + on disk); ttl=None means forever."""
    now = time.time()
    hit = _mem.get(url)
    if hit and (ttl is None or now - hit[0] < ttl):
        return hit[1]
    f = CACHE / (hashlib.sha1(url.encode()).hexdigest()[:20] + ".json")
    if f.exists() and (ttl is None or now - f.stat().st_mtime < ttl):
        data = json.loads(f.read_text())
        _mem[url] = (f.stat().st_mtime, data)
        return data
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                data = json.load(r)
            break
        except Exception as e:  # network blip: retry, then fall back to any old copy
            last = e
            time.sleep(1 + attempt)
    else:
        if f.exists():
            return json.loads(f.read_text())
        if hit:
            return hit[1]
        raise last
    CACHE.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data))
    _mem[url] = (now, data)
    return data


def week_schedule(monday: str) -> list[dict]:
    """All regular-season games Mon..Sun of the week starting `monday` (YYYY-MM-DD)."""
    d = _get(f"https://api-web.nhle.com/v1/schedule/{monday}", 6 * 3600)
    games = []
    for day in d.get("gameWeek", []):
        for g in day.get("games", []):
            if g.get("gameType") == 2:
                games.append(dict(id=g["id"], date=day["date"], start=g["startTimeUTC"],
                                  away=g["awayTeam"]["abbrev"], home=g["homeTeam"]["abbrev"]))
    return games


def scores(date: str, finished: bool) -> list[dict]:
    """Every game on `date` with its goals. Cached forever once the whole day is over."""
    return _get(f"https://api-web.nhle.com/v1/score/{date}", None if finished else 20).get("games", [])


def skater_stats(cayenne: str, ttl: float = 6 * 3600) -> list[dict]:
    """Skater summary rows (goals, assists, points, games, shGoals, shPoints, otGoals...).
    The feed returns at most 100 rows per request, so this pages through all of them."""
    q = urllib.parse.quote(cayenne)
    rows, start = [], 0
    while True:
        url = (f"https://api.nhle.com/stats/rest/en/skater/summary?limit=100&start={start}"
               f"&sort=%5B%7B%22property%22:%22points%22,%22direction%22:%22DESC%22%7D,"
               f"%7B%22property%22:%22playerId%22,%22direction%22:%22ASC%22%7D%5D&cayenneExp={q}")
        d = _get(url, ttl)
        page = d.get("data", [])
        rows += page
        start += len(page)
        if not page or start >= d.get("total", 0) or start >= 2000:
            return rows


def season_id(today: str) -> str:
    y, m = int(today[:4]), int(today[5:7])
    start = y if m >= 7 else y - 1
    return f"{start}{start + 1}"
