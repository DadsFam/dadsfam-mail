#!/bin/sh
# Runs one GUI script on a private, invisible screen: its own D-Bus session and its own compositor.
#   tests/run-gui.sh tests/shots.py --out /tmp/pictures
set -e
SIZE="${DFM_SCREEN:-1600x1000}"
NAME="dfm-test-$$"
exec dbus-run-session -- sh -c '
  mutter --headless --wayland --no-x11 --wayland-display "$1" --virtual-monitor "$2" >"${DFM_MUTTER_LOG:-/dev/null}" 2>&1 &
  MUTTER=$!
  trap "kill $MUTTER 2>/dev/null" EXIT INT TERM
  i=0
  while [ ! -S "$XDG_RUNTIME_DIR/$1" ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done
  WAYLAND_DISPLAY="$1"; export WAYLAND_DISPLAY
  GDK_BACKEND=wayland; export GDK_BACKEND
  unset DISPLAY
  shift 2
  python3 "$@"
' sh "$NAME" "$SIZE" "$@"
