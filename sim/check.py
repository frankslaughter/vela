"""Runs every scenario through the tracker without Signal K and compares the states with what the
scenario says should happen. Exit criterion 7's first half.

    server/.venv/bin/python sim/check.py            # all scenarios, three seeds each
    server/.venv/bin/python sim/check.py marlin -v  # one, with every transition
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "assistant"))
from scenarios import BACKDOWNS, EXPECTED, SCENARIOS, samples  # noqa: E402
from tracker import Sample, Tracker  # noqa: E402


def run(name: str, seed: int, verbose: bool = False) -> tuple[list[str], int, bool]:
    tr = Tracker()
    states = ["TROLLING"]
    for s in samples(SCENARIOS[name](), seed=seed):
        for t in tr.feed(Sample(at=1_000_000 + s["t"], lat=s["lat"], lon=s["lon"], sog=s["sog"], cog=s["cog"],
                                heading=s["heading"], rpm=s["rpm"], rot=s["rot"])):
            states.append(t.after)
            if verbose:
                print(f"  {s['t'] / 60:5.1f} min  {t.before:9} -> {t.after:9}  during '{s['note']}'")
    fights = tr.fights + ([tr.fight] if tr.fight else [])
    backdowns = sum(f.fish for f in fights)
    ok = states == EXPECTED[name] and backdowns == BACKDOWNS[name]
    return states, backdowns, ok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", nargs="?", choices=sorted(SCENARIOS))
    ap.add_argument("-v", action="store_true")
    ap.add_argument("--seeds", type=int, default=3)
    args = ap.parse_args()
    names = [args.scenario] if args.scenario else list(SCENARIOS)
    failed = 0
    for name in names:
        for seed in range(1, args.seeds + 1):
            states, backdowns, ok = run(name, seed, args.v)
            failed += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {name:13} seed {seed}: {' > '.join(states)}; {backdowns} back-down(s)"
                  + ("" if ok else f"  expected {' > '.join(EXPECTED[name])}, {BACKDOWNS[name]}"))
    print("all scenarios as expected" if not failed else f"{failed} run(s) not as expected")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
