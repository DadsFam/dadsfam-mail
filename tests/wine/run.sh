#!/bin/bash
# Runs a test with the installed Windows version, in Wine on an invisible screen. Meant for a throwaway container.
#   tests/wine/run.sh <installed app folder> <seconds> tests/gui_windows.py [what goes with it ...]
# DFM_FONT="Selawik 9": the letters of the app. Wine draws some letters of its own Tahoma only half. Selawik is Microsoft's
# free font with the sizes of Segoe UI, the one in Windows; put its files in the Fonts folder of Wine first.
set -u
APP="$1"; SECS="$2"; SCRIPT="$(realpath "$3")"; shift 3
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COPY="${TRY_COPY:-/tmp/dfm-try}"; LOG="$(mktemp)"
rm -rf "$COPY"; cp -r "$APP" "$COPY"
mv "$COPY/app/launch.py" "$COPY/app/launch_real.py"; cp "$ROOT/tests/wine/launch.py" "$COPY/app/launch.py"
cp -r "$ROOT/tests" "$COPY/app/"; find "$COPY/app" -name __pycache__ -prune -exec rm -rf {} +
[ -d "$COPY/lib/python/unittest" ] || cp -r "$(python3 -c 'import os, unittest; print(os.path.dirname(unittest.__file__))')" "$COPY/app/"
if [ -z "${DFM_TEST_CERT:-}" ]; then
  mkdir -p "$COPY/cert"; openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=DNS:localhost,IP:127.0.0.1 -keyout "$COPY/cert/key.pem" -out "$COPY/cert/cert.pem" 2>/dev/null
  export DFM_TEST_CERT; DFM_TEST_CERT="$(winepath -w "$COPY/cert" 2>/dev/null)"
fi
ARGS=""; for a in "$@"; do case "$a" in /*) a="$(winepath -w "$a" 2>/dev/null)";; esac; ARGS="$ARGS|$a"; done
export TRY_LOG TRY_SCRIPT TRY_ARGS="$ARGS" DFM_SECONDS="$SECS" GSK_RENDERER="${GSK_RENDERER:-cairo}"
TRY_LOG="$(winepath -w "$LOG" 2>/dev/null)"; TRY_SCRIPT="$(winepath -w "$COPY/app/tests/${SCRIPT#"$ROOT"/tests/}" 2>/dev/null)"
cd "$COPY" && timeout $((SECS + 30)) wine "DadsFam Mail.exe" >/dev/null 2>&1; code=$?
cat "$LOG"; rm -f "$LOG"; echo "exit $code"
