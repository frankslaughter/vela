"""The Stage 6 live test: scenarios replayed through Signal K while phones made of Python are on the intercom.

    server/.venv/bin/python sim/rehearsal.py           # the base station, Signal K and the assistant must be up

Two runs, at real time, about ten minutes each:

  marlin, nothing called    The boat chases and backs down with nothing in the log. The captain's
                            phone must hear exactly one question, "You backed down at ... Was that a
                            fish?", and answering "Yes, that was a fish" by hold-to-ask must log a hookup.
  sailfish, called          The mate calls "got him on" on the crew channel as the boat starts to
                            circle, and "leader" during the back-down. The hookup must be confirmed by
                            the boat circling and the leader by the back-down, with a position, and
                            nobody is asked anything.

Exit criterion 7: the right state sequences, and one question for one unlogged back-down.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "assistant"))

import settings as config  # noqa: E402
from bench import load_noise, speak  # noqa: E402
from fishlog import FishLog  # noqa: E402
from rehearsal import Reader  # noqa: E402  (the Stage 5 phone made of Python)
from stt import SAMPLE_RATE  # noqa: E402

ASSISTANT = HERE.parent / "assistant"


class Phone(Reader):
    """The Stage 5 reader with hold-to-ask added: say a line marked asking, and wait for the reply."""

    async def ask(self, text: str, clips: Path, wait: float = 8.0) -> str | None:
        before = len(self.heard)
        await self.room.local_participant.set_attributes({"asking": "1"})
        await asyncio.sleep(0.4)
        seconds = await self.say(text, clips)
        await asyncio.sleep(seconds + 0.3)
        await self.room.local_participant.set_attributes({"asking": ""})
        for _ in range(int(wait * 10)):
            if len(self.heard) > before:
                return self.heard[-1][1]
            await asyncio.sleep(0.1)
        return None


def feed(scenario: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(HERE / "feed.py"), scenario, "--trim"], stdout=subprocess.DEVNULL)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default="marlin,sailfish", help="which of the two runs, e.g. --runs sailfish")
    args = ap.parse_args()
    runs = args.runs.split(",")
    settings = config.load()
    a = settings["assistant"]
    log = FishLog(ASSISTANT / a["log_db"])
    noise = load_noise()
    clips = ASSISTANT / "data" / "bench-clips"
    clips.mkdir(parents=True, exist_ok=True)
    all_ch, crew = settings["channels"][0], a["spotter_channels"][0]
    captain = Phone(settings, a["captain"] or "Captain", "Daniel", all_ch, noise, 12.0)
    mate = Phone(settings, "Mate", "Samantha", crew, noise, 12.0)
    for p in (captain, mate):
        p.set_level(float(np.sqrt(np.mean(speak("Got him on!", p.voice, clips / f"lvl-{p.voice}.wav") ** 2))))
        await p.connect()
    await asyncio.sleep(3)
    results = {}

    # Run 1: the marlin with nothing called.
    started = time.time()
    proc = feed("marlin") if "marlin" in runs else None
    if proc:
        print("Run 1: marlin, nothing called. The captain should be asked once, after the back-down.")
    while proc and proc.poll() is None:
        await asyncio.sleep(1)
        for at, said in captain.heard:
            if "backed down" in said and "asked" not in results:
                results["asked"] = at - started
                print(f"  {at - started:5.0f} s  captain heard: {said!r}")
                reply = await captain.ask("Yes, that was a fish.", clips)
                print(f"  {time.time() - started:5.0f} s  captain asked 'Yes, that was a fish.' -> {reply!r}")
                results["answered"] = reply
    questions = [s for _, s in captain.heard if "backed down" in s]
    rows = [r for r in log.list_day() if r["at"] >= started - 1 and not r["deleted"]]
    if proc:
        results["questions_run1"] = len(questions)
        results["hookup_from_track"] = any(r["event"] == "hookup" and r["source"] == "tracker" for r in rows)
        print(f"  questions: {len(questions)}, hookup from the track in the log: {results['hookup_from_track']}")

    # Run 2: the sailfish, called as it happens.
    captain.heard.clear()
    mate.heard.clear()
    started2 = time.time()
    proc = feed("sailfish") if "sailfish" in runs else None
    if proc:
        print("Run 2: sailfish, called on the crew channel. Nobody should be asked.")
    said_hookup = said_leader = False
    while proc and proc.poll() is None:
        await asyncio.sleep(1)
        t = time.time() - started2
        if t >= 75 and not said_hookup:         # the circling begins at 60 s; the call comes with it
            said_hookup = True
            await mate.say("Got him on!", clips)
            print(f"  {t:5.0f} s  mate: 'Got him on!'")
        if t >= 345 and not said_leader:        # backing down from 320 s
            said_leader = True
            await mate.say("Leader! Got the leader.", clips)
            print(f"  {t:5.0f} s  mate: 'Leader! Got the leader.'")
    await asyncio.sleep(3)
    for who, p in (("captain", captain), ("mate", mate)):
        for at, said in p.heard:
            print(f"  {at - started2:5.0f} s  {who} heard: {said!r}")
    rows = [r for r in log.list_day() if r["at"] >= started2 - 1 and not r["deleted"]]
    hook = next((r for r in rows if r["event"] == "hookup"), None)
    catch = next((r for r in rows if r["event"] == "catch"), None)
    if proc:
        results["questions_run2"] = sum(1 for _, s in captain.heard if "backed down" in s)
        results["hookup_confirmed"] = bool(hook and hook["status"] == "confirmed" and "circling" in (hook["notes"] or ""))
        results["leader_confirmed"] = bool(catch and catch["status"] == "confirmed" and "back-down" in (catch["notes"] or "") and catch["lat"] is not None)
        print(f"  hookup: {hook and (hook['status'], hook['notes'])}; leader: {catch and (catch['status'], catch['notes'], catch['lat'])}")
    for p in (captain, mate):
        await p.close()

    ok = all(results.get(k, True) for k in ("hookup_from_track", "hookup_confirmed", "leader_confirmed")) and \
        results.get("questions_run1", 1) == 1 and results.get("questions_run2", 0) == 0
    print(f"\n{'pass' if ok else 'FAIL'}: {json.dumps(results)}")
    out = ASSISTANT / "logs" / f"track-rehearsal-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=1))
    print("Log:", out)


if __name__ == "__main__":
    asyncio.run(main())
