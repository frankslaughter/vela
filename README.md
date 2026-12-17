# Vela

A full-duplex intercom for a sportfishing crew, and the voice assistant of the same name. The crew's iPhones and Bluetooth headsets talk through a Mac in the cabin over the boat's own Wi-Fi; the Apple Watch is the mute and ask button; the assistant on the Mac keeps the fish log, listens to the crew channel for the calls the crew already makes, and reads the boat's track to confirm each fight. Nothing needs the internet.

**State, 2026-12-15.** The home prototype is complete: all eight exit criteria of the [prototype plan](prototype-plan.md) pass, and the whole system runs as launch agents that come back by themselves. Left for the dock Mac: the real power cut, the TestFlight upload, and a network change with phones aboard. Not yet tried against a real boat.

## Read

- [boat-intercom-proposal.md](boat-intercom-proposal.md): what Vela is and why it is shaped this way.
- [prototype-plan.md](prototype-plan.md): the eight criteria, the eight stages, and where each stands.
- [docs/runbook.md](docs/runbook.md): two pages for the person at the helm, starting and resetting.
- [docs/test-bench.md](docs/test-bench.md): testing several phones alone.
- `docs/stage-*-log.md`: what each stage built, measured and left open.
- [shokz-comparison.md](shokz-comparison.md): the headsets.

## Run

Once: the tools, `server/settings.toml`, and the Mac's own setup, as the runbook's page one says. Then

```bash
server/launchd/install.sh
```

starts the audio server, the control service, Signal K and the assistant at every login and restarts whatever stops. `server/launchd/status.sh` shows them. The dashboard is at `http://<the Mac's name>.local:7890`. To watch it in a terminal instead, `server/launchd/uninstall.sh`, then `server/start.sh` and `assistant/start.sh`.

Without the boat: `server/.venv/bin/python sim/feed.py sailfish` replays a sailfish fight into Signal K, `sim/day.py` runs the whole scripted day against a spare base station, and `sim/powercut.sh` kills everything at once to watch it come back. `sim/recording_test.py` rehearses a recorded session and checks its transcript.

## Where things are

| | |
|---|---|
| `server/` | Control service, dashboard and log pages, `settings.toml`, `start.sh`, `launchd/`, `signalk/` |
| `ios/` | iPhone app, Watch app, lock-screen activity, complication; `archive.sh` for TestFlight |
| `assistant/` | Speech-to-text, grammar, local model, tools, fish log, spotter, tracker; data under `data/` |
| `sim/` | Track scenarios, Signal K feeder, the scripted day, the power cut |
| `docs/` | Stage logs, test bench, runbook |

The two permanent names are the Bonjour service type `_vela._tcp` and the bundle identifier `com.tower3.vela`. Everything else is in `server/settings.toml`.
