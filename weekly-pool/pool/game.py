"""The weekly pool: weeks, tiers, the pick-bots, scoring and the season standings.

SCORING (per player, per game):  goal 2 · assist 1 · overtime goal/assist +1 · shorthanded goal/assist +1
                                 (both bonuses stack; shootout goals don't count)
A WEEK runs Monday to Sunday (Toronto time). Picks lock when the week's first game starts.
TIERS are rebuilt every week from season pool-points per game: tier 1 = top 12, tier 2 = next 24,
tier 3 = next 36, tier 4 = next 48. Pick 2 from each tier = 8 players.
"""
import json
import random
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import nhl

try:
    TZ = ZoneInfo("America/Toronto")
except Exception:  # no time-zone data: Eastern standard time is close enough
    TZ = timezone(timedelta(hours=-5))
WEEKS = nhl.ROOT / "data" / "weeks"
TIER_SIZES = (12, 24, 36, 48)
PICKS_PER_TIER = 2
F1 = (10, 8, 6, 5, 4, 3, 2, 1)
BOTS = {
    "CHALK BOT": "always takes the best scorers in each tier",
    "SCHEDULE BOT": "takes whoever plays the most games this week",
    "HOT HAND BOT": "takes whoever scored the most in the last 2 weeks",
    "RANDOM BOT": "throws darts: random picks (the luck test)",
}


def today() -> date:
    return datetime.now(TZ).date()


def monday_of(d: date) -> str:
    return (d - timedelta(days=d.weekday())).isoformat()


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def pool_points_rate(row: dict) -> float:
    """Season pool points per game, from NHL summary stats (OT assists aren't in the summary)."""
    gp = max(1, row.get("gamesPlayed") or 0)
    pts = 2 * (row.get("goals") or 0) + (row.get("assists") or 0) + (row.get("shPoints") or 0) + (row.get("otGoals") or 0)
    return pts / gp


# ---------------------------------------------------------------- weeks
def week_path(monday: str) -> Path:
    return WEEKS / f"{monday}.json"


def load_week(monday: str) -> dict | None:
    f = week_path(monday)
    return json.loads(f.read_text()) if f.exists() else None


def save_week(w: dict) -> None:
    WEEKS.mkdir(parents=True, exist_ok=True)
    tmp = week_path(w["monday"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(w, indent=1))
    tmp.replace(week_path(w["monday"]))


def all_weeks() -> list[str]:
    return sorted(f.stem for f in WEEKS.glob("*.json")) if WEEKS.exists() else []


def create_week(monday: str) -> dict | None:
    """Build the tiers for a week and let the bots pick. None if there are no games that week."""
    games = nhl.week_schedule(monday)
    sunday = (date.fromisoformat(monday) + timedelta(days=6)).isoformat()
    games = [g for g in games if monday <= g["date"] <= sunday]
    if not games:
        return None
    team_games: dict[str, int] = {}
    for g in games:
        for t in (g["away"], g["home"]):
            team_games[t] = team_games.get(t, 0) + 1
    season = nhl.season_id(monday)
    before = (date.fromisoformat(monday) - timedelta(days=1)).isoformat()
    rows = nhl.skater_stats(f'seasonId={season} and gameTypeId=2 and gameDate<="{before}"')
    hot_from = (date.fromisoformat(monday) - timedelta(days=14)).isoformat()
    hot = {r["playerId"]: r for r in nhl.skater_stats(
        f'gameTypeId=2 and gameDate>="{hot_from}" and gameDate<="{before}"')}
    players, seen = [], set()
    for r in rows:
        if r["playerId"] in seen:
            continue
        seen.add(r["playerId"])
        team = (r.get("teamAbbrevs") or "").split(",")[-1].strip()
        if (r.get("gamesPlayed") or 0) < 5 or team not in team_games:
            continue
        h = hot.get(r["playerId"])
        players.append(dict(id=r["playerId"], name=r["skaterFullName"], team=team, pos=r.get("positionCode", ""),
                            gp=r["gamesPlayed"], rate=round(pool_points_rate(r), 3),
                            hot=round(pool_points_rate(h), 3) if h and h.get("gamesPlayed", 0) >= 3 else 0.0,
                            season_pts=r.get("points", 0), games=team_games[team]))
    players.sort(key=lambda p: (-p["rate"], -p["season_pts"]))
    tiers, i = [], 0
    for n in TIER_SIZES:
        tiers.append(players[i:i + n])
        i += n
    w = dict(monday=monday, sunday=sunday, created=iso_utc(time.time()),
             lock=min(g["start"] for g in games), games=games, tiers=tiers, entries={})
    for bot in BOTS:
        w["entries"][bot] = dict(kind="bot", picks=bot_picks(bot, tiers, monday), picked_at=w["created"])
    save_week(w)
    return w


def ensure_weeks() -> None:
    """Make sure this week and next week exist (tiers + bot picks)."""
    for m in (monday_of(today()), monday_of(today() + timedelta(days=7))):
        if not load_week(m):
            try:
                create_week(m)
            except Exception as e:
                print(f"  couldn't build week {m} yet: {e}")


def bot_picks(bot: str, tiers: list[list[dict]], monday: str) -> list[int]:
    out = []
    rng = random.Random(f"{monday}-{bot}")
    for tier in tiers:
        if bot == "CHALK BOT":
            order = sorted(tier, key=lambda p: -p["rate"])
        elif bot == "SCHEDULE BOT":
            order = sorted(tier, key=lambda p: (-p["games"], -p["rate"]))
        elif bot == "HOT HAND BOT":
            order = sorted(tier, key=lambda p: (-p["hot"], -p["rate"]))
        else:
            order = rng.sample(tier, len(tier))
        out += [p["id"] for p in order[:PICKS_PER_TIER]]
    return out


def is_locked(w: dict, now: float | None = None) -> bool:
    return (now or time.time()) >= parse_utc(w["lock"])


def set_picks(monday: str, name: str, picks: list[int]) -> tuple[bool, str]:
    """Save a human's picks. Before the lock: free changes. After the lock (a practice week you
    joined late): allowed, but only games that START after the pick time count for you."""
    w = load_week(monday)
    if not w:
        return False, "that week doesn't exist"
    if date.fromisoformat(w["sunday"]) < today():
        return False, "that week is over"
    if len(set(picks)) != len(picks):
        return False, "same player twice"
    for k, tier in enumerate(w["tiers"]):
        ids = {p["id"] for p in tier}
        n = sum(pid in ids for pid in picks)
        if n != PICKS_PER_TIER:
            return False, f"pick exactly {PICKS_PER_TIER} from tier {k + 1} (you have {n})"
    if len(picks) != PICKS_PER_TIER * len(w["tiers"]):
        return False, "some picks aren't in this week's tiers"
    w["entries"][name] = dict(kind="you", picks=picks, picked_at=iso_utc(time.time()),
                              late=is_locked(w))
    save_week(w)
    return True, "saved"


# ---------------------------------------------------------------- scoring
def _goal_events(w: dict) -> tuple[list[dict], list[dict]]:
    """(scoring events, games) for the week so far. Event: who, pts, kind, game start."""
    events, games = [], []
    tdy = today()
    starts = {g["id"]: g["start"] for g in w["games"]}
    d = date.fromisoformat(w["monday"])
    end = min(date.fromisoformat(w["sunday"]), tdy)
    while d <= end:
        finished = d <= tdy - timedelta(days=2)       # a whole day is final after the next day
        for g in nhl.scores(d.isoformat(), finished):
            if g.get("gameType") != 2 or g["id"] not in starts:
                continue
            games.append(g)
            for goal in g.get("goals", []) or []:
                ptype = (goal.get("periodDescriptor") or {}).get("periodType", "REG")
                if ptype == "SO":
                    continue
                ot = ptype == "OT"
                sh = goal.get("strength") == "sh"
                bonus = int(ot) + int(sh)
                tag = "+OT" if ot else ""
                tag += "+SH" if sh else ""
                events.append(dict(pid=goal["playerId"], pts=2 + bonus, g=1, a=0, ot=int(ot), sh=int(sh),
                                   start=starts[g["id"]], game=g["id"], what=f"goal{tag}"))
                for a in goal.get("assists", []) or []:
                    events.append(dict(pid=a["playerId"], pts=1 + bonus, g=0, a=1, ot=int(ot), sh=int(sh),
                                       start=starts[g["id"]], game=g["id"], what=f"assist{tag}"))
        d += timedelta(days=1)
    return events, games


def score_week(w: dict) -> dict:
    """Everything the page needs for one week."""
    now = time.time()
    events, games = _goal_events(w)
    live_states = {"LIVE", "CRIT"}
    done_states = {"OFF", "FINAL", "OVER"}
    state = {g["id"]: g.get("gameState", "FUT") for g in games}
    players = {p["id"]: dict(p, tier=k + 1) for k, tier in enumerate(w["tiers"]) for p in tier}
    team_games = {}
    for g in w["games"]:
        for t in (g["away"], g["home"]):
            team_games.setdefault(t, []).append(g)
    entries = []
    for name, e in w["entries"].items():
        since = parse_utc(e["picked_at"]) if e.get("late") else 0
        roster = []
        for pid in e["picks"]:
            p = players.get(pid, dict(id=pid, name=str(pid), team="?", tier=0, games=0))
            mine = [ev for ev in events if ev["pid"] == pid and parse_utc(ev["start"]) >= since]
            tg = team_games.get(p["team"], [])
            counted = [g for g in tg if parse_utc(g["start"]) >= since]
            played = sum(1 for g in counted if state.get(g["id"]) in done_states)
            live = [g for g in counted if state.get(g["id"]) in live_states]
            left = [g for g in counted if state.get(g["id"], "FUT") not in done_states | live_states]
            roster.append(dict(id=pid, name=p["name"], team=p["team"], tier=p["tier"], pos=p.get("pos", ""),
                               pts=sum(ev["pts"] for ev in mine), g=sum(ev["g"] for ev in mine),
                               a=sum(ev["a"] for ev in mine), ot=sum(ev["ot"] for ev in mine),
                               sh=sum(ev["sh"] for ev in mine), games=len(counted), played=played,
                               live=bool(live), left=len(left),
                               next=min((g["start"] for g in left), default=None)))
        entries.append(dict(name=name, kind=e["kind"], late=bool(e.get("late")), picked_at=e["picked_at"],
                            pts=sum(r["pts"] for r in roster), left=sum(r["left"] for r in roster),
                            live=sum(r["live"] for r in roster), roster=roster,
                            about=BOTS.get(name, "")))
    entries.sort(key=lambda x: (-x["pts"], x["name"]))
    for i, x in enumerate(entries):
        x["rank"] = 1 + sum(1 for y in entries if y["pts"] > x["pts"])
    tday = [dict(id=g["id"], away=g["awayTeam"]["abbrev"], home=g["homeTeam"]["abbrev"],
                 away_score=g["awayTeam"].get("score"), home_score=g["homeTeam"].get("score"),
                 state=g.get("gameState"), start=g.get("startTimeUTC"),
                 period=(g.get("periodDescriptor") or {}).get("number"),
                 ptype=(g.get("periodDescriptor") or {}).get("periodType"),
                 clock=(g.get("clock") or {}).get("timeRemaining"),
                 intermission=(g.get("clock") or {}).get("inIntermission", False))
            for g in games if g.get("gameDate") == today().isoformat()]
    picked = {pid for e in w["entries"].values() for pid in e["picks"]}
    gmeta = {g["id"]: g for g in w["games"]}
    mine = [ev for ev in events if ev["pid"] in picked]       # newest first (events are in game order)
    feed = []
    for ev in reversed(mine[-25:]):
        gm = gmeta.get(ev["game"], {})
        feed.append(dict(name=players.get(ev["pid"], {}).get("name", str(ev["pid"])), what=ev["what"], pts=ev["pts"],
                         game=f"{gm.get('away', '?')} @ {gm.get('home', '?')}", date=gm.get("date", ""),
                         who=[n for n, e in w["entries"].items() if ev["pid"] in e["picks"]]))
    over = date.fromisoformat(w["sunday"]) < today() or (
        all(state.get(g["id"]) in done_states for g in w["games"]) and len(state) >= len(w["games"]))
    return dict(monday=w["monday"], sunday=w["sunday"], lock=w["lock"], locked=is_locked(w, now), over=over,
                games_total=len(w["games"]), games_done=sum(1 for s in state.values() if s in done_states),
                games_live=sum(1 for s in state.values() if s in live_states),
                entries=entries, today=tday, feed=feed, tiers=w["tiers"], tier_sizes=TIER_SIZES,
                picks_per_tier=PICKS_PER_TIER, now=iso_utc(now))


def standings() -> dict:
    """Season standings from finished weeks: F1 points by weekly finish (ties share the better spot)."""
    table: dict[str, dict] = {}
    weeks = []
    for m in all_weeks():
        w = load_week(m)
        if not w or date.fromisoformat(w["sunday"]) >= today():
            continue
        s = score_week(w)
        weeks.append(dict(monday=m, results=[(e["name"], e["pts"], e["rank"]) for e in s["entries"]]))
        for e in s["entries"]:
            t = table.setdefault(e["name"], dict(name=e["name"], season=0, wins=0, weeks=0, pool_pts=0))
            t["season"] += F1[e["rank"] - 1] if e["rank"] <= len(F1) else 0
            t["wins"] += e["rank"] == 1
            t["weeks"] += 1
            t["pool_pts"] += e["pts"]
    rows = sorted(table.values(), key=lambda t: (-t["season"], -t["wins"], -t["pool_pts"]))
    return dict(rows=rows, weeks=weeks)
