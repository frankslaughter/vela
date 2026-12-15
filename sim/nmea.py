"""NMEA 0183 sentences for a sample, as a Wi-Fi gateway on the boat's bus would broadcast them.

Signal K reads these over UDP and turns them into its own paths: RMC into position, speed and
course over the ground; HDT into the heading; ROT into the rate of turn; RPM into the engine's
revolutions; DPT and MTW into depth and water temperature.
"""

from __future__ import annotations

import datetime as dt


def checksum(body: str) -> str:
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"{c:02X}"


def sentence(body: str) -> str:
    return f"${body}*{checksum(body)}\r\n"


def _latlon(lat: float, lon: float) -> str:
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    lat, lon = abs(lat), abs(lon)
    return f"{int(lat):02d}{(lat - int(lat)) * 60:07.4f},{ns},{int(lon):03d}{(lon - int(lon)) * 60:07.4f},{ew}"


def sentences(sample: dict, when: dt.datetime) -> list[str]:
    hms = when.strftime("%H%M%S.00")
    dmy = when.strftime("%d%m%y")
    out = [
        sentence(f"GPRMC,{hms},A,{_latlon(sample['lat'], sample['lon'])},{sample['sog']:.1f},{sample['cog']:.1f},{dmy},,,A"),
        sentence(f"HEHDT,{sample['heading']:.1f},T"),
        sentence(f"TIROT,{sample['rot'] * 60:.1f},A"),  # degrees a minute
        sentence(f"ERRPM,E,1,{sample['rpm']:.0f},0.0,A"),
    ]
    if "depth" in sample:
        out.append(sentence(f"SDDPT,{sample['depth']:.1f},0.0"))
    if "temp" in sample:
        out.append(sentence(f"YXMTW,{sample['temp']:.1f},C"))
    return out
