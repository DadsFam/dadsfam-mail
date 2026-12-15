"""Keeps the app smooth and writes down any moment it wasn't.

- A few seconds after start, everything built so far is moved out of Python's garbage collector's
  way (gc.freeze), so its clean-ups stay short however many messages are loaded.
- A small watcher notes every time the window was held up for longer than about a third of a
  second, with where the app was at that moment, in the log file. That turns "laggy at times"
  into something that can be fixed. Nothing leaves the computer.
"""
import gc
import os
import sys
import threading
import time

STALL = 0.35          # seconds the window may be held up before it is written down
MAX_LINES = 60        # per session, so the log never fills up
_state = {"beat": time.monotonic(), "on": False, "lines": 0}


def _where(frame):
    out = []
    while frame is not None and len(out) < 6:
        code = frame.f_code
        name = os.path.basename(code.co_filename)
        if name not in ("Gio.py", "threading.py", "__init__.py") or not out:
            out.append(f"{name}:{frame.f_lineno} {code.co_name}")
        frame = frame.f_back
    return " < ".join(out) if out else "drawing the window"


def _watch(main_id):
    stalled_at, where = None, ""
    while _state["on"]:
        time.sleep(0.05)
        late = time.monotonic() - _state["beat"]
        if late > STALL:
            if stalled_at is None:
                stalled_at = _state["beat"]
                f = sys._current_frames().get(main_id)
                # waiting in the main loop means GTK itself (drawing, laying out) held it up
                where = _where(f) if f is not None else "?"
                if where.startswith(("Gio.py", "Gtk.py")):
                    where = "drawing the window (" + where + ")"
        elif stalled_at is not None:
            took = (_state["beat"] - stalled_at) * 1000
            if _state["lines"] < MAX_LINES:
                _state["lines"] += 1
                print(f"slow moment: window held up {took:.0f} ms in {where}", flush=True)
            stalled_at = None


def start(app=None):
    """Call once the main loop runs."""
    from gi.repository import GLib
    if _state["on"]:
        return

    def beat():
        _state["beat"] = time.monotonic()
        return _state["on"]

    _state["on"] = True
    _state["beat"] = time.monotonic()
    GLib.timeout_add(100, beat)
    threading.Thread(target=_watch, args=(threading.get_ident(),), name="slow-moments", daemon=True).start()

    def freeze():
        try:
            gc.freeze()          # what's built by now stays; the collector skips it from here on
        except Exception as e:
            print("gc:", e)
        return False
    GLib.timeout_add_seconds(8, freeze)


def stop():
    _state["on"] = False
