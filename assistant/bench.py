"""The Stage 4 test: forty commands, three voices, boat noise, each timed and checked.

Offline, the default, each command is spoken by a macOS voice, mixed with the Stage 2 boat-noise
recording, and run through the same path a request takes after the button is let go: Whisper,
the grammar, the model when the grammar does not match. The transcript, the action, whether it
was the right one, and the time to the reply are logged for each. Live (`--live`), the bench
joins the boat as a phone would, plays each command into its microphone track while marked
asking, and times the reply from the assistant, end to end through the audio server. Live needs
the base station and the assistant running.

  server/.venv/bin/python assistant/bench.py                # offline, grammar and model
  server/.venv/bin/python assistant/bench.py --no-model     # grammar only
  server/.venv/bin/python assistant/bench.py --live         # through LiveKit, assistant must be running
  server/.venv/bin/python assistant/bench.py --snr 6        # noisier; the default is 12 dB

Exit criterion 5: all core commands correct, replies under two seconds, no internet.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

import settings as config
from actions import Action
from grammar import parse_all
from stt import SAMPLE_RATE, Transcriber

HERE = Path(__file__).resolve().parent
NOISE = HERE.parent / "stage2" / "boat-noise.wav"
VOICES = ["Samantha", "Daniel", "Karen"]

# Forty commands: what is said, and the action that must come out. Fields not listed are not checked.
# A list of actions is wanted where one line carries several commands.
COMMANDS: list[tuple[str, dict | list[dict]]] = [
    ("Mute me.", {"tool": "mute", "who": "me"}),
    ("Unmute me.", {"tool": "unmute", "who": "me"}),
    ("Put me on crew.", {"tool": "channel", "channel": "crew"}),
    ("Put me on all.", {"tool": "channel", "channel": "all"}),
    ("Switch me to crew.", {"tool": "channel", "channel": "crew"}),
    ("Who's on?", {"tool": "roster"}),
    ("Log a raised sail.", {"tool": "log", "event": "raised", "species": "sailfish"}),
    ("Raised a sailfish on the right long.", {"tool": "log", "event": "raised", "species": "sailfish", "spread": "right long"}),
    ("Log a bite.", {"tool": "log", "event": "bite"}),
    ("Two bites, wahoo, shotgun.", {"tool": "log", "event": "bite", "species": "wahoo", "count": 2, "spread": "shotgun"}),
    ("Bite on the left short.", {"tool": "log", "event": "bite", "spread": "left short"}),
    ("Got him on.", {"tool": "log", "event": "hookup"}),
    ("Log a hookup, blue marlin.", {"tool": "log", "event": "hookup", "species": "blue marlin"}),
    ("Caught it, released.", {"tool": "log", "event": "catch", "outcome": "released"}),
    ("Leader.", {"tool": "log", "event": "catch"}),
    ("Boated a mahi.", {"tool": "log", "event": "catch", "species": "mahi", "outcome": "boated"}),
    ("Came off.", {"tool": "log", "event": "lost"}),
    ("Lost him.", {"tool": "log", "event": "lost"}),
    ("Log a lost fish, yellowfin.", {"tool": "log", "event": "lost", "species": "yellowfin"}),
    ("Raised a blue marlin on the teaser.", {"tool": "log", "event": "raised", "species": "blue marlin", "spread": "teaser"}),
    ("Three bites on the flat line.", {"tool": "log", "event": "bite", "count": 3, "spread": "flat line"}),
    ("Log a wahoo bite, right short.", {"tool": "log", "event": "bite", "species": "wahoo", "spread": "right short"}),
    ("What's the count?", {"tool": "count"}),
    ("How many today?", {"tool": "count"}),
    ("Scratch that.", {"tool": "undo"}),
    ("Undo.", {"tool": "undo"}),
    ("Never mind.", {"tool": "undo"}),
    ("Make that a wahoo.", {"tool": "correct", "species": "wahoo"}),
    ("That was two.", {"tool": "correct", "count": 2}),
    ("Make that a lost fish.", {"tool": "correct", "event": "lost"}),
    ("Where are we?", {"tool": "position"}),
    ("Mark this spot.", {"tool": "position"}),
    ("Where was the last bite?", {"tool": "last", "event": "bite"}),
    ("Where was the last hookup?", {"tool": "last", "event": "hookup"}),
    ("What can you do?", {"tool": "help"}),
    # Phrasings the grammar does not know, for the model.
    ("I'd like to be muted, please.", {"tool": "mute"}),
    ("Move me over to the crew channel.", {"tool": "channel", "channel": "crew"}),
    ("We just raised a sailfish behind the boat.", {"tool": "log", "event": "raised", "species": "sailfish"}),
    ("How are we doing so far today?", {"tool": "count"}),
    ("Is anybody else on the intercom?", {"tool": "roster"}),
    # Several commands in one line, and setting a total. From the first wrist test, 2026-11-22.
    ("Two sailfish raised, one bite, one caught.", [{"tool": "log", "event": "raised", "species": "sailfish", "count": 2},
                                                    {"tool": "log", "event": "bite", "count": 1},
                                                    {"tool": "log", "event": "catch", "count": 1}]),
    ("Raised a sail, then a bite on the right long.", [{"tool": "log", "event": "raised", "species": "sailfish"},
                                                       {"tool": "log", "event": "bite", "spread": "right long"}]),
    ("Mute me and put me on crew.", [{"tool": "mute", "who": "me"}, {"tool": "channel", "channel": "crew"}]),
    ("Log a bite. Scratch that.", [{"tool": "log", "event": "bite"}, {"tool": "undo"}]),
    ("Fix the count. Only three raised.", {"tool": "adjust", "event": "raised", "count": 3}),
    ("We've had two bites so far.", {"tool": "adjust", "event": "bite", "count": 2}),
    # For the model.
    ("We raised two sails and then hooked one of them.", [{"tool": "log", "event": "raised", "species": "sailfish", "count": 2},
                                                          {"tool": "log", "event": "hookup"}]),
    ("We'll be right back.", {"tool": "unknown"}),
]


def speak(text: str, voice: str, out: Path) -> np.ndarray:
    """The command as 16 kHz mono float32, through the macOS voice, cached on disk."""
    if not out.exists():
        subprocess.run(["say", "-v", voice, "--file-format=WAVE", f"--data-format=LEI16@{SAMPLE_RATE}", "-o", str(out), text], check=True)
    with wave.open(str(out)) as w:
        assert w.getframerate() == SAMPLE_RATE and w.getnchannels() == 1
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def load_noise() -> np.ndarray:
    from scipy.signal import resample_poly
    with wave.open(str(NOISE)) as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            pcm = pcm.reshape(-1, w.getnchannels()).mean(axis=1)
    if rate != SAMPLE_RATE:
        pcm = resample_poly(pcm, SAMPLE_RATE, rate).astype(np.float32)
    return pcm


def mix(speech: np.ndarray, noise: np.ndarray, snr_db: float, offset: int) -> np.ndarray:
    """Speech over noise at the given speech-to-noise ratio, with a quarter second of noise before and after."""
    pad = SAMPLE_RATE // 4
    n = len(speech) + 2 * pad
    start = offset % max(1, len(noise) - n)
    bed = noise[start:start + n].copy()
    s_rms = np.sqrt(np.mean(speech ** 2)) + 1e-9
    n_rms = np.sqrt(np.mean(bed ** 2)) + 1e-9
    bed *= s_rms / n_rms / (10 ** (snr_db / 20))
    out = bed
    out[pad:pad + len(speech)] += speech
    return np.clip(out, -1, 1).astype(np.float32)


def matches(actions: list[Action], want: dict | list[dict]) -> bool:
    wants = want if isinstance(want, list) else [want]
    if len(actions) != len(wants):
        return False
    return all(all(a.to_dict().get(k) == v for k, v in w.items()) for a, w in zip(actions, wants))


class Offline:
    def __init__(self, settings: dict, use_model: bool):
        self.settings = settings
        self.transcriber = Transcriber(settings["assistant"]["stt_model"])
        self.transcriber.warm_up()
        self.brain = None
        if use_model:
            from brain import Brain
            self.brain = Brain(settings["assistant"]["llm_model"])
            self.brain.warm_up()

    def run(self, audio: np.ndarray) -> dict:
        started = time.monotonic()
        text = self.transcriber.transcribe(audio)
        stt = time.monotonic() - started
        actions = parse_all(text, self.settings["channels"]) if text else []
        how, model_s = "grammar", 0.0
        if not actions and text and self.brain is not None:
            t = time.monotonic()
            actions = self.brain.decide(text, {"channels": self.settings["channels"], "requester": "Bench", "people": [], "log": []})
            model_s = time.monotonic() - t
            how = "model"
        return {"heard": text, "actions": actions, "how": how if actions else "none", "stt_s": stt, "model_s": model_s,
                "total_s": time.monotonic() - started}


class Live:
    """A phone made of Python: publishes the command on a microphone track, marked asking, and waits for the reply."""

    def __init__(self, settings: dict, voice: str):
        from livekit import api, rtc
        self.rtc = rtc
        self.settings = settings
        self.identity = f"bench-{voice.lower()}"
        self.name = f"Bench {voice}"
        self.token = (api.AccessToken(settings["api_key"], settings["api_secret"])
                      .with_identity(self.identity).with_name(self.name)
                      .with_grants(api.VideoGrants(room_join=True, room=settings["channels"][0], can_update_own_metadata=True))
                      .to_jwt())
        self.room = rtc.Room()
        self.reply: asyncio.Future | None = None

    async def connect(self) -> None:
        rtc = self.rtc

        @self.room.on("data_received")
        def on_data(packet: rtc.DataPacket):
            if packet.topic == "vela" and self.reply is not None and not self.reply.done():
                self.reply.set_result(json.loads(packet.data))

        await self.room.connect(config.livekit_url(self.settings), self.token)
        self.source = rtc.AudioSource(SAMPLE_RATE, 1)
        track = rtc.LocalAudioTrack.create_audio_track("microphone", self.source)
        await self.room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        await asyncio.sleep(1)  # let the assistant subscribe

    async def run(self, audio: np.ndarray) -> dict:
        rtc = self.rtc
        self.reply = asyncio.get_running_loop().create_future()
        await self.room.local_participant.set_attributes({"asking": "1"})
        await asyncio.sleep(0.3)  # the phone's own delay under the listening cue
        frame_len = SAMPLE_RATE // 100
        pcm = (audio * 32767).astype(np.int16)
        for i in range(0, len(pcm), frame_len):
            chunk = pcm[i:i + frame_len]
            if len(chunk) < frame_len:
                chunk = np.pad(chunk, (0, frame_len - len(chunk)))
            frame = rtc.AudioFrame(chunk.tobytes(), SAMPLE_RATE, 1, frame_len)
            await self.source.capture_frame(frame)
        await self.source.wait_for_playout()
        released = time.monotonic()
        await self.room.local_participant.set_attributes({"asking": ""})
        try:
            reply = await asyncio.wait_for(self.reply, timeout=10)
        except asyncio.TimeoutError:
            reply = {"say": ""}
        return {"heard": "", "actions": [], "how": "live", "stt_s": 0.0, "model_s": 0.0,
                "total_s": time.monotonic() - released, "reply": reply.get("say", "")}

    async def close(self) -> None:
        await self.room.disconnect()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--no-model", action="store_true")
    ap.add_argument("--snr", type=float, default=12.0, help="speech-to-noise ratio in dB")
    ap.add_argument("--voices", default=",".join(VOICES))
    ap.add_argument("--only", type=int, default=0, help="run only the first N commands")
    args = ap.parse_args()

    settings = config.load()
    voices = args.voices.split(",")
    commands = COMMANDS[: args.only] if args.only else COMMANDS
    noise = load_noise()
    clips = HERE / "data" / "bench-clips"
    clips.mkdir(parents=True, exist_ok=True)
    out = HERE / "logs" / f"bench-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    runner = None if args.live else Offline(settings, use_model=not args.no_model)
    rows = []
    for voice in voices:
        live = None
        if args.live:
            live = Live(settings, voice)
            await live.connect()
        for i, (text, want) in enumerate(commands):
            speech = speak(text, voice, clips / f"{voice}-{i:02d}.wav")
            audio = mix(speech, noise, args.snr, offset=(i * 7 + len(voice)) * SAMPLE_RATE)
            result = await live.run(audio) if live else runner.run(audio)
            actions = result.pop("actions", [])
            row = {"voice": voice, "said": text, "want": want, **result,
                   "actions": [a.to_dict() for a in actions],
                   "ok": matches(actions, want) if not args.live else bool(result.get("reply"))}
            rows.append(row)
            with open(out, "a") as f:
                f.write(json.dumps(row) + "\n")
            mark = "ok " if row["ok"] else "MISS"
            shown = row["actions"][0] if len(row["actions"]) == 1 else (row["actions"] or row.get("reply", ""))
            print(f"{mark} {voice:9} {text!r:45} heard {row['heard']!r:45} -> {shown} "
                  f"({row['how']}, {row['total_s']:.2f} s)")
        if live:
            await live.close()

    ok = sum(r["ok"] for r in rows)
    times = sorted(r["total_s"] for r in rows)
    print()
    print(f"{ok}/{len(rows)} right. Reply time: median {statistics.median(times):.2f} s, "
          f"slowest {times[-1]:.2f} s, over two seconds: {sum(t > 2 for t in times)}.")
    for voice in voices:
        vs = [r for r in rows if r["voice"] == voice]
        print(f"  {voice}: {sum(r['ok'] for r in vs)}/{len(vs)}")
    print(f"Log: {out}")


if __name__ == "__main__":
    asyncio.run(main())
