"""The Stage 7 dress rehearsal: a whole simulated fishing day against the base station as installed.

    server/.venv/bin/python sim/day.py      # the base station, Signal K and the assistant must be up (launchd or start.sh)

About twenty minutes at real time. Two phones made of Python sit on the crew channel streaming the
boat noise without a break, as Stage 5's readers did: the captain (Daniel) and the mate (Samantha).
Meanwhile the Stage 6 tracks replay through Signal K: the sailfish, called as it happens, then the
marlin with nothing called. The plan's scripted day is read over the noise, with its traps, and
hold-to-ask commands are mixed in. At the end everything is checked at once:

  - the spotter: at least ten of the eleven calls logged, the traps and the joke rejected, nothing logged
    that nobody said (exit criterion 6);
  - the tracker: each track gave its state sequence, the sailfish's hookup was confirmed by the boat
    circling and its leader placed by the back-down, and the marlin's unlogged back-down drew exactly
    one question, which "yes" turned into a hookup (exit criterion 7);
  - hold-to-ask: every command answered in under two seconds (exit criterion 5);
  - the dashboard: the track API has the day's fixes and the page serves.

Exit criteria 5, 6 and 7 together, on the installed base station. Criterion 8, the power cut, is the
other half of Stage 7: sim/powercut.sh.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "assistant"))

import settings as config  # noqa: E402
from bench import load_noise, speak  # noqa: E402
from fishlog import FishLog  # noqa: E402
from rehearsal import Reader, judge  # noqa: E402  (the Stage 5 phone made of Python, and its judge)

ASSISTANT = HERE.parent / "assistant"
RAISED, BITE, HOOKUP, CATCH, LOST = "raised", "bite", "hookup", "catch", "lost"
SAILFISH_AT, MARLIN_AT = 5, 630   # when each track starts replaying, seconds into the day

# The day, in seconds from the start. The Stage 5 script's lines, placed against the tracks: the fish is
# called as the boat starts to circle, a second leader comes during the back-down, the rest after the
# marlin. ("ask", text) is a hold-to-ask command from the captain; "trap" must log nothing.
DAY = [
    (8, "Captain", "Lines out.", None),
    (12, "Mate", "Put the right long out.", "trap"),
    (16, "Captain", "Set the shotgun back a bit.", "trap"),
    (78, "Mate", "Right long! Right long!", {"event": RAISED, "spread": "right long"}),
    (84, "Captain", "He ate it!", {"event": BITE}),
    (90, "Mate", "Got him on!", {"event": HOOKUP}),
    (98, "Captain", "Double! Two on!", {"event": HOOKUP, "count": 2}),
    (106, "Mate", "Leader! Got the leader.", {"event": CATCH, "outcome": "released"}),
    (112, "Captain", "That leader is too long.", "trap"),
    (118, "Mate", "Came off.", {"event": LOST}),
    (350, "Mate", "Leader! Got the leader.", {"event": CATCH, "outcome": "released"}),   # backing down to the second one
    (600, "Captain", ("ask", "What's the count?"), None),
    (612, "Captain", ("ask", "Log a raised sail."), None),
    (622, "Captain", ("ask", "Scratch that."), None),
    (1045, "Captain", "Left short, there he is!", {"event": RAISED, "spread": "left short"}),
    (1051, "Mate", "Bite, left short.", {"event": BITE, "spread": "left short"}),
    (1057, "Captain", "Ha, got him on.", "trap"),      # a joke, taken back three seconds later
    (1060, "Captain", "Just kidding.", None),
    (1066, "Mate", "Shotgun!", {"event": RAISED, "spread": "shotgun"}),
    (1072, "Captain", "Pulled the hook.", {"event": LOST}),
    (1200, "Captain", ("ask", "What's the count?"), None),
]
EXPECTED_STATES = {
    "sailfish": ["TROLLING", "CIRCLING", "BACKING", "RESUMING", "TROLLING"],
    "marlin": ["TROLLING", "CHASING", "BACKING", "RESUMING", "TROLLING"],
}
ASK_LIMIT = 2.0


class Phone(Reader):
    """The Stage 5 reader with hold-to-ask added, as in sim/rehearsal.py, timing the reply."""

    async def ask_timed(self, text: str, clips: Path) -> tuple[str | None, float]:
        """Hold-to-ask, with the time from letting go to the reply."""
        before = len(self.heard)
        await self.room.local_participant.set_attributes({"asking": "1"})
        await asyncio.sleep(0.4)
        seconds = await self.say(text, clips)
        await asyncio.sleep(seconds + 0.3)
        await self.room.local_participant.set_attributes({"asking": ""})
        released = time.time()
        for _ in range(80):
            if len(self.heard) > before:
                return self.heard[-1][1], self.heard[-1][0] - released
            await asyncio.sleep(0.1)
        return None, 8.0


def feed(scenario: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(HERE / "feed.py"), scenario, "--trim"], stdout=subprocess.DEVNULL)


def states_between(track_dir: Path, start: float, end: float) -> list[str]:
    """The tracker's states in the day's track file between two times, repeats collapsed."""
    seq: list[str] = []
    day = time.strftime("%Y-%m-%d", time.localtime(start))
    path = track_dir / f"{day}.jsonl"
    if not path.exists():
        return seq
    for line in path.read_text().splitlines():
        try:
            p = json.loads(line)
        except json.JSONDecodeError:
            continue
        if start <= p["at"] <= end and (not seq or seq[-1] != p["state"]):
            seq.append(p["state"])
    return seq


def fetch(url: str) -> dict | str:
    with urllib.request.urlopen(url, timeout=5) as r:
        body = r.read()
    return json.loads(body) if r.headers.get_content_type() == "application/json" else body.decode()


async def main() -> None:
    settings = config.load()
    a = settings["assistant"]
    log = FishLog(ASSISTANT / a["log_db"])
    track_dir = ASSISTANT / a["track_dir"]
    noise = load_noise()
    clips = ASSISTANT / "data" / "bench-clips"
    clips.mkdir(parents=True, exist_ok=True)
    crew = a["spotter_channels"][0]
    control = config.control_url(settings)

    phones = {"Captain": Phone(settings, a["captain"] or "Captain", "Daniel", crew, noise, 12.0),
              "Mate": Phone(settings, "Mate", "Samantha", crew, noise, 12.0)}
    for who, p in phones.items():
        lines = [t for _, w, t, _ in DAY if w == who and isinstance(t, str)]
        rms = float(np.mean([np.sqrt(np.mean(speak(t, p.voice, clips / f"day-{p.voice}-{abs(hash(t)) % 10**8}.wav") ** 2)) for t in lines]))
        p.set_level(rms)
        await p.connect()
    print(f"Two phones on {crew} with the boat noise. The day takes about {DAY[-1][0] // 60 + 1} minutes.")
    await asyncio.sleep(3)

    started = time.time()
    feeds: dict[str, dict] = {}
    asks: list[dict] = []
    questions: list[float] = []
    answered: str | None = None
    script = list(DAY)
    procs: dict[str, subprocess.Popen] = {}

    def t() -> float:
        return time.time() - started

    while script or any(p.poll() is None for p in procs.values()) or t() < DAY[-1][0] + 10:
        now = t()
        for name, at in (("sailfish", SAILFISH_AT), ("marlin", MARLIN_AT)):
            if name not in procs and now >= at:
                procs[name] = feed(name)
                feeds[name] = {"start": time.time()}
                print(f"{now:6.0f} s  the {name} track starts replaying")
        for name, proc in procs.items():
            if proc.poll() is not None and "end" not in feeds[name]:
                feeds[name]["end"] = time.time()
                print(f"{now:6.0f} s  the {name} track is over")
        while script and now >= script[0][0]:
            _, who, text, _ = script.pop(0)
            if isinstance(text, tuple):
                reply, took = await phones[who].ask_timed(text[1], clips)
                asks.append({"at": round(now), "said": text[1], "reply": reply, "seconds": round(took, 2)})
                print(f"{now:6.0f} s  {who} asked {text[1]!r} -> {reply!r} in {took:.2f} s")
            else:
                seconds = await phones[who].say(text, clips)
                print(f"{now:6.0f} s  {who:8} {text!r}")
                await asyncio.sleep(min(seconds, 4))
        for at, said in phones["Captain"].heard:
            if "backed down" in said and at not in questions:
                questions.append(at)
                print(f"{now:6.0f} s  the captain heard: {said!r}")
                if answered is None:
                    answered, took = await phones["Captain"].ask_timed("Yes, that was a fish.", clips)
                    asks.append({"at": round(now), "said": "Yes, that was a fish.", "reply": answered, "seconds": round(took, 2)})
                    print(f"{t():6.0f} s  the captain answered 'Yes, that was a fish.' -> {answered!r} in {took:.2f} s")
        await asyncio.sleep(0.5)
    await asyncio.sleep(6)   # the last utterance's transcription and readback

    # The verdicts.
    results: dict = {"at": started}
    rows = [r for r in log.list_day() if r["at"] >= started - 1]
    spotted = [r for r in rows if r["source"] == "spotter"]
    caught, extra, notes = judge(spotted, DAY)
    wanted = sum(1 for _, _, _, w in DAY if isinstance(w, dict))
    results["spotter"] = {"caught": caught, "wanted": wanted, "extra": extra, "notes": notes,
                          "ok": caught >= wanted - 1 and extra == 0}
    live = [r for r in rows if not r["deleted"]]
    hook = next((r for r in live if r["event"] == HOOKUP and r["source"] == "spotter"), None)
    second_leader = next((r for r in live if r["event"] == CATCH and r["at"] >= started + 340), None)
    track_hook = next((r for r in live if r["source"] == "tracker"), None)
    results["tracker"] = {
        "hookup_confirmed_by_circling": bool(hook and "circling" in (hook["notes"] or "")),
        "leader_placed_by_backdown": bool(second_leader and "back-down" in (second_leader["notes"] or "") and second_leader["lat"] is not None),
        "questions": len(questions),
        "hookup_from_track": bool(track_hook),
        "states": {name: states_between(track_dir, f["start"], f.get("end", time.time())) for name, f in feeds.items()},
    }
    tr = results["tracker"]
    tr["ok"] = (tr["hookup_confirmed_by_circling"] and tr["leader_placed_by_backdown"] and tr["questions"] == 1
                and tr["hookup_from_track"] and all(tr["states"].get(n) == seq for n, seq in EXPECTED_STATES.items()))
    results["asks"] = asks
    results["asks_ok"] = bool(asks) and all(x["reply"] and x["seconds"] <= ASK_LIMIT for x in asks)
    try:
        track = fetch(f"{control}/api/track")
        page = fetch(f"{control}/")
        results["dashboard"] = {"fixes": track["total"], "state": track["latest"] and track["latest"]["state"],
                                "page_has_track": isinstance(page, str) and 'id="map"' in page}
        results["dashboard"]["ok"] = track["total"] > 1000 and results["dashboard"]["page_has_track"]
    except Exception as e:
        results["dashboard"] = {"ok": False, "error": str(e)}

    for who, p in phones.items():
        results[f"{who.lower()}_heard"] = [(round(at - started), s) for at, s in p.heard]
        await p.close()

    print()
    print(f"spotter:   {caught}/{wanted} calls logged, {extra} from nothing in the script  {'ok' if results['spotter']['ok'] else 'FAIL'}")
    for n in notes:
        print("           " + n)
    print(f"tracker:   states {tr['states']}")
    print(f"           hookup by circling {tr['hookup_confirmed_by_circling']}, leader by back-down {tr['leader_placed_by_backdown']},"
          f" questions {tr['questions']}, hookup from the track {tr['hookup_from_track']}  {'ok' if tr['ok'] else 'FAIL'}")
    print(f"asks:      {len(asks)} answered, slowest {max((x['seconds'] for x in asks), default=0):.2f} s  {'ok' if results['asks_ok'] else 'FAIL'}")
    print(f"dashboard: {results['dashboard']}")
    ok = results["spotter"]["ok"] and tr["ok"] and results["asks_ok"] and results["dashboard"].get("ok")
    results["ok"] = ok
    print(f"\n{'pass' if ok else 'FAIL'}")
    out = ASSISTANT / "logs" / f"day-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=1))
    print("Log:", out)


if __name__ == "__main__":
    asyncio.run(main())
