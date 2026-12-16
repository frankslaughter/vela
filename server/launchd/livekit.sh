#!/bin/sh
# Runs the audio server for Vela, and starts it again when it stops or when the Mac's address changes.
#
#   server/launchd/livekit.sh        # from a launch agent (install.sh) or from start.sh
#
# LiveKit learns the Mac's addresses once, when it starts, and tells the phones to send audio to
# them. When the base station moves to another network, or the boat's Wi-Fi comes up after the Mac
# has booted, those addresses are wrong and every phone is deaf. So this script looks at the Mac's
# Ethernet and Wi-Fi addresses every few seconds and restarts LiveKit when they change. The phones
# lose the boat for a few seconds and rejoin by themselves.
#
# Ports and keys come from settings.toml (or the file VELA_SETTINGS names). The Mac is kept awake
# while this runs. Ctrl-C, or launchd stopping the agent, stops LiveKit too.

cd "$(dirname "$0")/.." || exit 1

CONFIG=$(.venv/bin/python - <<'PY'
import control
s = control.SETTINGS
if s["livekit_udp_port_range"]:
    first, last = s["livekit_udp_port_range"]
    udp = f"  port_range_start: {first}\n  port_range_end: {last}\n"
else:
    udp = f"  udp_port: {s['livekit_udp_port']}\n"
# --dev would log every packet at debug level, which over a season fills the disk: info is enough.
print(f"port: {s['livekit_port']}\nrtc:\n  tcp_port: {s['livekit_tcp_port']}\n{udp}keys:\n  {s['api_key']}: {s['api_secret']}\nlogging:\n  level: info\n")
PY
) || { echo "Could not read settings.toml."; exit 1; }

# The Mac's addresses on its wired and wireless interfaces, as one line. A test can point
# VELA_ADDRESSES_CMD at a command of its own to make the address "change" without touching the network.
addresses() {
    if [ -n "$VELA_ADDRESSES_CMD" ]; then
        sh -c "$VELA_ADDRESSES_CMD"
    else
        ifconfig 2>/dev/null | awk '/^[a-z]/ { iface = $1 } $1 == "inet" && iface ~ /^(en|bridge)/ { print $2 }' | sort | tr '\n' ' '
    fi
}

LIVEKIT=
AWAKE=
stop_all() {
    trap - INT TERM EXIT
    kill $LIVEKIT $AWAKE 2>/dev/null
    wait 2>/dev/null
}
trap 'stop_all; echo "LiveKit stopped."; exit 0' INT TERM
trap stop_all EXIT

if command -v caffeinate >/dev/null 2>&1; then
    caffeinate -i &
    AWAKE=$!
fi

was=$(addresses)
while :; do
    livekit-server --dev --bind 0.0.0.0 --config-body "$CONFIG" &
    LIVEKIT=$!
    echo "$(date '+%H:%M:%S') LiveKit started (pid $LIVEKIT) with the Mac at: ${was:-no address yet}"
    while kill -0 "$LIVEKIT" 2>/dev/null; do
        sleep 3
        now=$(addresses)
        if [ "$now" != "$was" ]; then
            was=$now
            if [ -n "$now" ]; then
                echo "$(date '+%H:%M:%S') The Mac's address changed to: $now. Restarting LiveKit so the phones can find it."
                kill "$LIVEKIT" 2>/dev/null
                wait "$LIVEKIT" 2>/dev/null
            else
                echo "$(date '+%H:%M:%S') The Mac has no network address. LiveKit restarts when it has one again."
            fi
        fi
    done
    wait "$LIVEKIT" 2>/dev/null
    echo "$(date '+%H:%M:%S') LiveKit is not running. Starting it again in 2 s."
    sleep 2
done
