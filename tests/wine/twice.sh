#!/bin/bash
# One copy of the app at a time, with the installed Windows version in Wine. Meant for a throwaway container: it starts the
# real app, with whatever settings are in that Wine.    tests/wine/twice.sh <installed app folder>
set -u
APP="$1"; HERE="$(cd "$(dirname "$0")" && pwd)"; LOG="$(dirname "$(dirname "$(dirname "$APP")")")/Local/DadsFam Mail/logs/dadsfam-mail.log"
BAD=0
copies() { pgrep -fx '.*[\\/]DadsFam Mail\.exe( .*)?' | while read -r p; do [ "$(ps -o stat= -p "$p" | cut -c1)" = Z ] || echo "$p"; done; }
check() { if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "WRONG $1: $2, not $3"; BAD=1; fi; }
start() { (cd "$APP" && exec wine "$APP/DadsFam Mail.exe" "$@") >/dev/null 2>&1; }
settle() { for _ in $(seq 60); do [ "$(copies | wc -l)" -le "$1" ] && break; sleep 0.5; done; }
windows() { xdotool search --onlyvisible --name "$1" 2>/dev/null | wc -l; }

start --quit; settle 0
check "nothing runs to begin with" "$(copies | wc -l)" 0
for _ in 1 2 3 4; do start & done; sleep 12; settle 1
check "four starts at the same moment give one copy" "$(copies | wc -l)" 1
FIRST="$(copies)"
start & sleep 4; check "a start later on ends again" "$(copies)" "$FIRST"
start "mailto:thandi@home.example?subject=Twice" & sleep 6
check "an email link goes to the copy that runs" "$(copies)" "$FIRST"
check "… and opens a window to write in" "$(windows 'Twice')" 1
start --safe-drawing & sleep 14; settle 1
check "safe drawing takes its place" "$([ "$(copies)" != "$FIRST" ] && copies | wc -l)" 1
start --quit
check "after --quit it has gone at once" "$(copies | wc -l)" 0

mkdir -p /tmp/twice; mv "$APP/app/launch.py" "$APP/app/launch_real.py"; cp "$HERE/launch.py" "$APP/app/launch.py"; cp "$HERE/twice.py" /tmp/twice/
say() { TRY_LOG="$(winepath -w "/tmp/twice/$1.log" 2>/dev/null)"; TRY_SCRIPT="$(winepath -w /tmp/twice/twice.py 2>/dev/null)"; export TRY_LOG TRY_SCRIPT; }
rm -f /tmp/twice/*.log
(say hang; TRY_ARGS=hang start) & sleep 16
HUNG="$(copies)"
start & sleep 20                                     # asks for 25 s, then shows its question
(say press; TRY_ARGS="press|yes" DFM_SECONDS=80 start); cat /tmp/twice/press.log | grep "says\|pressed\|no box"
sleep 14; settle 1
check "a copy that hangs is closed when you say yes, and a new one opens" "$([ "$(copies)" != "$HUNG" ] && copies | wc -l)" 1
grep -c "hangs now" /tmp/twice/hang.log | sed 's/^/hung: /'
start --quit; mv -f "$APP/app/launch_real.py" "$APP/app/launch.py"
tail -n 60 "$LOG" | grep -i "single\|Traceback\|Error\|answer" | tail -5
echo "$([ "$BAD" = 0 ] && echo "all right" || echo "NOT all right")"; exit "$BAD"
