"""Writes the transcript of a recorded session. The control service runs this when a recording stops.

    server/.venv/bin/python assistant/transcribe_session.py server/sessions/2026-12-17-101500

Each person was recorded on a track of their own, so who said what is known and not guessed. The
quiet between words is cut away first: Whisper makes things up when handed silence. When two people
stand together each microphone hears both, so a line that turns up on both tracks at once is kept
only from the louder one.
"""

from __future__ import annotations

import argparse
import json
import sys
import wave
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stt import LOGPROB_BELOW, NO_SPEECH_ABOVE, SAMPLE_RATE, Transcriber  # noqa: E402

FRAME = SAMPLE_RATE // 50     # 20 ms
ABOVE_FLOOR_DB = 9.0          # speech is this far above the quiet between words
QUIETEST_SPEECH_DB = -55.0    # and never fainter than this
JOIN_SECONDS = 0.8            # a pause shorter than this stays inside one line
ROOM_SECONDS = 0.25           # kept either side of the words
MIN_SECONDS = 0.3             # shorter is a click
MAX_SECONDS = 28.0            # Whisper's window is 30 s; longer is cut at its quietest moment
SAME_WORDS = 0.7              # two lines this alike, at the same time, are one voice on two microphones


def speech_spans(audio: np.ndarray) -> list[tuple[int, int]]:
    """The stretches with speech in them, as sample positions."""
    n = len(audio) // FRAME
    if n == 0:
        return []
    levels = 20 * np.log10(np.sqrt(np.mean(audio[: n * FRAME].reshape(n, FRAME) ** 2, axis=1)) + 1e-9)
    sounding = levels[levels > -80]  # digital silence is not a floor to measure from
    if sounding.size == 0:
        return []
    floor = float(np.percentile(sounding, 15))
    # Where a person hardly pauses, the 15th percentile is already speech: never ask for more than -40 dB.
    threshold = min(max(floor + ABOVE_FLOOR_DB, QUIETEST_SPEECH_DB), -40.0)
    loud = np.flatnonzero(np.convolve(levels, np.ones(3) / 3, mode="same") > threshold)
    if loud.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(loud) > JOIN_SECONDS * 50)
    spans = []
    for first, last in zip(np.r_[loud[0], loud[breaks + 1]], np.r_[loud[breaks], loud[-1]] + 1):
        if last - first < MIN_SECONDS * 50:
            continue
        most = int(MAX_SECONDS * 50)
        while last - first > most:
            half = first + most // 2
            cut = half + int(np.argmin(levels[half:first + most]))
            spans.append((int(first), cut))
            first = cut
        spans.append((int(first), int(last)))
    room = int(ROOM_SECONDS * SAMPLE_RATE)
    return [(max(0, a * FRAME - room), min(len(audio), b * FRAME + room)) for a, b in spans]


def words_in(transcriber: Transcriber, audio: np.ndarray, prompt: str) -> str:
    segments = transcriber._run(audio, prompt).get("segments") or []
    kept = [s["text"].strip() for s in segments
            if s.get("no_speech_prob", 0.0) <= NO_SPEECH_ABOVE and s.get("avg_logprob", 0.0) >= LOGPROB_BELOW]
    text = " ".join(kept).strip()
    return "" if text and text in prompt else text


def drop_echoes(lines: list[dict]) -> list[dict]:
    """One voice heard by two microphones: keeps the louder."""
    def plain(text: str) -> str:
        return "".join(c for c in text.lower() if c.isalnum() or c == " ")

    dropped = set()
    for i, a in enumerate(lines):
        for j in range(i + 1, len(lines)):
            b = lines[j]
            if b["began"] > a["ended"]:
                break
            if a["identity"] == b["identity"]:
                continue
            if SequenceMatcher(None, plain(a["text"]), plain(b["text"])).ratio() >= SAME_WORDS:
                dropped.add(i if a["level"] < b["level"] else j)
    return [line for i, line in enumerate(lines) if i not in dropped]


def clock(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M:%S")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    folder: Path = args.folder

    chunks = []
    if (folder / "chunks.jsonl").exists():
        for row in (folder / "chunks.jsonl").read_text().splitlines():
            try:
                chunks.append(json.loads(row))
            except json.JSONDecodeError:
                pass
    info = json.loads((folder / "session.json").read_text())
    names = sorted({c["name"] for c in chunks})

    lines = []
    if chunks:
        try:
            transcriber = Transcriber(args.model)
        except ImportError:
            sys.exit("The speech model's packages are missing: server/.venv/bin/pip install -r assistant/requirements.txt")
        prompt = f"{' and '.join(names)} are talking."
        for chunk in chunks:
            try:
                with wave.open(str(folder / chunk["file"]), "rb") as f:
                    audio = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(np.float32) / 32768
            except (FileNotFoundError, EOFError, wave.Error):
                continue
            for a, b in speech_spans(audio):
                piece = audio[a:b]
                text = words_in(transcriber, piece, prompt)
                if text:
                    lines.append({"began": chunk["began"] + a / SAMPLE_RATE, "ended": chunk["began"] + b / SAMPLE_RATE,
                                  "identity": chunk["identity"], "name": chunk["name"], "channel": chunk["channel"],
                                  "level": float(np.sqrt(np.mean(piece ** 2))), "text": text})
    lines = drop_echoes(sorted(lines, key=lambda x: x["began"]))

    started, ended = info.get("started"), info.get("ended")
    several = len({line["channel"] for line in lines}) > 1
    out = [f"# Transcript, {datetime.fromtimestamp(started).strftime('%Y-%m-%d')}", "",
           f"{clock(started)} to {clock(ended)}. Recorded: {', '.join(names) or 'nobody'}.",
           "Written by the Mac from each person's microphone. Expect some wrong words.", ""]
    for line in lines:
        where = f" ({line['channel']})" if several else ""
        out += [f"**{clock(line['began'])} {line['name']}{where}:** {line['text']}", ""]
    if not lines:
        out += ["No speech was found.", ""]
    (folder / "transcript.md").write_text("\n".join(out))


if __name__ == "__main__":
    main()
