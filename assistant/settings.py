"""The assistant's settings: the shared `server/settings.toml`, plus an `[assistant]` table of its own.

Everything changeable lives in that one file, as the plan says. The assistant reads the boat's
name, the assistant's name, the channels and the audio server's address and keys from it, and
takes its models from the `[assistant]` table, with defaults here when the table is missing.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `VELA_SETTINGS` points at another file, as it does for the control service: a spare base station for testing.
SETTINGS_PATH = Path(os.environ.get("VELA_SETTINGS", HERE.parent / "server" / "settings.toml"))

DEFAULTS = {
    # Speech to text, an MLX port of Whisper. The turbo model is the accurate one that still
    # answers in well under a second on Apple silicon; "mlx-community/whisper-small-mlx" is faster.
    "stt_model": "mlx-community/whisper-large-v3-turbo",
    # The local language model, only consulted when the grammar does not match. 8B class on the
    # MacBook, as the plan says; the 30B class arrives with the Mac mini.
    "llm_model": "mlx-community/Llama-3.1-8B-Instruct-4bit",
    # Signal K, when it is running (Stage 5). The assistant asks it for the position.
    "signalk_url": "http://127.0.0.1:3000",
    # The fishing log. A path relative to this folder.
    "log_db": "data/fishlog.sqlite",
    # Crew names the recognizer should expect, besides those on the roster.
    "crew_names": [],
    # The spotter: which channels it listens to for the crew's calls, how long a spotted entry stays
    # provisional before it is confirmed, the species assumed when none is said, and where clips go.
    "spotter_channels": ["crew"],
    "spotter_confirm_minutes": 3,
    "target_species": "sailfish",
    "clips_dir": "data/clips",
    # The fight tracker: who gets its one question, and where the 1 Hz track is kept.
    "captain": "",
    "track_dir": "data/track",
    "backdown_unlogged_minutes": 30,
    # The grammar logs every transcript, the action and the timing here, relative to this folder.
    "log_dir": "logs",
}


def load(path: Path = SETTINGS_PATH) -> dict:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    livekit = raw.get("livekit", {})
    control = raw.get("control", {})
    assistant = {**DEFAULTS, **raw.get("assistant", {})}
    return {
        "boat_name": raw.get("boat_name", "Unnamed Boat"),
        "assistant_name": raw.get("assistant_name", "Vela"),
        "channels": raw.get("channels", ["all", "crew"]),
        "control_port": control.get("port", 7890),
        "livekit_port": livekit.get("port", 7880),
        "api_key": livekit.get("api_key", "devkey"),
        "api_secret": livekit.get("api_secret", "secret"),
        "assistant": assistant,
    }


def livekit_url(settings: dict) -> str:
    return f"ws://127.0.0.1:{settings['livekit_port']}"


def control_url(settings: dict) -> str:
    return f"http://127.0.0.1:{settings['control_port']}"
