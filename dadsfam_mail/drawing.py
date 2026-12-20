"""How the window is drawn (Settings, Look, Drawing).

GTK reads its drawing settings before it starts, so choose() runs when the app is imported, and on
Windows settle() runs from launch.py once it is clear that this copy is the one that opens the window.

Linux: GTK picks the graphics card by itself; only "Safe" (software) is set here.

Windows: GTK 4.24 draws with the graphics card only through Direct Composition (GDK_DEBUG=dcomp),
which GTK's own makers keep off by default because some graphics drivers crash with it.

What the app itself has done beats any test: a way of drawing that the app has drawn its window with
on this computer, without trouble, is used again without a test, also after updates of the app or the
driver. That is also true of 2.0.0's way (Vulkan) when 2.0.0 drew with it here and never crashed: it
is used with exactly 2.0.0's settings.

Only without that (a new computer or graphics card, after a crash, or when Fast is picked again in
Settings) a copy of the app of its own first draws a small hidden test window (drawprobe.py): frames,
resizes, pop-ups as small as a tooltip, and a picture it reads back. The way is only used when that
copy comes through and drew what it should. The result of a test is remembered per graphics card,
driver, GTK, Windows and app version (it takes a few seconds, before the window opens).

The ways, best first: Vulkan, then OpenGL, then software (the processor). On AMD cards OpenGL comes
first: there GTK's Vulkan code makes a new drawing surface for every window and pop-up, starting at one
pixel, and re-makes it at every new size; when AMD's Windows driver refuses one of those, GTK 4.24
carries on without it and crashes. OpenGL has no such surfaces to re-make.

A test can't catch a crash that only comes later. So while a window is drawn with the graphics card a
mark stays in the settings folder, and only a clean exit (or Windows shutting down) removes it. If the
mark is still there at the next start, that way crashed or froze: it isn't used again with this card,
driver and GTK (also not after an app update, and it no longer counts as working here), and the next
way is tested. Picking Fast in Settings forgets all of that and starts again, with a test.
"""
import json
import os
import re
import sys
import time

WINDOWS = sys.platform == "win32"
SAFE_ARG = "--safe-drawing"
PROBE_ARG = "--drawing-probe"
TRIAL = "drawing-trial"
FAILED = "drawing-fast-failed"       # 2.0.0's mark. Still written, so that going back to 2.0.0 stays safe.
STATE = "drawing.json"
TEST_LOG = "drawing-test.log"
SHOWN = "shown"                      # added to the trial mark once the window has been on screen a few seconds
OPTIONS = ("vulkan", "gl")
NAMES = {"vulkan": "Vulkan", "gl": "OpenGL"}
NVIDIA, AMD = "10de", "1002"

# How long a test may take. Loading Python and GTK can be slow on a busy computer (right after an
# update a virus scanner looks at every file), so that part gets long and is never held against the
# graphics card. Once GTK is loaded, the whole test takes a second or two; a driver that hangs is
# caught by the second limit.
LOAD_LIMIT = 60.0
DRAW_LIMIT = 15.0

# which renderer each way should give (GTK's own names: GskVulkanRenderer, GskGLRenderer, GskCairoRenderer)
WANT = {"vulkan": lambda name: "Vulkan" in name, "gl": lambda name: "GL" in name or "Ngl" in name}

# what drawing.py tells GTK (and the copies it tests with) about each way; lists are added to what's there
_WAY_KEYS = ("GSK_RENDERER", "GDK_DEBUG", "GDK_DISABLE", "VK_LOADER_LAYERS_DISABLE")

state = {"mode": "default", "reason": "", "just_failed": "", "option": "", "pending": [], "failed": {},
         "gpu": "", "tested": False, "cards": "", "known": ""}
_env_before = {}                     # the environment as it was before choose() changed anything
_vendors = set()

# reasons that mean "the graphics card isn't used, and Settings should say Safe"
GAVE_UP = ("the graphics card didn't work here", "started in safe mode")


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


def _note(line):
    """For the log, and for the crash log (crashlog.py), which keeps it with the session."""
    print("drawing:", line, flush=True)
    try:
        from . import crashlog
        crashlog.note("drawing: " + line)
    except Exception:
        pass


# ---------------------------------------------------------------- the marks (2.0.0 reads them too)
def _failed_info():
    """What the crash mark says, or None when there is no mark. Marks from before 1.4.7 held only a
    time; they count as one crash on an older version."""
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


def _mark_failed(asked=False, option=""):
    """2.0.0 stays on safe drawing while this mark is there; this version only reads "asked" from it."""
    if not WINDOWS:
        return
    prev = _failed_info() or {}
    try:
        count = int(prev.get("count", 0) or 0) + 1
    except (TypeError, ValueError):
        count = 1
    _write_failed({"when": int(time.time()), "version": _version(), "count": count, "retry": False,
                   "asked": bool(asked), "by": _version(), "option": option})


def fast_failed():
    """True while Windows draws the safe way because the graphics card didn't work, or because safe
    drawing was asked for with the shortcut (Settings then shows Safe)."""
    return WINDOWS and state["mode"] == "safe" and state["reason"] in GAVE_UP


def _trial_read(path):
    """(pid, shown, way, started) from the mark; pid is None when there is no mark. 2.0.0 wrote "pid" or
    "pid shown"; this version adds the way of drawing and when that copy started ("t=..."), which 2.0.0
    doesn't mind. (Windows hands a number of a copy that has gone to the next new program, so the number
    alone can point at another program.)"""
    try:
        with open(path, encoding="utf-8") as f:
            parts = f.read().split()
    except OSError:
        return None, False, "", 0
    try:
        pid = int(parts[0]) if parts else 0
    except ValueError:
        pid = 0
    way = next((p for p in parts[1:] if p in OPTIONS), "")
    started = next((p[2:] for p in parts[1:] if p.startswith("t=")), "0")
    return pid, SHOWN in parts[1:], way, int(started) if started.isdigit() else 0


def _trial_write(path, pid, shown, way, started):
    with open(path, "w", encoding="utf-8") as f:
        f.write(" ".join([str(pid)] + ([SHOWN] if shown else []) + ([way] if way else []) + ([f"t={started}"] if started else [])))


def _kernel32():
    """Windows' kernel32 with the few calls used here declared (an own copy: other parts set theirs)."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    return k


def _started(pid):
    """When a program started (Windows' own count), or 0 when that can't be told."""
    if not WINDOWS or not pid:
        return 0
    try:
        import ctypes
        from ctypes import wintypes
        k = _kernel32()
        h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return 0
        times = [wintypes.FILETIME() for _ in range(4)]
        try:
            ok = k.GetProcessTimes(h, *[ctypes.byref(t) for t in times])
        finally:
            k.CloseHandle(h)
        return (times[0].dwHighDateTime << 32 | times[0].dwLowDateTime) if ok else 0
    except Exception:
        return 0


def _trial_pid(path):
    return _trial_read(path)[0]


def _alive(pid, started=0):
    """Is the copy that wrote the trial mark still running? (started: when it started, if known)"""
    if not pid or pid == os.getpid():
        return False
    if WINDOWS and started:
        now = _started(pid)
        if now and now != started:
            return False                             # that number belongs to another program now
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        k = _kernel32()
        h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = wintypes.DWORD()
        try:
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        finally:
            k.CloseHandle(h)
        return bool(ok) and code.value == 259         # STILL_ACTIVE
    except Exception:
        return False


# ---------------------------------------------------------------- what is in this computer
def _ven_dev(text):
    m = re.search(r"ven_([0-9a-f]{4})&dev_([0-9a-f]{4})", (text or "").lower())
    return (m.group(1), m.group(2)) if m else ("", "")


def _gpus():
    """The graphics cards Windows draws with, and their drivers: [{"name", "vendor", "driver"}]."""
    if not WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32), ("DeviceString", wintypes.WCHAR * 128),
                    ("StateFlags", wintypes.DWORD), ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]

    cards, seen = [], set()
    try:
        enum = ctypes.windll.user32.EnumDisplayDevicesW
        for i in range(32):
            dd = DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(dd)
            if not enum(None, i, ctypes.byref(dd), 0):
                break
            if dd.StateFlags & 0x8 or not dd.DeviceString.strip():    # DISPLAY_DEVICE_MIRRORING_DRIVER
                continue
            key = (dd.DeviceString.strip(), _ven_dev(dd.DeviceID))
            if key not in seen:
                seen.add(key)
                cards.append({"name": key[0], "vendor": key[1][0], "id": key[1], "driver": ""})
    except Exception as e:
        print("graphics cards:", e)
    try:                       # the driver versions are in the registry, next to each card's driver
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}") as root:
            drivers = {}
            for i in range(64):
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                values = {}
                try:
                    with winreg.OpenKey(root, sub) as k:
                        for name in ("DriverVersion", "MatchingDeviceId"):
                            try:
                                values[name] = str(winreg.QueryValueEx(k, name)[0])
                            except OSError:
                                values[name] = ""
                except OSError:
                    continue
                vd = _ven_dev(values["MatchingDeviceId"])
                if vd[0] and values["DriverVersion"]:
                    drivers.setdefault(vd, set()).add(values["DriverVersion"])
            for c in cards:
                c["driver"] = ",".join(sorted(drivers.get(c["id"], ())))
    except OSError:
        pass
    return [{k: c[k] for k in ("name", "vendor", "driver")} for c in cards]


def _gtk_version():
    """The version of the GTK that comes with the app (from gtk-4-1.dll), without loading it."""
    if not WINDOWS:
        return ""
    import ctypes
    from ctypes import wintypes
    places = [os.path.join(os.path.dirname(sys.executable), "Library", "bin")] + os.environ.get("PATH", "").split(os.pathsep)
    dll = next((os.path.join(p, "gtk-4-1.dll") for p in places if p and os.path.isfile(os.path.join(p, "gtk-4-1.dll"))), "")
    if not dll:
        return ""
    try:
        v = ctypes.WinDLL("version")
        v.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
        v.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        v.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                     ctypes.POINTER(wintypes.UINT)]
        size = v.GetFileVersionInfoSizeW(dll, None)
        buf = ctypes.create_string_buffer(max(size, 1))
        p, n = ctypes.c_void_p(), wintypes.UINT()
        if size and v.GetFileVersionInfoW(dll, 0, size, buf) and v.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(n)) \
                and p.value and n.value >= 52:
            ms, ls = ctypes.cast(p, ctypes.POINTER(wintypes.DWORD * 13)).contents[2:4]   # dwFileVersionMS, dwFileVersionLS
            return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}"
    except Exception as e:
        print("GTK version:", e)
    try:
        return f"size {os.path.getsize(dll)}"
    except OSError:
        return ""


def _keys():
    """(card key, test key). The card key holds the cards, their drivers, GTK and Windows: a crash is
    remembered under it. The test key adds the app version: a test result is remembered under that."""
    cards = _gpus()
    _vendors.clear()
    _vendors.update(c["vendor"] for c in cards if c["vendor"])
    state["gpu"] = "; ".join(c["name"] + (f" (driver {c['driver']})" if c["driver"] else "") for c in cards)
    try:
        build = sys.getwindowsversion().build if WINDOWS else 0
    except Exception:
        build = 0
    card = "|".join([";".join(sorted(f"{c['vendor']}:{c['name']}:{c['driver']}" for c in cards)) or "unknown",
                     "gtk " + _gtk_version(), f"windows {build}"])
    # (what has worked is remembered under the cards alone: it stays known after a new driver or app version)
    state["cards"] = ";".join(sorted(f"{c['vendor']}:{c['name']}" for c in cards)) or "unknown"
    return card, card + "|app " + _version()


def _order():
    """The ways to try, best first."""
    if AMD in _vendors and NVIDIA not in _vendors:
        return ["gl", "vulkan"]
    return ["vulkan", "gl"]


def _way_env(way):
    """What GTK is told for each way."""
    if way == "vulkan":
        env = {"GDK_DEBUG": ["dcomp"], "GDK_DISABLE": ["gl"], "GSK_RENDERER": "vulkan"}
        if NVIDIA not in _vendors:
            # Add-ons that hook into every Vulkan program (screen recorders, frame counters, AMD's own
            # switchable-graphics layer) are left out. NVIDIA keeps exactly what 2.0.0 did: it works there,
            # and NVIDIA's own layers decide how it shows pictures.
            env["VK_LOADER_LAYERS_DISABLE"] = "~implicit~"
        return env
    if way == "gl":
        # (EGL stays off: with Direct Composition GTK 4.24's EGL draws nothing, so only Windows' own OpenGL is used)
        return {"GDK_DEBUG": ["dcomp"], "GDK_DISABLE": ["vulkan", "egl"], "GSK_RENDERER": "gl"}
    return {"GSK_RENDERER": "cairo"}


def _apply(env, into):
    for k, v in env.items():
        if isinstance(v, list):
            have = [x for x in into.get(k, "").split(",") if x]
            into[k] = ",".join(have + [x for x in v if x not in have])
        else:
            into[k] = v
    return into


# ---------------------------------------------------------------- remembered results
def _load():
    try:
        with open(_path(STATE), encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError
    except (OSError, ValueError):
        data = {}
    for k in ("probes", "crashed", "good"):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    data["v"] = 1
    return data


def _save(data):
    try:
        os.makedirs(config_dir(), exist_ok=True)
        path = _path(STATE)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        for wait in (0.02, 0.05, 0.1, 0.2, None):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:               # a virus scanner is looking at it
                if wait is None:
                    raise
                time.sleep(wait)
    except OSError as e:
        print("drawing state:", e)


def _record_crash(data, card, way, how):
    _forget_good(data, way)                                    # (a crash beats what worked before)
    crashed = data["crashed"].setdefault(card, {})
    if not isinstance(crashed, dict):
        crashed = data["crashed"][card] = {}
    crashed[way] = {"when": int(time.time()), "version": _version(), "how": how}
    data["crashed"][card] = data["crashed"].pop(card)          # the newest card and driver last
    for old in list(data["crashed"])[:-6]:                     # and only the newest few kept
        del data["crashed"][old]


def _forget_good(data, way):
    good = data["good"].get(state["cards"])
    if not isinstance(good, dict) or good.get("way") == way:
        data["good"].pop(state["cards"], None)


def _remember_good(data, way, **how):
    """`way` has drawn the app's window on this computer without trouble: from now on it's used without a test."""
    data["good"].pop(state["cards"], None)
    data["good"][state["cards"]] = dict(way=way, when=int(time.time()), version=_version(), **how)
    for old in list(data["good"])[:-6]:                        # (the newest few graphics cards are kept)
        del data["good"][old]


def _earlier_drew_fast():
    """The version used here last, when that was 2.0 or 1.7 with Fast drawing ("" otherwise). Both drew with
    Vulkan in one and the same way (2.0.0's). Asked only before this version has decided anything here, and
    only when there's no crash mark: then that version drew with the graphics card without trouble."""
    try:
        with open(_path("config.json"), encoding="utf-8") as f:
            settings = json.load(f).get("settings") or {}
        last, renderer = str(settings.get("last_version") or ""), settings.get("renderer") or "auto"
    except (OSError, ValueError, AttributeError):
        return ""
    return last if last.startswith(("2.0.", "1.7.")) and renderer in ("auto", "fast") else ""


# ---------------------------------------------------------------- choosing
def _safe(reason):
    os.environ["GSK_RENDERER"] = "cairo"
    state.update(mode="safe", reason=reason, option="")


def _use(way, as_2_0=False):
    for k in _WAY_KEYS:                                        # (from a provisional safe choice)
        if k in _env_before:
            os.environ[k] = _env_before[k]
        else:
            os.environ.pop(k, None)
    env = _way_env(way)
    if as_2_0:
        env.pop("VK_LOADER_LAYERS_DISABLE", None)              # exactly what 2.0.0 set, which drew fine here
    _apply(env, os.environ)
    state.update(mode="fast", reason="", option=way)


def choose():
    """At import, before GTK loads: decide from what's known. When a way still has to be tested, the
    app draws safely unless settle() tests it and it works."""
    _env_before.clear()
    _env_before.update(os.environ)
    asked_safe = SAFE_ARG in sys.argv[1:]
    if asked_safe:
        sys.argv[:] = [a for a in sys.argv if a != SAFE_ARG]
    if os.environ.get("DFM_DRAWING_PROBE"):
        state.update(mode="probe", reason="drawing test")      # (drawprobe.py: its way is already set)
        return
    if os.environ.get("GSK_RENDERER"):
        state.update(mode="default", reason="set outside the app")
        return
    if asked_safe:
        # the "safe drawing" shortcut: stay safe from now on, until Fast is picked in Settings
        _mark_failed(asked=True)
        _safe("started in safe mode")
        return
    if _saved_choice() == "software":
        _safe("chosen in Settings")
        return
    if not WINDOWS:
        return                      # Linux: GTK already uses the graphics card
    if {"--quit", "--wipe-secrets"} & set(sys.argv[1:]):
        _safe("no window")                  # (a copy that only closes the app or removes passwords: nothing to decide)
        return
    info = _failed_info()
    if info is not None and info.get("asked"):
        _safe("started in safe mode")
        return
    first_time = not os.path.exists(_path(STATE))       # (no version since 2.1.0 has decided anything here yet)
    data = _load()
    card, test = _keys()
    trial = _path(TRIAL)
    pid, shown, way, started = _trial_read(trial)
    if pid is not None and not _alive(pid, started):
        # the last copy drew with the graphics card and never closed cleanly: it crashed, or froze and was ended
        way = way or "vulkan"                        # (2.0.0 only drew with Vulkan)
        how = "closed unexpectedly" if shown else "crashed while starting"
        _record_crash(data, card, way, how)
        _mark_failed(option=way)
        state["just_failed"] = way
        try:
            os.remove(trial)
        except OSError:
            pass
        _note(f"{NAMES[way]} {how} last time, so it isn't used again with this graphics card and driver")
    elif info is not None and not info.get("by") and data.get("old_mark") != info.get("when"):
        # 2.0.0 (or older) went to safe drawing after Vulkan crashed here
        _record_crash(data, card, "vulkan", "crashed in an earlier version")
        data["old_mark"] = info.get("when")
    elif first_time and info is None and (version := _earlier_drew_fast()):
        # 2.0.0 (or 1.7) drew with the graphics card here and never crashed: that is what keeps being used
        _remember_good(data, "vulkan", by=version, as_2_0=True)
    if data.get("probe_key") != test:
        data["probe_key"], data["probes"] = test, {}
    data["gpu"] = state["gpu"]
    crashed = data["crashed"].get(card) or {}
    state["failed"] = {w: (crashed[w].get("how") if isinstance(crashed[w], dict) else "crashed") for w in crashed if w in OPTIONS}
    good = data["good"].get(state["cards"])
    if isinstance(good, dict) and good.get("way") in OPTIONS and good["way"] not in crashed:
        # what the app itself has drawn here without trouble beats any test
        as_before, by = bool(good.get("as_2_0")), str(good.get("by") or "2.0.0")
        _use(good["way"], as_2_0=as_before)
        state["known"] = "it drew here before" + (f" in {by}" if as_before else "")
        _save(data)
        _note(f"{NAMES[good['way']]} has drawn here before without trouble"
              + (f" (in {by}), so it is used just as {by} did" if as_before else ", so it is used") + ", with no test")
        return
    ways = [w for w in _order() if w not in crashed]
    for i, w in enumerate(ways):
        p = data["probes"].get(w)
        if not isinstance(p, dict) or "result" not in p:
            state["pending"] = ways[i:]
            break
        if p["result"] == "ok":
            _use(w)
            _save(data)
            return
        state["failed"].setdefault(w, p["result"])
    _save(data)
    if state["pending"]:
        _safe("testing the graphics card")      # until settle() has tested it
    else:
        _safe("the graphics card didn't work here")


def settle(args=()):
    """This copy opens the window: test the ways that haven't been tested yet, then use the first that
    works. (Windows only; called from launch.py before GTK loads.) Never stops the app from starting."""
    try:
        _settle(args)
    except Exception as e:
        print("drawing test:", repr(e), flush=True)
        _safe("testing the graphics card next time")


def _settle(args):
    if not state["pending"]:
        return
    ways, state["pending"] = list(state["pending"]), []
    if "--quit" in args:
        return                                  # no window: no test needed
    data = _load()
    card, test = _keys()
    if data.get("probe_key") != test:
        data["probe_key"], data["probes"] = test, {}
    for w in ways:
        res = probe(w)
        state["tested"] = True
        _note(f"test of {NAMES[w]}: {res['result']}" + (f" ({res['detail']})" if res.get("detail") else "")
              + f", {res.get('secs', 0):.1f} s")
        if res["result"] == "slow":
            # the computer is busy: draw safely now, and test again next time
            _safe("testing the graphics card next time")
            return
        data["probes"][w] = res
        _save(data)
        if res["result"] == "ok":
            _use(w)
            return
        state["failed"][w] = res["result"]
        if w == "vulkan" and res["result"] in ("crashed", "hung", "partial", "wrong") and _failed_info() is None:
            _mark_failed(option=w)              # so that going back to 2.0.0 (which only knows Vulkan) stays safe here
    _save(data)
    _safe("the graphics card didn't work here")


# ---------------------------------------------------------------- the test itself
def probe_command(way):
    """What runs the test: on Windows "DadsFam Mail.exe --drawing-probe <way>" (see windows/launch.py)."""
    python = os.environ.get("DFM_PROBE_PYTHON")
    if WINDOWS and not python:
        return [sys.executable, PROBE_ARG, way]
    # (the tests on Linux: drawprobe.py with this Python)
    return [python or sys.executable, "-I", "-c",
            "import sys; sys.path.insert(0, sys.argv[2]); from dadsfam_mail import drawprobe; sys.exit(drawprobe.main(sys.argv[1]))",
            way, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]


def _code_words(code):
    if code < 0:
        return f"signal {-code}"
    code &= 0xFFFFFFFF
    known = {0xC0000005: "access violation", 0xC0000409: "fail-fast", 0xC00000FD: "stack overflow",
             0xC000001D: "illegal instruction", 0x80000003: "breakpoint", 0xC0000374: "heap corruption",
             0xC0000142: "couldn't start", 0x40010004: "ended from outside"}
    if code in known:
        return f"0x{code:08X} {known[code]}"
    return f"0x{code:08X}" if code > 0xFFFF else f"code {code}"


def _parse_result(line):
    """ "result main=VulkanRenderer popup=VulkanRenderer small=VulkanRenderer picture=right frames=40" -> dict"""
    out = {}
    for word in line.split()[1:]:
        k, _, v = word.partition("=")
        out[k] = v
    return out


def probe(way, limits=None):
    """Draw the test window `way`'s way in a copy of its own, and say how it went:
    {"result": ok | crashed | hung | unavailable | partial | wrong | broken | slow, "detail", "secs", "when"}."""
    import subprocess
    import threading
    load_limit, draw_limit = limits or (LOAD_LIMIT, DRAW_LIMIT)
    base = dict(_env_before or os.environ)
    base.pop("GSK_RENDERER", None)
    env = _apply(_way_env(way), base)
    env["DFM_DRAWING_PROBE"] = way
    began = time.monotonic()
    lines = []
    log = None
    try:
        os.makedirs(config_dir(), exist_ok=True)
        path = _path(TEST_LOG)
        if os.path.exists(path) and os.path.getsize(path) > 200_000:
            os.replace(path, path + ".old")
        log = open(path, "a", encoding="utf-8", errors="replace")
        log.write(f"--- test of {NAMES.get(way, way)}, {time.strftime('%Y-%m-%d %H:%M:%S')}, DadsFam Mail {_version()}\n")
        log.flush()
    except OSError:
        log = None
    try:
        proc = subprocess.Popen(probe_command(way), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=log or subprocess.DEVNULL, close_fds=True,
                                creationflags=0x08000000 if WINDOWS else 0)      # CREATE_NO_WINDOW
    except OSError as e:
        if log:
            log.close()
        return {"result": "broken", "detail": f"the test didn't start: {e}"[:300], "secs": 0.0, "when": int(time.time())}

    def read():
        try:
            for raw in proc.stdout:
                lines.append((time.monotonic(), raw.decode("utf-8", "replace").strip()))
        except (OSError, ValueError):
            pass
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    loaded, result, detail, code = None, None, "", None
    while True:
        code = proc.poll()
        if code is not None:
            break
        now = time.monotonic()
        if loaded is None:
            loaded = next((t for t, line in list(lines) if line == "stage loaded"), None)
        if loaded is None and now - began > load_limit:
            result, detail = "slow", "Python and GTK didn't load in time"
        elif loaded is not None and now - loaded > draw_limit:
            stages = [line[6:] for _, line in list(lines) if line.startswith("stage ")]
            result, detail = "hung", "froze after: " + (stages[-1] if stages else "starting")
        if result:
            try:
                proc.kill()
                proc.wait(10)
            except Exception:
                pass
            break
        time.sleep(0.05)
    reader.join(3)
    try:
        proc.stdout.close()
    except OSError:
        pass
    said = [line for _, line in list(lines)]
    if log:
        try:
            log.write(f"--- said: {' | '.join(said)[-1500:]}\n--- ended: {result or _code_words(code)}\n")
        except OSError:
            pass
        log.close()
    out = {"result": result, "detail": detail} if result else judge(way, code, said)
    out.update(secs=round(time.monotonic() - began, 2), when=int(time.time()))
    return out


def judge(way, code, said):
    """How a test went, from how its copy ended (code) and what it said."""
    stages = [line[6:] for line in said if line.startswith("stage ")]
    done = next((line for line in reversed(said) if line.startswith("result ")), "")
    if code == 0 and done:
        r = _parse_result(done)
        want = WANT[way]
        drew = [r.get(k, "") for k in ("main", "popup", "small")]
        out = {"detail": " ".join(f"{k}={v}" for k, v in r.items())[:300]}
        if not want(drew[0]):
            out["result"] = "unavailable"          # GTK couldn't start this way here and drew with something else
        elif not all(want(d) for d in drew):
            out["result"] = "partial"              # the window could, but a pop-up couldn't: a warning sign
        elif r.get("picture") != "right":
            out["result"] = "wrong"                # it drew, but not what it was asked to
        else:
            out["result"] = "ok"
        return out
    if code in (0, 2):
        errors = [line[6:] for line in said if line.startswith("error ")]
        return {"result": "broken", "detail": (errors[-1] if errors else "the test ended without a result")[:300]}
    return {"result": "crashed", "detail": _code_words(code) + (f", after: {stages[-1]}" if stages else "")}


# ---------------------------------------------------------------- while the app runs
def begin_trial():
    """The first window is about to be made and drawn with the graphics card: leave a mark that a crash
    would leave behind. Written then, not at start-up, so a copy that runs without a window (in the tray,
    or one that hands over to a copy that is already running) never looks like a crash. (2.0.0 wrote it
    once the window was made, so a crash while GTK made it left no mark.)"""
    if state["mode"] != "fast":
        return
    trial = _path(TRIAL)
    if _trial_pid(trial) is not None:
        return
    try:
        os.makedirs(config_dir(), exist_ok=True)
        _trial_write(trial, os.getpid(), False, state["option"], _started(os.getpid()))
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
    pid = _trial_read(path)[0]
    try:
        if pid in (None, 0, os.getpid()):
            os.remove(path)
    except OSError:
        pass


def mark_shown():
    """The window has been on screen a few seconds: this way of drawing works here. From now on it's used
    without a test (until it crashes)."""
    path = _path(TRIAL)
    pid, shown, way, started = _trial_read(path)
    if pid != os.getpid() or shown:
        return
    try:
        _trial_write(path, pid, True, way, started)
    except OSError:
        pass
    if (WINDOWS and state["mode"] == "fast" and way in OPTIONS and way == state["option"] and state["cards"]
            and not state.get("software")):         # (GTK really draws with the graphics card: see app._drawing_checks)
        data = _load()
        good = data["good"].get(state["cards"])
        if not (isinstance(good, dict) and good.get("way") == way):
            _remember_good(data, way, by=_version())
            _save(data)


def drop_own_trial():
    """This copy is closing without opening a window (it handed over to a running copy, or was only
    asked to do a small job): take away its trial mark so it isn't taken for a crash."""
    try:
        path = _path(TRIAL)
        if _trial_read(path)[0] == os.getpid():
            os.remove(path)
    except OSError:
        pass


def set_choice_fast():
    """The person picked Fast again: forget earlier crashes, tests and what worked, so every way gets another
    try, with a test (also where 2.0.0 drew fast: the state that is left says so)."""
    for name in (FAILED, TRIAL, STATE):
        try:
            os.remove(_path(name))
        except OSError:
            pass
    _save({"v": 1, "fast_picked": int(time.time())})


def watch(win):
    """Call with the main window: leaves the mark while it is drawn with the graphics card (a clean exit removes it).
    (The app also leaves it just before it shows the window, see app.do_activate.)"""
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
    if "GL" in name or "Gl" in name:
        return "graphics card (OpenGL)"
    if "Cairo" in name:
        return "software (processor)"
    return name or "unknown"


def summary():
    """One line for the crash log: how this session draws, and with which graphics card."""
    if state["mode"] == "fast":
        how = f"drawing with {NAMES.get(state['option'], state['option'])}"
        if state.get("known"):
            how += f" ({state['known']})"
    elif state["mode"] == "safe":
        how = f"drawing safely ({state['reason']})"
    else:
        how = "drawing: " + (state["reason"] or "as GTK chooses")
    return how + (f"; graphics: {state['gpu']}" if state["gpu"] else "")


def words():
    """For Settings: why the window is drawn the way it is, in plain words ("" when there's nothing to add)."""
    if not WINDOWS:
        return ""
    failed = [NAMES[w] for w in OPTIONS if w in state["failed"]]
    if state["mode"] == "fast":
        if failed:
            return f"{' and '.join(failed)} didn't work on this computer, so {NAMES[state['option']]} is used."
        return ""
    if state["reason"] in ("testing the graphics card", "testing the graphics card next time"):
        return "The graphics card is tested the next time DadsFam Mail starts."
    if state["reason"] == "started in safe mode":
        return "You started DadsFam Mail with safe drawing. Pick Fast to try the graphics card again."
    if state["reason"] == "the graphics card didn't work here":
        return "The graphics card didn't work on this computer, so Safe is used. Pick Fast to test it again."
    return ""
