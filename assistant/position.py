"""Where the boat is and how it moves, from Signal K.

Position.current() asks Signal K's REST API for the position when an event is logged, and
answers None without Signal K rather than inventing one. Feed streams the 1 Hz movement over
Signal K's WebSocket for the fight tracker (Stage 6): position, speed and course over the
ground, heading, rate of turn and RPM, as samples.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import AsyncIterator, Optional

import httpx

from tracker import Sample

NM = 1852.0
log = logging.getLogger("vela")


class Position:
    def __init__(self, signalk_url: str):
        self.url = signalk_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=0.5)

    async def current(self) -> Optional[dict]:
        """lat, lon, and when known sog (knots), cog (degrees), depth (m), temp (C). None without Signal K."""
        try:
            r = await self.client.get(f"{self.url}/signalk/v1/api/vessels/self")
            r.raise_for_status()
            v = r.json()
        except Exception:
            return None
        nav = v.get("navigation", {})
        pos = nav.get("position", {}).get("value")
        if not pos or "latitude" not in pos:
            return None
        env = v.get("environment", {})
        out = {"lat": pos["latitude"], "lon": pos["longitude"]}
        sog = nav.get("speedOverGround", {}).get("value")
        cog = nav.get("courseOverGroundTrue", {}).get("value")
        if sog is not None:
            out["sog"] = sog * 3600 / NM  # m/s to knots
        if cog is not None:
            out["cog"] = math.degrees(cog) % 360
        depth = env.get("depth", {}).get("belowTransducer", {}).get("value")
        temp = env.get("water", {}).get("temperature", {}).get("value")
        if depth is not None:
            out["depth"] = depth
        if temp is not None:
            out["temp"] = temp - 273.15
        return out

    async def aclose(self) -> None:
        await self.client.aclose()


class Feed:
    """Signal K's stream of the boat's own data, one Sample per position fix. Reconnects on its own."""

    def __init__(self, signalk_url: str):
        self.ws_url = signalk_url.rstrip("/").replace("http://", "ws://").replace("https://", "wss://") + "/signalk/v1/stream?subscribe=self"
        self.values: dict[str, object] = {}
        self.connected = False

    async def samples(self) -> AsyncIterator[Sample]:
        import aiohttp

        while True:
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(self.ws_url, heartbeat=20) as ws:
                        if not self.connected:
                            log.info("Signal K feed connected")
                        self.connected = True
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue
                            sample = self._take(json.loads(msg.data))
                            if sample is not None:
                                yield sample
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if self.connected:
                    log.warning("Signal K feed lost: %s", e or type(e).__name__)
                self.connected = False
            await asyncio.sleep(5)

    def _take(self, delta: dict) -> Optional[Sample]:
        fix = False
        for update in delta.get("updates", []):
            for v in update.get("values", []):
                path, value = v.get("path"), v.get("value")
                if path is None:
                    continue
                self.values[path] = value
                if path == "navigation.position":
                    fix = True
        if not fix:
            return None
        pos = self.values.get("navigation.position") or {}
        if "latitude" not in pos:
            return None
        sog = self.values.get("navigation.speedOverGround")
        cog = self.values.get("navigation.courseOverGroundTrue")
        if sog is None or cog is None:
            return None
        hdg = self.values.get("navigation.headingTrue")
        rot = self.values.get("navigation.rateOfTurn")
        rpm = next((v for k, v in self.values.items() if k.startswith("propulsion.") and k.endswith(".revolutions")), None)
        return Sample(at=time.time(), lat=pos["latitude"], lon=pos["longitude"], sog=sog * 3600 / NM, cog=math.degrees(cog) % 360,
                      heading=math.degrees(hdg) % 360 if hdg is not None else None,
                      rpm=rpm * 60 if rpm is not None else None, rot=math.degrees(rot) if rot is not None else None)


def said(pos: dict) -> str:
    lat, lon = pos["lat"], pos["lon"]
    ns = "north" if lat >= 0 else "south"
    ew = "east" if lon >= 0 else "west"
    lat, lon = abs(lat), abs(lon)
    text = f"{int(lat)} degrees {60 * (lat - int(lat)):.1f} {ns}, {int(lon)} degrees {60 * (lon - int(lon)):.1f} {ew}"
    if "sog" in pos:
        text += f", making {pos['sog']:.0f} knots"
        if "cog" in pos:
            text += f" on {pos['cog']:.0f}"
    return text


def distance_bearing(a: dict, b: dict) -> tuple[float, float]:
    """Nautical miles and true bearing from a to b."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    miles = 2 * 6371000 * math.asin(math.sqrt(h)) / NM
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return miles, math.degrees(math.atan2(y, x)) % 360
