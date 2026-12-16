#!/bin/sh
# What Vela's launch agents are doing: running or not, since when, and whether the ports answer.
#
#   server/launchd/status.sh

cd "$(dirname "$0")/.." || exit 1
LABEL=${VELA_LABEL:-com.tower3.vela}
eval "$(.venv/bin/python -c 'import control, shlex; s = control.SETTINGS; print("CONTROL_PORT=%s; LIVEKIT_PORT=%s; BOAT=%s" % (s["control_port"], s["livekit_port"], shlex.quote(s["boat_name"])))')" 2>/dev/null
echo "Vela for \"${BOAT:-?}\", agents $LABEL.*"
for svc in livekit control signalk assistant; do
    info=$(launchctl print "gui/$(id -u)/$LABEL.$svc" 2>/dev/null)
    if [ -z "$info" ]; then
        printf '  %-10s not installed\n' "$svc"
        continue
    fi
    pid=$(printf '%s\n' "$info" | awk '/^\tpid = /{print $3}')
    state=$(printf '%s\n' "$info" | awk '/^\tstate = /{print $3}')
    if [ -n "$pid" ]; then
        since=$(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ')
        printf '  %-10s running, pid %s, up %s\n' "$svc" "$pid" "${since:-?}"
    else
        printf '  %-10s %s\n' "$svc" "${state:-not running}"
    fi
done
for pair in "audio server:$LIVEKIT_PORT" "control service:$CONTROL_PORT" "Signal K:3000"; do
    name=${pair%%:*}; port=${pair##*:}
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
        printf '  %s answers on port %s\n' "$name" "$port"
    else
        printf '  %s is NOT listening on port %s\n' "$name" "$port"
    fi
done
echo "  Dashboard: http://$(scutil --get LocalHostName).local:$CONTROL_PORT"
