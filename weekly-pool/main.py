"""Weekly hockey pool: you vs 4 pick-bots, live scoring from the NHL's free stats feed.

    uv run main.py              start the app (opens your browser)
    uv run main.py --port 9000  use another port
    uv run main.py --no-browser
"""
import argparse

from pool.server import serve

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    serve(a.port, not a.no_browser)
