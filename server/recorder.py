"""Recording a session on the Mac, and having it transcribed afterwards.

Off unless someone turns it on from the dashboard, and off again after a restart. While it is on:

- The room's metadata carries the session's id. Each phone then shows that it is being recorded,
  says so in the ear, and answers by putting the same id on its own seat.
- Only a phone that has answered is recorded. One that cannot show the notice, such as an older
  Vela, is left out, and the dashboard says so. Nothing said to Vela with Ask is recorded either.

Audio goes to <sessions>/<id>/, one WAV for each stretch a person was sending, with the time it
began in chunks.jsonl. When the recording stops, transcribe_session.py (beside the assistant, with
its speech model) runs as a program of its own and writes transcript.md. Nothing leaves the Mac.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

from livekit import rtc

# Permanent: the contract between the apps and the base station.
METADATA_KEY = "recording"          # in the room's metadata: the session's id, or false
SHOWN_ATTRIBUTE = "recording_shown"  # on a phone's seat: the id of the session it is showing

SESSION_ID = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}$")
RATE = 16000
GAP_SECONDS = 1.0          # nothing arriving for this long ends a file; the next sound starts another
DRIFT_SECONDS = 0.3        # a file this far behind the clock is padded with silence
ALONE_MINUTES = 30         # a recording nobody is in stops by itself: someone forgot it
MIN_FREE_BYTES = 2 * 1024 ** 3
TRANSCRIBE = Path(__file__).resolve().parent.parent / "assistant" / "transcribe_session.py"


class Recorder:
    def __init__(self, folder: Path, model: str) -> None:
        self.folder = folder
        self.model = model
        self.session: dict | None = None
        self.stopped_because: str | None = None
        # track sid -> (channel, participant, track), kept current by the activity monitor.
        self.tracks: dict[str, tuple[str, rtc.RemoteParticipant, rtc.Track]] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.last_heard = 0.0
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.worker: asyncio.Task | None = None

    # ---- Life of the service ----

    def start(self) -> None:
        """Nothing records after a restart. A session the last run left unfinished is transcribed now."""
        self.worker = asyncio.create_task(self._transcribe_queue())
        for info in self.sessions():
            if info["state"] in ("recording", "waiting", "transcribing"):
                self._save(info["id"], state="waiting", ended=info.get("ended") or self._last_write(info["id"]))
                self.queue.put_nowait(info["id"])

    async def shutdown(self) -> None:
        await self.stop(transcribe=False)
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)

    # ---- On and off ----

    @property
    def active_id(self) -> str | None:
        return self.session["id"] if self.session else None

    def begin(self) -> None:
        if self.session:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.folder).free < MIN_FREE_BYTES:
            raise RuntimeError("The Mac has less than 2 GB free. Make room, then record.")
        now = time.time()
        sid = datetime.fromtimestamp(now).strftime("%Y-%m-%d-%H%M%S")
        (self.folder / sid).mkdir()
        self.session = {"id": sid, "started": now}
        self.stopped_because = None
        self.last_heard = now
        self._save(sid, state="recording", started=now)
        for key in self.tracks:
            self._record(key)

    async def stop(self, because: str | None = None, transcribe: bool = True) -> None:
        session, self.session = self.session, None
        if session is None:
            return
        self.stopped_because = because
        tasks, self.tasks = list(self.tasks.values()), {}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._save(session["id"], state="waiting", ended=time.time())
        if transcribe:
            self.queue.put_nowait(session["id"])

    async def check(self) -> None:
        """Every few seconds: stops a recording that has been forgotten, or that is filling the disk."""
        if not self.session:
            return
        if time.time() - self.last_heard > ALONE_MINUTES * 60:
            await self.stop(f"Nobody was being recorded for {ALONE_MINUTES} minutes")
        elif shutil.disk_usage(self.folder).free < MIN_FREE_BYTES / 2:
            await self.stop("The Mac is nearly out of space")

    # ---- The audio ----

    def track_added(self, channel: str, participant: rtc.RemoteParticipant, key: str, track: rtc.Track) -> None:
        self.tracks[key] = (channel, participant, track)
        if self.session:
            self._record(key)

    def track_removed(self, key: str) -> None:
        self.tracks.pop(key, None)
        task = self.tasks.pop(key, None)
        if task:
            task.cancel()

    def channel_gone(self, channel: str) -> None:
        for key in [k for k, (c, _, _) in self.tracks.items() if c == channel]:
            self.track_removed(key)

    def shows_notice(self, participant: rtc.RemoteParticipant) -> bool:
        return self.session is not None and participant.attributes.get(SHOWN_ATTRIBUTE) == self.session["id"]

    def _record(self, key: str) -> None:
        if key not in self.tasks:
            self.tasks[key] = asyncio.create_task(self._write(self.session["id"], key, *self.tracks[key]))

    async def _write(self, sid: str, key: str, channel: str, participant: rtc.RemoteParticipant, track: rtc.Track) -> None:
        folder = self.folder / sid
        stream = rtc.AudioStream(track, sample_rate=RATE, num_channels=1)
        out, began, written, last = None, 0.0, 0, 0.0
        try:
            async for event in stream:
                now = time.time()
                allowed = self.shows_notice(participant) and participant.attributes.get("asking") != "1"
                if out and (not allowed or now - last > GAP_SECONDS):
                    out.close()
                    out = None
                if not allowed:
                    continue
                data = bytes(event.frame.data)
                samples = len(data) // 2
                if out is None:
                    began, written = now - samples / RATE, 0
                    name = f"{key}-{int(began * 1000)}.wav"
                    out = wave.open(str(folder / name), "wb")
                    out.setnchannels(1)
                    out.setsampwidth(2)
                    out.setframerate(RATE)
                    with open(folder / "chunks.jsonl", "a") as f:
                        f.write(json.dumps({"file": name, "began": began, "identity": participant.identity,
                                            "name": participant.name or participant.identity, "channel": channel}) + "\n")
                behind = (now - began) - (written + samples) / RATE
                if behind > DRIFT_SECONDS:
                    pad = int(behind * RATE)
                    out.writeframes(bytes(pad * 2))
                    written += pad
                out.writeframes(data)  # also brings the header up to date, so a power cut loses nothing
                written += samples
                last = self.last_heard = now
        finally:
            if out:
                out.close()
            await stream.aclose()

    # ---- The transcript ----

    async def _transcribe_queue(self) -> None:
        while True:
            sid = await self.queue.get()
            if not (self.folder / sid).is_dir():
                continue  # deleted while it waited
            self._save(sid, state="transcribing", problem=None)
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    sys.executable, str(TRANSCRIBE), str(self.folder / sid), "--model", self.model,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                _, err = await process.communicate()
                if not (self.folder / sid).is_dir():
                    continue
                if process.returncode == 0:
                    self._save(sid, state="done")
                else:
                    lines = err.decode(errors="replace").strip().splitlines()
                    self._save(sid, state="failed", problem=lines[-1] if lines else "The transcriber stopped")
            except asyncio.CancelledError:
                if process and process.returncode is None:
                    process.terminate()
                raise
            except Exception as e:
                self._save(sid, state="failed", problem=str(e) or type(e).__name__)

    def retry(self, sid: str) -> None:
        self._save(sid, state="waiting", problem=None)
        self.queue.put_nowait(sid)

    # ---- What is on the disk ----

    def path(self, sid: str) -> Path | None:
        """The session's folder, only ever inside the sessions folder."""
        path = self.folder / sid
        return path if SESSION_ID.match(sid) and path.is_dir() else None

    def sessions(self) -> list[dict]:
        if not self.folder.is_dir():
            return []
        found = []
        for path in sorted(self.folder.iterdir(), reverse=True):
            if self.path(path.name) is None:
                continue
            info = self._load(path.name)
            names = {c["name"] for c in self._chunks(path)}
            found.append({"id": path.name, "state": "waiting", **info, "people": sorted(names),
                          "bytes": sum(f.stat().st_size for f in path.glob("*.wav")),
                          "has_transcript": (path / "transcript.md").exists()})
        return found

    def delete(self, sid: str) -> None:
        path = self.path(sid)
        if path:
            shutil.rmtree(path)

    @staticmethod
    def _chunks(path: Path) -> list[dict]:
        try:
            lines = (path / "chunks.jsonl").read_text().splitlines()
        except FileNotFoundError:
            return []
        chunks = []
        for line in lines:
            try:
                chunks.append(json.loads(line))
            except json.JSONDecodeError:
                pass  # cut short by a power cut
        return chunks

    def _last_write(self, sid: str) -> float:
        return max(f.stat().st_mtime for f in [self.folder / sid, *(self.folder / sid).iterdir()])

    def _load(self, sid: str) -> dict:
        try:
            return json.loads((self.folder / sid / "session.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save(self, sid: str, **changes) -> None:
        path = self.folder / sid / "session.json"
        fresh = path.with_suffix(".tmp")
        fresh.write_text(json.dumps({**self._load(sid), **changes}))
        fresh.replace(path)
