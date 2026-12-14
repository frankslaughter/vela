"""Where the boat is, from Signal K when it is running. Stage 5 brings the simulator and the real feed.

Until then the assistant says so plainly rather than inventing a position, and logs events without one.
"""

from __future__ import annotations

import math
from typing import Optional

import httpx

NM = 1852.0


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
