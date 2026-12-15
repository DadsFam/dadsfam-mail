"""How the window is drawn (Preferences > Appearance > Drawing).

GTK reads its drawing settings before it starts, so choose() runs when the app is imported.

Windows: GTK 4.24 only uses the graphics card when Direct Composition is switched on
(GDK_DEBUG=dcomp); without it every frame is drawn by the processor, which makes the
window slow. So on Windows "Fast" switches it on and uses Vulkan. Some graphics drivers
crash or freeze with it, so while a window is drawn that way a mark stays in the settings
folder, and only a clean exit (or Windows shutting down) removes it. If the mark is still
there at the next start, the app crashed or froze while drawing fast, so it goes back to
safe drawing by itself and says so once.

Once fast drawing has crashed, the app stays on safe drawing on this computer, also after an
update: on some graphics drivers it runs fine for a while and then crashes, so trying again only
brings the crash back. Picking Fast in Preferences gives it another try.
"""
import json
import os
import sys
import time

WINDOWS = sys.platform == "win32"
SAFE_ARG = "--safe-drawing"
TRIAL = "drawing-trial"
FAILED = "drawing-fast-failed"

state = {"mode": "default", "reason": "", "just_failed": False, "retrying": False}
RETRY_AFTER = 24 * 3600   # no longer used: a crash keeps safe drawing (see _try_again)
SHOWN = "shown"          # added to the mark once the window has been on screen a few seconds


def config_dir():
    if WINDOWS:
        base = os.environ.get("DADSFAM_MAIL_HOME") or os.environ.get("APPDATA") or ""
        return os.path.join(base, "DadsFam Mail")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "dadsfam-mail")


def _path(name):
    return os.path.join(config_dir(), name)


def _saved_choice():
    try:
        with open(_path("config.json"), encoding="utf-8") as f:
            return (json.load(f).get("settings") or {}).get("renderer") or "auto"
    except (OSError, ValueError, AttributeError):
        return "auto"


def _version():
    try:
        from . import VERSION
        return VERSION
    except Exception:
        return ""


def _failed_info():
    """What the crash mark says, or None when there is no mark. Marks from before 1.4.7 held
    only a time; they count as one crash on an older version."""
    try:
        with open(_path(FAILED), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    try:
        info = json.loads(text)
        if not isinstance(info, dict):
            raise ValueError
    except ValueError:
        info = {"when": 0, "version": "", "count": 1}
    info.setdefault("when", 0)
    info.setdefault("version", "")
    info.setdefault("count", 1)
    return info


def _write_failed(info):
    try:
        os.makedirs(config_dir(), exist_ok=True)
        with open(_path(FAILED), "w", encoding="utf-8") as f:
            json.dump(info, f)
    except OSError:
        pass


def fast_failed():
    """True while the app stays on safe drawing because fast drawing crashed."""
    return _failed_info() is not None


def _mark_failed(asked=False):
    if not WINDOWS:
        return
    prev = _failed_info() or {}
    # a crash during another try counts on top of the earlier one; any other crash starts again at one
    count = int(prev.get("count", 1)) + 1 if prev.get("retry") else 1
    _write_failed({"when": int(time.time()), "version": _version(), "count": count,
                   "retry": False, "asked": bool(asked)})
    try:
        os.remove(_path(TRIAL))
    except OSError:
        pass


def _try_again(info):
    """Should fast drawing get another go despite the crash mark? Not by itself: 1.4.7 tried the
    graphics card again after an update, and on a driver that crashes now and then the crash came
    straight back. Only picking Fast in Preferences (which removes the mark) tries again."""
    return False


def _safe(reason):
    os.environ["GSK_RENDERER"] = "cairo"
    state.update(mode="safe", reason=reason)


def _trial_read(path):
    """(pid, shown) from the mark; pid is None when there is no mark."""
    try:
        with open(path, encoding="utf-8") as f:
            parts = f.read().split()
    except OSError:
        return None, False
    try:
        pid = int(parts[0]) if parts else 0
    except ValueError:
        pid = 0
    return pid, SHOWN in parts[1:]


def _trial_pid(path):
    return _trial_read(path)[0]


def _alive(pid):
    """Is the copy that wrote the trial mark still running?"""
    if not pid or pid == os.getpid():
        return False
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259         # STILL_ACTIVE
    except Exception:
        return False


def choose():
    asked_safe = SAFE_ARG in sys.argv[1:]
    if asked_safe:
        sys.argv[:] = [a for a in sys.argv if a != SAFE_ARG]
    if os.environ.get("GSK_RENDERER"):
        state.update(mode="default", reason="set outside the app")
        return
    if asked_safe:
        # the "safe drawing" shortcut: stay safe from now on, until Fast is picked in Preferences
        _mark_failed(asked=True)
        _safe("started in safe mode")
        return
    choice = _saved_choice()
    if choice == "software":
        _safe("chosen in Preferences")
        return
    if not WINDOWS:
        return                      # Linux: GTK already uses the graphics card
    trial = _path(TRIAL)
    if _failed_info() is not None:
        # fast drawing crashed here before (a mark left by 1.4.7 while it was trying the graphics
        # card again counts too: a clean exit would have removed it)
        _safe("fast drawing crashed before")
        return
    pid, shown = _trial_read(trial)
    if pid is not None and not _alive(pid):
        # the last copy drew fast and never closed cleanly: it crashed, or froze and was ended
        _mark_failed()
        state["just_failed"] = True
        _safe("fast drawing crashed before" if not shown else "closed unexpectedly while drawing fast")
        return
    flags = [x for x in os.environ.get("GDK_DEBUG", "").split(",") if x]
    if "dcomp" not in flags:
        flags.append("dcomp")
    os.environ["GDK_DEBUG"] = ",".join(flags)
    # if Vulkan can't start, fall back to software rather than OpenGL (which draws black edges here)
    off = [x for x in os.environ.get("GDK_DISABLE", "").split(",") if x]
    if "gl" not in off:
        off.append("gl")
    os.environ["GDK_DISABLE"] = ",".join(off)
    os.environ["GSK_RENDERER"] = "vulkan"
    state.update(mode="fast", reason="")


def begin_trial():
    """The first window is about to be drawn the fast way: leave a mark that a crash would leave behind.
    Written here, not at start-up, so a copy that runs without a window (in the tray, or one that
    hands over to a copy that is already running) never looks like a crash."""
    if state["mode"] != "fast":
        return
    trial = _path(TRIAL)
    if _trial_pid(trial) is not None:
        return
    try:
        os.makedirs(config_dir(), exist_ok=True)
        with open(trial, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass


def _clear_failed():
    try:
        os.remove(_path(FAILED))
    except OSError:
        pass


def confirm_ok():
    """The app is closing cleanly (or Windows is shutting down): this session was not a crash."""
    path = _path(TRIAL)
    pid, _ = _trial_read(path)
    if state["mode"] == "fast" and pid in (0, os.getpid()):
        _clear_failed()           # a whole session drawn fast without a crash: forget the old one
    try:
        if pid in (None, 0, os.getpid()):
            os.remove(path)
    except OSError:
        pass


def mark_shown():
    """The window has been on screen a few seconds: fast drawing at least starts here."""
    path = _path(TRIAL)
    pid, shown = _trial_read(path)
    if pid != os.getpid() or shown:
        return
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{pid} {SHOWN}")
    except OSError:
        pass


def drop_own_trial():
    """This copy is closing without opening a window (it handed over to a running copy, or was
    only asked to do a small job): take away its trial mark so it isn't taken for a crash."""
    try:
        path = _path(TRIAL)
        if _trial_read(path)[0] == os.getpid():
            os.remove(path)
    except OSError:
        pass


def set_choice_fast():
    """The person picked Fast again: forget an earlier crash so it gets another try."""
    for name in (FAILED, TRIAL):
        try:
            os.remove(_path(name))
        except OSError:
            pass


def watch(win):
    """Call with the main window: leaves the mark while it is drawn fast (a clean exit removes it)."""
    if state["mode"] != "fast":
        return
    from gi.repository import GLib
    if win.get_realized():
        begin_trial()
    else:
        win.connect("realize", lambda *_: begin_trial())

    def mapped(*_):
        GLib.timeout_add_seconds(6, lambda: (mark_shown(), False)[1])
    if win.get_mapped():
        mapped()
    else:
        win.connect("map", mapped)


def in_use(win):
    """What is drawing the window right now, in plain words."""
    try:
        name = type(win.get_renderer()).__name__
    except Exception:
        name = ""
    if "Vulkan" in name:
        return "graphics card (Vulkan)"
    if "Gl" in name or "GL" in name:
        return "graphics card (OpenGL)"
    if "Cairo" in name:
        return "software (processor)"
    return name or "unknown"
