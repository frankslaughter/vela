#!/bin/sh
# Starts Vela, the assistant, on the base station. The audio server and the control service
# must already be running (server/start.sh). Ctrl-C stops it.
#
#   assistant/start.sh              # with the language model
#   assistant/start.sh --no-model   # the grammar only, for a quick start
#
# Models load in a few seconds once downloaded. The first start downloads them, which needs
# the internet; after that the assistant runs with none. Requests are logged, one JSON line
# each, in assistant/logs/requests.jsonl.

cd "$(dirname "$0")" || exit 1
PY=../server/.venv/bin/python
[ -x "$PY" ] || { echo "No Python environment at server/.venv. Make one: python3 -m venv server/.venv && server/.venv/bin/pip install -r server/requirements.txt -r assistant/requirements.txt"; exit 1; }
$PY -c "import mlx_whisper, mlx_lm, httpx" 2>/dev/null || { echo "The assistant's packages are missing. Install them: server/.venv/bin/pip install -r assistant/requirements.txt"; exit 1; }
mkdir -p logs data
exec $PY vela_assistant.py "$@"
