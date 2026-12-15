"""The language model, consulted only when the grammar does not match.

A local open-weight model through MLX. It gets the transcript and a compact state block: who is
on, today's log, the requester's name. It answers with JSON actions, one or a list, which are
checked against the action schema before anything acts on them: an unknown tool, species or
spread is dropped, and malformed JSON becomes "unknown". 8B class on the MacBook; the plan's 30B class arrives with the
Mac mini, and this file does not care which.

The plan asked for the output to be constrained at decode time. That was tried (Outlines over
mlx-lm, 2026-11-21) and cost a second per request, a tenth of a second per token, for a model
that produces clean JSON anyway; the check after the fact gives the same safety. The fixed part
of the prompt, the instructions, is computed once and kept in the model's cache, so each request
only has to read the state block and the words.
"""

from __future__ import annotations

import json
import time

from actions import Action, actions_from

SYSTEM = """You are Vela, the voice assistant on a sportfishing boat's crew intercom. A crew member held the Ask button and said something. Turn it into actions as JSON on one line, and nothing else: one object, or an array of objects, in order, when they said several things.

Tools:
- mute / unmute: "who" is "me" or a crew member's name.
- channel: move "who" ("me" or a name) to a channel. Channels: {channels}.
- roster: who is on the intercom.
- log: a fishing event. "event" is one of raised, bite, hookup, catch, lost. Add "species", "count", "spread" and "outcome" (released or boated, for a catch) only when they were said. Spread positions are only: left long, right long, left short, right short, shotgun, teaser, flat line. "Behind the boat" or "on the left" is not a spread position. Fishing talk: "raised a sail" is a raised sailfish; "got him on" is a hookup; "came off" or "pulled the hook" is lost; "leader" or "released" is a catch released.
- correct: change the most recent event: "make that a wahoo" is {"tool": "correct", "species": "wahoo"}.
- undo: drop the most recent event: "scratch that", "never mind".
- adjust: set today's total for an event: "only three raised so far" is {"tool": "adjust", "event": "raised", "count": 3}.
- count: today's tally.
- position: where the boat is; "notes": "mark" to mark the spot.
- last: where the last event of a kind was: {"tool": "last", "event": "bite"}.
- help: what you can do.
- answer: a plain yes or no to the question the assistant asked about a back-down: {"tool": "answer", "notes": "yes"} or "no". Only when the state block shows a question is pending.
- unknown: anything else, including chat, remarks and questions these tools cannot answer.

Use a tool when the meaning is clear. Log only when they state that a fishing event happened: a fish raised, a bite, a hookup, a catch or a fish lost. An instruction to someone ("pull it in", "tell the crew", "bring the teaser in"), a plan, a complaint, an observation that nothing happened, or a remark is never a log entry: it is unknown. When unsure between log and unknown, answer unknown, because a wrong entry costs a fish and unknown costs nothing. Include only the fields that were said; leave every other field out. Never invent names, species, counts or spread positions.

Examples:
"I'd like to be muted, please." -> {"tool": "mute", "who": "me"}
"Move me over to the crew channel." -> {"tool": "channel", "who": "me", "channel": "crew"}
"We just raised a sailfish behind the boat." -> {"tool": "log", "event": "raised", "species": "sailfish"}
"Dave hooked a wahoo on the right long." -> {"tool": "log", "event": "hookup", "species": "wahoo", "spread": "right long"}
"How are we doing so far today?" -> {"tool": "count"}
"Is anybody else on?" -> {"tool": "roster"}
"We raised two sails and then hooked one of them." -> [{"tool": "log", "event": "raised", "species": "sailfish", "count": 2}, {"tool": "log", "event": "hookup", "species": "sailfish"}]
"Quiet me and stick me on crew." -> [{"tool": "mute", "who": "me"}, {"tool": "channel", "who": "me", "channel": "crew"}]
"The bite count is wrong, we've had four." -> {"tool": "adjust", "event": "bite", "count": 4}
"Double hookup on the riggers, one pulled the hook." -> [{"tool": "log", "event": "hookup", "count": 2}, {"tool": "log", "event": "lost"}]
"Undo the last two." -> [{"tool": "undo"}, {"tool": "undo"}]
"Can you turn Mimi's mic back on?" -> {"tool": "unmute", "who": "Mimi"}
"Bring the teaser in, nothing's looking at it." -> {"tool": "unknown"}
"Let everyone know we're heading in." -> {"tool": "unknown"}
"The shotgun's been dead all day." -> {"tool": "unknown"}
"What's the water temperature?" -> {"tool": "unknown"}
"We'll be right back." -> {"tool": "unknown"}
"Thank you." -> {"tool": "unknown"}"""


class Brain:
    def __init__(self, model_name: str):
        from mlx_lm import load
        from mlx_lm.sample_utils import make_sampler

        started = time.monotonic()
        self.model, self.tokenizer = load(model_name)
        self.sampler = make_sampler(temp=0.0)  # the same answer every time
        self.model_name = model_name
        self.prefix: list[int] = []
        self.cache = None
        self.load_seconds = time.monotonic() - started

    def warm_up(self) -> None:
        """Finds the fixed prefix of the prompt, fills the cache with it, and answers once."""
        state = {"channels": ["all", "crew"], "requester": "Test", "people": [], "log": []}
        a = self.tokens("what can you do", state)
        b = self.tokens("log a bite on the right long", {**state, "requester": "Someone else"})
        n = 0
        while n < min(len(a), len(b)) and a[n] == b[n]:
            n += 1
        self.prefix = a[:n]
        try:
            from mlx_lm import generate
            from mlx_lm.models.cache import make_prompt_cache, trim_prompt_cache

            self.cache = make_prompt_cache(self.model)
            generate(self.model, self.tokenizer, self.prefix, max_tokens=1, sampler=self.sampler, prompt_cache=self.cache)
            trim_prompt_cache(self.cache, self.cache[0].offset - len(self.prefix))
        except Exception:  # an mlx-lm without this cache API: every request reads the whole prompt
            self.cache = None
        self.decide("what can you do", state)

    def messages(self, transcript: str, state: dict) -> list[dict]:
        people = ", ".join(f"{p['name']} on {p['channel']}" for p in state.get("people", [])) or "nobody else"
        log = "\n".join(state.get("log", [])) or "nothing yet"
        user = (f"Requester: {state.get('requester', 'someone')}\n"
                f"On the intercom: {people}\n"
                f"Today's log, newest first:\n{log}\n\n"
                f"They said: \"{transcript}\"")
        return [{"role": "system", "content": SYSTEM.replace("{channels}", ", ".join(state.get("channels", [])))},
                {"role": "user", "content": user}]

    def tokens(self, transcript: str, state: dict) -> list[int]:
        return list(self.tokenizer.apply_chat_template(self.messages(transcript, state), tokenize=True, add_generation_prompt=True))

    def decide(self, transcript: str, state: dict) -> list[Action]:
        from mlx_lm import generate

        tokens = self.tokens(transcript, state)
        if self.cache is not None and tokens[: len(self.prefix)] == self.prefix:
            from mlx_lm.models.cache import trim_prompt_cache

            text = generate(self.model, self.tokenizer, tokens[len(self.prefix):], max_tokens=160, sampler=self.sampler,
                            prompt_cache=self.cache)
            trim_prompt_cache(self.cache, self.cache[0].offset - len(self.prefix))
        else:
            text = generate(self.model, self.tokenizer, tokens, max_tokens=160, sampler=self.sampler)
        return self.parse(text)

    @staticmethod
    def parse(text: str) -> list[Action]:
        """The JSON in the model's answer, an object or an array, as checked actions."""
        obj, arr = text.find("{"), text.find("[")
        if arr >= 0 and (obj < 0 or arr < obj) and text.rfind("]") > arr:
            start, end = arr, text.rfind("]")
        else:
            start, end = obj, text.rfind("}")
        if start < 0 or end <= start:
            return [Action(tool="unknown")]
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            try:  # several objects with commas between and no brackets, which some models write for a list
                data = json.loads("[" + text[start:end + 1] + "]")
            except json.JSONDecodeError:
                return [Action(tool="unknown")]
        return actions_from(data)
