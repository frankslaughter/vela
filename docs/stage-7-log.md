# Stage 7 log: dress rehearsal

Started 2026-12-15. Done when exit criterion 8 passes, everything restarting by itself after the Mac loses power, and all the others hold together in one simulated day.

**Status at the end of 2026-12-15: built and passed, everything after the login. Killed all at once, the base station was answering again within two seconds and the phone in the simulator was back on the roster without a touch; the audio server restarts itself when the Mac's address changes; and the full simulated day on the installed base station passed exit criteria 5, 6 and 7 together: eleven of eleven calls logged and the traps rejected, both tracks' state sequences right with one question for the unlogged back-down, every hold-to-ask answered in under a second, the dashboard showing the day. The plug itself was not pulled: this MacBook has FileVault on and no automatic login, so it would wait at the password screen; that is the first item of the runbook for the dock Mac. TestFlight is scripted, not run.**

- **Launched at login, restarted on failure** (`server/launchd/`): four launch agents in `~/Library/LaunchAgents`, one each for the audio server, the control service, Signal K and the assistant, written by `install.sh` from `settings.toml` with the tools' own paths baked in (launchd gives an agent no PATH), loaded with `launchctl bootstrap`. Each is started at login and started again five seconds after it dies; a clean exit, such as Signal K saying it is not installed, is left alone. `status.sh` says what is running and whether the ports answer; `uninstall.sh` takes them out. `VELA_SETTINGS` and `VELA_LABEL` let a spare base station be installed beside the real one, which is how this stage was tested without touching the real one.
- **LiveKit restarts when the Mac's address changes** (`launchd/livekit.sh`): LiveKit learns the Mac's addresses once, at start, and tells the phones to send audio there, so a base station that moves to another network, or boots before the boat's Wi-Fi is up, is deaf until LiveKit restarts. The wrapper reads the Ethernet and Wi-Fi addresses every three seconds and restarts LiveKit when they change; while the Mac has no address it waits. `server/start.sh` runs LiveKit through the same wrapper now, so a terminal gets the same behaviour, and the wrapper also keeps the Mac awake. LiveKit now logs at info level: `--dev` alone logs every packet at debug level, 200,000 lines in a day of testing, which a season would turn into gigabytes.
- **The assistant rejoins by itself**: it used to connect once and die if the audio server was not up, and sit deaf if the server went away. Now it waits for the server at start and, when a channel's connection is lost, takes the seat again when the server is back, keeping its loaded models. The control service's listener already did this.
- **The helm dashboard** (`server/roster.html`): the roster page is now the first page, with what the boat is doing from the track (state, speed, heading, whether the fix is live), the day's tally, and the track drawn as a flat north-up chart with the stretches coloured by state, the boat with its heading, a scale bar, and a pin where each fish was logged. The chart needs no map tiles and so no internet. `/api/track` serves the day's 1 Hz file as it grows, thinned to two thousand points but keeping every change of state, and only the new points after the first load.
- **The runbook** (`docs/runbook.md`): page one, starting, once per Mac and then never again; page two, resetting, a table of what is wrong and the one line that fixes it.
- **TestFlight** (`ios/archive.sh`): archives the phone, widget and Watch apps for App Store Connect with the build number from the commit count, and exports the `.ipa`, or uploads with `--upload`. Not run: this Mac has only a development certificate, and making the distribution certificate and the App Store Connect record is the account owner's step. The runbook has the rest.
- **A finding for the dock**: this MacBook has FileVault on and no automatic login, so after a power cut it waits at the password screen and nothing of Vela's runs. The base station needs FileVault off, automatic login on, and `pmset autorestart 1`; it is page one, step 3 of the runbook. The plug was not pulled here for that reason: what was tested is everything after the login.
- **`backdown_unlogged_minutes`** is a setting now, the half hour of silence before a back-down that earns the one question, so the spare could use five minutes and the day's question could come twenty minutes after the sailfish was logged.

## The power cut, without the plug

`sim/powercut.sh` kills every process of the base station at once with SIGKILL, the wrappers' children included, the way a power cut ends them, and then watches. Twice on 2026-12-15, with the phone app in the iOS simulator aboard the spare:

| | Cut | Back | The phone |
|---|---|---|---|
| First | 17:33:48 | 1 s later, all four parts | the link dropped at 17:33:48 and the phone was on the roster again 20 s later without being touched |
| Second | 17:35:09 | 2 s later | the same: "The link dropped; reconnecting" at 17:35:10, back on the roster by 17:35:31 |

The assistant was listening on both channels eleven seconds after the first cut, its models reloaded. The phone never saw a lost boat: LiveKit was back before the app's own reconnect gave up, so the app's session resumed rather than rejoined.

## The address change, without a new network

`launchd/livekit.sh` was run on a third set of ports with its address probe pointed at a file: one address, then two, then none, then one. LiveKit was restarted within three seconds of each change that left the Mac with an address, waited while there was none, and the wrapper stopped LiveKit with itself. The phones' side of this, a real network change with a phone aboard, waits for the boat: see To try on the boat.

## The day

`sim/day.py` is the plan's day against the installed spare: two phones made of Python on the crew channel streaming the boat noise, the sailfish track replaying while the Stage 5 script is read with its traps, a second leader called during the back-down, hold-to-ask commands between the tracks, then the marlin with nothing called, and the rest of the script after it. Run on 2026-12-15 from 17:36 to 17:57, with the model loaded:

| Part | Result |
|---|---|
| The spotter (criterion 6) | 11 of 11 calls logged, the three traps rejected, nothing logged that nobody said; the joke hookup logged and scratched on "just kidding" |
| The sailfish (criterion 7) | TROLLING > CIRCLING > BACKING > RESUMING > TROLLING; the hookup called at 17:37 noted "confirmed by the boat circling", the leader called during the back-down at 17:42 noted "confirmed by the back-down" with the boat's position |
| The marlin (criterion 7) | TROLLING > CHASING > BACKING > RESUMING > TROLLING; one question, "You backed down at 17:50 with nothing logged. Was that a fish?", at the end of the back-down, and "yes" logged the hookup at 17:50 from the track |
| Hold-to-ask (criterion 5) | five commands ("what's the count" twice, "log a raised sail", "scratch that", "yes, that was a fish"), every reply between 0.24 and 0.53 s after letting go |
| The dashboard | 1,137 fixes drawn, both fights coloured by state, eleven fish pinned; the tally read 3 raised, 2 bites, 4 hookups, 2 caught, 2 lost at the end, the same as the count in the captain's ear |

The record is `assistant/logs/day-20261215-175636.json`. The LiveKit Python SDK printed one "server is not configured" line as the phones left; harmless, the phones were closing.

## To try on the boat

- The plug itself, with the Mac set up as the runbook's page one says: FileVault off, automatic login, `autorestart`. Then the minute from power to dashboard is the number to write down.
- A real network change with phones aboard: the Mac moved between the house Wi-Fi and the boat's. The phones should say "lost the boat" for a few seconds and come back.
- TestFlight: the distribution certificate, the first upload, the crew's invitations.
- The dashboard on the helm's iPad in sunlight: the colours of the states and the size of the pins were chosen on a desk.
