"""Makes the Windows app folder from an earlier release: its parts (Python, GTK and so on) with this app in them.

    python3 windows/restage.py <unpacked installer of the last release> <folder for the new one> [--webp libwebpdecoder.dll --webp-licence COPYING]

The parts only change when there's a reason to (windows/solve.py, fetch.py and assemble.py gather them from scratch).
Unpack an installer with: 7z x DadsFam-Mail-Setup-<version>.exe
"""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("old", type=Path)
ap.add_argument("new", type=Path)
ap.add_argument("--webp", type=Path)
ap.add_argument("--webp-licence", type=Path)
ap.add_argument("--zones", type=Path, default=Path("/usr/share/zoneinfo"))
ap.add_argument("--python", default="python3.15", help="the same version as the one inside, to prepare its files (a faster first start)")
a = ap.parse_args()

if a.new.exists():
    sys.exit(f"{a.new} is already there")
NOT_OURS = {"$PLUGINSDIR", "Uninstall DadsFam Mail.exe", "DadsFam Mail.exe", "app"}
shutil.copytree(a.old, a.new, ignore=lambda where, names: (NOT_OURS & set(names) if Path(where) == a.old else set()) | {n for n in names if n == "__pycache__"})
for must in ("python315.dll", "Library/bin/gtk-4-1.dll", "Library/bin/adwaita-1-0.dll", "lib/python/encodings", "Library/ssl/cacert.pem"):
    if not (a.new / must).exists():
        sys.exit(f"{a.old} doesn't look like an unpacked DadsFam Mail installer: {must} is missing")

(a.new / "Library/bin/gdbus.exe").unlink(missing_ok=True)          # nothing uses it (see launch.py)

app = a.new / "app"
shutil.copytree(HERE.parent / "dadsfam_mail", app / "dadsfam_mail", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
shutil.copy2(HERE / "launch.py", app / "launch.py")

licences = a.new / "licenses"
licences.mkdir(exist_ok=True)
(licences / "PARTS.txt").write_bytes((HERE / "parts.txt").read_text(encoding="utf-8").replace("\n", "\r\n").encode())
(licences / "LICENSE.txt").write_bytes((HERE.parent / "LICENSE").read_text(encoding="utf-8").replace("\n", "\r\n").encode())
if a.webp:                                       # pictures that websites send as WebP (dadsfam_mail/winsupport/html/webp.py)
    shutil.copy2(a.webp, a.new / "Library/bin/libwebpdecoder.dll")
    (licences / "libwebp").mkdir(exist_ok=True)
    shutil.copy2(a.webp_licence, licences / "libwebp/COPYING")
if not (a.new / "Library/bin/libwebpdecoder.dll").exists():
    print("careful: no libwebpdecoder.dll, so WebP pictures won't show")

zones = a.new / "Library/share/zoneinfo"         # the world's time zones, for invitations from other countries
if zones.exists():
    shutil.rmtree(zones)
for f in sorted(a.zones.rglob("*")):
    rel = f.relative_to(a.zones)
    if f.is_file() and rel.parts[0] not in ("posix", "right") and f.open("rb").read(4) == b"TZif":
        (zones / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, zones / rel)
dll = next(f.name for f in a.new.glob("python3??.dll"))
says = subprocess.run([a.python, "-c", "import sys; print('python%d%d.dll' % sys.version_info[:2])"], capture_output=True, text=True, check=True).stdout.strip()
if says != dll:
    sys.exit(f"{a.python} isn't the version that is inside ({dll})")
for part in ("lib/python", "app"):
    subprocess.run([a.python, "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash", "-s", str(a.new), "-p", "",
                    "-x", r"lib2to3|bad_coding|badsyntax|app/launch\.py", str(a.new / part)], check=True)
print("ready:", a.new, sum(1 for f in a.new.rglob("*") if f.is_file()), "files,", sum(f.stat().st_size for f in a.new.rglob("*") if f.is_file()) // 1_000_000, "MB")
