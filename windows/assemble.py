"""Put the Windows app folder together from the conda-forge parts and the app source."""
import os, shutil, sys, subprocess, re
from pathlib import Path

PREFIX = Path(os.path.expanduser("~/build/prefix"))
SRC = Path(sys.argv[1])            # folder holding dadsfam_mail/ and launch.py
OUT = Path(sys.argv[2])            # e.g. build/stage/DadsFam Mail
if OUT.exists():
    shutil.rmtree(OUT)
OUT.mkdir(parents=True)

def copy(rel, dst=None, ignore=None):
    s = PREFIX / rel
    d = OUT / (dst or rel)
    if s.is_dir():
        shutil.copytree(s, d, ignore=ignore, dirs_exist_ok=True)
    else:
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)

# 1. Python runtime at the top
for f in os.listdir(PREFIX):
    if f.lower().endswith(".dll") and f != "python3t.dll" and not f.lower().startswith(("vcamp", "vccorlib", "api-ms-win-", "ucrtbase")):
        copy(f)
if (PREFIX / "lib/python/LICENSE_PYTHON.txt").exists():
    pass
DROP_STD = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "__phello__", "venv", "pydoc_data",
            "lib2to3", "unittest", "site-packages", "config-3.15", "_pyrepl"}
def std_ignore(dirpath, names):
    out = set()
    rel = os.path.relpath(dirpath, PREFIX / "lib/python")
    for n in names:
        if rel == "." and n in DROP_STD:
            out.add(n)
        elif n == "__pycache__" or n.endswith((".pdb", ".lib")) or n.startswith("_tkinter") or n.startswith("_test") \
                or n in ("turtle.py",):
            out.add(n)
    return out
copy("lib/python", ignore=std_ignore)
# site-packages: gi and cairo only
sp_src = PREFIX / "lib/python/site-packages"
(OUT / "lib/python/site-packages").mkdir(parents=True)
for n in os.listdir(sp_src):
    if n.startswith(("gi", "cairo", "pygobject", "pycairo")):
        s = sp_src / n
        d = OUT / "lib/python/site-packages" / n
        if s.is_dir():
            shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pdb", "*.lib", "include", "tests"))
        else:
            shutil.copy2(s, d)

# 2. GTK and friends
bin_keep_exe = {"gspawn-win64-helper.exe", "gspawn-win64-helper-console.exe"}          # (no gdbus.exe: see launch.py)
bin_drop = re.compile(r"^(tcl|tk|wish|tclsh|turbojpeg|api-ms-win-|ucrtbase)", re.I)
(OUT / "Library/bin").mkdir(parents=True)
for n in os.listdir(PREFIX / "Library/bin"):
    low = n.lower()
    if low.endswith(".dll") and not bin_drop.match(low):
        copy(f"Library/bin/{n}")
    elif low in bin_keep_exe:
        copy(f"Library/bin/{n}")
copy("Library/lib/girepository-1.0")
copy("Library/lib/gdk-pixbuf-2.0", ignore=shutil.ignore_patterns("*.lib", "*.pdb"))
copy("Library/ssl/cacert.pem")
copy("Library/share/glib-2.0/schemas")
copy("Library/share/gtk-4.0", ignore=shutil.ignore_patterns("*.rng"))
copy("Library/share/icons/hicolor")
if (PREFIX / "share/zoneinfo").exists():          # the world's time zones, for invitations from other countries
    copy("share/zoneinfo", "Library/share/zoneinfo")
copy("share/icons/Adwaita", "Library/share/icons/Adwaita")
copy("Library/share/licenses") if (PREFIX / "Library/share/licenses").exists() else None
copy("share/licenses", "licenses") if (PREFIX / "share/licenses").exists() else None
(OUT / "licenses").mkdir(exist_ok=True)
(OUT / "licenses/PARTS.txt").write_bytes((Path(__file__).parent / "parts.txt").read_text(encoding="utf-8").replace("\n", "\r\n").encode())
# English only: drop translations except the ones GTK/libadwaita ship for Afrikaans and English
loc = PREFIX / "Library/share/locale"
for lang in ("af", "en_GB"):
    if (loc / lang).exists():
        copy(f"Library/share/locale/{lang}")

# svg loader for pictures and the app icon
cache = OUT / "Library/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache"
txt = cache.read_text(encoding="utf-8")
if "pixbufloader_svg" not in txt:
    txt = txt.rstrip("\n") + "\n\n" + (
        '"lib\\\\gdk-pixbuf-2.0\\\\2.10.0\\\\loaders\\\\libpixbufloader_svg.dll"\n'
        '"svg" 6 "gdk-pixbuf" "Scalable Vector Graphics" "LGPL"\n'
        '"image/svg+xml" "image/svg" "image/svg-xml" "image/vnd.adobe.svg+xml" "text/xml-svg" '
        '"image/svg+xml-compressed" ""\n'
        '"svg" "svgz" "svg.gz" ""\n'
        '" <svg" "*    " 100\n'
        '" <!DOCTYPE svg" "*             " 100\n\n')
    txt = re.sub(r"^# LoaderDir = .*$", "# LoaderDir = lib\\\\gdk-pixbuf-2.0\\\\2.10.0\\\\loaders", txt, flags=re.M)
    cache.write_text(txt, encoding="utf-8", newline="\n")

# schemas
sch = OUT / "Library/share/glib-2.0/schemas"
subprocess.run(["glib-compile-schemas", str(sch)], check=True)
for f in sch.glob("*.xml"):
    pass

# 2b. Python 3.15's calendar.py asks strftime for '%OB'; the Windows C runtime rejects it with
# ValueError outside the try that was meant to catch it, so "import calendar" (and imaplib) fails.
cal = OUT / "lib/python/calendar.py"
txt = cal.read_text(encoding="utf-8")
old = """else:
    # Some systems that do not support '%OB' will keep it as-is (i.e.,
    # we get [..., '%OB', '%OB', '%OB']), so for non-distinct names,
    # we fall back to month_name/month_abbr.
    if len(set(standalone_month_name)) != len(set(month_name)):
        standalone_month_name = month_name
    if len(set(standalone_month_abbr)) != len(set(month_abbr)):
        standalone_month_abbr = month_abbr
"""
new = """else:
    # DadsFam Mail: the Windows C runtime raises ValueError for '%OB' only when the names
    # are read, so check here too and fall back to the normal names.
    try:
        if len(set(standalone_month_name)) != len(set(month_name)):
            standalone_month_name = month_name
    except ValueError:
        standalone_month_name = month_name
    try:
        if len(set(standalone_month_abbr)) != len(set(month_abbr)):
            standalone_month_abbr = month_abbr
    except ValueError:
        standalone_month_abbr = month_abbr
"""
assert old in txt, "calendar.py changed: check the %OB patch"
cal.write_text(txt.replace(old, new), encoding="utf-8", newline="\n")

# 3. the app
app = OUT / "app"
shutil.copytree(SRC / "dadsfam_mail", app / "dadsfam_mail",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
shutil.copy2(SRC / "launch.py", app / "launch.py")
# where Python finds its parts (also switches on isolated mode, so nothing outside the folder is used)
pth = "lib\\python\nlib\\python\\lib-dynload\nlib\\python\\site-packages\napp\n"
for name in ("python315._pth", "DadsFam Mail._pth"):
    (OUT / name).write_text(pth, encoding="ascii", newline="\r\n")
print("assembled", OUT)
