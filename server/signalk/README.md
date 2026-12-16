# Signal K on the base station

Signal K reads the boat's NMEA 2000 bus through a gateway and publishes a clean feed the
assistant reads: position, speed and course over the ground, heading, rate of turn, depth,
water temperature and engine RPM. It is installed here, not globally:

    cd server/signalk && npm install

`config/settings.json` listens for NMEA 0183 over UDP on port 10110, which is what a Wi-Fi
gateway on the boat broadcasts and what `sim/feed.py` sends at home. A USB gateway is one more
provider in that file, added from Signal K's own admin page at http://localhost:3000 once it is
plugged in. `server/start.sh` starts Signal K with the rest, and so does the launch agent that
`server/launchd/install.sh` writes; by hand:

    server/signalk/node_modules/.bin/signalk-server -c server/signalk/config

Everything else Signal K writes under `config/` (plugin data, security, the vessel's own
settings) stays out of git.
