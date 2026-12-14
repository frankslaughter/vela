"""The Stage 5 test: two voices read a scripted fishing day over the crew channel, with the boat noise.

Each voice joins the boat as a phone would and streams, without a break, the Stage 2 boat noise
with its lines of the script mixed in at the bench's speech-to-noise ratio. The assistant must be
running: its spotter cuts the talk into utterances, matches the crew's calls, logs them as
provisional entries, and reads each back in the speaker's ear, which the reader collects. At the
end the day's spotted entries are compared with what the script said happened.

  server/.venv/bin/python assistant/rehearsal.py             # the base station and the assistant must be up
  server/.venv/bin/python assistant/rehearsal.py --snr 6     # noisier; the default is 12 dB
  server/.venv/bin/python assistant/rehearsal.py --quick     # a short setup window, for a fast run

Exit criterion 6: at least nine of ten calls logged, and the setup-talk traps rejected.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import numpy as np

import settings as config
from bench import load_noise, speak
from fishlog import FishLog
from stt import SAMPLE_RATE

HERE = Path(__file__).resolve().parent

# The day. (seconds after the previous line, who, the line, what should be logged: fields to match,
# "trap" for a line that must log nothing, None for a line that is neither.)
RAISED, BITE, HOOKUP, CATCH, LOST = "raised", "bite", "hookup", "catch", "lost"
SCRIPT = [
    (0, "Captain", "Lines out.", None),
    (4, "Mate", "Put the right long out.", "trap"),
    (4, "Captain", "Set the shotgun back a bit.", "trap"),
    ("setup", "Mate", "Right long! Right long!", {"event": RAISED, "spread": "right long"}),
    (6, "Captain", "He ate it!", {"event": BITE}),
    (6, "Mate", "Got him on!", {"event": HOOKUP}),
    (8, "Captain", "Double! Two on!", {"event": HOOKUP, "count": 2}),
    (8, "Mate", "Leader! Got the leader.", {"event": CATCH, "outcome": "released"}),
    (6, "Captain", "That leader is too long.", "trap"),
    (6, "Mate", "Came off.", {"event": LOST}),
    (6, "Captain", "Left short, there he is!", {"event": RAISED, "spread": "left short"}),
    (6, "Mate", "Bite, left short.", {"event": BITE, "spread": "left short"}),
    (6, "Captain", "Ha, got him on.", "trap"),      # a joke, taken back three seconds later
    (3, "Captain", "Just kidding.", None),
    (6, "Mate", "Shotgun!", {"event": RAISED, "spread": "shotgun"}),
    (6, "Captain", "Pulled the hook.", {"event": LOST}),
]
VOICES = {"Captain": "Daniel", "Mate": "Samantha"}


class Reader:
    """A phone made of Python on the crew channel, streaming noise and, on cue, a line of the script."""

    def __init__(self, settings: dict, who: str, voice: str, channel: str, noise: np.ndarray, snr_db: float):
        from livekit import api, rtc
        self.rtc = rtc
        self.settings = settings
        self.who, self.voice, self.channel = who, voice, channel
        self.identity = f"reader-{who.lower()}"
        self.token = (api.AccessToken(settings["api_key"], settings["api_secret"])
                      .with_identity(self.identity).with_name(who)
                      .with_grants(api.VideoGrants(room_join=True, room=channel, can_update_own_metadata=True))
                      .to_jwt())
        self.room = rtc.Room()
        self.noise = noise
        self.snr_db = snr_db
        self.speech: np.ndarray | None = None    # the line being spoken, consumed as it streams
        self.heard: list[tuple[float, str]] = []  # readbacks from the assistant, with when
        self.gain = 1.0
        self.task: asyncio.Task | None = None

    async def connect(self) -> None:
        rtc = self.rtc

        @self.room.on("data_received")
        def on_data(packet: rtc.DataPacket):
            if packet.topic == "vela":
                self.heard.append((time.time(), json.loads(packet.data).get("say", "")))

        await self.room.connect(config.livekit_url(self.settings), self.token)
        self.source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=400)
        track = rtc.LocalAudioTrack.create_audio_track("microphone", self.source)
        await self.room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        self.task = asyncio.create_task(self._stream())

    def set_level(self, speech_rms: float) -> None:
        """Noise under the voice at the given ratio, from this voice's loudness."""
        n_rms = float(np.sqrt(np.mean(self.noise ** 2))) + 1e-9
        self.gain = speech_rms / n_rms / (10 ** (self.snr_db / 20))

    async def _stream(self) -> None:
        """Noise without a break, in 20 ms frames at real time, with the line mixed in while there is one."""
        rtc = self.rtc
        n = SAMPLE_RATE // 50
        pos = hash(self.who) % (len(self.noise) - n)
        started = time.monotonic()
        sent = 0
        while True:
            bed = self.noise[pos:pos + n] * self.gain
            pos = pos + n if pos + 2 * n < len(self.noise) else 0
            frame = bed.copy()
            if self.speech is not None and self.speech.size:
                take = self.speech[:n]
                frame[:take.size] += take
                self.speech = self.speech[n:] if self.speech.size > n else None
            pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16)
            await self.source.capture_frame(rtc.AudioFrame(pcm.tobytes(), SAMPLE_RATE, 1, n))
            sent += 1
            due = started + sent * n / SAMPLE_RATE
            delay = due - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

    async def say(self, text: str, clips: Path) -> float:
        """Queues the line; returns how long it lasts."""
        audio = speak(text, self.voice, clips / f"day-{self.voice}-{abs(hash(text)) % 10**8}.wav")
        self.speech = audio
        return len(audio) / SAMPLE_RATE

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
        await self.room.disconnect()


def judge(rows: list[dict], script: list) -> tuple[int, int, list[str]]:
    """How many of the script's calls were logged, in order, and how many entries nothing in the script explains."""
    wanted = [w for _, _, _, w in script if isinstance(w, dict)]
    live = [r for r in rows if not r["deleted"]]
    caught, used, notes = 0, set(), []
    for want in wanted:
        for i, r in enumerate(live):
            if i in used:
                continue
            if all(r.get(k) == v for k, v in want.items()) and (want.get("count") or r["count"] == 1):
                caught += 1
                used.add(i)
                break
        else:
            notes.append(f"missed: {want}")
    extra = [r for i, r in enumerate(live) if i not in used]
    for r in extra:
        notes.append(f"unexplained: {r['event']} {r['spread'] or ''} x{r['count']} from \"{r['transcript']}\"")
    taken_back = [r for r in rows if r["deleted"]]
    for r in taken_back:
        notes.append(f"logged then taken back: {r['event']} from \"{r['transcript']}\"")
    return caught, len(extra), notes


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--snr", type=float, default=12.0)
    ap.add_argument("--quick", action="store_true", help="a 10 s setup window instead of the full minute")
    args = ap.parse_args()
    settings = config.load()
    a = settings["assistant"]
    channel = a["spotter_channels"][0]
    log = FishLog(HERE / a["log_db"])
    noise = load_noise()
    clips = HERE / "data" / "bench-clips"
    clips.mkdir(parents=True, exist_ok=True)

    readers = {who: Reader(settings, who, voice, channel, noise, args.snr) for who, voice in VOICES.items()}
    for who, r in readers.items():
        lines = [t for _, w, t, _ in SCRIPT if w == who]
        rms = float(np.mean([np.sqrt(np.mean(speak(t, r.voice, clips / f"day-{r.voice}-{abs(hash(t)) % 10**8}.wav") ** 2)) for t in lines]))
        r.set_level(rms)
        await r.connect()
    print(f"Two readers on {channel}, noise at {args.snr:.0f} dB under the voice. The assistant should be listening.")
    await asyncio.sleep(3)  # the assistant subscribes, and the segmenters settle on the noise floor

    started = time.time()
    setup_wait = 12 if args.quick else 65
    for gap, who, text, want in SCRIPT:
        await asyncio.sleep(setup_wait if gap == "setup" else gap)
        seconds = await readers[who].say(text, clips)
        print(f"{time.time() - started:6.1f} s  {who:8} {text!r}")
        await asyncio.sleep(seconds)
    await asyncio.sleep(6)  # the last utterance's hang, transcription and readback

    for who, r in readers.items():
        for at, said in r.heard:
            print(f"  {who} heard at {at - started:5.1f} s: {said!r}")
        await r.close()

    rows = [r for r in log.list_day() if r["at"] >= started - 1 and r["source"] == "spotter"]
    caught, extra, notes = judge(rows, SCRIPT)
    wanted = sum(1 for _, _, _, w in SCRIPT if isinstance(w, dict))
    for n in notes:
        print("  " + n)
    verdict = "pass" if caught >= 9 and extra == 0 else "FAIL"
    print(f"\n{verdict}: {caught}/{wanted} calls logged, {extra} entries from nothing in the script.")
    out = HERE / "logs" / f"rehearsal-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w") as f:
        json.dump({"at": started, "snr_db": args.snr, "caught": caught, "wanted": wanted, "extra": extra, "notes": notes,
                   "rows": rows, "heard": {who: r.heard for who, r in readers.items()}}, f, indent=1)
    print("Log:", out)


if __name__ == "__main__":
    asyncio.run(main())
