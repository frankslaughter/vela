"""Vela, the assistant: a hidden participant in every channel, listening only while someone holds Ask.

How a request travels:
  Watch hold-to-ask -> the phone marks its seat `asking=1`, the other phones turn that seat's volume
  to zero, and its microphone audio comes here as usual -> on release the phone clears the mark ->
  Whisper, local -> the grammar, then the model if the grammar does not match -> a tool ->
  a message to the phone, which speaks the reply in that ear and does what it was told.

Nothing is recorded from anyone who is not asking, except on the spotter's channels (Stage 5):
there each talker's audio is cut into utterances, each is matched against the crew's calls
("right long", "got him on", "leader", "came off") and dropped unless it matches, and a match
becomes a provisional log entry with a readback in that one ear and the seconds of audio around
it kept as a clip. The helm can switch the spotter off; the switch is the room's metadata.

The fight tracker (Stage 6) reads the boat's movement from Signal K, one sample a second, and
keeps five states: trolling, circling, chasing, backing, resuming. It confirms a hookup called
in the minutes before a fight shows in the track, confirms and places a release called during a
back-down, and when the boat backed down with nothing logged asks the captain, once: "You
backed down at 10:42 with nothing logged. Was that a fish?" The 1 Hz track is kept all day with
the state beside each sample, which with the confirmed events is the labelled movement data.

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
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
from livekit import api, rtc

import settings as config
from actions import Action
from fishlog import FishLog
from grammar import parse_all
from position import Feed, Position
from segmenter import Segmenter
from tracker import Tracker, Transition
from spotter import Spotter, said as readback
from stt import CREW_VOCABULARY, SAMPLE_RATE, Transcriber
from tools import Message, Person, Tools

HERE = Path(__file__).resolve().parent
ASKING_ATTRIBUTE = "asking"
TOPIC = "vela"          # data messages between the assistant and the phones
MAX_ASK_SECONDS = 20    # a stuck button is not a request
MIN_ASK_SECONDS = 0.5   # a tap is not a request either: Whisper hears "Thank you." in a third of a second of nothing
SPOTTER_KEY = "spotter"  # in the room's metadata: {"spotter": false} switches it off for that channel

log = logging.getLogger("vela")


@dataclass
class Seat:
    identity: str
    name: str
    channel: str
    asking: bool = False
    asked_at: float = 0.0
    audio: list[np.ndarray] = field(default_factory=list)  # float32 at 16 kHz while asking
    segmenter: Optional[Segmenter] = None                 # on a spotter channel: cuts the talk into utterances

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
        self.stt_lock = asyncio.Lock()               # one transcription at a time on the GPU; an ask waits for a call at most
        self.brain = None
        self.use_model = use_model
        self.request_log = HERE / a["log_dir"] / "requests.jsonl"
        self.request_log.parent.mkdir(parents=True, exist_ok=True)
        # The spotter: the crew's calls on these channels, on unless the helm switches them off.
        self.spotter = Spotter(a["target_species"] or None)
        self.spotting: dict[str, bool] = {c: True for c in a["spotter_channels"] if c in settings["channels"]}
        self.confirm_seconds = float(a["spotter_confirm_minutes"]) * 60
        self.clips_dir = HERE / a["clips_dir"]
        self.spotted_log = HERE / a["log_dir"] / "spotted.jsonl"
        # The fight tracker, on Signal K's feed.
        self.tracker = Tracker()
        self.feed = Feed(a["signalk_url"])
        self.captain = a["captain"]
        self.track_dir = HERE / a["track_dir"]
        self.asked_fight: Optional[int] = None   # the fight the one question was asked about
        self.quiet_seconds = float(a["backdown_unlogged_minutes"]) * 60  # nothing logged this long before a back-down: ask
        self.closing = False
        self.tools.witness = self.witnessed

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
            await self._join(channel)
        if self.spotting:
            self._spawn(self._confirm_loop())
        self._spawn(self._track_loop())

    async def _join(self, channel: str) -> None:
        """Takes the seat in a channel, waiting for the audio server if it is not up yet.

        At login the assistant may start before the audio server answers, and the server restarts
        by itself when the Mac's address changes; neither is a reason to give up.
        """
        complained = False
        while True:
            room = rtc.Room()
            self._wire(room, channel)
            try:
                await room.connect(config.livekit_url(self.settings), self.token(channel),
                                   rtc.RoomOptions(auto_subscribe=True))
                break
            except Exception as e:
                if not complained:
                    log.warning("The audio server is not answering for %s (%s); trying again every 3 s", channel, e)
                    complained = True
                await asyncio.sleep(3)
        self.rooms[channel] = room
        self._read_switch(channel, room.metadata)
        for p in room.remote_participants.values():
            self._seat(p, channel)
            for pub in p.track_publications.values():
                if pub.track is not None and pub.kind == rtc.TrackKind.KIND_AUDIO:
                    self._listen(pub.track, p, channel)
        log.info("On %s with %d others%s", channel, len(room.remote_participants),
                 ", spotting the crew's calls" if self.spotting.get(channel) else "")

    async def _rejoin(self, channel: str) -> None:
        """The audio server went away: everyone in that channel is gone until it is back."""
        for identity in [i for i, s in self.seats.items() if s.channel == channel]:
            del self.seats[identity]
        await asyncio.sleep(2)
        await self._join(channel)

    def _wire(self, room: rtc.Room, channel: str) -> None:
        @room.on("disconnected")
        def on_disconnected(*_):
            if self.closing or self.rooms.get(channel) is not room:
                return
            log.warning("Lost the audio server on %s; rejoining when it is back", channel)
            self._spawn(self._rejoin(channel))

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

        @room.on("room_metadata_changed")
        def on_metadata(old: str, new: str):
            self._read_switch(channel, new)

    def _read_switch(self, channel: str, metadata: str) -> None:
        """The helm's spotter switch lives in the room's metadata, so the control service can flip it."""
        if channel not in self.spotting:
            return
        try:
            on = json.loads(metadata or "{}").get(SPOTTER_KEY, True)
        except (json.JSONDecodeError, AttributeError):
            on = True
        if on != self.spotting[channel]:
            self.spotting[channel] = bool(on)
            log.info("Spotter on %s switched %s from the helm", channel, "on" if on else "off")

    def _seat(self, p: rtc.Participant, channel: str) -> Seat:
        seat = self.seats.get(p.identity)
        if seat is None or seat.channel != channel:
            seat = Seat(identity=p.identity, name=p.name or p.identity, channel=channel,
                        segmenter=Segmenter() if channel in self.spotting else None)
            self.seats[p.identity] = seat
        return seat

    def _listen(self, track: rtc.Track, p: rtc.RemoteParticipant, channel: str) -> None:
        self._spawn(self._read(track, p.identity, channel))

    async def _read(self, track: rtc.Track, identity: str, channel: str) -> None:
        """Frames arrive at 16 kHz mono. Kept while the seat is asking; on a spotter channel, cut into
        utterances for the spotter; otherwise dropped."""
        stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1)
        try:
            async for event in stream:
                seat = self.seats.get(identity)
                if seat is None or seat.channel != channel:
                    continue
                if seat.asking:
                    if time.monotonic() - seat.asked_at > MAX_ASK_SECONDS:
                        seat.asking = False
                        seat.audio = []
                        log.info("%s held Ask for over %d s; dropped", seat.name, MAX_ASK_SECONDS)
                        continue
                    frame = event.frame
                    seat.audio.append(np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0)
                elif seat.segmenter is not None and self.spotting.get(channel):
                    frame = event.frame
                    pcm = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
                    for utterance in seat.segmenter.feed(pcm):
                        self._spawn(self.spotted(seat, utterance))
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
        async with self.stt_lock:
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
                         "log": self.log.today_for_context(), "boat": self.tracker.describe() if self.feed.connected else "no feed",
                         "question pending": bool(self.tools.question)}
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

    # MARK: - The spotter

    async def spotted(self, seat: Seat, audio: np.ndarray) -> None:
        """One utterance from a talker on a spotter channel: matched, acted on, or dropped."""
        heard_at = time.time()
        async with self.stt_lock:
            text = await asyncio.to_thread(self.transcriber.transcribe, audio, CREW_VOCABULARY)
        if not text:
            return
        result = self.spotter.spot(text, seat.name, heard_at)
        if result is None:
            return  # not a call: the words and the audio go no further
        requester = Person(seat.identity, seat.name, seat.channel)
        line = {"at": heard_at, "who": seat.name, "channel": seat.channel, "audio_s": round(len(audio) / SAMPLE_RATE, 2),
                "heard": text, "why": result.why, "action": result.action.to_dict() if result.action else None}
        if result.action is None:
            log.info("%s: \"%s\": %s", seat.name, text, result.why)
        elif result.action.tool == "log":
            a = result.action
            ev = self.log.add(seat.name, a.event, a.species, a.count, a.spread, a.outcome, text, await self.position.current(),
                              notes=a.notes, status="provisional", source="spotter")
            clip = self._save_clip(ev.id, seat, audio, text, a)
            self.log.set_clip(ev.id, clip)
            self.witnessed(ev)
            line["event_id"], line["clip"] = ev.id, clip
            await self.tell(Message(seat.identity, readback(a)))
            log.info("%s called \"%s\" -> %s (provisional, #%d)", seat.name, text, ev.said(), ev.id)
        else:  # undo or correct, through the same tools an ask uses
            outcome = await self.tools.run(result.action, requester, text)
            await self.tell(outcome.reply)
            line["done"] = outcome.done
            log.info("%s said \"%s\" -> %s", seat.name, text, outcome.done)
        with open(self.spotted_log, "a") as f:
            f.write(json.dumps(line) + "\n")

    def _save_clip(self, event_id: int, seat: Seat, audio: np.ndarray, text: str, action: Action) -> str:
        """The audio around the call, with what was made of it beside it: the training set."""
        day = time.strftime("%Y-%m-%d")
        folder = self.clips_dir / day
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{time.strftime('%H%M%S')}-{event_id}-{''.join(c for c in seat.name if c.isalnum()) or 'x'}-{action.event}"
        with wave.open(str(folder / f"{stem}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        room = self.rooms.get(seat.channel)
        p = room.remote_participants.get(seat.identity) if room else None
        with open(folder / f"{stem}.json", "w") as f:
            json.dump({"at": time.time(), "speaker": seat.name, "channel": seat.channel, "mic": (p.attributes.get("mic") if p else None),
                       "heard": text, "action": action.to_dict(), "event_id": event_id, "seconds": round(len(audio) / SAMPLE_RATE, 2)}, f)
        return f"{day}/{stem}.wav"

    async def _confirm_loop(self) -> None:
        """A spotted entry left alone for the configured minutes stands."""
        while True:
            await asyncio.sleep(15)
            for ev in self.log.confirm_older_than(self.confirm_seconds):
                log.info("Confirmed #%d: %s", ev.id, ev.said())

    # MARK: - The fight tracker

    async def _track_loop(self) -> None:
        """Every sample from Signal K goes through the tracker and into the day's track file."""
        async for s in self.feed.samples():
            transitions = self.tracker.feed(s)
            for t in transitions:
                await self._moved(t)
            day = time.strftime("%Y-%m-%d", time.localtime(s.at))
            self.track_dir.mkdir(parents=True, exist_ok=True)
            with open(self.track_dir / f"{day}.jsonl", "a") as f:
                f.write(json.dumps({"at": round(s.at, 1), "lat": round(s.lat, 6), "lon": round(s.lon, 6), "sog": round(s.sog, 2),
                                    "cog": round(s.cog, 1), "hdg": None if s.heading is None else round(s.heading, 1),
                                    "rpm": None if s.rpm is None else round(s.rpm), "state": self.tracker.state}) + "\n")

    async def _moved(self, t: Transition) -> None:
        """What a change of state means for the log."""
        log.info("Boat: %s -> %s", t.before.lower(), t.after.lower())
        fight = self.tracker.fight
        here = {"lat": self.tracker.last.lat, "lon": self.tracker.last.lon} if self.tracker.last else None
        if t.after in ("CIRCLING", "CHASING", "BACKING") and t.before in ("TROLLING", "RESUMING"):
            # The fight shows in the track: a hookup called in the last few minutes is confirmed without
            # asking. One already confirmed by the minutes passing gets the note too: it is the label.
            for ev in self.log.since(5 * 60, ("hookup",)):
                if "by the boat" not in (ev.notes or ""):
                    self.log.confirm(ev.id, f"confirmed by the boat {t.after.lower()}", here)
                    log.info("Confirmed #%d by the boat %s: %s", ev.id, t.after.lower(), ev.said())
        if t.before == "BACKING" and fight is not None and fight.backdowns:
            bd = fight.backdowns[-1]
            # A back-down with nothing logged in the half hour before it: the one question, once a fight.
            if not self.log.since(self.quiet_seconds, ("hookup", "catch", "lost")) and self.asked_fight != id(fight):
                self.asked_fight = id(fight)
                when = time.strftime("%H:%M", time.localtime(bd.started))
                self.tools.question = {"at": bd.started, "position": {"lat": bd.where[0], "lon": bd.where[1]} if bd.where else here}
                await self.ask_captain(f"You backed down at {when} with nothing logged. Was that a fish?")
        if t.after == "TROLLING" and t.before == "RESUMING":
            self.spotter.mark_setup(None, time.time())  # lines going back out: a minute of setup talk
            done = self.tracker.fights[-1] if self.tracker.fights else None
            if done is not None:
                log.info("Fight over: %d back-down(s), %s, %.0f s", done.fish, "a chase" if done.chased else "circling" if done.circled else "a straight fight",
                         (done.ended or time.time()) - done.started)

    def witnessed(self, ev) -> None:
        """A new log entry: a release called during or just after a back-down is confirmed and placed."""
        if ev.event != "catch" or self.tracker.last is None:
            return
        fight = self.tracker.fight
        backing = self.tracker.state == "BACKING"
        just_after = fight is not None and fight.backdowns and fight.backdowns[-1].ended and ev.at - fight.backdowns[-1].ended <= 120
        if (backing or just_after) and "by the back-down" not in (ev.notes or ""):
            here = {"lat": self.tracker.last.lat, "lon": self.tracker.last.lon}
            self.log.confirm(ev.id, "confirmed by the back-down", here)
            log.info("Confirmed #%d by the back-down: %s", ev.id, ev.said())

    async def ask_captain(self, words: str) -> None:
        """In the captain's ear by name; without a captain named, everyone on the first channel hears it."""
        ears = [s for s in self.seats.values() if self.captain and s.name.lower() == self.captain.lower()]
        if not ears:
            ears = [s for s in self.seats.values() if s.channel == self.settings["channels"][0]]
        if not ears:
            log.info("Nobody to ask: \"%s\"", words)
            return
        for seat in ears:
            await self.tell(Message(seat.identity, words))
        log.info("Asked %s: \"%s\"", ", ".join(s.name for s in ears), words)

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
        self.closing = True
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
