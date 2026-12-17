# Vela runbook

Two pages: how to start, how to reset. For the person at the helm, not the person who wrote it.
Everything changeable is in `server/settings.toml`; nothing refers to an address.

## Page 1: Starting

**Once, when the Mac is set up as the base station.**

1. Tools: `brew install livekit`; Python 3.12 with `python3 -m venv server/.venv && server/.venv/bin/pip install -r server/requirements.txt -r assistant/requirements.txt`; Node 22 or newer and `cd server/signalk && npm install` for Signal K (`server/signalk/README.md`). Start the assistant once from a terminal with the internet on (`assistant/start.sh`) so it downloads its two models; after that it needs none.
2. `server/settings.toml`: the boat's name, the captain's name as it is typed in the app, the channels, and new LiveKit keys in place of `devkey` / `secret`.
3. The Mac must come back by itself after a power cut, with nobody at it:
   - System Settings > Users & Groups > **Automatic login**: this user. It is greyed out while **FileVault** is on (Privacy & Security), so FileVault must be off on the base station. The MacBook used for the home tests has FileVault on and no automatic login: after a power cut it waits at the password screen and nothing of Vela's runs until someone types it.
   - `sudo pmset -a autorestart 1 sleep 0 displaysleep 10`: start up again after a power failure, never sleep. A MacBook also needs the lid open or an external display; a Mac mini needs nothing.
   - The Mac joins the boat's Wi-Fi by itself, or is on the boat's Ethernet.
4. `server/launchd/install.sh` (or `install.sh --no-model` on a Mac too small for the language model). From then on Vela starts at every login and every part is started again when it stops. The audio server also restarts itself when the Mac's address changes, so moving to another network needs nothing.
5. Phones: TestFlight from App Store Connect (`ios/archive.sh` builds and exports the archive). Each person installs TestFlight, accepts the invitation, opens Vela, types their name and picks the boat. Headsets pair to the phone as any Bluetooth headset does.

**Every day: nothing.** Switch the boat on. Within a minute of the Mac logging in, the dashboard answers at
`http://<the Mac's name>.local:7890` from any phone or tablet on the boat's Wi-Fi (the name is in System Settings > General > Sharing, or in what `install.sh` printed). Phones open Vela and are aboard; a phone that was aboard yesterday rejoins on its own.

**What good looks like.** On the dashboard: the pulse is green and says *Listening*; the boat line says *Trolling* with a speed and heading once Signal K has a feed, or *No track yet today* until it has; everyone aboard is listed under their channel; *Spotter on crew: Listening for calls*. In a terminal, `server/launchd/status.sh` shows four parts running and three ports answering.

**Recording a session.** Off unless someone presses *Record* on the dashboard, and off again after a restart. While it is on, every phone shows a red *Recording* banner, says "Recording is on" in the ear, and marks its lock-screen card; a phone that has not shown the notice is not recorded, and the dashboard names it. Muting keeps a person out, and what is said to Vela with Ask is left out. *Stop and transcribe* ends it, and the Mac writes the transcript with the assistant's speech model; nothing leaves the Mac. Read, or delete for good, under *Transcripts*, which opens only in a browser on the Mac itself. The audio is kept too, about 115 MB an hour for each person, in `server/sessions/`. A recording with nobody in it for 30 minutes stops by itself.

**The position feed.** Signal K listens for NMEA 0183 over UDP on port 10110, which is what a Wi-Fi gateway on the boat's bus sends. A USB gateway is added in Signal K's own pages at `http://<the Mac's name>.local:3000` as another provider. To prove the chain without the boat, `server/.venv/bin/python sim/feed.py trolling` replays a trolling track into it and the dashboard's boat line comes alive.

## Page 2: Resetting

Try these in order. Each one is a line in a terminal on the Mac, from the `fishing` folder, unless it says otherwise. `<id>` below is `gui/$(id -u)/com.tower3.vela`, which the shell expands.

| What is wrong | What to do |
|---|---|
| One phone cannot hear or be heard | On that phone: Settings page in Vela, switch Vela off and on. If its row on the dashboard says *Muted by captain*, tap *Release*. Then the headset: forget it and pair again. |
| Nobody can hear anybody | `server/launchd/status.sh`. A part not running comes back by itself within five seconds; if the audio server says it is running but the dashboard pulse is red, `launchctl kickstart -k gui/$(id -u)/com.tower3.vela.livekit`. Phones say *Lost the boat* for a few seconds and rejoin. |
| The Mac changed networks, or the Wi-Fi came up late | Nothing. The audio server restarts itself within ten seconds of the change (`server/logs/livekit.log` says *The Mac's address changed*). Phones must be on the same Wi-Fi as the Mac. |
| The dashboard does not load | Is the phone on the boat's Wi-Fi? Is the Mac awake and logged in? Then `launchctl kickstart -k gui/$(id -u)/com.tower3.vela.control`. |
| Hold-to-ask gets no answer, or the crew's calls are not logged | `tail -20 assistant/logs/assistant.log`. The assistant takes up to half a minute after a start to load its models. `launchctl kickstart -k gui/$(id -u)/com.tower3.vela.assistant` restarts it; the log and the track are kept. |
| The dashboard says *No track yet today* with the boat moving | Signal K: `http://<the Mac's name>.local:3000`, Data Browser, is anything arriving? If not, the gateway is not sending to the Mac's port 10110, or the Mac is on another network than the gateway. `server/logs/signalk.log` for the rest. |
| A wrong entry in the log | The *Fishing log* page: tap the row, correct it or mark it deleted. Nothing is ever lost; a marked row stays, greyed. |
| Start everything again | `server/launchd/install.sh` again. It stops all four parts and starts them fresh. |
| Run Vela in a terminal instead, to watch it | `server/launchd/uninstall.sh`, then `server/start.sh` in one terminal and `assistant/start.sh` in another. Ctrl-C stops them. `install.sh` puts the agents back. |
| After a power cut | The Mac starts, logs in, and Vela is up within a minute; phones rejoin themselves, and anyone who was muted by the captain is released. If the Mac waits at a password screen, see page 1, step 3. |

**Where things are.** Logs: `server/logs/livekit.log`, `control.log`, `signalk.log`, `assistant/logs/assistant.log`; what each phone did: its own log, Settings > Send the log. The fishing log: `assistant/data/fishlog.sqlite`, one row an event, with the clips the spotter kept in `assistant/data/clips/` and the day's track in `assistant/data/track/<day>.jsonl`. Copy `assistant/data/` to keep a season.

**Stop Vela for good on this Mac:** `server/launchd/uninstall.sh`.
