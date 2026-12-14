"""Vela, the assistant: a hidden participant in every channel, listening only while someone holds Ask.

How a request travels:
  Watch hold-to-ask -> the phone marks its seat `asking=1`, the other phones turn that seat's volume
  to zero, and its microphone audio comes here as usual -> on release the phone clears the mark ->
  Whisper, local -> the grammar, then the model if the grammar does not match -> a tool ->
  a message to the phone, which speaks the reply in that ear and does what it was told.

Nothing is recorded from anyone who is not asking: audio frames are dropped on arrival unless the
seat is marked. The crew channel is never transcribed here; that is the spotter's job in Stage 5,
and it keeps only the seconds around a fishing call.

Run with `assistant/start.sh`, or `server/.venv/bin/python assistant/vela_assistant.py`.
Models are loaded at start and warmed up, so the first request is not slow.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
from livekit import api, rtc

import settings as config
from actions import Action
from fishlog import FishLog
from grammar import parse_all
from position import Position
from stt import SAMPLE_RATE, Transcriber
from tools import Message, Person, Tools

HERE = Path(__file__).resolve().parent
ASKING_ATTRIBUTE = "asking"
TOPIC = "vela"          # data messages between the assistant and the phones
MAX_ASK_SECONDS = 20    # a stuck button is not a request
MIN_ASK_SECONDS = 0.5   # a tap is not a request either: Whisper hears "Thank you." in a third of a second of nothing

log = logging.getLogger("vela")


@dataclass
class Seat:
    identity: str
    name: str
    channel: str
    asking: bool = False
    asked_at: float = 0.0
    audio: list[np.ndarray] = field(default_factory=list)  # float32 at 16 kHz while asking

    def seconds(self) -> float:
        return sum(len(a) for a in self.audio) / SAMPLE_RATE


class Assistant:
    def __init__(self, settings: dict, use_model: bool = True):
        self.settings = settings
        self.name = settings["assistant_name"]
        a = settings["assistant"]
        self.rooms: dict[str, rtc.Room] = {}
        self.seats: dict[str, Seat] = {}           # by identity, across rooms
        self.tasks: set[asyncio.Task] = set()
        self.log = FishLog(HERE / a["log_db"])
        self.position = Position(a["signalk_url"])
        self.tools = Tools(settings, self.log, self.position, self.people)
        self.transcriber = Transcriber(a["stt_model"], a["crew_names"])
        self.brain = None
        self.use_model = use_model
        self.request_log = HERE / a["log_dir"] / "requests.jsonl"
        self.request_log.parent.mkdir(parents=True, exist_ok=True)

    # MARK: - Models

    def load_models(self) -> None:
        log.info("Loading speech recognition: %s", self.transcriber.model)
        self.transcriber.warm_up()
        log.info("Speech recognition ready in %.1f s", self.transcriber.load_seconds)
        if self.use_model:
            from brain import Brain
            log.info("Loading the language model: %s", self.settings["assistant"]["llm_model"])
            self.brain = Brain(self.settings["assistant"]["llm_model"])
            started = time.monotonic()
            self.brain.warm_up()
            log.info("Language model ready in %.1f s, first answer in %.1f s", self.brain.load_seconds, time.monotonic() - started)

    # MARK: - Rooms

    def token(self, channel: str) -> str:
        return (api.AccessToken(self.settings["api_key"], self.settings["api_secret"])
                .with_identity(self.name).with_name(self.name)
                .with_grants(api.VideoGrants(room_join=True, room=channel, can_subscribe=True, can_publish=False,
                                             can_publish_data=True, hidden=True))
                .to_jwt())

    async def connect(self) -> None:
        for channel in self.settings["channels"]:
            room = rtc.Room()
            self._wire(room, channel)
            await room.connect(config.livekit_url(self.settings), self.token(channel),
                               rtc.RoomOptions(auto_subscribe=True))
            self.rooms[channel] = room
            for p in room.remote_participants.values():
                self._seat(p, channel)
                for pub in p.track_publications.values():
                    if pub.track is not None and pub.kind == rtc.TrackKind.KIND_AUDIO:
                        self._listen(pub.track, p, channel)
            log.info("On %s with %d others", channel, len(room.remote_participants))

    def _wire(self, room: rtc.Room, channel: str) -> None:
        @room.on("participant_connected")
        def on_connected(p: rtc.RemoteParticipant):
            self._seat(p, channel)

        @room.on("participant_disconnected")
        def on_disconnected(p: rtc.RemoteParticipant):
            seat = self.seats.get(p.identity)
            if seat and seat.channel == channel:
                del self.seats[p.identity]

        @room.on("track_subscribed")
        def on_track(track: rtc.Track, pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant):
            if track.kind == rtc.TrackKind.KIND_AUDIO:
                self._listen(track, p, channel)

        @room.on("participant_attributes_changed")
        def on_attributes(changed: dict, p: rtc.Participant):
            if ASKING_ATTRIBUTE not in changed or isinstance(p, rtc.LocalParticipant):
                return
            seat = self._seat(p, channel)
            asking = changed[ASKING_ATTRIBUTE] == "1"
            if asking and not seat.asking:
                seat.asking, seat.asked_at, seat.audio = True, time.monotonic(), []
                log.info("%s is asking", seat.name)
            elif not asking and seat.asking:
                seat.asking = False
                self._spawn(self.answer(seat, seat.audio))
                seat.audio = []

        @room.on("participant_name_changed")
        def on_name(name: str, p: rtc.Participant):
            if p.identity in self.seats:
                self.seats[p.identity].name = name

    def _seat(self, p: rtc.Participant, channel: str) -> Seat:
        seat = self.seats.get(p.identity)
        if seat is None or seat.channel != channel:
            seat = Seat(identity=p.identity, name=p.name or p.identity, channel=channel)
            self.seats[p.identity] = seat
        return seat

    def _listen(self, track: rtc.Track, p: rtc.RemoteParticipant, channel: str) -> None:
        self._spawn(self._read(track, p.identity, channel))

    async def _read(self, track: rtc.Track, identity: str, channel: str) -> None:
        """Frames arrive at 16 kHz mono and are kept only while the seat is asking."""
        stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1)
        try:
            async for event in stream:
                seat = self.seats.get(identity)
                if seat is None or not seat.asking or seat.channel != channel:
                    continue
                if time.monotonic() - seat.asked_at > MAX_ASK_SECONDS:
                    seat.asking = False
                    seat.audio = []
                    log.info("%s held Ask for over %d s; dropped", seat.name, MAX_ASK_SECONDS)
                    continue
                frame = event.frame
                pcm = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
                seat.audio.append(pcm)
        finally:
            await stream.aclose()

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def people(self) -> list[Person]:
        return [Person(s.identity, s.name, s.channel) for s in self.seats.values()]

    # MARK: - A request

    async def answer(self, seat: Seat, chunks: list[np.ndarray]) -> None:
        released = time.monotonic()
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        seconds = len(audio) / SAMPLE_RATE
        timings: dict[str, float] = {}

        if seconds < MIN_ASK_SECONDS:
            await self.tell(Message(seat.identity, "I didn't catch that."))
            self._record(seat, seconds, "", [], "too short", timings, released)
            return
        text = await asyncio.to_thread(self.transcriber.transcribe, audio)
        timings["stt"] = time.monotonic() - released
        requester = Person(seat.identity, seat.name, seat.channel)
        if not text:
            await self.tell(Message(seat.identity, "I didn't catch that."))
            self._record(seat, seconds, "", [], "nothing heard", timings, released)
            return

        actions = parse_all(text, self.settings["channels"])
        how = "grammar"
        if not actions:
            if self.brain is not None:
                state = {"channels": self.settings["channels"], "requester": seat.name,
                         "people": [{"name": p.name, "channel": p.channel} for p in self.people() if p.identity != seat.identity],
                         "log": self.log.today_for_context()}
                started = time.monotonic()
                actions = await asyncio.to_thread(self.brain.decide, text, state)
                timings["model"] = time.monotonic() - started
                how = "model"
            else:
                actions = [Action(tool="unknown")]
                how = "no model"

        outcome = await self.tools.run_all(actions, requester, text)
        await self.tell(outcome.reply)
        for m in outcome.others:
            await self.tell(m)
        timings["total"] = time.monotonic() - released
        self._record(seat, seconds, text, actions, f"{how}: {outcome.done}", timings, released, outcome.reply.say)

    async def tell(self, message: Message) -> None:
        seat = self.seats.get(message.identity)
        room = self.rooms.get(seat.channel) if seat else None
        if room is None:
            log.warning("No room for %s; not told: %s", message.identity, message.say)
            return
        await room.local_participant.publish_data(json.dumps(message.payload()), reliable=True,
                                                  destination_identities=[message.identity], topic=TOPIC)

    def _record(self, seat: Seat, seconds: float, text: str, actions: list[Action], done: str,
                timings: dict, released: float, reply: str = "") -> None:
        line = {"at": time.time(), "who": seat.name, "channel": seat.channel, "audio_s": round(seconds, 2),
                "heard": text, "actions": [a.to_dict() for a in actions], "done": done, "reply": reply,
                "stt_s": round(timings.get("stt", 0), 2), "model_s": round(timings.get("model", 0), 2),
                "total_s": round(timings.get("total", time.monotonic() - released), 2)}
        with open(self.request_log, "a") as f:
            f.write(json.dumps(line) + "\n")
        log.info("%s said \"%s\" -> %s -> \"%s\" in %.2f s (stt %.2f%s)", seat.name, text, done, reply, line["total_s"],
                 line["stt_s"], f", model {line['model_s']:.2f}" if timings.get("model") else "")

    async def close(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        for room in self.rooms.values():
            await room.disconnect()
        await self.position.aclose()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("livekit").setLevel(logging.WARNING)
    settings = config.load()
    use_model = "--no-model" not in sys.argv
    assistant = Assistant(settings, use_model=use_model)
    await asyncio.to_thread(assistant.load_models)
    await assistant.connect()
    log.info("%s is listening on %s for %s. Hold Ask on the Watch.", assistant.name, ", ".join(settings["channels"]), settings["boat_name"])

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await assistant.close()
    log.info("%s stopped.", assistant.name)


if __name__ == "__main__":
    asyncio.run(main())
