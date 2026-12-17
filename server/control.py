"""Vela control service.

Advertises the boat over Bonjour, mints LiveKit tokens for phones that ask to
join, listens for who is talking, and serves the roster. Everything it needs to know comes from
settings.toml; nothing here refers to a machine by address.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from livekit import api, rtc
from pydantic import BaseModel, Field

from recorder import METADATA_KEY, Recorder
from testbench import VOICE_PREFIX, TestBench

HERE = Path(__file__).resolve().parent
# The fishing log is the assistant's, in the folder beside this one; this service opens the same
# file for the log page, where the day's rows are reviewed and corrected.
sys.path.insert(0, str(HERE.parent / "assistant"))
from actions import EVENTS, OUTCOMES, SPECIES, SPREAD  # noqa: E402
from fishlog import FishLog  # noqa: E402

SETTINGS_PATH = Path(os.environ.get("VELA_SETTINGS", HERE / "settings.toml"))

# Permanent: the contract between the apps and the base station.
SERVICE_TYPE = "_vela._tcp"

TOKEN_LIFETIME = timedelta(hours=24)
DEVICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{8,64}$")
# The control service's own seat in each channel. Phones never see it.
MONITOR_IDENTITY = "vela-monitor"


# Each connection to the audio server gets a UDP port of its own from this range. With one port
# shared by every phone, the Mac discarded about a fifth of one phone's audio whenever the port
# had just been used to talk to another: found by a capture on 2026-11-19, docs/stage-2-log.md.
# A connection holds about twenty ports, one for each of the Mac's addresses, and a phone makes
# two connections. Counted on 2026-11-19: 84 ports for the control service's four seats. So six
# phones and the seats need about 350, and the range leaves plenty of room.
DEFAULT_UDP_PORT_RANGE = (20000, 21999)


def udp_ports(livekit: dict) -> tuple[int | None, tuple[int, int] | None]:
    """The single UDP port, or the range of them. A range unless settings.toml asks for the single port."""
    wanted = livekit.get("rtc_udp_port_range")
    if wanted is None:
        if "rtc_udp_port" in livekit:
            return int(livekit["rtc_udp_port"]), None
        return None, DEFAULT_UDP_PORT_RANGE
    if not (isinstance(wanted, list) and len(wanted) == 2 and all(isinstance(p, int) for p in wanted)
            and 1024 <= wanted[0] < wanted[1] <= 65535):
        raise SystemExit("settings.toml: rtc_udp_port_range must be two port numbers, the lower first")
    return None, (wanted[0], wanted[1])


def load_settings() -> dict:
    with open(SETTINGS_PATH, "rb") as f:
        s = tomllib.load(f)
    channels = s.get("channels") or ["all"]
    udp_port, udp_port_range = udp_ports(s.get("livekit", {}))
    return {
        "boat_name": s.get("boat_name", "Unnamed Boat"),
        "assistant_name": s.get("assistant_name", "Vela"),
        "channels": channels,
        "control_port": s.get("control", {}).get("port", 7890),
        "livekit_port": s.get("livekit", {}).get("port", 7880),
        # Media ports. The defaults are LiveKit's own; they only need naming to move them.
        "livekit_tcp_port": s.get("livekit", {}).get("rtc_tcp_port", 7881),
        "livekit_udp_port": udp_port,
        "livekit_udp_port_range": udp_port_range,
        "api_key": s.get("livekit", {}).get("api_key", "devkey"),
        "api_secret": s.get("livekit", {}).get("api_secret", "secret"),
        # The assistant's log, resolved as the assistant resolves it: relative to its own folder.
        "log_db": str(HERE.parent / "assistant" / s.get("assistant", {}).get("log_db", "data/fishlog.sqlite")),
        "clips_dir": str(HERE.parent / "assistant" / s.get("assistant", {}).get("clips_dir", "data/clips")),
        "spotter_channels": [c for c in s.get("assistant", {}).get("spotter_channels", ["crew"]) if c in channels],
        # The 1 Hz track the assistant writes, one file a day, for the dashboard's map.
        "track_dir": str(HERE.parent / "assistant" / s.get("assistant", {}).get("track_dir", "data/track")),
        # Recorded sessions and their transcripts. Kept out of git: they are private conversations.
        "sessions_dir": str(HERE / s.get("recording", {}).get("folder", "sessions")),
        "stt_model": s.get("assistant", {}).get("stt_model", "mlx-community/whisper-large-v3-turbo"),
    }


SETTINGS = load_settings()


def local_host_name() -> str:
    """The Mac's Bonjour name, for example MacBook-Pro.local."""
    name = subprocess.run(
        ["scutil", "--get", "LocalHostName"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return f"{name}.local"


class Advertiser:
    """Registers the boat with macOS's own Bonjour responder.

    The system follows the Mac across networks and address changes, so the
    service never has to know an address.
    """

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        host = local_host_name()
        self.process = subprocess.Popen(
            [
                "dns-sd", "-R", SETTINGS["boat_name"], SERVICE_TYPE, "local",
                str(SETTINGS["control_port"]),
                f"boat={SETTINGS['boat_name']}",
                f"host={host}",
                f"port={SETTINGS['control_port']}",
                "v=1",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()


advertiser = Advertiser()
bench = TestBench(SETTINGS, HERE / "logs")
recorder = Recorder(Path(SETTINGS["sessions_dir"]), SETTINGS["stt_model"])


class ActivityMonitor:
    """Knows who is talking, by sitting in every channel as a hidden participant.

    LiveKit's server API lists people and their mute state, but not speech. Someone in a
    room is told which of the people they are listening to are speaking, so the control
    service takes a seat: hidden from the phones, publishing nothing. It has to subscribe
    to everyone's microphone to be told about them; the audio it receives is not used.
    """

    def __init__(self) -> None:
        self.speaking: dict[str, str] = {}  # identity -> channel
        self.last_spoke: dict[str, float] = {}  # identity -> time
        self.listening: dict[str, bool] = {}  # channel -> seat taken
        self.tasks: list[asyncio.Task] = []

    def start(self) -> None:
        self.tasks = [asyncio.create_task(self._watch(c)) for c in SETTINGS["channels"]]

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def snapshot(self) -> dict:
        return {
            "listening": bool(self.listening) and all(self.listening.values()),
            "speaking": sorted(self.speaking),
            "last_spoke": self.last_spoke,
        }

    def _set_speakers(self, channel: str, identities: set[str]) -> None:
        now = time.time()
        for identity in [i for i, c in self.speaking.items() if c == channel and i not in identities]:
            del self.speaking[identity]
            self.last_spoke[identity] = now  # when they stopped
        for identity in identities:
            self.speaking[identity] = channel
            self.last_spoke[identity] = now

    async def _watch(self, channel: str) -> None:
        url = f"ws://127.0.0.1:{SETTINGS['livekit_port']}"
        while True:
            room = rtc.Room()
            gone = asyncio.Event()
            room.on("disconnected", lambda *_: gone.set())

            # The test bench and the session recorder take the audio from these when they are on.
            def track_added(track, publication, participant) -> None:
                if track.kind == rtc.TrackKind.KIND_AUDIO:
                    bench.track_added(channel, participant.identity, participant.name or participant.identity, track)
                    recorder.track_added(channel, participant, publication.sid, track)

            def track_removed(_track, publication, participant) -> None:
                bench.track_removed(channel, participant.identity)
                recorder.track_removed(publication.sid)

            room.on("track_subscribed", track_added)
            room.on("track_unsubscribed", track_removed)
            room.on(
                "active_speakers_changed",
                lambda speakers: self._set_speakers(channel, {p.identity for p in speakers}),
            )
            token = (
                api.AccessToken(SETTINGS["api_key"], SETTINGS["api_secret"])
                .with_identity(MONITOR_IDENTITY)
                .with_grants(
                    api.VideoGrants(
                        room_join=True, room=channel, hidden=True,
                        can_publish=False, can_publish_data=False,
                    )
                )
                .with_ttl(TOKEN_LIFETIME)
                .to_jwt()
            )
            try:
                await room.connect(url, token, rtc.RoomOptions(auto_subscribe=True))
                self.listening[channel] = True
                await gone.wait()
            except asyncio.CancelledError:
                await room.disconnect()
                raise
            except Exception:
                pass  # the audio server is down or restarting; try again shortly
            self.listening[channel] = False
            self._set_speakers(channel, set())
            for key in [k for k in bench.tracks if k[0] == channel]:
                bench.track_removed(*key)
            recorder.channel_gone(channel)
            await asyncio.sleep(2)


monitor = ActivityMonitor()
bench.speaking = monitor.speaking  # the same dictionary: the bench reads who is talking
bench.last_spoke = monitor.last_spoke  # and when each was last heard, so a test voice can check it is
bench.is_listening = lambda: monitor.snapshot()["listening"]

# device_id -> what we last knew about that phone. In memory only for now.
devices: dict[str, dict] = {}

# Phones the captain has muted from the roster: identity -> when. A forced mute holds until it is
# released here, across channel changes and rejoins, because the join token carries it. In memory,
# like the rest: a restart of the control service releases everyone.
forced_mutes: dict[str, float] = {}
# The attribute on a phone's seat that tells it the captain has it muted. The phone refuses to
# unmute while it is "1". Permanent: the contract between the apps and the base station.
FORCED_MUTE_ATTRIBUTE = "forced_mute"


@asynccontextmanager
async def lifespan(app: FastAPI):
    advertiser.start()
    app.state.livekit = api.LiveKitAPI(
        f"http://127.0.0.1:{SETTINGS['livekit_port']}",
        SETTINGS["api_key"],
        SETTINGS["api_secret"],
    )
    monitor.start()
    recorder.start()
    keeper = asyncio.create_task(keep_recording_notice(app.state.livekit))
    app.state.fishlog = FishLog(Path(SETTINGS["log_db"]))
    try:
        yield
    finally:
        advertiser.stop()
        keeper.cancel()
        await recorder.shutdown()
        try:
            await asyncio.wait_for(tell_rooms(app.state.livekit), 2)  # take the notice off the phones
        except Exception:
            pass
        await bench.shutdown()
        await monitor.stop()
        await app.state.livekit.aclose()


app = FastAPI(title="Vela control", lifespan=lifespan)


class JoinRequest(BaseModel):
    device_id: str = Field(description="Stable per-install identifier chosen by the app")
    name: str = Field(description="Display name the person typed")
    channel: str | None = Field(default=None, description="Channel to join; default is the first")


def request_host(request: Request) -> str:
    """The name the phone used to reach us, so the LiveKit URL uses the same one."""
    host = request.headers.get("host", "")
    if host.startswith("["):  # bracketed IPv6 literal
        return host[: host.index("]") + 1]
    return host.rsplit(":", 1)[0] if ":" in host else host


@app.get("/api/info")
async def info() -> dict:
    return {
        "boat": SETTINGS["boat_name"],
        "assistant": SETTINGS["assistant_name"],
        "channels": SETTINGS["channels"],
    }


@app.post("/api/join")
async def join(body: JoinRequest, request: Request) -> dict:
    if not DEVICE_ID_PATTERN.match(body.device_id):
        raise HTTPException(400, "device_id must be 8-64 letters, digits or hyphens")
    name = " ".join(body.name.split())[:24]
    if not name:
        raise HTTPException(400, "name is required")
    channel = body.channel if body.channel in SETTINGS["channels"] else SETTINGS["channels"][0]

    # A token is no use if the audio server is down, and the phone's own error for that is obscure.
    try:
        await asyncio.wait_for(request.app.state.livekit.room.list_rooms(api.ListRoomsRequest()), timeout=2)
    except Exception:
        raise HTTPException(503, "The boat's audio server is not answering. Restart Vela on the base station.")

    token = (
        api.AccessToken(SETTINGS["api_key"], SETTINGS["api_secret"])
        .with_identity(body.device_id)
        .with_name(name)
        # A phone sets its own attributes to report a mute made on the headset itself.
        .with_grants(api.VideoGrants(room_join=True, room=channel, can_update_own_metadata=True))
        # A phone the captain has muted stays muted when it rejoins or changes channel.
        .with_attributes({FORCED_MUTE_ATTRIBUTE: "1"} if body.device_id in forced_mutes else {})
        .with_ttl(TOKEN_LIFETIME)
        .to_jwt()
    )
    devices[body.device_id] = {"name": name, "channel": channel, "joined": time.time()}

    return {
        "boat": SETTINGS["boat_name"],
        "assistant": SETTINGS["assistant_name"],
        "channels": SETTINGS["channels"],
        "channel": channel,
        "identity": body.device_id,
        "name": name,
        "livekit_url": f"ws://{request_host(request)}:{SETTINGS['livekit_port']}",
        "token": token,
    }


async def channel_roster(lk: api.LiveKitAPI, channel: str) -> list[dict]:
    try:
        res = await lk.room.list_participants(api.ListParticipantsRequest(room=channel))
    except api.TwirpError as e:
        if e.code == "not_found":  # nobody has joined this channel yet
            return []
        raise
    people = []
    for p in res.participants:
        if p.identity == MONITOR_IDENTITY or p.permission.hidden:
            continue  # our own listening seat
        mics = [t for t in p.tracks if t.source == api.TrackSource.MICROPHONE]
        # The phone's own report on its microphone: "headset-muted" when the headset is sending
        # silence, a mute on its boom; "off" when the microphone is not delivering audio at all.
        mic = p.attributes.get("mic")
        headset_muted = mic == "headset-muted"
        force_muted = p.identity in forced_mutes
        people.append(
            {
                "identity": p.identity,
                "name": p.name or p.identity,
                # No published mic counts as muted: nothing of theirs can be heard.
                "muted": force_muted or headset_muted or mic == "off" or not mics or all(t.muted for t in mics),
                "headset_muted": headset_muted,
                "mic_off": mic == "off",
                # Muted by the captain from this page. The phone has been told, or will be when it next joins.
                "force_muted": force_muted,
                # Whether the phone has acted on it yet: it sets the attribute itself, in the token or by hand.
                "force_mute_acknowledged": p.attributes.get(FORCED_MUTE_ATTRIBUTE) == "1",
                # Holding Ask on the Watch: the crew's phones silence this seat, and the assistant listens.
                "asking": p.attributes.get("asking") == "1",
                # A test voice from the Mac, not a person.
                "voice": p.identity.startswith(VOICE_PREFIX),
                "joined_at": p.joined_at,
                "speaking": p.identity in monitor.speaking,
                "last_spoke": monitor.last_spoke.get(p.identity),
                "attributes": dict(p.attributes),
            }
        )
    return sorted(people, key=lambda x: x["name"].lower())


@app.get("/api/roster")
async def roster(request: Request) -> dict:
    lk: api.LiveKitAPI = request.app.state.livekit
    try:
        lists = await asyncio.gather(*(channel_roster(lk, c) for c in SETTINGS["channels"]))
    except Exception as e:  # LiveKit not running, most likely
        return {"boat": SETTINGS["boat_name"], "ok": False, "error": str(e) or type(e).__name__, "channels": []}
    return {
        "boat": SETTINGS["boat_name"],
        "ok": True,
        # False while the control service has no listening seat, so speech is unknown.
        "listening": monitor.snapshot()["listening"],
        "channels": [{"name": c, "people": people} for c, people in zip(SETTINGS["channels"], lists)],
    }


class ForceMuteRequest(BaseModel):
    identity: str = Field(description="The phone's identity on the roster")
    on: bool


@app.post("/api/force-mute")
async def force_mute(body: ForceMuteRequest, request: Request) -> dict:
    """The captain mutes a phone, or releases it. The phone cannot unmute itself until released.

    The phone is told through an attribute on its seat; it mutes, plays a distinct tone, and refuses
    to unmute while the attribute stands. The audio server is also told to mute the phone's
    microphone track, so the mute takes effect even before the phone acts. The attribute, not the
    track mute, is what holds: a phone could unmute a track, but it will not clear the attribute.
    """
    identity = checked_device_id(body.identity)
    if body.on:
        forced_mutes[identity] = time.time()
    else:
        forced_mutes.pop(identity, None)
    lk: api.LiveKitAPI = request.app.state.livekit
    told = False
    for channel in SETTINGS["channels"]:
        try:
            await lk.room.update_participant(
                api.UpdateParticipantRequest(
                    room=channel, identity=identity,
                    # An empty value deletes the attribute.
                    attributes={FORCED_MUTE_ATTRIBUTE: "1" if body.on else ""},
                )
            )
        except api.TwirpError as e:
            if e.code == "not_found":
                continue  # not in this channel
            raise HTTPException(502, f"The audio server refused: {e}")
        told = True
        if body.on:
            try:
                res = await lk.room.list_participants(api.ListParticipantsRequest(room=channel))
                for p in res.participants:
                    if p.identity != identity:
                        continue
                    for t in p.tracks:
                        if t.source == api.TrackSource.MICROPHONE and not t.muted:
                            await lk.room.mute_published_track(
                                api.MuteRoomTrackRequest(room=channel, identity=identity, track_sid=t.sid, muted=True)
                            )
            except api.TwirpError:
                pass  # the phone's own mute follows from the attribute anyway
    return {"identity": identity, "force_muted": body.on, "told": told}


@app.get("/api/activity")
async def activity() -> dict:
    """Who is talking right now. Answered from memory, so it can be asked several times a second."""
    return monitor.snapshot()


@app.get("/")
async def roster_page() -> FileResponse:
    # no-cache: the browser must ask each time whether the page has changed, or it shows an old one after an update.
    return FileResponse(HERE / "roster.html", headers={"Cache-Control": "no-cache"})


# MARK: - The track, for the dashboard's map

DAY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TrackReader:
    """The day's 1 Hz track as the assistant writes it, read as it grows.

    One file a day, one JSON line a sample. The page asks every few seconds; only the bytes written
    since the last look are parsed, and the day's points are kept in memory.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.day: str | None = None
        self.offset = 0
        self.points: list[dict] = []

    def read(self, day: str) -> list[dict]:
        path = self.folder / f"{day}.jsonl"
        if day != self.day:
            self.day, self.offset, self.points = day, 0, []
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            self.offset, self.points = 0, []
            return self.points
        if size < self.offset:  # the file was replaced: start over
            self.offset, self.points = 0, []
        if size > self.offset:
            with open(path, "rb") as f:
                f.seek(self.offset)
                chunk = f.read(size - self.offset)
            # The assistant may be mid-line; the rest of that line comes next time.
            cut = chunk.rfind(b"\n")
            if cut < 0:
                return self.points
            for line in chunk[: cut + 1].splitlines():
                try:
                    self.points.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
            self.offset += cut + 1
        return self.points


tracks = TrackReader(Path(SETTINGS["track_dir"]))
LIVE_SECONDS = 15  # a sample this fresh means the feed is live


@app.get("/api/track")
async def track(day: str | None = None, after: float = 0.0, limit: int = 2000) -> dict:
    """The day's track for the map: points after a time, thinned to a limit but keeping every change of state."""
    if day is not None and not DAY_PATTERN.match(day):
        raise HTTPException(400, "day is YYYY-MM-DD")
    day = day or FishLog.day(time.time())
    points = tracks.read(day)
    fresh = [p for p in points if p["at"] > after] if after else points
    limit = max(10, min(limit, 20000))
    if len(fresh) > limit:
        step = len(fresh) / limit
        kept, nxt = [], 0.0
        for i, p in enumerate(fresh):
            if i >= nxt or (i and p["state"] != fresh[i - 1]["state"]) or i == len(fresh) - 1:
                kept.append(p)
                if i >= nxt:
                    nxt += step
        fresh = kept
    latest = points[-1] if points else None
    return {
        "day": day,
        "points": [[p["at"], p["lat"], p["lon"], p["sog"], p.get("hdg"), p["state"]] for p in fresh],
        "latest": latest,
        "live": bool(latest) and time.time() - latest["at"] < LIVE_SECONDS,
        "total": len(points),
    }


# MARK: - The fishing log page


@app.get("/log")
async def log_page() -> FileResponse:
    return FileResponse(HERE / "log.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/log")
async def log_day(request: Request, day: str | None = None) -> dict:
    """The day's rows, marked ones included, the tally, the days that have entries, and the word lists for editing."""
    fishlog: FishLog = request.app.state.fishlog
    if day is not None and not DAY_PATTERN.match(day):
        raise HTTPException(400, "day is YYYY-MM-DD")
    day = day or FishLog.day(time.time())
    return {
        "boat": SETTINGS["boat_name"],
        "day": day,
        "today": FishLog.day(time.time()),
        "days": fishlog.days(),
        "rows": fishlog.list_day(day),
        "tally": fishlog.tally(day),
        "said": fishlog.tally_said(day),
        "words": {"events": list(EVENTS), "species": list(SPECIES), "spread": list(SPREAD), "outcomes": list(OUTCOMES)},
    }


class LogEdit(BaseModel):
    event: str | None = None
    species: str | None = None
    count: int | None = Field(default=None, ge=-50, le=50)
    spread: str | None = None
    outcome: str | None = None
    notes: str | None = Field(default=None, max_length=200)


@app.patch("/api/log/{event_id}")
async def log_edit(event_id: int, body: LogEdit, request: Request) -> dict:
    """Changes one row from the page. Empty strings clear a field; words must be from the lists."""
    fishlog: FishLog = request.app.state.fishlog
    fields = body.model_dump(exclude_unset=True)
    for key, allowed in (("event", EVENTS), ("species", SPECIES), ("spread", SPREAD), ("outcome", OUTCOMES)):
        if key in fields:
            if fields[key] == "":
                fields[key] = None
            if fields[key] is not None and fields[key] not in allowed:
                raise HTTPException(400, f"{key} must be one of {', '.join(allowed)}")
    if fields.get("event") is None and "event" in fields:
        raise HTTPException(400, "an entry needs an event")
    if "notes" in fields and fields["notes"] == "":
        fields["notes"] = None
    row = fishlog.edit(event_id, fields)
    if row is None:
        raise HTTPException(404, "no such entry")
    return row


class LogMark(BaseModel):
    deleted: bool


def clip_path(clip: str | None) -> Path | None:
    """The clip's file, only ever inside the clips folder."""
    if not clip:
        return None
    root = Path(SETTINGS["clips_dir"]).resolve()
    path = (root / clip).resolve()
    return path if path.is_relative_to(root) and path.exists() else None


@app.get("/api/log/{event_id}/clip")
async def log_clip(event_id: int, request: Request) -> FileResponse:
    """The seconds of audio around a spotted call, to hear what the spotter heard."""
    fishlog: FishLog = request.app.state.fishlog
    row = fishlog.db.execute("SELECT clip FROM events WHERE id = ?", (event_id,)).fetchone()
    path = clip_path(row["clip"]) if row else None
    if path is None:
        raise HTTPException(404, "no clip for this entry")
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-cache"})


@app.delete("/api/log/{event_id}/clip")
async def log_clip_delete(event_id: int, request: Request) -> dict:
    """The crew can delete any clip. The entry stays; only the audio goes."""
    fishlog: FishLog = request.app.state.fishlog
    row = fishlog.db.execute("SELECT clip FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such entry")
    path = clip_path(row["clip"])
    if path is not None:
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)
    fishlog.set_clip(event_id, None)
    return {"ok": True}


# MARK: - The rooms' metadata, where the spotter switch and the recording notice both live

metadata_lock = asyncio.Lock()


async def change_room_metadata(lk: api.LiveKitAPI, channel: str, changes: dict) -> None:
    """Changes some keys and leaves the rest. Does nothing if they are already so, or there is no such room."""
    async with metadata_lock:
        rooms = (await lk.room.list_rooms(api.ListRoomsRequest(names=[channel]))).rooms
        if not rooms:
            return
        try:
            old = json.loads(rooms[0].metadata or "{}")
        except json.JSONDecodeError:
            old = {}
        if any(k not in old or old[k] != v for k, v in changes.items()):
            await lk.room.update_room_metadata(
                api.UpdateRoomMetadataRequest(room=channel, metadata=json.dumps({**old, **changes})))


# MARK: - Recording a session. See recorder.py.


async def tell_rooms(lk: api.LiveKitAPI) -> None:
    """Every phone learns from its room whether it is being recorded."""
    for c in SETTINGS["channels"]:
        await change_room_metadata(lk, c, {METADATA_KEY: recorder.active_id or False})


async def keep_recording_notice(lk: api.LiveKitAPI) -> None:
    """Puts the notice right again after the audio server restarts, which loses it."""
    while True:
        try:
            await recorder.check()
            await tell_rooms(lk)
        except Exception:
            pass  # the audio server is down or restarting
        await asyncio.sleep(2)


def from_this_mac(request: Request) -> bool:
    """Whether the browser is on the Mac itself: a connection to oneself has the same address at both ends."""
    client = request.client.host if request.client else ""
    server = (request.scope.get("server") or ("",))[0]
    return client in ("127.0.0.1", "::1") or (client != "" and client == server)


def only_this_mac(request: Request) -> None:
    if not from_this_mac(request):
        raise HTTPException(403, "Transcripts can only be opened on the Mac itself.")


def session_or_404(sid: str) -> Path:
    path = recorder.path(sid)
    if path is None:
        raise HTTPException(404, "no such session")
    return path


@app.get("/api/recording")
async def recording_get(request: Request) -> dict:
    people = {}
    for channel, person, _ in recorder.tracks.values():
        if not person.identity.startswith(VOICE_PREFIX) and person.identity != SETTINGS["assistant_name"]:
            people[person.identity] = {"name": person.name or person.identity, "recorded": recorder.shows_notice(person)}
    return {
        "on": recorder.session is not None,
        "started": recorder.session["started"] if recorder.session else None,
        "stopped_because": recorder.stopped_because,
        "people": sorted(people.values(), key=lambda p: p["name"].lower()),
        "transcripts_here": from_this_mac(request),
    }


class RecordingSwitch(BaseModel):
    on: bool


@app.post("/api/recording")
async def recording_set(body: RecordingSwitch, request: Request) -> dict:
    if body.on:
        try:
            recorder.begin()
        except (RuntimeError, OSError) as e:
            raise HTTPException(507, str(e))
    else:
        await recorder.stop()
    try:
        await tell_rooms(request.app.state.livekit)
    except Exception:
        pass  # keep_recording_notice tries again; no phone is recorded until it has been told
    return await recording_get(request)


@app.get("/sessions")
async def sessions_page() -> FileResponse:
    return FileResponse(HERE / "sessions.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/sessions")
async def sessions_list(request: Request) -> dict:
    only_this_mac(request)
    return {"boat": SETTINGS["boat_name"], "folder": str(recorder.folder), "sessions": recorder.sessions()}


@app.get("/api/sessions/{sid}/transcript", response_class=PlainTextResponse)
async def session_transcript(sid: str, request: Request) -> str:
    only_this_mac(request)
    path = session_or_404(sid) / "transcript.md"
    if not path.exists():
        raise HTTPException(404, "no transcript yet")
    return path.read_text()


@app.post("/api/sessions/{sid}/transcribe")
async def session_transcribe(sid: str, request: Request) -> dict:
    only_this_mac(request)
    session_or_404(sid)
    state = next(s["state"] for s in recorder.sessions() if s["id"] == sid)
    if state not in ("done", "failed"):
        raise HTTPException(409, "It is already on its way")
    recorder.retry(sid)
    return {"ok": True}


@app.delete("/api/sessions/{sid}")
async def session_delete(sid: str, request: Request) -> dict:
    """Removes the audio and the transcript for good."""
    only_this_mac(request)
    session_or_404(sid)
    if sid == recorder.active_id:
        raise HTTPException(409, "Stop the recording first")
    recorder.delete(sid)
    return {"ok": True}


# MARK: - The spotter switch

SPOTTER_KEY = "spotter"


async def spotter_state(lk: api.LiveKitAPI) -> dict:
    """Per spotter channel: on or off from the room's metadata, and whether the room exists at all.
    The assistant keeps the rooms alive as a hidden participant, so no room means no assistant."""
    channels = SETTINGS["spotter_channels"]
    rooms = await lk.room.list_rooms(api.ListRoomsRequest(names=channels))
    by_name = {r.name: r for r in rooms.rooms}
    out = {}
    for c in channels:
        room = by_name.get(c)
        on = True
        if room is not None and room.metadata:
            try:
                on = bool(json.loads(room.metadata).get(SPOTTER_KEY, True))
            except json.JSONDecodeError:
                pass
        out[c] = {"on": on, "present": room is not None}
    return out


@app.get("/api/spotter")
async def spotter_get(request: Request) -> dict:
    try:
        return {"channels": await spotter_state(request.app.state.livekit)}
    except Exception as e:
        return {"channels": {}, "error": str(e) or type(e).__name__}


class SpotterSwitch(BaseModel):
    on: bool


@app.post("/api/spotter")
async def spotter_set(body: SpotterSwitch, request: Request) -> dict:
    """The helm's switch: the room's metadata carries it to the assistant, which stops listening at once."""
    lk: api.LiveKitAPI = request.app.state.livekit
    state = await spotter_state(lk)
    for c, st in state.items():
        if not st["present"]:
            continue
        await change_room_metadata(lk, c, {SPOTTER_KEY: body.on})
    return {"channels": await spotter_state(lk)}


@app.post("/api/log/{event_id}/deleted")
async def log_mark(event_id: int, body: LogMark, request: Request) -> dict:
    """Marks a row out of the tally, or back in. Nothing is ever removed from the file."""
    fishlog: FishLog = request.app.state.fishlog
    row = fishlog.set_deleted(event_id, body.deleted)
    if row is None:
        raise HTTPException(404, "no such entry")
    return row


# ---- Test bench: one person testing several phones. See testbench.py. ----


class LogLines(BaseModel):
    device_id: str
    name: str = "phone"
    lines: list[str] = Field(max_length=2000)


class VoicesRequest(BaseModel):
    on: bool


class RunRequest(BaseModel):
    minutes: float = Field(default=30, gt=0, le=600)
    record: bool = False


class CommandRequest(BaseModel):
    device_id: str
    action: str


def checked_device_id(device_id: str) -> str:
    if not DEVICE_ID_PATTERN.match(device_id):
        raise HTTPException(400, "device_id must be 8-64 letters, digits or hyphens")
    return device_id


@app.post("/api/report")
async def report(body: dict, request: Request) -> dict:
    """A phone in test mode says what it is sending and hearing. The reply carries its commands."""
    checked_device_id(str(body.get("device_id", "")))
    # Where the report came from is where the bench pings during a run. Nothing is stored.
    address = request.client.host if request.client else None
    return {"commands": bench.accept_report(body, address)}


@app.post("/api/log")
async def phone_log(body: LogLines) -> dict:
    bench.append_log(checked_device_id(body.device_id), body.name, body.lines)
    return {"ok": True}


@app.get("/api/test")
async def test_state() -> dict:
    return {"boat": SETTINGS["boat_name"], "channels": SETTINGS["channels"], **bench.view()}


@app.post("/api/test/voices")
async def test_voices(body: VoicesRequest) -> dict:
    if body.on:
        bench.start_voices()
    else:
        await bench.stop_voices()
    return {"voices": bench.voices_on}


@app.post("/api/test/run")
async def test_run(body: RunRequest) -> dict:
    return {"run": await bench.start_run(body.minutes, body.record)}


@app.post("/api/test/run/stop")
async def test_run_stop() -> dict:
    return {"last_run": await bench.stop_run()}


@app.post("/api/test/command")
async def test_command(body: CommandRequest) -> dict:
    try:
        bench.queue_command(checked_device_id(body.device_id), body.action)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/test/log/{device_id}", response_class=PlainTextResponse)
async def test_log(device_id: str) -> str:
    return bench.read_log(checked_device_id(device_id))


@app.get("/test")
async def test_page() -> FileResponse:
    return FileResponse(HERE / "test.html", headers={"Cache-Control": "no-cache"})
