"""The deterministic grammar: the dozen commands that must work even if the model is slow or wrong.

It is matched on the transcript before the model is consulted, so it is also the fastest path.
It works on words, not regular expressions over the raw text: the transcript is lowercased,
punctuation dropped, number words turned into digits, and a few of Whisper's habits undone
("sale" for "sail"). Then each rule looks for its words. A rule that matches returns an Action;
nothing matching returns None, and the model gets its turn.

A line can carry several commands: "two sailfish raised, one bite, one caught" or "mute me and
put me on crew". `parse_all` splits the line at punctuation, "and" and "then", reads each clause
on its own, and returns them in order when every clause is understood; otherwise the whole line
is read as one command, so "put Dave and me on crew" still works.
"""

from __future__ import annotations

import re
from typing import Optional

from actions import Action, EVENTS, SPECIES, SPREAD


NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
           "seven": 7, "eight": 8, "nine": 9, "ten": 10, "to": 2, "too": 2, "for": 4}

# Things the recognizer says for what the crew said. Applied to whole words.
HEARD_AS = {
    "sale": "sailfish", "sales": "sailfish", "sails": "sailfish", "sail": "sailfish", "sailfish": "sailfish",
    "mahimahi": "mahi", "dorado": "mahi", "dolphin": "mahi", "mahi-mahi": "mahi",
    "marlon": "marlin", "merlin": "marlin",
    "wahoo": "wahoo", "ono": "wahoo",
    "yellowfin": "yellowfin", "ahi": "yellowfin",
    "king": "kingfish", "kingfish": "kingfish",
    "veela": "vela", "villa": "vela", "bella": "vela", "vila": "vela",
    "hooked": "hookup", "hook": "hookup", "hookups": "hookup",
    "bit": "bite", "bites": "bite", "bight": "bite", "abide": "bite",
    "raise": "raised", "raises": "raised", "raze": "raised",
    "release": "released", "releases": "released",
    "caught": "catch", "catches": "catch", "landed": "catch",
    "crew": "crew", "all": "all", "oil": "all", "awl": "all", "awe": "all", "aisle": "all", "isle": "all",
    "write": "right", "wright": "right", "rite": "right", "ride": "right",
    "amahi": "mahi", "mahee": "mahi",
    "shot": "shotgun", "gun": "shotgun",
}

EVENT_WORDS = {
    "raised": "raised", "raised fish": "raised",
    "bite": "bite", "bites": "bite", "bit": "bite",
    "hookup": "hookup", "hook up": "hookup", "got him on": "hookup", "got one on": "hookup", "hooked up": "hookup",
    "catch": "catch", "caught": "catch", "released": "catch", "boated": "catch", "boat it": "catch", "in the boat": "catch",
    "leader": "catch", "landed": "catch",
    "lost": "lost", "came off": "lost", "pulled the hook": "lost", "pulled hook": "lost", "threw the hook": "lost",
}


# Where one command ends and the next begins, within a line.
CLAUSE_BREAK = re.compile(r"[.,;!?]+|\b(?:and|then|plus|also)\b", re.IGNORECASE)
# Words that only qualify a command and never make one: "two bites, wahoo, shotgun" is one entry,
# and so is "caught it, released". A clause made only of these joins the clause before it.
QUALIFIERS = {"released", "boated", "kept", "tagged", "leader", "gaffed",
              "a", "an", "the", "on", "in", "at", "of", "it", "him", "her", "one", "fish", "today",
              *(w for sp in SPECIES for w in sp.split()), *(w for sp in SPREAD for w in sp.split()),
              *(w for w in NUMBERS if w not in ("to", "too", "for")), *(str(n) for n in range(0, 51))}


def normalize(text: str) -> list[str]:
    text = text.lower().replace("-", " ")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    words = []
    for word in text.split():
        word = word.strip("'")
        words.append(HEARD_AS.get(word, word))
    return words


def _find_phrase(words: list[str], phrases: dict[str, str] | tuple[str, ...]) -> Optional[str]:
    """The first phrase (one to three words) found in the words. Longer phrases are tried first."""
    text = " " + " ".join(words) + " "
    table = phrases if isinstance(phrases, dict) else {p: p for p in phrases}
    for phrase in sorted(table, key=lambda p: -len(p.split())):
        if f" {phrase} " in text:
            return table[phrase]
    return None


def _count(words: list[str]) -> Optional[int]:
    for word in words:
        if word.isdigit():
            return max(1, min(int(word), 20))
    for word in words:
        if word in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"):
            return NUMBERS[word]
    return None


def _channel(words: list[str], channels: list[str]) -> Optional[str]:
    for name in channels:
        if name.lower() in words:
            return name
    return None


def _name_after(words: list[str], keys: tuple[str, ...]) -> Optional[str]:
    """The word after "mute" or "put": "me", or someone's name."""
    for i, word in enumerate(words):
        if word in keys and i + 1 < len(words):
            nxt = words[i + 1]
            if nxt in ("me", "myself", "my"):
                return "me"
            if nxt not in ("the", "a", "an", "on", "to", "everyone", "everybody", "all"):
                return nxt
    return None


def parse_all(transcript: str, channels: list[str]) -> list[Action]:
    """Every command in the line, in order; empty when the grammar understands none of it.

    The clauses win only when each one is understood on its own. A line whose clauses do not all
    parse is read whole, and a line with a single clause is simply parsed. Repeats are dropped:
    "mute me, mute me" is one mute.
    """
    whole = parse(transcript, channels)
    # Setting a total spans its clauses ("fix the count, only three raised"), so it is read whole.
    if whole and whole.tool == "adjust":
        return [whole]
    clauses: list[str] = []
    for clause in (c.strip() for c in CLAUSE_BREAK.split(transcript)):
        words = normalize(clause)
        if not words:
            continue
        if clauses and all(w in QUALIFIERS for w in words):
            clauses[-1] += " " + clause
        else:
            clauses.append(clause)
    if len(clauses) >= 2:
        actions = [parse(c, channels) for c in clauses]
        if all(actions):
            kept: list[Action] = []
            for a in actions:
                if not kept or a != kept[-1]:
                    kept.append(a)
            return kept
    return [whole] if whole else []


YES_WORDS = ("yes", "yeah", "yep", "yup", "it was", "that was a fish", "was a fish", "a fish", "affirmative", "correct")
NO_WORDS = ("no", "nope", "nah", "not a fish", "wasn't a fish", "wasn't", "just turning", "we were turning", "negative")


def parse_answer(words: list[str]) -> Optional[Action]:
    """A short yes or no, for the tracker's question. Anything longer is not an answer."""
    if not words or len(words) > 8:
        return None
    text = f" {' '.join(words)} "
    if any(f" {p} " in text for p in NO_WORDS):
        return Action(tool="answer", notes="no")
    if any(f" {p} " in text for p in YES_WORDS):
        return Action(tool="answer", notes="yes")
    return None


def parse(transcript: str, channels: list[str]) -> Optional[Action]:
    """One command in the words, or None."""
    words = normalize(transcript)
    if not words:
        return None
    text = " ".join(words)

    # Undo first: "scratch that" must never be read as a log entry.
    if any(p in f" {text} " for p in (" scratch that ", " undo ", " never mind ", " cancel that ", " take that back ", " strike that ")):
        return Action(tool="undo")

    # Setting the day's total: "fix the count, only three raised", "we've had two bites", "no hookups today".
    if any(p in f" {text} " for p in (" only ", " fix ", " should be ", " set the ", " set that ", " the count is ",
                                       " correct the count ", " total ", " we have ", " we've had ", " we had ", " so far ",
                                       " no ", " zero ")):
        event = _find_phrase(words, EVENT_WORDS)
        count = _count(words)
        if count is None:  # "no hookups today": the word must sit right before the event
            for phrase, ev in EVENT_WORDS.items():
                if f" no {phrase} " in f" {text} " or f" zero {phrase} " in f" {text} ":
                    event, count = ev, 0
                    break
        if event and count is not None:
            return Action(tool="adjust", event=event, species=_find_phrase(words, SPECIES), count=count)

    if any(p in f" {text} " for p in (" what's the count ", " whats the count ", " what is the count ", " the count ",
                                       " how many ", " the tally ", " tally ", " score ", " how are we doing ")):
        return Action(tool="count")

    if any(p in f" {text} " for p in (" who's on ", " whos on ", " who is on ", " roster ", " who's here ", " who is here ")):
        return Action(tool="roster")

    if any(p in f" {text} " for p in (" where was the last ", " where did we ", " how far to ", " back to the last ")):
        return Action(tool="last", event=_find_phrase(words, EVENT_WORDS) or "bite", species=_find_phrase(words, SPECIES))

    if any(p in f" {text} " for p in (" where are we ", " mark this spot ", " mark the spot ", " position ", " our position ", " mark it ")):
        return Action(tool="position", notes="mark" if "mark" in words else None)

    if "unmute" in words or " un mute " in f" {text} " or " open my mic " in f" {text} ":
        who = _name_after(words, ("unmute",)) or "me"
        return Action(tool="unmute", who=who)

    if "mute" in words or " go quiet " in f" {text} " or " quiet me " in f" {text} ":
        who = _name_after(words, ("mute",)) or "me"
        return Action(tool="mute", who=who)

    channel = _channel(words, channels)
    if channel and any(w in words for w in ("put", "move", "switch", "channel", "go", "join", "send")):
        who = _name_after(words, ("put", "move", "switch", "send")) or "me"
        return Action(tool="channel", who=who, channel=channel)
    # "<verb> me on all" whatever the verb was heard as: "hook me on all" is not a hookup.
    if channel and any(p in f" {text} " for p in (f" me on {channel.lower()} ", f" me to {channel.lower()} ")):
        return Action(tool="channel", who="me", channel=channel)

    # Corrections land on the latest event: "make that a wahoo", "that was two", "make it a release".
    if any(p in f" {text} " for p in (" make that ", " make it ", " that was ", " change that ", " correct that ")):
        event = _find_phrase(words, EVENT_WORDS)
        species = _find_phrase(words, SPECIES)
        count = _count([w for w in words if w not in ("that", "it")])
        spread = _find_phrase(words, SPREAD)
        if event or species or count or spread:
            return Action(tool="correct", event=event, species=species, count=count, spread=spread)

    # A log entry: an event word, with whatever species, count and spread came with it.
    event = _find_phrase(words, EVENT_WORDS)
    if event:
        # The outcome of a catch only when it was said: "caught one" is a catch, not yet a release.
        outcome = None
        if event == "catch":
            if any(w in words for w in ("boated", "kept", "boat", "gaffed", "gaff")):
                outcome = "boated"
            elif any(w in words for w in ("released", "leader", "tagged", "tag")):
                outcome = "released"
        return Action(tool="log", event=event, species=_find_phrase(words, SPECIES), count=_count(words),
                      spread=_find_phrase(words, SPREAD), outcome=outcome)

    if any(p in f" {text} " for p in (" what can you do ", " help ", " what do you do ")):
        return Action(tool="help")
    return parse_answer(words)
