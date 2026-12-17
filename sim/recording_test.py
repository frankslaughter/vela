"""Rehearses a recorded session: phones made of Python talk, and the transcript is checked.

    VELA_SETTINGS=<spare settings> server/.venv/bin/python sim/recording_test.py    # against a spare base station

Nobody may be in the transcript who was not showing the notice, and nothing said before the recording
began, after it stopped, or to Vela with Ask. A line heard by two microphones must appear once.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

import numpy as np
from livekit import rtc

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
if not os.environ.get("VELA_SETTINGS"):
    sys.exit("Set VELA_SETTINGS to a spare base station's settings. This does not run against the real one.")
from control import SETTINGS  # noqa: E402

BASE = f"http://127.0.0.1:{SETTINGS['control_port']}"
RATE = 16000


def call(method: str, path: str, body: dict | None = None) -> dict | str:
    request = urllib.request.Request(BASE + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as answer:
        text = answer.read().decode()
    return json.loads(text) if text[:1] in "{[" else text


def speak(words: str, voice: str) -> np.ndarray:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "line.wav"
        subprocess.run(["say", "-v", voice, "-o", str(path), f"--data-format=LEI16@{RATE}", words], check=True)
        with wave.open(str(path)) as f:
            return np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(np.float32) / 32768


class Phone:
    def __init__(self, name: str, voice: str, shows_notice: bool = True) -> None:
        self.name, self.voice, self.shows_notice = name, voice, shows_notice
        self.room, self.line = rtc.Room(), np.zeros(0, np.float32)
        self.identity = str(uuid.uuid4())

    async def join(self) -> None:
        ticket = await asyncio.to_thread(call, "POST", "/api/join", {"device_id": self.identity, "name": self.name, "channel": "all"})
        self.room.on("room_metadata_changed", lambda _old, new: asyncio.ensure_future(self.answer(new)))
        await self.room.connect(ticket["livekit_url"], ticket["token"])
        self.source = rtc.AudioSource(RATE, 1, queue_size_ms=200)
        track = rtc.LocalAudioTrack.create_audio_track("microphone", self.source)
        await self.room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        self.task = asyncio.create_task(self.stream())
        await self.answer(self.room.metadata)

    async def answer(self, metadata: str) -> None:
        if self.shows_notice:
            await self.room.local_participant.set_attributes({"recording_shown": json.loads(metadata or "{}").get("recording") or ""})

    async def stream(self) -> None:
        n, noise = RATE // 50, np.random.default_rng(1)
        while True:
            frame = (noise.standard_normal(n) * 0.0015).astype(np.float32)
            take, self.line = self.line[:n], self.line[n:]
            frame[: take.size] += take
            pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16)
            await self.source.capture_frame(rtc.AudioFrame(pcm.tobytes(), RATE, 1, n))

    async def say(self, words: str, also: "Phone | None" = None) -> None:
        line = await asyncio.to_thread(speak, words, self.voice)
        self.line = line
        if also:  # standing beside: the other microphone hears it too, fainter
            also.line = line * 0.3
        await asyncio.sleep(len(line) / RATE + 1.5)

    async def leave(self) -> None:
        self.task.cancel()
        await self.room.disconnect()


async def main() -> None:
    ann, ben, old = Phone("Ann", "Samantha"), Phone("Ben", "Daniel"), Phone("Olga", "Karen", shows_notice=False)
    for phone in (ann, ben, old):
        await phone.join()
    assert call("GET", "/api/recording")["on"] is False, "recording must be off to begin with"
    await ann.say("The secret word before is pineapple.")

    call("POST", "/api/recording", {"on": True})
    await asyncio.sleep(3)
    state = call("GET", "/api/recording")
    print("while recording:", state["people"])
    await ann.say("Can you hand me the big screwdriver from the red toolbox?")
    await ben.say("Sure, I will bring it up the ladder in a minute.")
    await old.say("Nobody should ever read this watermelon sentence.")
    await ann.say("We still need twelve more screws for the last panel.", also=ben)
    await ben.room.local_participant.set_attributes({"asking": "1"})
    await asyncio.sleep(0.5)
    await ben.say("Vela, what is the count of elephants?")
    await ben.room.local_participant.set_attributes({"asking": ""})
    await asyncio.sleep(0.5)
    await ben.leave()
    await asyncio.sleep(2)
    ben = Phone("Ben", "Daniel")
    await ben.join()
    await asyncio.sleep(2)
    await ben.say("I am back on the roof, and the sealant is dry.")
    call("POST", "/api/recording", {"on": False})
    await asyncio.sleep(1)
    await ann.say("The secret word after is coconut.")
    for phone in (ann, ben, old):
        await phone.leave()

    for _ in range(90):
        session = call("GET", "/api/sessions")["sessions"][0]
        if session["state"] in ("done", "failed"):
            break
        await asyncio.sleep(2)
    print("session:", session)
    text = call("GET", f"/api/sessions/{session['id']}/transcript")
    print(text)
    low = text.lower()
    wrong = [f"missing: {w}" for w in ("screwdriver", "ladder", "screws", "roof", "sealant") if w not in low]
    wrong += [f"must not be there: {w}" for w in ("pineapple", "coconut", "watermelon", "elephants", "olga") if w in low]
    if low.count("screws") > 1:
        wrong.append("one line heard by two microphones appears twice")
    if "ann:** we still need" not in low:
        wrong.append("the line heard twice went to the wrong person")
    print("PASS" if not wrong else "FAIL: " + "; ".join(wrong))
    sys.exit(bool(wrong))


asyncio.run(main())
