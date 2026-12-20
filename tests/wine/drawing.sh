#!/bin/bash
# How the window is drawn on Windows (drawing.py, drawprobe.py), with the installed Windows version in Wine. Meant for a
# throwaway container: it starts the real app with the settings in that Wine, and removes its drawing marks.
#   tests/wine/drawing.sh <installed app folder>
# The drawing test is made to crash, hang or say it worked (DFM_PROBE_TEST), and the app itself is ended hard, the way a
# graphics driver would take it down. Whatever happens, the main window has to open. In Wine there's no DirectComposition,
# so without help GTK can't draw with the graphics card at all: its OpenGL even crashes there, for real.
# What the app itself has drawn without trouble (also 2.0.0, before the update) is used again without a test.
set -u
APP="$1"; USERS="$(dirname "$(dirname "$(dirname "$APP")")")"
CFG="$USERS/Roaming/DadsFam Mail"; LOG="$USERS/Local/DadsFam Mail/logs/dadsfam-mail.log"
BAD=0
copies() { pgrep -fx '.*[\\/]DadsFam Mail\.exe( .*)?' | while read -r p; do [ "$(ps -o stat= -p "$p" | cut -c1)" = Z ] || echo "$p"; done; }
check() { if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "WRONG $1: $2, not $3"; BAD=1; fi; }
start() { (cd "$APP" && exec wine "$APP/DadsFam Mail.exe" "$@") >/dev/null 2>&1; } 2>/dev/null      # (no "Killed" notes)
wait_for() { for _ in $(seq "$1"); do eval "$2" && return 0; sleep 1; done; return 1; }
trial_way() { grep -o 'vulkan\|gl' "$CFG/drawing-trial" 2>/dev/null || echo "-"; }
main_window() { xdotool search --onlyvisible --name '^DadsFam Mail( \([0-9]+ unread\))?$' 2>/dev/null | wc -l; }
wait_window() { for _ in $(seq "${1:-90}"); do [ "$(main_window)" -ge 1 ] && return 0; sleep 1; done; return 1; }
settle() { for _ in $(seq 60); do [ "$(copies | wc -l)" -le "$1" ] && break; sleep 0.5; done; }
quit() { start --quit; settle 0; }
fresh() { quit; rm -f "$CFG/drawing.json" "$CFG/drawing-trial" "$CFG/drawing-fast-failed" "$CFG/drawing-test.log"; }
said() { grep -a "| in use:" "$LOG" | tail -1 | sed 's/^drawing: //; s/ | in use:.*//'; }
probe() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["probes"].get(sys.argv[2], {}).get("result", "-"))' "$CFG/drawing.json" "$1" 2>/dev/null; }
crashed() { python3 -c 'import json, sys; c = json.load(open(sys.argv[1]))["crashed"]; print(",".join(sorted({w for v in c.values() for w in v})) or "-")' "$CFG/drawing.json" 2>/dev/null; }
mark() { python3 -c 'import json, sys; m = json.load(open(sys.argv[1])); print(m.get(sys.argv[2]))' "$CFG/drawing-fast-failed" "$1" 2>/dev/null || echo "-"; }
good() { python3 -c 'import json, sys; g = json.load(open(sys.argv[1]))["good"]; print(",".join(sorted(v["way"] + (" as 2.0.0" if v.get("as_2_0") else "") for v in g.values())) or "-")' "$CFG/drawing.json" 2>/dev/null || echo "-"; }
tests() { cat "$CFG/drawing-test.log" 2>/dev/null | grep -c '^--- ended'; }
last_version() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["settings"].get("last_version"))' "$CFG/config.json" 2>/dev/null || echo "-"; }
KEEP="$CFG/config.json.before-drawing-test"
restore_config() { if [ -f "$KEEP" ]; then cp "$KEEP" "$CFG/config.json"; else rm -f "$CFG/config.json"; fi; }
used_2_0_0() {      # 2.0.0 was used here last, with Fast drawing (its own settings file says so)
  python3 -c 'import json, sys
try:
    c = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    c = {}
c.setdefault("settings", {}).update(last_version="2.0.0", renderer="auto")
json.dump(c, open(sys.argv[1], "w"))' "$CFG/config.json"; }
mkdir -p "$CFG"; rm -f "$KEEP"
[ -f "$CFG/config.json" ] && cp "$CFG/config.json" "$KEEP"
pkill -9 -f 'DadsFam Mail\.exe'; settle 0                  # nothing of an earlier run may still be running
# a program that crashes ends at once, as on Windows, instead of waiting behind Wine's crash window
wine reg add 'HKCU\Software\Wine\WineDbg' /v ShowCrashDialog /t REG_DWORD /d 0 /f >/dev/null 2>&1

fresh
(DFM_PROBE_TEST="vulkan:crash,gl:hang@display" start &); wait_window 120
check "the test crashes with Vulkan and hangs with OpenGL: the window opens anyway" "$(main_window)" 1
check "… one copy of the app runs" "$(copies | wc -l)" 1
check "… the Vulkan test crashed" "$(probe vulkan)" crashed
check "… the OpenGL test hung, and was stopped" "$(probe gl)" hung
check "… so it draws the safe way" "$(said)" "safe - the graphics card didn't work here"
check "… and going back to 2.0.0 would stay safe" "$(mark asked)" False
quit
SIZE="$(stat -c %s "$CFG/drawing-test.log")"
(start &); wait_window 60
check "the second start tests nothing again" "$(stat -c %s "$CFG/drawing-test.log")" "$SIZE"
check "… and draws the same way" "$(said)" "safe - the graphics card didn't work here"

fresh
(DFM_PROBE_TEST="*:pretend" start &); wait_window 90
check "a test that went well: that way is used" "$(said)" "fast vulkan -"
check "… and a mark stays while it draws" "$(trial_way)" vulkan
sleep 8
pkill -9 -f 'DadsFam Mail\.exe'; settle 0                       # what a driver crash does to the app
check "the app was ended hard: its mark stays behind" "$([ -f "$CFG/drawing-trial" ] && echo there)" there
# OpenGL then works in its test (it says so), but in Wine GTK's OpenGL really crashes in the app itself
(DFM_PROBE_TEST="*:pretend" start &); wait_for 90 '[ "$(trial_way)" = gl ]'
check "the next start moves on to OpenGL" "$(trial_way)" gl
check "… Vulkan is written down as crashed" "$(crashed)" vulkan
check "… and says why in the log" "$(grep -ac 'Vulkan closed unexpectedly last time' "$LOG" | sed 's/^[1-9][0-9]*$/yes/')" yes
check "… the 2.0.0 mark says which way" "$(mark option)" vulkan
wait_for 90 '[ "$(copies | wc -l)" = 0 ]'
check "… GTK's OpenGL crashes the app for real in Wine, before its window is up" "$(copies | wc -l)/$(main_window)" 0/0
check "… and leaves its mark" "$(trial_way)" gl
(DFM_PROBE_TEST="*:pretend" start &); wait_window 90
check "the start after that: the window opens, the safe way" "$(said)" "safe - the graphics card didn't work here"
check "… both written down" "$(crashed)" gl,vulkan
check "… and says why in the log" "$(grep -ac 'OpenGL crashed while starting last time' "$LOG" | sed 's/^[1-9][0-9]*$/yes/')" yes
check "… nothing was tested again" "$(grep -c '^--- ended' "$CFG/drawing-test.log")" 2
quit

fresh
used_2_0_0
(DFM_PROBE_TEST="*:crash" start &); wait_window 120        # (a test would crash now)
check "2.0.0 drew fast here and never crashed: the window opens" "$(main_window)" 1
check "… with 2.0.0's way (Vulkan), and no test at all" "$(said)/$(tests)" "fast vulkan -/0"
check "… just as 2.0.0 did, the log says" "$(grep -ac 'in 2.0.0), so it is used just as 2.0.0 did' "$LOG" | sed 's/^[1-9][0-9]*$/yes/')" yes
check "… and from now on it counts as working here" "$(good)" "vulkan as 2.0.0"
quit
(DFM_PROBE_TEST="*:crash" start &); wait_window 90
check "… also at the next start, with 2.1.0 the last version used" "$(said)/$(tests)/$(last_version)" "fast vulkan -/0/2.1.0"
sleep 8
pkill -9 -f 'DadsFam Mail\.exe'; settle 0                       # and then it crashes after all
(DFM_PROBE_TEST="*:pretend" start &); wait_for 90 '[ "$(trial_way)" = gl ]'
check "a crash beats what worked before: OpenGL is tested, and used" "$(tests)/$(trial_way)" 1/gl
check "… Vulkan no longer counts as working here" "$(good)/$(crashed)" "-/vulkan"
wait_for 90 '[ "$(copies | wc -l)" = 0 ]'                         # (GTK's OpenGL crashes for real in Wine)
restore_config

fresh
used_2_0_0
echo '{"when": 1797000000, "version": "2.0.0", "count": 1, "retry": false, "asked": false}' > "$CFG/drawing-fast-failed"
(DFM_PROBE_TEST="*:pretend" start &); wait_for 90 '[ "$(trial_way)" = gl ]'
check "2.0.0 went safe after a crash: Vulkan isn't tried again, OpenGL is" "$(trial_way)" gl
check "… only OpenGL was tested" "$(probe vulkan)/$(probe gl)" "-/ok"
check "… Vulkan is written down as crashed in 2.0.0" "$(crashed)" vulkan
wait_for 90 '[ "$(copies | wc -l)" = 0 ]'
(DFM_PROBE_TEST="*:pretend" start --safe-drawing &); wait_window 90
check "the safe drawing shortcut: safe" "$(said)" "safe - started in safe mode"
quit
(DFM_PROBE_TEST="*:pretend" start &); wait_window 90
check "… and it stays safe after that" "$(said)" "safe - started in safe mode"
quit
restore_config

fresh
(start &); wait_window 120
check "without help in Wine: the window opens" "$(main_window)" 1
check "… Vulkan isn't there (no DirectComposition)" "$(probe vulkan)" unavailable
check "… GTK's OpenGL crashes for real, in the test only" "$(probe gl)" crashed
check "… so it draws the safe way" "$(said)" "safe - the graphics card didn't work here"
check "… one copy" "$(copies | wc -l)" 1
quit
check "nothing is left running" "$(copies | wc -l)" 0
restore_config; rm -f "$KEEP"
grep -a "drawing: test of" "$LOG" | tail -3
echo "$([ "$BAD" = 0 ] && echo "all right" || echo "NOT all right")"; exit "$BAD"
