"""Tiny local web server: serves the page and a JSON API. Standard library only.

    GET  /                     the app
    GET  /api/state?week=...   leaderboard, rosters, live games, tiers (default: this week)
    GET  /api/weeks            all weeks + season standings
    POST /api/picks            {"week": "YYYY-MM-DD", "picks": [playerId x 8]}
"""
import json
import socket
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import game

WEB = Path(__file__).resolve().parent.parent / "web"
YOU = "YOU"
_lock = threading.Lock()          # one scoring pass at a time (the NHL feed is cached anyway)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the terminal quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/state":
                q = parse_qs(u.query)
                monday = q.get("week", [game.monday_of(game.today())])[0]
                with _lock:
                    game.ensure_weeks()
                    w = game.load_week(monday)
                    if not w:
                        return self._json(dict(error="no games that week", week=monday), 404)
                    s = game.score_week(w)
                s["weeks"] = game.all_weeks()
                s["this_week"] = game.monday_of(game.today())
                s["you"] = YOU
                if not s["locked"]:   # bots' picks stay secret until the lock, like a real pool
                    for e in s["entries"]:
                        if e["kind"] == "bot":
                            e["roster"] = []
                return self._json(s)
            if u.path == "/api/weeks":
                with _lock:
                    return self._json(dict(weeks=game.all_weeks(), standings=game.standings()))
            self._send(404, b"not found", "text/plain")
        except Exception as e:
            traceback.print_exc()
            self._json(dict(error=f"{type(e).__name__}: {e}"), 500)

    def do_POST(self):
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if u.path == "/api/picks":
                with _lock:
                    ok, msg = game.set_picks(str(body.get("week")), YOU, [int(x) for x in body.get("picks", [])])
                return self._json(dict(ok=ok, message=msg), 200 if ok else 400)
            self._send(404, b"not found", "text/plain")
        except Exception as e:
            traceback.print_exc()
            self._json(dict(ok=False, message=f"{type(e).__name__}: {e}"), 500)


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def serve(port: int = 8765, open_browser: bool = True) -> None:
    print("Building this week's and next week's tiers from the NHL feed...")
    game.ensure_weeks()
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    url = f"http://localhost:{port}"
    print(f"\n  WEEKLY HOCKEY POOL is running\n")
    print(f"  On this laptop:   {url}")
    print(f"  On your phone:    http://{lan_ip()}:{port}   (same Wi-Fi)\n")
    print("  Leave this window open. Ctrl+C to stop.\n")
    if open_browser:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    def keep_weeks():   # build next week's tiers when a new week starts, even if nobody opens the page
        while True:
            time.sleep(3600)
            try:
                with _lock:
                    game.ensure_weeks()
            except Exception:
                pass
    threading.Thread(target=keep_weeks, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
