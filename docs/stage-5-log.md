# Stage 5 log: hearing the cockpit

Started 2026-12-13. Done when exit criterion 6 passes: crew-channel calls logged automatically from a read script, at least nine of ten caught, and the setup-talk false positives rejected.

**Status at the end of 2026-12-13: built and passed with the Mac's voices. Two readers over boat noise, the scripted day as the plan gives it: all ten calls logged, the three traps rejected, nothing logged that the script did not say; a joke hookup logged and then scratched four seconds later on "just kidding", as the plan has it. Not yet tried with people, and the clips the spotter keeps are the first of the training set rather than a trained spotter.**

- **The spotter** (`assistant/spotter.py`, wired in `assistant/vela_assistant.py`): the assistant, already a hidden participant on the crew channel, now listens to every talker there. Each talker's audio is cut into utterances on the base station (`assistant/segmenter.py`), each utterance goes through Whisper with the crew's vocabulary as the prompt, and the words are matched against a phrase table: raised ("right long!", "there he is", "fish up"), bite ("he ate it", "bite"), hookup ("got him on", "double", "two on", "tight"), release ("leader", "got the leader", "tagged"), boated, lost ("came off", "pulled the hook", "lost him"). A match becomes a provisional log entry with a readback in that one ear, "Raised, right long." or "Hooked up, 2."; the words and audio of anything that does not match go no further.
- **Provisional entries** stand for a few minutes (`spotter_confirm_minutes`, three) and are confirmed by the assistant if nobody takes them back. "Scratch that", "just kidding", "never mind" within twenty seconds undo the last call; "no, that was a wahoo" corrects it. The log page shows a spotted entry with a "heard" badge and a "provisional" badge while it waits, and the crew can edit or remove it there as any other entry.
- **Setup talk.** "Lines out" starts a minute in which a bare spread position ("right long") is a line being set, not a fish. At any time a position said with a handling word ("put the right long out", "bring the left long in", "set the shotgun back a bit") is a line being handled, and "leader" with a tackle word ("that leader is too long") is tackle, not a release. The same call heard again within fifteen seconds, from the same talker or another, is the same fish.
- **Clips.** The audio of every match is kept under `assistant/data/clips/<day>/` as a 16 kHz WAV with a JSON file beside it: who, headset (the seat's `mic` attribute), what was heard, what was logged, and the log entry's id. The log page plays the clip under its entry and has a "Delete clip" button; the control service serves clips from the clips folder only (`GET` and `DELETE /api/log/{id}/clip`). Nothing is kept for an utterance that did not match.
- **The helm switch.** The roster page has a line "Spotter on crew: Listening for calls / Off" with a button. It is kept in the room's metadata (`POST /api/spotter`), which LiveKit carries to the assistant at once; the assistant stops cutting the crew's audio into utterances while it is off. Stage 7's helm dashboard takes this switch over.
- **Not in this stage**: a trained lightweight spotter (the plan's later step, once there are clips), the fight tracker's confirmation of voice events (Stage 6), and the setup-talk window on a phone's screen.

## How a call travels

```
a crew phone's microphone on the crew channel ─► LiveKit ─► the assistant (hidden, subscribed to every talker)
   ─► the segmenter: 20 ms frames, a noise floor learned between calls, open 7 dB above it, closed after 0.7 s near it
   ─► Whisper with the crew's vocabulary as the prompt (shares the GPU with asks, one at a time)
   ─► the phrase table: take-backs first, then "lines out", then species, then lost > hookup > release > bite > raised
   ─► a provisional row in the log (status, source and clip columns) + the clip + {"say": "Raised, right long."} to that phone
   ─► three minutes later, confirmed, unless scratched or corrected
```

## The rehearsal

`assistant/rehearsal.py` is the plan's test with the Mac's voices: Daniel as the captain and Samantha as the mate join the crew channel as two phones would and stream the Stage 2 boat noise without a break, each line of the script mixed into it 12 dB above the noise. The script is the plan's day, sixteen lines, ten of them calls to log, three of them traps, with a real wait after "lines out". The readers collect the readbacks in their ears, and at the end the day's spotted entries are compared with the script.

| Run | Setup window | Logged | From nothing | Notes |
|---|---|---|---|---|
| 1 | 12 s | 5 of 10 | 0 | the captain's utterances never closed (8 s each); the double was taken for the same call again; "bite" heard as "fight" |
| 2 | 12 s | 9 of 10 | 0 | the mate's "got him on" came back as "cut him on" and matched nothing |
| 3 | 65 s | 10 of 10 | 0 | the joke "got him on" was logged and scratched on "just kidding" four seconds later; readbacks 1.5 to 2.1 s after the end of each line |

What the runs changed:

- **A floor learned from silence.** A LiveKit track delivers digital silence for a moment before the audio flows. The captain's segmenter took that as the noise floor, opened on the boat noise and could never close, so it handed Whisper eight seconds at a time with calls lost inside. Now frames under -80 dB are not a floor, and the floor keeps creeping up while an utterance is open, so a floor learned low recovers within one utterance.
- **The same call again.** "Got him on!" then "Double! Two on!" nine seconds later is not the same call: the count is part of what makes a call the same.
- **Mishearings over the engines.** "Bite" comes back as "fight", "right" as "ride", "got him on" as "cut him on" or "want him on"; the spotter's own table maps the first two and matches a hookup on "him on", which the verb cannot spoil. "Put him on ice" is excepted.
- **A call taken back in the same breath.** "Ha, got him on... just kidding" cut as one utterance logs nothing, rather than undoing the call before it.
- **"Pulled the hook."** The command grammar turns "hook" into "hookup"; the lost-fish phrases are matched on the words as said, before that.

Timings on the base station (this Mac, the 8B model not loaded since the spotter does not use it): Whisper on a two-second utterance 0.20 to 0.33 s, readback in the ear about 2 s after the end of the call, most of it the segmenter's 0.7 s hang and the lead-in. The ask path shares Whisper under a lock, so an ask arriving during a call waits for it, a third of a second at most.

## To try with people

- The script read by two people over the crew channel with headsets on, the engines running: the plan's own test. The Mac's voices do not say "boated" or "bite" well, and real voices will have other habits for the table.
- The assistant's readback while someone else is talking on the channel: the phone speaks it over the intercom audio.
- A real day's clips, to see what the spotter keeps and what it should have kept; the JSON beside each clip is the label.
