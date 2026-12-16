#!/bin/sh
# Runs the control service for Vela: Bonjour, join tickets, the roster and dashboard, the log page.
#
#   server/launchd/control.sh        # from a launch agent (install.sh); start.sh runs uvicorn itself
#
# The port comes from settings.toml (or the file VELA_SETTINGS names).

cd "$(dirname "$0")/.." || exit 1
# Each seat on the audio server opens some twenty sockets; the terminal's default of 256 ran out.
ulimit -n 4096 2>/dev/null
PORT=$(.venv/bin/python -c 'import control; print(control.SETTINGS["control_port"])') || exit 1
mkdir -p logs
exec .venv/bin/uvicorn control:app --host 0.0.0.0 --port "$PORT" --no-access-log
