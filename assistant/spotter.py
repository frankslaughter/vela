"""The spotter: the crew's own calls on the crew channel, turned into provisional log entries.

The crew already narrates the fishing: a raised fish is called by its position in the spread,
a hookup is "got him on", a lost fish "came off", a billfish release is "leader". This matches
the proposal's phrase table against each utterance on the crew channel, per talker, and says
what it heard. It never transcribes to keep: the words are matched and dropped, and only the
seconds of audio around a match are stored, as the start of the training set.

Setup talk is the main false positive. "Put the right long out" while setting the spread is a
sentence about deploying a line, not a fish, so a position in a sentence with a deploying verb is
ignored, and for a minute after "lines out" a bare position is ignored too. "That leader is too
long" is about tackle: "leader" counts only on its own or as "got the leader". A call followed by
"just kidding" undoes itself, as "scratch that" does.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Optional

from actions import Action, SPECIES, SPREAD
from grammar import _count, _find_phrase, normalize

# The proposal's table, as phrases found in the normalized words. Longer phrases are tried first.
RAISED_WORDS = {"there he is": "raised", "there she is": "raised", "look at the": "raised", "look at that": "raised",
                "fish on the": "raised", "raised": "raised", "behind the": "raised"}
BITE_WORDS = {"he ate": "bite", "he ate it": "bite", "she ate": "bite", "ate it": "bite", "bite": "bite", "he's eating": "bite",
              "hes eating": "bite", "eating": "bite", "drop back": "bite", "feed him": "bite", "bit": "bite"}
HOOKUP_WORDS = {"got him on": "hookup", "got one on": "hookup", "got her on": "hookup", "hooked up": "hookup", "hook up": "hookup",
                "we're on": "hookup", "were on": "hookup", "he's on": "hookup", "hes on": "hookup", "tight": "hookup",
                "double": "hookup", "triple": "hookup", "two on": "hookup", "three on": "hookup", "hookup": "hookup",
                # "got him on" over the engines comes back as "cut him on", "want him on": the "him on" is what counts
                "him on": "hookup", "her on": "hookup", "one on": "hookup", "fish on": "hookup"}
RELEASE_WORDS = {"got the leader": "release", "leader": "release", "release": "release", "released": "release",
                 "tagged": "release", "tag": "release"}
LOST_WORDS = {"came off": "lost", "come off": "lost", "pulled the hook": "lost", "pulled hook": "lost", "lost him": "lost",
              "lost her": "lost", "lost it": "lost", "he's off": "lost", "hes off": "lost", "broke off": "lost",
              "threw the hook": "lost", "spit the hook": "lost"}
BOATED_WORDS = ("boated", "in the boat", "gaffed", "gaff")

# Lines going out or coming in: a minute of setup talk follows, in which a bare position is not a fish.
SETUP_WORDS = ("lines out", "lines in", "lines are out", "lines are in", "put them out", "put them back out",
               "set the spread", "reset the spread", "back out", "spread's out", "spread is out", "spread out")
# A position in a sentence with one of these is about a line, not a fish, any time.
DEPLOY_WORDS = ("put", "set", "let", "bring", "take", "reel", "clear", "move", "pull", "drop", "run", "swap", "change",
                "check", "fix", "wind", "crank", "rig", "out", "in")
# "Leader" is tackle, not a fish, when it is being talked about.
TACKLE_WORDS = ("is too", "is long", "too long", "too short", "change", "new", "needs", "chafed", "frayed", "knot",
                "wind on", "tie", "rig", "the leader is", "leader's")
UNDO_WORDS = ("scratch that", "just kidding", "only kidding", "kidding", "joking", "never mind", "scratch it",
              "cancel that", "take that back", "false alarm", "nothing there", "no fish")
CORRECT_WORDS = ("make that", "make it", "that was", "that's a", "no that", "correction")

# Mishearings of the crew's calls over the engines, on top of the grammar's own table.
CREW_HEARD_AS = {"fight": "bite", "fights": "bite", "bight": "bite", "ride": "right", "rite": "right", "hook up": "hookup"}

SETUP_SECONDS = 60.0     # after "lines out", a bare spread position is setup talk
UNDO_SECONDS = 20.0      # "just kidding" takes back a call this recent
SAME_CALL_SECONDS = 15.0 # the same call again, by anyone, is the same fish: "right long! right long!"

COUNT_WORDS = {"double": 2, "two on": 2, "triple": 3, "three on": 3}


@dataclass
class Spotted:
    """What one utterance meant: an action to take, or a setup mark, with why."""
    action: Optional[Action]
    why: str
    setup: bool = False      # "lines out": start the setup window
    ignored: Optional[str] = None  # a position heard but not taken, and why


@dataclass
class Talker:
    setup_until: float = 0.0
    last_call_at: float = 0.0


class Spotter:
    def __init__(self, default_species: Optional[str] = None):
        self.default_species = default_species
        self.talkers: dict[str, Talker] = {}
        self.last_call: tuple[str, Optional[str], Optional[int], float] = ("", None, None, 0.0)  # event, spread, count, when
        self.setup_until = 0.0  # for everyone, including talkers not heard yet: after "lines out" or a fight

    def talker(self, who: str) -> Talker:
        return self.talkers.setdefault(who, Talker())

    def mark_setup(self, who: Optional[str] = None, now: Optional[float] = None) -> None:
        """Lines out or back out, by anyone: setup talk follows for everyone."""
        now = now or time.time()
        self.setup_until = now + SETUP_SECONDS
        for t in self.talkers.values():
            t.setup_until = now + SETUP_SECONDS
        if who:
            self.talker(who).setup_until = now + SETUP_SECONDS

    def spot(self, transcript: str, who: str, now: Optional[float] = None) -> Optional[Spotted]:
        now = now or time.time()
        words = [CREW_HEARD_AS.get(w, w) for w in normalize(transcript)]
        if not words:
            return None
        text = f" {' '.join(words)} "
        # The words as said, before "hook" became "hookup": "pulled the hook" is a lost fish.
        raw = " " + re.sub(r"[^a-z0-9' ]+", " ", transcript.lower().replace("-", " ")) + " "
        raw = " " + " ".join(raw.split()) + " "
        talker = self.talker(who)

        # Taking a call back comes first: "got him on... just kidding" must not log twice.
        undo_at = min((text.find(f" {p} ") for p in UNDO_WORDS if f" {p} " in text), default=-1)
        if undo_at >= 0:
            call_words = {**LOST_WORDS, **HOOKUP_WORDS, **RELEASE_WORDS, **BITE_WORDS, **RAISED_WORDS}
            if any(0 <= text.find(f" {p} ") < undo_at for p in call_words):
                return Spotted(None, "a call taken back in the same breath")  # "got him on... just kidding"
            if now - talker.last_call_at <= UNDO_SECONDS or " scratch that " in text or " never mind " in text:
                talker.last_call_at = 0.0
                return Spotted(Action(tool="undo"), "took it back")
            return None

        if any(f" {p} " in text for p in SETUP_WORDS):
            self.mark_setup(who, now)
            return Spotted(None, "lines out: setup talk for a minute", setup=True)

        species = _find_phrase(words, SPECIES) or _find_phrase(words, {"sail": "sailfish", "sails": "sailfish", "blue": "blue marlin",
                                                                         "white": "white marlin", "dolphin": "mahi", "tuna": "tuna"})
        spread = _find_phrase(words, SPREAD)

        # Corrections to the last call: "no, that was a wahoo", "make that two".
        if any(f" {p} " in text for p in CORRECT_WORDS) and now - talker.last_call_at <= 120:
            count = _count([w for w in words if w not in ("that", "it")])
            if species or count or spread:
                return Spotted(Action(tool="correct", species=species, count=count, spread=spread), "corrected the last call")

        lost = _find_phrase(words, LOST_WORDS) or next((ev for p, ev in LOST_WORDS.items() if f" {p} " in raw), None)
        # A hookup is matched on the words as said: "hook" alone, which the recognizer's table turns into
        # "hookup" for the command path, is tackle ("call the hook", "check the hook"), not a fish on.
        hookup = next((ev for p, ev in sorted(HOOKUP_WORDS.items(), key=lambda kv: -len(kv[0])) if f" {p} " in raw), None)
        if hookup and " put " in raw:
            hookup = None  # "put him on ice" is a fish already in the boat
        event = (lost or hookup or _find_phrase(words, RELEASE_WORDS)
                 or _find_phrase(words, BITE_WORDS) or _find_phrase(words, RAISED_WORDS))
        if event == "bite" and " bite" not in raw and " bit " in raw and not any(
                p in raw for p in (" he bit ", " she bit ", " it bit ", " just bit ", " bit it ", " bit the ", " bit him ")):
            event = None  # "a bit", as in "let it out a bit", is not a bite
        if event == "release" and _find_phrase(words, {"leader": "x", "got the leader": "x"}) and not _find_phrase(words, {"got the leader": "x"}):
            # A bare "leader" is the call; "that leader is too long" is tackle talk.
            if any(f" {p} " in text for p in TACKLE_WORDS) or len(words) > 6:
                return Spotted(None, "leader as tackle, not a release", ignored="leader")
        if event is None and spread:
            # A position on its own is a raised fish at that position, unless it is a line being handled.
            if any(f" {p} " in text for p in DEPLOY_WORDS):
                return Spotted(None, "a line being handled, not a fish", ignored=spread)
            if now < max(talker.setup_until, self.setup_until):
                return Spotted(None, "setup talk after lines out", ignored=spread)
            event = "raised"
        if event is None:
            return None
        if event == "raised" and spread and any(f" {p} " in text for p in DEPLOY_WORDS) and not _find_phrase(words, RAISED_WORDS):
            return Spotted(None, "a line being handled, not a fish", ignored=spread)

        count = next((n for p, n in COUNT_WORDS.items() if f" {p} " in text), None) or _count(words)
        outcome = None
        if event == "release":
            event, outcome = "catch", "released"
        if any(f" {p} " in text for p in BOATED_WORDS):
            event, outcome = "catch", "boated"
        if (event, spread, count) == self.last_call[:3] and now - self.last_call[3] <= SAME_CALL_SECONDS:
            return Spotted(None, "the same call again", ignored=f"{event} {spread or ''}".strip())
        self.last_call = (event, spread, count, now)
        talker.last_call_at = now
        return Spotted(Action(tool="log", event=event, species=species or self.default_species, count=count, spread=spread,
                              outcome=outcome, notes="assumed species" if species is None and self.default_species else None),
                       f"heard {event}")


def said(action: Action) -> str:
    """The short readback in the speaker's ear: "Raised, right long." """
    if action.tool == "undo":
        return "Scratched."
    if action.tool == "correct":
        return "Corrected."
    word = {"raised": "Raised", "bite": "Bite", "hookup": "Hooked up", "catch": "Released" if action.outcome != "boated" else "Boated",
            "lost": "Lost"}[action.event or "raised"]
    parts = [word if not action.count or action.count == 1 else f"{word}, {action.count}"]
    if action.species and action.notes != "assumed species":
        parts.append(action.species)
    if action.spread:
        parts.append(action.spread)
    return ", ".join(parts) + "."
