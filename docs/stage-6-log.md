# Stage 6 log: the fight tracker on replayed tracks

Started 2026-12-13. Done when exit criterion 7 passes: replayed tracks produce the right state sequence (trolling, circling, chasing, backing, resuming) and one "was that a fish?" prompt for an unlogged back-down.

**Status at the end of 2026-12-13: built and passed. Every scenario gives its state sequence offline, fifteen runs of fifteen, and the spread-reset turn never circles. Live through Signal K on the spare base station: the marlin with nothing logged produced exactly one question in the captain's ear and "yes" logged the hookup; the sailfish called on the crew channel was confirmed by the circling and the back-down with nobody asked. Not yet tried against a real track from the boat.**

- **Signal K** runs on the base station, installed under `server/signalk` rather than globally (`npm install` there; `server/start.sh` starts and stops it with the rest). Its one provider listens for NMEA 0183 over UDP on port 10110, which is what a Wi-Fi gateway on the boat's bus broadcasts and what the simulator sends at home. A USB gateway is one more provider, added from Signal K's own page. The assistant's position tool now answers from it: "where are we" has a position whenever Signal K has one.
- **The simulator** (`sim/`): five scripted scenarios as legs of speed, turn rate, ahead or astern, and RPM, integrated at 1 Hz into a track off Kona with GPS jitter and a seaway's wander: straight trolling, a spread-reset turn (180 degrees in a minute), a sailfish circled for four minutes then backed down to, a marlin run with acceleration, a chase and a back-down, and a double with back-down, forward, back-down. `sim/feed.py` sends any of them, or any GPX file, to Signal K as RMC, HDT, ROT, RPM, DPT and MTW sentences, at real time or faster.
- **The tracker** (`assistant/tracker.py`): five states from the samples, with the thresholds as plain numbers at the top. CIRCLING needs 330 degrees of heading change the same way inside two minutes at trolling speed, so a spread-reset turn, half that, never fires it. CHASING is 20 s above 11.5 kt. BACKING is the course over the ground more than 120 degrees from the heading while moving, five seconds of it, and holds through the pauses between bursts. A chase or a circling lasts until the boat backs down or trolls steadily for half a minute; a stop with the fish still on is part of the fight. RESUMING is the fight over until a minute of steady trolling. Each fight keeps its back-downs, so a double is two fish.
- **What the assistant does with it**: a hookup called in the five minutes before the boat circles, chases or backs down is confirmed without asking, and noted as such; a release called during a back-down or within two minutes after is confirmed and given the boat's position; a back-down with nothing logged in the previous half hour puts one question in the captain's ear, "You backed down at 10:42 with nothing logged. Was that a fish?", once per fight. "Yes, that was a fish" by hold-to-ask logs a hookup at the back-down's time and place; "no, we were just turning" logs nothing. The captain is named in `server/settings.toml`; unnamed, everyone on the first channel hears the question. When the fight ends the spotter gets a minute of setup talk, as after "lines out". The 1 Hz track is written all day to `assistant/data/track/<day>.jsonl` with the state beside each sample.
- **Not in this stage**: a saved chartplotter track (none could be exported yet; `sim/feed.py --gpx` is ready for one), RPM and rudder angle in the decisions (kept in the track for later), and the helm dashboard's track with pins (Stage 7).

## The scenarios, offline

`sim/check.py` runs every scenario through the tracker with three seeds of noise each and compares the states with what the scenario says. All fifteen runs as expected:

| Scenario | States | Back-downs |
|---|---|---|
| trolling | TROLLING | 0 |
| spread_reset | TROLLING | 0 |
| sailfish | TROLLING > CIRCLING > BACKING > RESUMING > TROLLING | 1 |
| marlin | TROLLING > CHASING > BACKING > RESUMING > TROLLING | 1 |
| double | TROLLING > BACKING > RESUMING > BACKING > RESUMING > TROLLING | 2 |

One thing the first run changed: a chase that ended with the boat slowing to a stop before the back-down went CHASING > RESUMING > BACKING, which reads as the fight ending twice. A chase or a circling now holds until the boat backs down or is back at steady trolling speed.

## Live, through Signal K

`sim/rehearsal.py` replays two scenarios at real time into Signal K with the spare base station and the assistant up, and two phones made of Python on the intercom: the captain on the first channel, the mate on crew.

| Run | What happened | Result |
|---|---|---|
| marlin, nothing called | CHASING 95 s in, BACKING at 4 min, RESUMING at 7 min. At the end of the back-down the captain's phone heard "You backed down at 21:29 with nothing logged. Was that a fish?" and nothing else. The captain answered "Yes, that was a fish" by hold-to-ask; the reply "Logged a hookup at 21:29. Say caught or lost if you know." came 0.37 s after release, and the log has the hookup at the back-down's time and place, source "tracker". | one question, one hookup |
| sailfish, called | The mate called "got him on" on the crew channel as the circle began, "leader" during the back-down. CIRCLING 2 min after the circle began and noted the hookup "confirmed by the boat circling"; BACKING at 5 min confirmed the leader "by the back-down" with the boat's position on it; RESUMING at 7 min, TROLLING a minute later, and the captain heard nothing. | no question, both calls confirmed |

The track written during the runs (`assistant/data/track/2026-12-13.jsonl`) carries the state beside every sample, and the confirmed entries carry the note of what confirmed them: the labels the proposal asks for.

One thing the live run changed: the spare base station confirms a spotted entry after 30 s, so the hookup was already confirmed when the circling began and the movement left no note on it. The movement's agreement is now noted on an entry whether or not it was still provisional, because that note is the label.

## To try on the boat

- The thresholds against a real track. The sailfish circle's rate, the chase speed and the back-down's course-versus-heading angle are guesses for this boat; the day's track file with the confirmed events on it is what they will be tuned from.
- Heading from the boat's compass rather than the simulator: BACKING depends on it, and without a heading the tracker sees only speed and turning.
- RPM from the engines, if the gateway reports it, as the sharper sign of a marlin acceleration.
