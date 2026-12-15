"""Carrying out an action: the intercom, the fishing log and the position, and what gets said.

The assistant acts on phones by message: a phone told {"mute": true} mutes itself as if the person
had tapped, {"channel": "crew"} moves it, and "say" is spoken in that person's ear by the phone
itself. Every reply reads back what was done, so a mis-hearing gets caught in the moment.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import position as positioning
from actions import Action
from fishlog import Event, FishLog, PLURAL


@dataclass
class Person:
    identity: str
    name: str
    channel: str


@dataclass
class Message:
    """What one phone is told. `say` is spoken in that ear; the rest is done."""
    identity: str
    say: str
    mute: Optional[bool] = None
    channel: Optional[str] = None

    def payload(self) -> dict:
        d = {"say": self.say}
        if self.mute is not None:
            d["mute"] = self.mute
        if self.channel is not None:
            d["channel"] = self.channel
        return d


@dataclass
class Outcome:
    reply: Message
    others: list[Message] = field(default_factory=list)
    done: str = ""  # one line for the log: what happened
    event: Optional[Event] = None  # the row a log action added, so several can be read back together


HELP = ("I can mute and unmute, move people between channels, say who's on, log raised fish, bites, "
        "hookups, catches and lost fish, several at once, correct or undo the last one, set a count, "
        "give the count, and say where we are.")


class Tools:
    def __init__(self, settings: dict, log: FishLog, position: positioning.Position, people: Callable[[], list[Person]]):
        self.settings = settings
        self.log = log
        self.position = position
        self.people = people
        # The fight tracker (Stage 6): told of every entry logged, so it can confirm one the boat's
        # movement agrees with; and its one question, waiting for a yes or a no.
        self.witness: Optional[Callable[[Event], None]] = None
        self.question: Optional[dict] = None   # {"at": epoch of the back-down, "position": {...}}

    def find(self, who: Optional[str], requester: Person) -> Optional[Person]:
        if not who or who == "me":
            return requester
        who = who.lower()
        people = self.people()
        for p in people:
            if p.name.lower() == who:
                return p
        for p in people:
            if p.name.lower().startswith(who) or who in p.name.lower().split():
                return p
        return None

    async def run_all(self, actions: list[Action], requester: Person, transcript: str) -> Outcome:
        """Every action in order, read back as one reply: "Logged: 2 raised, sailfish; bite; catch. Today: ..."."""
        outcomes = [await self.run(a, requester, transcript) for a in actions]
        if len(outcomes) == 1:
            return outcomes[0]
        logged = [o.event for o in outcomes if o.event]
        if logged and len(logged) == len(outcomes):
            say = "Logged: " + "; ".join(e.said() for e in logged) + ". " + self.log.tally_said()
        else:
            say = " ".join(o.reply.say for o in outcomes)
        mutes = [o.reply.mute for o in outcomes if o.reply.mute is not None]
        channels = [o.reply.channel for o in outcomes if o.reply.channel is not None]
        reply = Message(requester.identity, say, mute=mutes[-1] if mutes else None, channel=channels[-1] if channels else None)
        return Outcome(reply, [m for o in outcomes for m in o.others], "; ".join(o.done for o in outcomes))

    async def run(self, action: Action, requester: Person, transcript: str) -> Outcome:
        tool = action.tool
        if tool in ("mute", "unmute"):
            target = self.find(action.who, requester)
            if not target:
                return Outcome(Message(requester.identity, f"I don't see anyone called {action.who}."), done="no such person")
            muted = tool == "mute"
            if target.identity == requester.identity:
                return Outcome(Message(requester.identity, "Muted." if muted else "You're live.", mute=muted), done=f"{tool} self")
            told = Message(target.identity, f"{requester.name} {'muted' if muted else 'unmuted'} you.", mute=muted)
            return Outcome(Message(requester.identity, f"{'Muted' if muted else 'Unmuted'} {target.name}."), [told], done=f"{tool} {target.name}")

        if tool == "channel":
            channel = self._channel(action.channel)
            if not channel:
                return Outcome(Message(requester.identity, f"There is no channel called {action.channel}. "
                                       f"The channels are {' and '.join(self.settings['channels'])}."), done="no such channel")
            target = self.find(action.who, requester)
            if not target:
                return Outcome(Message(requester.identity, f"I don't see anyone called {action.who}."), done="no such person")
            if target.identity == requester.identity:
                if target.channel == channel:
                    return Outcome(Message(requester.identity, f"You're already on {channel}."), done="same channel")
                return Outcome(Message(requester.identity, f"Moving you to {channel}.", channel=channel), done=f"channel {channel}")
            if target.channel == channel:
                return Outcome(Message(requester.identity, f"{target.name} is already on {channel}."), done="same channel")
            told = Message(target.identity, f"{requester.name} is moving you to {channel}.", channel=channel)
            return Outcome(Message(requester.identity, f"Moving {target.name} to {channel}."), [told], done=f"{target.name} to {channel}")

        if tool == "roster":
            by_channel: dict[str, list[str]] = {}
            for p in self.people():
                by_channel.setdefault(p.channel, []).append(p.name)
            if not by_channel:
                return Outcome(Message(requester.identity, "Nobody is on."), done="roster")
            parts = [f"On {c}: {self._names(sorted(by_channel[c]))}" for c in self.settings["channels"] if c in by_channel]
            return Outcome(Message(requester.identity, ". ".join(parts) + "."), done="roster")

        if tool == "log":
            if not action.event:
                return Outcome(Message(requester.identity, "Log what? A raised fish, a bite, a hookup, a catch or a lost fish."), done="log without event")
            ev = self.log.add(requester.name, action.event, action.species, action.count or 1, action.spread, action.outcome,
                              transcript, await self.position.current())
            if self.witness:
                self.witness(ev)
            return Outcome(Message(requester.identity, f"Logged: {ev.said()}. {self._tally_line(ev.event)}"), done=f"logged {ev.said()}", event=ev)

        if tool == "correct":
            ev = self.log.correct(requester.name, action.event, action.species, action.count, action.spread)
            if not ev:
                return Outcome(Message(requester.identity, "There is nothing to correct."), done="nothing to correct")
            return Outcome(Message(requester.identity, f"Now: {ev.said()}."), done=f"corrected to {ev.said()}")

        if tool == "undo":
            ev = self.log.undo(requester.name)
            if not ev:
                return Outcome(Message(requester.identity, "There is nothing to undo."), done="nothing to undo")
            return Outcome(Message(requester.identity, f"Scratched: {ev.said()}. {self._tally_line(ev.event)}"), done=f"undid {ev.said()}")

        if tool == "adjust":
            if not action.event or action.count is None:
                return Outcome(Message(requester.identity, "Set which count to what? Say, only three raised."), done="adjust without a total")
            before, after = self.log.set_total(requester.name, action.event, action.species, action.count, transcript,
                                               await self.position.current())
            what = f"{action.species} {self._word(action.event, after)}" if action.species else self._word(action.event, after)
            if before == after:
                return Outcome(Message(requester.identity, f"Already {after} {what} today."), done=f"{what} already {after}")
            return Outcome(Message(requester.identity, f"Now {after} {what} today, was {before}."), done=f"{what} {before} -> {after}")

        if tool == "count":
            return Outcome(Message(requester.identity, self.log.tally_said()), done="count")

        if tool == "position":
            pos = await self.position.current()
            if not pos:
                return Outcome(Message(requester.identity, "I don't have a position yet."), done="no position")
            if action.notes == "mark":
                self.log.add(requester.name, "raised", None, 1, None, None, transcript, pos)  # a marked spot is kept as a raised-fish row with no species
                return Outcome(Message(requester.identity, f"Marked. We're at {positioning.said(pos)}."), done="marked")
            return Outcome(Message(requester.identity, f"We're at {positioning.said(pos)}."), done="position")

        if tool == "last":
            ev = self.log.latest(event=action.event, species=action.species, within=24 * 3600)
            kind = action.event or "bite"
            if not ev:
                return Outcome(Message(requester.identity, f"No {kind} logged today."), done="no such event")
            when = time.strftime("%H:%M", time.localtime(ev.at))
            pos = await self.position.current()
            if ev.lat is None or not pos:
                return Outcome(Message(requester.identity, f"The last {kind} was at {when}. No position was recorded."), done="last without position")
            miles, bearing = positioning.distance_bearing(pos, {"lat": ev.lat, "lon": ev.lon})
            return Outcome(Message(requester.identity, f"The last {kind} was at {when}, {miles:.1f} miles back, bearing {bearing:.0f}."), done="last")

        if tool == "help":
            return Outcome(Message(requester.identity, HELP), done="help")

        if tool == "answer":
            q, self.question = self.question, None
            if q is None:
                return Outcome(Message(requester.identity, "I haven't asked anything."), done="answer without a question")
            when = time.strftime("%H:%M", time.localtime(q["at"]))
            if action.notes == "yes":
                ev = self.log.add(requester.name, "hookup", None, 1, None, None, transcript, q.get("position"),
                                  notes=f"back-down at {when} with nothing logged; {requester.name} said it was a fish",
                                  source="tracker", at=q["at"])
                return Outcome(Message(requester.identity, f"Logged a hookup at {when}. Say caught or lost if you know."),
                               done=f"back-down at {when} was a fish", event=ev)
            return Outcome(Message(requester.identity, "Okay, not a fish."), done=f"back-down at {when} was not a fish")

        return Outcome(Message(requester.identity, f"I heard: {transcript}. I don't know what to do with that."), done="unknown")

    def _channel(self, name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        for c in self.settings["channels"]:
            if c.lower() == name.lower():
                return c
        return None

    @staticmethod
    def _names(names: list[str]) -> str:
        if len(names) <= 1:
            return "".join(names)
        return ", ".join(names[:-1]) + " and " + names[-1]

    @staticmethod
    def _word(event: str, n: int) -> str:
        return "bite" if event == "bite" and n == 1 else PLURAL[event]

    def _tally_line(self, event: str) -> str:
        n = self.log.tally()["events"].get(event, 0)
        return f"{n} {self._word(event, n)} today."
