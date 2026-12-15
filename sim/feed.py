"""Feeds a scenario, or a GPX track, into Signal K as NMEA 0183 over UDP, standing in for the gateway.

    server/.venv/bin/python sim/feed.py sailfish                 # at real time
    server/.venv/bin/python sim/feed.py marlin --speed 10        # ten times faster
    server/.venv/bin/python sim/feed.py --gpx a-day.gpx --speed 20
    server/.venv/bin/python sim/feed.py --list

Signal K's UDP provider listens on port 10110 (server/signalk/config/settings.json). The samples
are stamped with the clock as they go out, so Signal K and the tracker see them as now.
"""

from __future__ import annotations

import argparse
import datetime as dt
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nmea  # noqa: E402
from scenarios import SCENARIOS, samples, trimmed  # noqa: E402


def gpx_samples(path: Path):
    """A GPX track replayed: speed and course come from the points; heading is taken as the course."""
    import math
    import xml.etree.ElementTree as ET

    ns = {"g": "http://www.topografix.com/GPX/1/1"}
    root = ET.parse(path).getroot()
    pts = root.findall(".//g:trkpt", ns) or root.findall(".//{http://www.topografix.com/GPX/1/0}trkpt")
    last = None
    for i, p in enumerate(pts):
        lat, lon = float(p.get("lat")), float(p.get("lon"))
        when = p.find("g:time", ns)
        t = dt.datetime.fromisoformat(when.text.replace("Z", "+00:00")).timestamp() if when is not None else float(i)
        if last is None:
            sog, cog = 0.0, 0.0
        else:
            dts = max(t - last[2], 1e-3)
            dlat = (lat - last[0]) * 111_320
            dlon = (lon - last[1]) * 111_320 * math.cos(math.radians(lat))
            sog = math.hypot(dlat, dlon) / dts * 3600 / 1852
            cog = math.degrees(math.atan2(dlon, dlat)) % 360
        yield {"t": t, "lat": lat, "lon": lon, "sog": sog, "cog": cog, "heading": cog, "rot": 0.0, "rpm": 0.0}
        last = (lat, lon, t)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", nargs="?", choices=sorted(SCENARIOS))
    ap.add_argument("--gpx", type=Path)
    ap.add_argument("--speed", type=float, default=1.0, help="how many simulated seconds per real second")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=10110)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--trim", action="store_true", help="less plain trolling at each end")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.list:
        for name, make in SCENARIOS.items():
            legs = make()
            print(f"{name:14} {sum(l.seconds for l in legs) / 60:5.1f} min  " + ", ".join(dict.fromkeys(l.note for l in legs)))
        return
    if args.gpx:
        stream = gpx_samples(args.gpx)
    elif args.scenario:
        legs = SCENARIOS[args.scenario]()
        stream = samples(trimmed(legs) if args.trim else legs, seed=args.seed)
    else:
        ap.error("a scenario or --gpx")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    started = time.monotonic()
    first = None
    n = 0
    for s in stream:
        first = s["t"] if first is None else first
        due = started + (s["t"] - first) / args.speed
        delay = due - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        for line in nmea.sentences(s, dt.datetime.now(dt.timezone.utc)):
            sock.sendto(line.encode(), (args.host, args.port))
        n += 1
        if n % 60 == 0:
            print(f"{s['t'] / 60:5.1f} min  {s.get('note', ''):24} {s['sog']:4.1f} kt  hdg {s['heading']:5.1f}  cog {s['cog']:5.1f}")
    print(f"done: {n} samples")


if __name__ == "__main__":
    main()
