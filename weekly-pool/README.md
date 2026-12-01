# Weekly Pool

A weekly NHL tier pool you play against 4 pick-bots, with live scoring from the NHL's free stats feed.
It runs on your own laptop. Your phone can use it too, on the same Wi-Fi.

## Rules
* Every week (Monday to Sunday): pick **2 players from each of 4 tiers** = 8 players.
* Picks **lock when the week's first game starts** (usually Monday).
* **Goal 2 · Assist 1 · Overtime +1 · Shorthanded +1** (bonuses stack; shootout goals don't count).
* Tiers are rebuilt every week from season pool-points per game (tier 1 = top 12, then 24, 36, 48).
  **GP WK** = how many games the player's team plays that week: more games, more chances.
* Weekly finish earns season points: 10, 8, 6, 5, 4. Most season points in April = season champ.

## The bots
| Bot | How it picks |
|---|---|
| CHALK BOT | the best scorers in each tier |
| SCHEDULE BOT | whoever plays the most games that week |
| HOT HAND BOT | whoever scored the most in the last 2 weeks |
| RANDOM BOT | random picks (if it keeps winning, the tiers need work) |

## Run it (Windows PowerShell)
```
cd C:\Projects\kraken-bot\weekly-pool
uv run main.py
```
Your browser opens the app. The window shows a second address for your phone (same Wi-Fi).
Leave the PowerShell window open; Ctrl+C stops it. Your picks are saved in `data\` on the laptop.

## How it works
* `pool/nhl.py`: the NHL feed (`api-web.nhle.com` schedule + live scores with every goal,
  `api.nhle.com` player stats), cached on disk; live scores refresh every 20 seconds.
* `pool/game.py`: weeks, tiers, bots, scoring, season standings.
* `pool/server.py` + `web/index.html`: a small local web server and the page.
