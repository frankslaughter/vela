#!/bin/sh
# Installs Vela as the base station's launch agents: started at login, started again when one stops.
#
#   server/launchd/install.sh              # the audio server, the control service, Signal K, the assistant
#   server/launchd/install.sh --no-model   # the assistant with the grammar only, for a slow Mac
#   server/launchd/uninstall.sh            # takes them out again
#   server/launchd/status.sh               # what is running
#
# Run it again after editing settings.toml, or after moving the folder: it rewrites the agents and
# restarts everything. The agents live in ~/Library/LaunchAgents and run as this user, so the Mac
# must log this user in by itself after a power cut: see docs/runbook.md.
#
# VELA_SETTINGS, if set, is passed on to every service, and VELA_LABEL names the agents (the default
# is com.tower3.vela), so a spare base station can be installed beside the real one for a test.

set -e
cd "$(dirname "$0")/.."
ROOT=$(cd .. && pwd)
LABEL=${VELA_LABEL:-com.tower3.vela}
AGENTS="$HOME/Library/LaunchAgents"
ASSISTANT_ARGS=""
[ "$1" = "--no-model" ] && ASSISTANT_ARGS="<string>--no-model</string>"

command -v livekit-server >/dev/null 2>&1 || { echo "livekit-server is not installed (brew install livekit)."; exit 1; }
[ -x .venv/bin/uvicorn ] || { echo "No Python environment at server/.venv; see docs/runbook.md."; exit 1; }
# launchd gives agents a bare PATH; the tools' own folders are written into each agent.
TOOL_PATH="$(dirname "$(command -v livekit-server)"):/usr/bin:/bin:/usr/sbin:/sbin"
command -v node >/dev/null 2>&1 && TOOL_PATH="$(dirname "$(command -v node)"):$TOOL_PATH"

eval "$(.venv/bin/python -c 'import control, shlex; s = control.SETTINGS; print("CONTROL_PORT=%s; LIVEKIT_PORT=%s; BOAT=%s" % (s["control_port"], s["livekit_port"], shlex.quote(s["boat_name"])))')"

# Anything of ours already installed is stopped first, so its ports are free for the check below.
for svc in livekit control signalk assistant; do
    launchctl bootout "gui/$(id -u)/$LABEL.$svc" 2>/dev/null || true
done
sleep 1
for port in "$LIVEKIT_PORT" "$CONTROL_PORT"; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
        echo "Port $port is in use: Vela is running in a terminal (server/start.sh). Stop it with Ctrl-C, then run this again."
        exit 1
    fi
done

mkdir -p "$AGENTS" logs ../assistant/logs
settings_env=""
[ -n "$VELA_SETTINGS" ] && settings_env="<key>VELA_SETTINGS</key><string>$VELA_SETTINGS</string>"

write_agent() {  # name, working directory, log file, program arguments (already as <string> elements)
    cat > "$AGENTS/$LABEL.$1.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL.$1</string>
  <key>ProgramArguments</key><array>$4</array>
  <key>WorkingDirectory</key><string>$2</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardOutPath</key><string>$3</string>
  <key>StandardErrorPath</key><string>$3</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$TOOL_PATH</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <key>HOME</key><string>$HOME</string>
    $settings_env
  </dict>
</dict>
</plist>
PLIST
}

write_agent livekit   "$ROOT/server"    "$ROOT/server/logs/livekit.log"      "<string>$ROOT/server/launchd/livekit.sh</string>"
write_agent control   "$ROOT/server"    "$ROOT/server/logs/control.log"      "<string>$ROOT/server/launchd/control.sh</string>"
write_agent signalk   "$ROOT/server"    "$ROOT/server/logs/signalk.log"      "<string>$ROOT/server/launchd/signalk.sh</string>"
write_agent assistant "$ROOT/assistant" "$ROOT/assistant/logs/assistant.log" "<string>$ROOT/assistant/start.sh</string>$ASSISTANT_ARGS"

for svc in livekit control signalk assistant; do
    launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.$svc.plist"
done

echo "Vela is installed for \"$BOAT\" and starting. It starts again at every login and whenever a part stops."
echo "  Dashboard: http://$(scutil --get LocalHostName).local:$CONTROL_PORT"
echo "  Logs: server/logs/livekit.log, control.log, signalk.log; assistant/logs/assistant.log"
echo "  What is running: server/launchd/status.sh. Take it out: server/launchd/uninstall.sh."
