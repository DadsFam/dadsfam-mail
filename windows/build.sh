#!/bin/bash
# Makes DadsFam-Mail-Setup-<version>.exe on Linux: the start program, the app folder, the installer.
#   windows/build.sh <unpacked installer of the last release> <output folder> [options for restage.py]
# Needs: mingw64-gcc mingw64-binutils mingw64-nsis python3 (Fedora names)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; OLD="$(realpath "$1")"; OUT="$(realpath -m "$2")"; shift 2
V="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$HERE/../dadsfam_mail/__init__.py")"
grep -q "\"ProductVersion\", \"$V\"" "$HERE/launcher/launcher.rc" || { echo "launcher.rc isn't at version $V"; exit 1; }
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"
python3 "$HERE/restage.py" "$OLD" "$WORK/stage" "$@"
# the start program: "DadsFam Mail.exe" only needs one thing from Python, so its name is enough to link with it
printf 'LIBRARY python315.dll\nEXPORTS\nPy_Main\n' > "$WORK/python.def"
( cd "$WORK" && x86_64-w64-mingw32-dlltool -d python.def -l libpython.a )
cp "$HERE"/launcher/* "$HERE/dadsfam-mail.ico" "$WORK/"
( cd "$WORK" && x86_64-w64-mingw32-windres launcher.rc -O coff -o launcher.res )
x86_64-w64-mingw32-gcc -O2 -s -municode -mwindows -Wall -Wl,--stack,8388608 -Wl,--dynamicbase,--nxcompat,--high-entropy-va \
  -o "$WORK/stage/DadsFam Mail.exe" "$WORK/launcher.c" "$WORK/launcher.res" "$WORK/libpython.a" -lshell32 -luser32
( cd "$HERE" && makensis -V2 -DVERSION="$V" -DSTAGE="$WORK/stage" -DOUTFILE="$OUT/DadsFam-Mail-Setup-$V.exe" dadsfam-mail.nsi )
ls -l "$OUT/DadsFam-Mail-Setup-$V.exe"
