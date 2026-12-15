"""What the assistant can do: typed actions, one or several per request.

The grammar produces these directly for the commands that must always work, and the language
model produces the same shape for everything else. Every change to the intercom or the log goes
through one of these, which is what makes "undo" possible. One request can carry several:
"two sailfish raised, one bite, one caught" is three log actions, done in order.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Literal, Optional

Tool = Literal[
    "mute",      # mute someone: "me" or a crew name
    "unmute",
    "channel",   # move someone to a channel
    "roster",    # who is on
    "log",       # add a fishing event
    "correct",   # change the most recent event
    "undo",      # drop the most recent event
    "adjust",    # set today's total for an event: "only three raised"
    "count",     # today's tally
    "position",  # where we are
    "last",      # where the last event of a kind was
    "help",      # what the assistant can do
    "answer",    # yes or no to the tracker's one question: "notes" is "yes" or "no"
    "unknown",   # nothing the assistant knows how to do
]

EVENTS = ("raised", "bite", "hookup", "catch", "lost")
EVENT_ALIASES = {"caught": "catch", "release": "catch", "released": "catch", "boated": "catch", "landed": "catch",
                 "bit": "bite", "bites": "bite", "hooked": "hookup", "hook": "hookup", "hookups": "hookup",
                 "raise": "raised", "lose": "lost", "came off": "lost"}
SPECIES = ("sailfish", "marlin", "blue marlin", "striped marlin", "black marlin", "wahoo", "mahi",
           "yellowfin", "tuna", "kingfish", "ono", "ahi", "spearfish", "swordfish", "barracuda")
SPREAD = ("left long", "right long", "left short", "right short", "shotgun", "teaser", "flat line",
          "left flat", "right flat", "center")
OUTCOMES = ("released", "boated")


@dataclass
class Action:
    tool: Tool
    who: Optional[str] = None       # "me", or a name as spoken
    channel: Optional[str] = None
    event: Optional[str] = None     # one of EVENTS
    species: Optional[str] = None   # one of SPECIES
    count: Optional[int] = None     # how many; for adjust, the total the day should show
    spread: Optional[str] = None    # one of SPREAD
    outcome: Optional[str] = None   # for a catch: released or boated
    notes: Optional[str] = None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_dict(cls, d: dict) -> "Action":
        fields = {k: d.get(k) for k in cls.__dataclass_fields__}
        if fields.get("tool") not in Tool.__args__:
            fields["tool"] = "unknown"
        if fields.get("count") is not None:
            try:
                # Zero is only meaningful for adjust ("no raised today"); a log entry of zero is one.
                fields["count"] = max(0 if fields["tool"] == "adjust" else 1, min(int(fields["count"]), 50))
            except (TypeError, ValueError):
                fields["count"] = None
        if isinstance(fields.get("event"), str):  # the model's own words for an event, when not the schema's
            fields["event"] = EVENT_ALIASES.get(fields["event"].lower(), fields["event"].lower())
        for key, allowed in (("event", EVENTS), ("species", SPECIES), ("spread", SPREAD), ("outcome", OUTCOMES)):
            if fields.get(key) not in allowed:
                fields[key] = None
        return cls(**fields)


def actions_from(data) -> list["Action"]:
    """One object or a list of them, as the model may answer either way; anything else is unknown."""
    if isinstance(data, dict):
        data = data.get("actions", [data]) if "actions" in data else [data]
    if not isinstance(data, list) or not data:
        return [Action(tool="unknown")]
    actions = [Action.from_dict(d) for d in data[:6] if isinstance(d, dict)]
    return actions or [Action(tool="unknown")]


# The JSON shape of one action, as described to the language model. It may answer with one or a list.
SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": list(Tool.__args__)},
        "who": {"type": ["string", "null"], "maxLength": 32},
        "channel": {"type": ["string", "null"], "maxLength": 16},
        "event": {"type": ["string", "null"], "enum": list(EVENTS) + [None]},
        "species": {"type": ["string", "null"], "enum": list(SPECIES) + [None]},
        "count": {"type": ["integer", "null"], "minimum": 0, "maximum": 50},
        "spread": {"type": ["string", "null"], "enum": list(SPREAD) + [None]},
        "outcome": {"type": ["string", "null"], "enum": list(OUTCOMES) + [None]},
        "notes": {"type": ["string", "null"], "maxLength": 80},
    },
    "required": ["tool"],
    "additionalProperties": False,
}
