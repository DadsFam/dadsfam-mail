"""Starts DadsFam Mail on Windows. "DadsFam Mail.exe" runs this file with the Python inside the app folder.

It points GTK at its own files in the app folder (nothing outside the folder is used),
writes messages to a log file instead of a console, and then starts the app.
"""
import os
import sys

APP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP)
LIB = os.path.join(ROOT, "Library")


def _setup_env():
    os.add_dll_directory(os.path.join(LIB, "bin"))
    os.environ["PATH"] = os.path.join(LIB, "bin") + os.pathsep + os.environ.get("PATH", "")
    env = {
        "GI_TYPELIB_PATH": os.path.join(LIB, "lib", "girepository-1.0"),
        "GDK_PIXBUF_MODULE_FILE": os.path.join(LIB, "lib", "gdk-pixbuf-2.0", "2.10.0", "loaders.cache"),
        "GDK_PIXBUF_MODULEDIR": os.path.join(LIB, "lib", "gdk-pixbuf-2.0", "2.10.0", "loaders"),
        "GSETTINGS_SCHEMA_DIR": os.path.join(LIB, "share", "glib-2.0", "schemas"),
        "XDG_DATA_DIRS": os.path.join(LIB, "share"),
        "SSL_CERT_FILE": os.path.join(LIB, "ssl", "cacert.pem"),
        "GTK_A11Y": os.environ.get("GTK_A11Y", ""),
        # Without this GLib starts a helper program (gdbus.exe) and waits for it, for a message bus that nothing here uses
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
    }
    for k, v in env.items():
        if v:
            os.environ[k] = v
    # settings written by GLib (e.g. the file picker's last folder) stay in the user's own folder
    os.environ.setdefault("GSETTINGS_BACKEND", "memory")
    # Connect to the desktop on this (main) thread before GTK loads, so the display driver is
    # ready before any other thread needs it while the DLL loader is busy with GTK.
    try:
        import ctypes
        ctypes.windll.user32.GetDesktopWindow()
        ctypes.windll.user32.GetSystemMetrics(0)
    except Exception:
        pass


def _log():
    """No console window: send messages to a log file that a helper can read when something goes wrong."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "DadsFam Mail", "logs")
    try:
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "dadsfam-mail.log")
        if os.path.exists(path) and os.path.getsize(path) > 2 * 1024 * 1024:
            os.replace(path, path + ".old")
        f = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
        sys.stdout = sys.stderr = f
        try:
            # GTK's own warnings go to the log too, and a hard crash writes where it happened
            os.dup2(f.fileno(), 2)
        except OSError:
            pass
        try:
            import faulthandler
            faulthandler.enable(file=f, all_threads=True)
        except Exception:
            pass
    except OSError:
        if sys.stdout is None:
            sys.stdout = sys.stderr = open(os.devnull, "w")


def _show_error(text):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "DadsFam Mail", 0x10)
    except Exception:
        pass


def _runs_already(args):
    """Asked before GTK is loaded, so a click on the icon or on an email link brings the open window up at once."""
    try:
        from dadsfam_mail.winsupport import single
        return not single.alone(args)
    except Exception:
        import traceback
        traceback.print_exc()
        return False                        # never a reason not to start


def _drawing_probe(way):
    """--drawing-probe <way>: a copy of its own that draws a hidden test window one way, so that a
    graphics driver that crashes takes only this copy down (see dadsfam_mail/drawing.py)."""
    try:
        import ctypes
        # no "DadsFam Mail stopped working" box when the driver crashes it: the app sees it by itself
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    except Exception:
        pass
    _setup_env()
    if APP not in sys.path:
        sys.path.insert(0, APP)
    from dadsfam_mail import drawprobe
    return drawprobe.main(way)


def main():
    if sys.argv[1:2] == ["--drawing-probe"]:
        return _drawing_probe(sys.argv[2] if len(sys.argv) > 2 else "")
    if any(a.lower().startswith("mailto:") for a in sys.argv[1:]):
        # an email link carries no switches: a link with a quote mark in it could try to slip some in
        sys.argv[1:] = [a for a in sys.argv[1:] if a.lower().startswith("mailto:")]
    _log()
    _setup_env()
    if APP not in sys.path:
        sys.path.insert(0, APP)
    import time
    args = sys.argv[1:]                     # (loading the app takes --safe-drawing out of sys.argv)
    print(f"--- start {time.strftime('%Y-%m-%d %H:%M:%S')} args={args}", flush=True)
    if args == ["--wipe-secrets"]:
        # used by the uninstaller when you choose to remove your saved passwords too
        from dadsfam_mail.winsupport import credman
        n = credman.wipe_all()
        print(f"removed {n} saved passwords", flush=True)
        from dadsfam_mail import drawing
        drawing.drop_own_trial()
        return 0
    try:
        if _runs_already(args):
            return 0
        # this copy opens the window: if the graphics card hasn't been tested with this version,
        # driver and GTK yet, test it now, before GTK loads (it never stops the app from starting)
        from dadsfam_mail import drawing
        drawing.settle(args)
        from dadsfam_mail.app import main as app_main
        return app_main()
    except Exception:
        import traceback
        traceback.print_exc()
        sys.stdout.flush()
        _show_error("DadsFam Mail couldn't start.\n\nThe details are in the log file:\n"
                    "%LOCALAPPDATA%\\DadsFam Mail\\logs\\dadsfam-mail.log")
        return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
