"""Takes the place of app\\launch.py in a copy of the installed Windows app, and runs one script in it instead of the app.

TRY_SCRIPT: the script, TRY_ARGS: what goes with it (between |), TRY_LOG: where its words go. Without them the app itself
starts, so that a script can let the app or its installer start another copy: take them out of os.environ first.
"""
import os
import runpy
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if not os.environ.get("TRY_SCRIPT") or sys.argv[1:2] == ["--drawing-probe"]:      # (the app's drawing test is the app's own)
    runpy.run_path(os.path.join(HERE, "launch_real.py"), run_name="__main__")       # (ends with sys.exit)
out = open(os.environ["TRY_LOG"], "a", encoding="utf-8", buffering=1, errors="replace")
sys.stdout = sys.stderr = out
try:
    os.dup2(out.fileno(), 2)
except OSError:
    pass
import faulthandler                                              # noqa: E402

faulthandler.enable(file=out, all_threads=True)
faulthandler.dump_traceback_later(int(os.environ.get("DFM_SECONDS", "240")) + 12, file=out)     # frozen: say where, before run.sh stops it
real = runpy.run_path(os.path.join(HERE, "launch_real.py"), run_name="launch")
real["_setup_env"]()
sys.path.insert(0, HERE)
if os.environ.get("DFM_FONT"):
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    if Gtk.init_check():
        Gtk.Settings.get_default().props.gtk_font_name = os.environ["DFM_FONT"]
script = os.environ["TRY_SCRIPT"]
sys.path.insert(0, os.path.dirname(script))
sys.argv = [script] + [a for a in os.environ.get("TRY_ARGS", "").split("|") if a]
code = 1
try:
    runpy.run_path(script, run_name="__main__")
    code = 0
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
except BaseException:
    traceback.print_exc()
print("exit", code)
out.flush()
os._exit(code)
