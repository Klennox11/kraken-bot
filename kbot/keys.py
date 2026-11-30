"""Keyboard scrolling for the live arena (works in the full-screen view, Windows and Mac/Linux).

    Up / Down        scroll RECENT TRADES one line
    PgUp / PgDn      scroll a page
    Home             oldest trades
    End              back to the newest (live)
"""
import sys
import threading
import time

SCROLL = {"trades": 0}        # how many lines up from the newest; 0 = live
PAGE = {"trades": 20}         # set by the dashboard to the panel height
# newest trades are at the TOP, so Down / PgDn move down the list to OLDER trades
_ACTIONS = {"up": -1, "down": 1, "pgup": "-page", "pgdn": "page", "home": "live", "end": "live"}


def _apply(action: str) -> None:
    step = _ACTIONS.get(action)
    if step is None:
        return
    if step == "live":
        SCROLL["trades"] = 0
    elif step == "top":
        SCROLL["trades"] = 10 ** 9      # the dashboard clamps it
    elif step == "page":
        SCROLL["trades"] += PAGE["trades"]
    elif step == "-page":
        SCROLL["trades"] = max(0, SCROLL["trades"] - PAGE["trades"])
    else:
        SCROLL["trades"] = max(0, SCROLL["trades"] + step)


def _windows_loop(stop: threading.Event) -> None:
    import msvcrt
    codes = {"H": "up", "P": "down", "I": "pgup", "Q": "pgdn", "G": "home", "O": "end"}
    while not stop.is_set():
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):          # arrow / page keys come as 2 characters
                _apply(codes.get(msvcrt.getwch(), ""))
            elif ch == "\x03":                   # Ctrl+C
                import _thread
                _thread.interrupt_main()
        else:
            time.sleep(0.05)


def _posix_loop(stop: threading.Event) -> None:
    import select
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    seqs = {"[A": "up", "[B": "down", "[5~": "pgup", "[6~": "pgdn", "[H": "home", "[1~": "home",
            "[F": "end", "[4~": "end"}
    try:
        tty.setcbreak(fd)
        buf = ""
        while not stop.is_set():
            if select.select([sys.stdin], [], [], 0.05)[0]:
                buf += sys.stdin.read(1)
                if not buf.startswith("\x1b"):
                    buf = ""
                    continue
                key = buf[1:]
                if key in seqs:
                    _apply(seqs[key])
                    buf = ""
                elif len(buf) > 4:
                    buf = ""
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def prepare_windows_console() -> None:
    """Windows console fixes for a dashboard that runs for weeks:
    - turn OFF "QuickEdit": in the old PowerShell window, one mouse click puts it in "Select" mode,
      which FREEZES the program until you press a key (the bots would stop trading!)
    - black background everywhere (no blue PowerShell space around the dashboard)"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-10)                  # keyboard input
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)   # -QUICK_EDIT, +EXTENDED_FLAGS
    except Exception:
        pass
    import os
    os.system("color 0F")                         # black background, white text
    os.system("cls")


def start() -> threading.Event | None:
    """Start listening for keys in the background. Returns an Event to stop it (or None if no keyboard)."""
    prepare_windows_console()
    if not sys.stdin or not sys.stdin.isatty():
        return None
    stop = threading.Event()
    target = _windows_loop if sys.platform == "win32" else _posix_loop
    threading.Thread(target=target, args=(stop,), daemon=True).start()
    return stop
