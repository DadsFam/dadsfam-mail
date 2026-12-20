"""A small crash log in the settings folder (crash.log), for when DadsFam Mail closes unexpectedly.

For every session that had something to say it keeps: when it started, the app and GTK versions
and how the window was drawn; the warnings and errors of GTK and GLib themselves (at most 50 a
session, repeats left out); and after a hard crash, where in the app it happened (Python's
faulthandler). A session with nothing to say is taken out again when the app closes normally.

It holds no mail, no addresses and no passwords: e-mail addresses and web links are blanked out,
long quoted text is cut short and the home folder is written as ~. It never grows past about
256 KB (one older copy is kept as crash.log.old). Nothing leaves the computer.
"""
import os
import re
import sys
import threading
import time

NAME = "crash.log"
LIMIT = 256 * 1024
PER_SESSION = 50

_lock = threading.Lock()
_state = {"f": None, "session": 0, "end": 0, "lines": 0, "seen": [], "pending": [], "writer": False, "said": False}

_ADDRESS = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")
_LINK = re.compile(r"\b(?:https?|ftp|file|mailto|imaps?|smtps?|data|cid):[^\s'\"<>]+", re.I)
_QUOTED = re.compile(r"(['\"\u201c\u2018])([^'\"\u201d\u2019]{41,})(['\"\u201d\u2019])")


def path():
    from .drawing import config_dir
    return os.path.join(config_dir(), NAME)


def scrub(text):
    """No mail, addresses or links in the log; short lines."""
    text = str(text).replace("\r", " ").replace("\n", " | ")
    home = os.path.expanduser("~")
    if home and len(home) > 3:
        text = text.replace(home, "~")
    text = _LINK.sub("[link]", text)
    text = _ADDRESS.sub("[address]", text)
    text = _QUOTED.sub(lambda m: m.group(1) + m.group(2)[:20] + "\u2026" + m.group(3), text)
    return text[:400]


def _open(p):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        if os.path.getsize(p) > LIMIT:
            os.replace(p, p + ".old")
    except OSError:
        pass
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    if sys.platform != "win32":
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    return os.fdopen(fd, "ab", buffering=0)


def _put(line, counts=True):
    f = _state["f"]
    if f is None:
        return
    with _lock:
        if counts:
            if _state["lines"] >= PER_SESSION:
                return
            _state["lines"] += 1
        try:
            f.write((line.rstrip() + "\n").encode("utf-8", "replace"))
            _state["said"] = True
        except (OSError, ValueError):
            pass


def note(line):
    """A line for this session (before start() it waits)."""
    if _state["f"] is None:
        if len(_state["pending"]) < 20:
            _state["pending"].append(scrub(line))
        return
    _put(time.strftime("%H:%M:%S ") + scrub(line))


def _writer(level, fields, n_fields, user_data):
    from gi.repository import GLib
    try:
        if level & (GLib.LogLevelFlags.LEVEL_ERROR | GLib.LogLevelFlags.LEVEL_CRITICAL | GLib.LogLevelFlags.LEVEL_WARNING) \
                and _state["f"] is not None and _state["lines"] < PER_SESSION:
            text = scrub(GLib.log_writer_format_fields(level, fields, False))
            key = re.sub(r"\d\d:\d\d:\d\d\.\d+", "", text)       # (the same warning at another time is a repeat)
            if key not in _state["seen"]:
                _state["seen"].append(key)
                del _state["seen"][:-40]
                _put(text)
    except Exception:
        pass
    return GLib.log_writer_default(level, fields, user_data)


def start(words=""):
    """Call once GTK is loaded, in the copy that shows the window."""
    if _state["f"] is not None:
        return
    try:
        f = _open(path())
    except OSError as e:
        print("crash log:", e)
        return
    _state["f"] = f
    try:
        _state["session"] = f.tell() if hasattr(f, "tell") else os.fstat(f.fileno()).st_size
    except OSError:
        _state["session"] = 0
    try:
        from . import VERSION
    except Exception:
        VERSION = "?"
    gtk = ""
    try:
        from gi.repository import Gtk
        gtk = f", GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}"
    except Exception:
        pass
    system = "Windows " + ".".join(str(x) for x in sys.getwindowsversion()[:3]) if sys.platform == "win32" else sys.platform
    _put(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} DadsFam Mail {VERSION} on {system}{gtk}"
         + (f", {scrub(words)}" if words else ""), counts=False)
    try:
        _state["end"] = os.fstat(f.fileno()).st_size
    except OSError:
        _state["end"] = -1
    _state["said"] = False
    for line in _state["pending"]:
        _put("         " + line)
    _state["pending"].clear()
    try:
        import faulthandler
        faulthandler.enable(file=f, all_threads=True)       # a hard crash writes where it happened
    except Exception as e:
        print("crash log (faulthandler):", e)
    if not _state["writer"]:
        try:
            from gi.repository import GLib
            GLib.log_set_writer_func(_writer, None)          # (GLib allows this once per run)
            _state["writer"] = True
        except Exception as e:
            print("crash log (GLib):", e)


def stop():
    """The app is closing normally: a session that had nothing to say is taken out again."""
    f = _state["f"]
    if f is None:
        return
    with _lock:
        try:
            if not _state["said"] and _state["end"] > 0 and os.fstat(f.fileno()).st_size == _state["end"]:
                f.truncate(_state["session"])
        except (OSError, ValueError):
            pass
