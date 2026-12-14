"""Cutting a talker's audio into utterances, for the spotter.

Audio from a seat on the crew channel arrives in 10 ms frames all day. The spotter wants whole
calls, "right long!" or "got him on", with a little room either side. This keeps a rolling
level of the quiet between words as the noise floor, opens on a few frames clearly above it,
and closes after a short silence. Nothing is kept beyond the utterance in hand and a second of
lead-in; an utterance that matches nothing is dropped on the spot.
"""

from __future__ import annotations

from collections import deque
from typing import Optional

import numpy as np

SAMPLE_RATE = 16000
FRAME = SAMPLE_RATE // 50        # 20 ms
LEAD_IN_SECONDS = 0.6            # kept before the first loud frame
HANG_SECONDS = 0.7               # quiet that ends an utterance: most of the last 0.7 s under the floor's lip
MIN_SECONDS = 0.4                # shorter than this is a cough or a click
MAX_SECONDS = 8.0                # longer is cut here and handed over
OPEN_ABOVE_DB = 7.0              # the smoothed level this far above the floor opens
CLOSE_ABOVE_DB = 3.5             # and this close to the floor is quiet
SMOOTH_FRAMES = 5                # 100 ms of levels averaged, so the noise's own flicker does not count
OPEN_FRAMES = 3
SILENCE_DB = -80.0               # below this is no sound at all, only the connection coming up


class Segmenter:
    def __init__(self):
        self.pending = np.zeros(0, dtype=np.float32)
        self.lead_in: deque[np.ndarray] = deque(maxlen=int(LEAD_IN_SECONDS * 50))
        self.levels: deque[float] = deque(maxlen=SMOOTH_FRAMES)
        self.quiet: deque[bool] = deque(maxlen=int(HANG_SECONDS * 50))
        self.floor_db: Optional[float] = None   # learned from the first frames; nothing opens in the first second
        self.seen = 0
        self.open = False
        self.loud_run = 0
        self.frames: list[np.ndarray] = []

    def feed(self, pcm: np.ndarray) -> list[np.ndarray]:
        """Takes any length of float32 audio; returns the utterances completed by it."""
        out: list[np.ndarray] = []
        self.pending = np.concatenate([self.pending, pcm]) if self.pending.size else pcm
        while self.pending.size >= FRAME:
            frame, self.pending = self.pending[:FRAME], self.pending[FRAME:]
            done = self._frame(frame)
            if done is not None:
                out.append(done)
        return out

    def _frame(self, frame: np.ndarray) -> Optional[np.ndarray]:
        self.levels.append(20 * np.log10(float(np.sqrt(np.mean(frame ** 2))) + 1e-9))
        level = sum(self.levels) / len(self.levels)
        # The floor is the average level of the noise between calls, learned over about a second
        # while nothing is open and held while a call is. Boat noise wanders a few dB about it, so
        # "quiet" is judged over the last 0.7 s by majority, not by every frame at once.
        if level < SILENCE_DB:
            return None  # digital silence, before the stream flows: not a floor to learn from
        self.seen += 1
        if self.floor_db is None:
            self.floor_db = level
        elif not self.open:
            self.floor_db += (level - self.floor_db) * 0.02
        elif level > self.floor_db:
            # Open, the floor still creeps up: a floor learned too low (the stream came up quietly)
            # would otherwise hold an utterance open forever, 8 s at a time.
            self.floor_db += (level - self.floor_db) * 0.004
        loud = level > self.floor_db + OPEN_ABOVE_DB and self.seen > 50
        quiet = level < self.floor_db + CLOSE_ABOVE_DB
        if not self.open:
            self.lead_in.append(frame)
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= OPEN_FRAMES:
                self.open = True
                self.frames = list(self.lead_in)
                self.lead_in.clear()
                self.quiet.clear()
            return None
        self.frames.append(frame)
        self.quiet.append(quiet)
        seconds = len(self.frames) * FRAME / SAMPLE_RATE
        hung = len(self.quiet) == self.quiet.maxlen and sum(self.quiet) >= 0.8 * self.quiet.maxlen
        if hung or seconds >= MAX_SECONDS:
            audio = np.concatenate(self.frames)
            self.open, self.frames, self.loud_run = False, [], 0
            self.levels.clear()
            self.quiet.clear()
            return audio if seconds - HANG_SECONDS >= MIN_SECONDS else None
        return None
