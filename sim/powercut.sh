#!/bin/sh
# The Stage 7 power-cut rehearsal without pulling a plug: kills every part of the base station at
# once, the way a power cut would, and watches launchd bring them back and the phones rejoin.
#
#   sim/powercut.sh                  # Vela must be installed as launch agents (server/launchd/install.sh)
#   VELA_LABEL=... sim/powercut.sh   # the spare base station's agents
#
# It stops only the agents named by VELA_LABEL (the default is com.tower3.vela), by their process
# ids as launchd reports them. Then it waits for the audio server and the control service to answer
# again, and prints the roster before and after, so the phones that rejoined can be read off.
#
# The real test, with the plug, is in docs/runbook.md: the Mac must also come back up and log in by itself.

cd "$(dirname "$0")/../server" || exit 1
LABEL=${VELA_LABEL:-com.tower3.vela}
eval "$(.venv/bin/python -c 'import control; s = control.SETTINGS; print("CONTROL_PORT=%s; LIVEKIT_PORT=%s" % (s["control_port"], s["livekit_port"]))')" || exit 1

aboard() { curl -s "http://127.0.0.1:$CONTROL_PORT/api/roster" | .venv/bin/python -c '
import json, sys
d = json.load(sys.stdin)
print(", ".join(p["name"] + " on " + c["name"] for c in d.get("channels", []) for p in c["people"] if not p.get("voice")) or "nobody")' 2>/dev/null || echo "no answer"; }

echo "Before: $(aboard)"
pids=""
for svc in livekit control signalk assistant; do
    pid=$(launchctl print "gui/$(id -u)/$LABEL.$svc" 2>/dev/null | awk '/^\tpid = /{print $3}')
    [ -n "$pid" ] && pids="$pids $pid"
done
[ -n "$pids" ] || { echo "Nothing of $LABEL.* is running; install it first."; exit 1; }
# The wrappers' children too (LiveKit itself, caffeinate), so nothing of the old run lingers.
children=$(pgrep -P $(echo $pids | tr ' ' ',') 2>/dev/null | tr '\n' ' ')
echo "Power cut at $(date '+%H:%M:%S'): killing$pids $children"
kill -9 $pids $children 2>/dev/null
cut=$(date +%s)

until curl -s -o /dev/null "http://127.0.0.1:$LIVEKIT_PORT/" && curl -s -o /dev/null "http://127.0.0.1:$CONTROL_PORT/api/info"; do
    sleep 1
    [ $(( $(date +%s) - cut )) -gt 120 ] && { echo "The base station did not come back in two minutes."; exit 1; }
done
echo "Back at $(date '+%H:%M:%S'), $(( $(date +%s) - cut )) s after the cut."
sleep 20
echo "After:  $(aboard)"
launchd/status.sh 2>/dev/null | sed 's/^/  /'
