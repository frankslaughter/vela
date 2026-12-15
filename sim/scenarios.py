"""The boat's movement for a scripted fishing scenario, one sample a second.

Each scenario is a list of legs. A leg says how the boat moves for some seconds: speed over the
ground, how fast the heading turns, whether the boat goes ahead or astern, and the engine RPM.
Position is integrated from the course and speed, starting off Kona. GPS jitter, a wandering
course and the noise of a boat in a seaway are added so the tracker sees something like a real
feed and not a textbook.

    from scenarios import SCENARIOS
    for sample in SCENARIOS["sailfish"]():
        ...

A sample is a dict: t (seconds from the start), lat, lon, sog (knots), cog and heading (degrees
true), rot (degrees a second, positive to starboard), rpm, depth (m), temp (C).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable, Iterator

NM = 1852.0
START = (19.60, -156.05)   # off Kona
TROLL_KT = 7.0
TROLL_RPM = 1150


@dataclass
class Leg:
    seconds: float
    sog: float                 # knots over the ground
    turn: float = 0.0          # heading change, degrees a second, positive to starboard
    astern: bool = False       # going backwards: course over the ground opposite the heading
    rpm: float = TROLL_RPM
    note: str = ""


def _bursts(total: float, back: float = 15.0, pause: float = 7.0, sog: float = 3.5) -> list[Leg]:
    """A back-down: bursts astern with pauses between, the heading hunting a little."""
    legs, t = [], 0.0
    while t < total:
        legs.append(Leg(min(back, total - t), sog, turn=random.uniform(-1.5, 1.5), astern=True, rpm=900, note="backing"))
        t += back
        if t < total:
            legs.append(Leg(min(pause, total - t), 0.6, turn=random.uniform(-1.0, 1.0), astern=True, rpm=650, note="backing pause"))
            t += pause
    return legs


def _resume() -> list[Leg]:
    """Idling ahead, then up to trolling speed and settled."""
    return [Leg(40, 2.5, rpm=700, note="idling ahead"), Leg(30, 5.0, rpm=950, note="coming up"),
            Leg(240, TROLL_KT, note="trolling")]


def trolling() -> list[Leg]:
    return [Leg(600, TROLL_KT, note="trolling")]


def spread_reset() -> list[Leg]:
    """A turn to run the other way along the ledge: 180 degrees in a minute, then straight."""
    return [Leg(180, TROLL_KT, note="trolling"), Leg(60, 6.0, turn=3.0, note="turning"), Leg(300, TROLL_KT, note="trolling")]


def sailfish() -> list[Leg]:
    """Circling a sailfish at trolling speed for four minutes, then backing down to it."""
    return [Leg(180, TROLL_KT, note="trolling"), Leg(240, 6.0, turn=3.6, note="circling"),
            Leg(20, 2.0, rpm=700, note="stopping"), *_bursts(100), *_resume()]


def marlin() -> list[Leg]:
    """A blue marlin: throttle up and run after it, then a back-down."""
    return [Leg(180, TROLL_KT, note="trolling"), Leg(30, 10.0, turn=0.5, rpm=1600, note="accelerating"),
            Leg(120, 14.0, turn=0.3, rpm=1900, note="chasing"), Leg(12, 6.0, rpm=800, note="off the throttles"),
            Leg(25, 1.5, rpm=700, note="stopped"), *_bursts(150), *_resume()]


def double() -> list[Leg]:
    """Two fish on: a back-down, a move forward to the second, another back-down."""
    return [Leg(180, TROLL_KT, note="trolling"), Leg(20, 2.0, rpm=700, note="stopping"), *_bursts(90),
            Leg(50, 3.0, turn=1.0, rpm=800, note="forward to the second"), *_bursts(110), *_resume()]


SCENARIOS: dict[str, Callable[[], list[Leg]]] = {
    "trolling": trolling, "spread_reset": spread_reset, "sailfish": sailfish, "marlin": marlin, "double": double,
}

# What the tracker should make of each: the states in order, repeats collapsed.
EXPECTED = {
    "trolling": ["TROLLING"],
    "spread_reset": ["TROLLING"],
    "sailfish": ["TROLLING", "CIRCLING", "BACKING", "RESUMING", "TROLLING"],
    "marlin": ["TROLLING", "CHASING", "BACKING", "RESUMING", "TROLLING"],
    "double": ["TROLLING", "BACKING", "RESUMING", "BACKING", "RESUMING", "TROLLING"],
}
BACKDOWNS = {"trolling": 0, "spread_reset": 0, "sailfish": 1, "marlin": 1, "double": 2}


def trimmed(legs: list[Leg], lead: float = 60.0, tail: float = 90.0) -> list[Leg]:
    """The same scenario with less plain trolling at each end, for a live run at real time."""
    legs = [Leg(**vars(l)) for l in legs]
    if legs and legs[0].note == "trolling":
        legs[0].seconds = min(legs[0].seconds, lead)
    if legs and legs[-1].note == "trolling":
        legs[-1].seconds = min(legs[-1].seconds, tail)
    return legs


def samples(legs: list[Leg], seed: int = 1, start: tuple[float, float] = START, heading: float = 90.0) -> Iterator[dict]:
    """One sample a second along the legs, with the noise of a real feed."""
    rng = random.Random(seed)
    lat, lon = start
    t = 0
    sea = 0.0  # a slow wander of the course in the seaway
    for leg in legs:
        for _ in range(int(leg.seconds)):
            heading = (heading + leg.turn + rng.gauss(0, 0.4)) % 360
            sea = 0.9 * sea + rng.gauss(0, 1.0)
            sog = max(0.0, leg.sog + rng.gauss(0, 0.25))
            track = (heading + 180.0) % 360 if leg.astern else heading
            cog = (track + sea + rng.gauss(0, 2.0 if sog > 1.5 else 25.0)) % 360
            metres = sog * NM / 3600
            lat += metres * math.cos(math.radians(cog)) / 111_320
            lon += metres * math.sin(math.radians(cog)) / (111_320 * math.cos(math.radians(lat)))
            yield {"t": t, "lat": lat + rng.gauss(0, 1.5e-5), "lon": lon + rng.gauss(0, 1.5e-5), "sog": sog, "cog": cog,
                   "heading": heading, "rot": leg.turn + rng.gauss(0, 0.3), "rpm": leg.rpm + rng.gauss(0, 15),
                   "depth": 600 + 20 * math.sin(t / 300), "temp": 26.4, "note": leg.note}
            t += 1
