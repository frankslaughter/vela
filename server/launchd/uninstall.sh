#!/bin/sh
# Stops Vela's launch agents and removes them. The Mac then runs nothing of Vela's at login.
#
#   server/launchd/uninstall.sh

LABEL=${VELA_LABEL:-com.tower3.vela}
any=0
for svc in livekit control signalk assistant; do
    plist="${HOME:?}/Library/LaunchAgents/$LABEL.$svc.plist"
    if [ -f "$plist" ]; then
        launchctl bootout "gui/$(id -u)/$LABEL.$svc" 2>/dev/null
        rm -f "$plist"
        any=1
    fi
done
# The audio server's wrapper looks up every three seconds and then stops LiveKit: give it that long.
tries=0
while [ "$tries" -lt 20 ] && launchctl print "gui/$(id -u)" 2>/dev/null | grep -q "$LABEL\."; do
    sleep 0.5
    tries=$((tries + 1))
done
[ "$any" = 1 ] && echo "Vela's launch agents are stopped and removed." || echo "Vela was not installed as launch agents."
