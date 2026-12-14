"""Speech to text: Whisper through MLX on the Mac's own silicon, with the boat's vocabulary.

Hold-to-ask gives each request a start and an end, so there is no need to stream: the whole
utterance is transcribed when the button is let go. The vocabulary goes in as Whisper's initial
prompt, which is what makes "two bites on the right long" come through as words rather than noise.
"""

from __future__ import annotations

import time
from typing import Optional

import numpy as np

SAMPLE_RATE = 16000

# The commands themselves, in the prompt: without them "who's on" came back as "Pusan" and "log a
# bite" as "laws of bite" (2026-11-21). On near-silence Whisper can hand a line of this back as the
# transcript, which the checks below catch by its low probability.
VOCABULARY = ("Vela. Sailfish, blue marlin, striped marlin, wahoo, mahi, yellowfin, kingfish, spearfish. "
              "Left long, right long, left short, right short, shotgun, teaser, flat line. "
              "Mute me. Unmute me. Put me on crew. Put me on all. Who's on? Log a raised sail. Log a bite. "
              "Two bites, wahoo, shotgun. Got him on. Came off. Leader. Caught it, released. Scratch that. "
              "Undo. What's the count? Where was the last bite? Mark this spot.")

# What the crew calls on the crew channel, for the spotter: positions, the calls, and corrections.
CREW_VOCABULARY = ("Lines out. Right long! Left long! Right short! Left short! Shotgun! Teaser! Flat line! There he is. "
                   "He ate it. Bite! Drop back. Got him on! Hooked up. We're on. Double! Two on. Leader! Got the leader. "
                   "Released. Tagged. Came off. Pulled the hook. Lost him. He's off. Sailfish, blue marlin, white marlin, "
                   "mahi, wahoo, tuna. Scratch that. Just kidding. Put the right long out. That leader is too long.")

# Whisper's own doubt about a segment: above this it was probably not speech, below this it was
# probably not these words. Both leave the transcript empty, and the phone says "I didn't catch that".
NO_SPEECH_ABOVE = 0.6
LOGPROB_BELOW = -0.9
# Speech over noise moves the loudness envelope; steady noise does not. The spread between the
# 90th and 20th percentile of 20 ms frame levels: the Stage 2 boat noise alone stays under 4.3 dB,
# the bench's commands over it reach 13.9 dB at 12 dB speech to noise and 7 dB at 3 dB (2026-11-21).
# Whisper, given noise alone, confidently returns a line of its own prompt; this is what stops it.
SPEECH_SPREAD_DB = 6.0


def has_speech(audio: np.ndarray, frame_seconds: float = 0.02) -> bool:
    n = int(SAMPLE_RATE * frame_seconds)
    frames = len(audio) // n
    if frames < 10:
        return False
    levels = 20 * np.log10(np.sqrt(np.mean(audio[: frames * n].reshape(frames, n) ** 2, axis=1)) + 1e-9)
    return float(np.percentile(levels, 90) - np.percentile(levels, 20)) > SPEECH_SPREAD_DB


class Transcriber:
    def __init__(self, model: str, crew_names: list[str] | None = None):
        import mlx_whisper  # slow import, done once

        self._whisper = mlx_whisper
        self.model = model
        self.crew_names = list(crew_names or [])
        self.load_seconds = 0.0

    def warm_up(self) -> None:
        """Loads the model by transcribing a second of faint noise, so the first request is not slow."""
        started = time.monotonic()
        noise = (np.random.default_rng(0).standard_normal(SAMPLE_RATE) * 0.01).astype(np.float32)
        self._run(noise)
        self.load_seconds = time.monotonic() - started

    def prompt(self) -> str:
        names = ", ".join(self.crew_names)
        return VOCABULARY + (f" Crew: {names}." if names else "")

    def transcribe(self, audio: np.ndarray, prompt: Optional[str] = None) -> str:
        """`audio` is mono float32 at 16 kHz, in [-1, 1]. Returns the text, "" for nothing said.

        `prompt` is the vocabulary to expect; the command vocabulary unless given.
        """
        if audio.size < SAMPLE_RATE // 4 or not has_speech(audio):
            return ""  # too short, or nothing but noise: Whisper would make something up
        result = self._run(audio, prompt)
        segments = result.get("segments") or []
        if not segments:
            return ""
        # A made-up transcript shows in the numbers: high no-speech probability, low log probability.
        kept = [seg for seg in segments
                if seg.get("no_speech_prob", 0.0) <= NO_SPEECH_ABOVE and seg.get("avg_logprob", 0.0) >= LOGPROB_BELOW]
        text = " ".join((seg.get("text") or "").strip() for seg in kept).strip()
        # The prompt itself coming back is not a request either.
        if text and len(text) > 40 and text in (prompt or self.prompt()):
            return ""
        return text

    def _run(self, audio: np.ndarray, prompt: Optional[str] = None) -> dict:
        result = self._whisper.transcribe(
            audio,
            path_or_hf_repo=self.model,
            language="en",
            initial_prompt=prompt or self.prompt(),
            condition_on_previous_text=False,
            temperature=0.0,
            no_speech_threshold=0.5,
            fp16=True,
            verbose=None,
        )
        return result
