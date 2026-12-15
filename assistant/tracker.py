"""The fight tracker: five states from the boat's movement, one sample a second.

    TROLLING   steady speed in the trolling band, heading more or less held
    CIRCLING   turning the same way for more than two minutes at trolling speed: a sailfish
               being worked. A spread-reset turn is half that and never gets here.
    CHASING    well above trolling speed for twenty seconds or more: running after a marlin.
               It lasts until the boat backs down or is back at trolling speed; a stop with the
               fish still on is part of the chase, as it is of the circling
    BACKING    course over the ground opposite the heading, in bursts: the finish of a fight
    RESUMING   the fight over, the boat not yet back at steady trolling speed for a minute

Billfish do not throttle the boat back at hookup, so the tracker does not try to see one; what
it sees is the fight and its end. It is the witness, not the record: the assistant uses its
transitions to confirm what the crew called, to stamp the position of a release, and to ask one
question when the boat backed down with nothing logged. Position, speed, course and heading are
enough; RPM and rate of turn are kept in the track for later and sharpen nothing yet.

The thresholds are plain numbers at the top, to be tuned against this boat's own tracks.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

TROLL_MIN_KT = 4.5
TROLL_MAX_KT = 9.5
CHASE_KT = 11.5            # faster than this, for CHASE_SECONDS, is a chase
CHASE_SECONDS = 20
CHASE_OVER_KT = 10.0       # and slower than this for as long ends it
SETTLE_SECONDS = 30        # a chase or circling is over once the boat has trolled steadily this long
CIRCLE_DEGREES = 330.0     # this much heading change the same way within CIRCLE_SECONDS
CIRCLE_SECONDS = 120
CIRCLE_OVER_DEGREES = 60.0 # under this over the last minute, the circling has stopped
BACK_ANGLE = 120.0         # course this far from the heading, moving, is going astern
BACK_MIN_KT = 1.5          # slower than this the course over the ground means nothing
BACK_SECONDS = 5           # astern for this long starts a back-down
BACK_HOLD_SECONDS = 30     # a pause in the bursts shorter than this is the same back-down
RESUME_SECONDS = 60        # steady trolling for this long after a fight, and the fight is over
STEADY_ROT = 2.0           # degrees a second; under this the heading counts as held


@dataclass
class Sample:
    at: float                  # epoch seconds
    lat: float
    lon: float
    sog: float                 # knots
    cog: float                 # degrees true
    heading: Optional[float]   # degrees true; None without a compass
    rpm: Optional[float] = None
    rot: Optional[float] = None


@dataclass
class Transition:
    at: float
    before: str
    after: str


@dataclass
class BackDown:
    started: float
    ended: Optional[float] = None
    where: Optional[tuple[float, float]] = None  # the position at the end


@dataclass
class Fight:
    """From the first state that is not trolling to the return to it."""
    started: float
    ended: Optional[float] = None
    chased: bool = False
    circled: bool = False
    backdowns: list[BackDown] = field(default_factory=list)

    @property
    def fish(self) -> int:
        return len(self.backdowns)


def angle_between(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


class Tracker:
    def __init__(self):
        self.state = "TROLLING"
        self.since = 0.0
        self.headings: deque[tuple[float, float]] = deque()   # (at, unwrapped heading)
        self._unwrapped = 0.0
        self._last_heading: Optional[float] = None
        self.speeds: deque[tuple[float, float]] = deque()     # (at, sog)
        self.astern: deque[tuple[float, bool]] = deque()      # (at, going astern)
        self.last_astern_at = 0.0
        self.steady_since: Optional[float] = None
        self.fight: Optional[Fight] = None
        self.fights: list[Fight] = []
        self.last: Optional[Sample] = None

    # MARK: - Feeding it

    def feed(self, s: Sample) -> list[Transition]:
        """One sample; returns the transitions it caused (usually none)."""
        self.last = s
        if not self.since:
            self.since = s.at
        self._remember(s)
        out: list[Transition] = []
        wanted = self._decide(s)
        if wanted != self.state:
            out.append(self._go(wanted, s))
        return out

    def _remember(self, s: Sample) -> None:
        h = s.heading if s.heading is not None else s.cog
        if self._last_heading is not None:
            self._unwrapped += (h - self._last_heading + 180.0) % 360.0 - 180.0
        self._last_heading = h
        self.headings.append((s.at, self._unwrapped))
        while self.headings and s.at - self.headings[0][0] > CIRCLE_SECONDS:
            self.headings.popleft()
        self.speeds.append((s.at, s.sog))
        while self.speeds and s.at - self.speeds[0][0] > max(CHASE_SECONDS, RESUME_SECONDS):
            self.speeds.popleft()
        astern = s.heading is not None and s.sog >= BACK_MIN_KT and angle_between(s.cog, s.heading) > BACK_ANGLE
        self.astern.append((s.at, astern))
        while self.astern and s.at - self.astern[0][0] > BACK_SECONDS:
            self.astern.popleft()
        if astern:
            self.last_astern_at = s.at
        rot = s.rot if s.rot is not None else self._turn_rate(s.at, 10)
        steady = TROLL_MIN_KT <= s.sog <= TROLL_MAX_KT and abs(rot) < STEADY_ROT
        if steady:
            self.steady_since = self.steady_since or s.at
        else:
            self.steady_since = None

    def _turn_rate(self, now: float, seconds: float) -> float:
        for at, h in self.headings:
            if now - at <= seconds:
                return (self._unwrapped - h) / max(now - at, 1.0)
        return 0.0

    def _heading_change(self, now: float, seconds: float) -> float:
        """Net heading change over the last seconds, signed."""
        for at, h in self.headings:
            if now - at <= seconds:
                return self._unwrapped - h
        return 0.0

    def _speed_for(self, now: float, seconds: float, above: Optional[float] = None, below: Optional[float] = None) -> bool:
        """Every sample of the last seconds above or below a speed, with a full window seen."""
        window = [sog for at, sog in self.speeds if now - at <= seconds]
        if len(window) < seconds * 0.8:
            return False
        if above is not None:
            return all(v > above for v in window)
        return all(v < below for v in window)

    def _trolling_for(self, now: float, seconds: float) -> bool:
        window = [sog for at, sog in self.speeds if now - at <= seconds]
        return len(window) >= seconds * 0.8 and all(TROLL_MIN_KT <= v <= TROLL_MAX_KT for v in window)

    # MARK: - Deciding

    def _decide(self, s: Sample) -> str:
        now = s.at
        backing_now = sum(1 for _, a in self.astern if a) >= BACK_SECONDS * 0.8 and len(self.astern) >= BACK_SECONDS
        if self.state == "BACKING":
            if now - self.last_astern_at <= BACK_HOLD_SECONDS:
                return "BACKING"
            return "RESUMING"
        if backing_now:
            return "BACKING"
        if self.state == "CHASING":
            # A chase ends in a back-down or with the boat back at trolling speed. Slowing and
            # stopping with the fish still on is the same chase, not the fight's end.
            if self._speed_for(now, CHASE_SECONDS, below=CHASE_OVER_KT) and self._trolling_for(now, SETTLE_SECONDS):
                return "RESUMING"
            return "CHASING"
        if self._speed_for(now, CHASE_SECONDS, above=CHASE_KT):
            return "CHASING"
        if self.state == "CIRCLING":
            if abs(self._heading_change(now, 60)) < CIRCLE_OVER_DEGREES and self._trolling_for(now, SETTLE_SECONDS):
                return "RESUMING"
            return "CIRCLING"
        change = self._heading_change(now, CIRCLE_SECONDS)
        if abs(change) >= CIRCLE_DEGREES and s.sog <= TROLL_MAX_KT and len(self.headings) >= CIRCLE_SECONDS * 0.8:
            return "CIRCLING"
        if self.state == "RESUMING":
            if self.steady_since and now - self.steady_since >= RESUME_SECONDS:
                return "TROLLING"
            return "RESUMING"
        return "TROLLING"

    def _go(self, to: str, s: Sample) -> Transition:
        t = Transition(s.at, self.state, to)
        if to != "TROLLING" and self.fight is None:
            self.fight = Fight(started=s.at)
        if self.fight is not None:
            if to == "CHASING":
                self.fight.chased = True
            if to == "CIRCLING":
                self.fight.circled = True
            if to == "BACKING":
                self.fight.backdowns.append(BackDown(started=s.at - BACK_SECONDS))
            if self.state == "BACKING" and self.fight.backdowns:
                bd = self.fight.backdowns[-1]
                bd.ended = self.last_astern_at or s.at
                bd.where = (s.lat, s.lon)
            if to == "TROLLING":
                self.fight.ended = s.at - RESUME_SECONDS
                self.fights.append(self.fight)
                self.fight = None
        self.state, self.since = to, s.at
        return t

    def describe(self) -> str:
        """For the state block and the log line."""
        held = f"{int((self.last.at if self.last else time.time()) - self.since)} s" if self.since else ""
        return f"{self.state.lower()} {held}".strip()
