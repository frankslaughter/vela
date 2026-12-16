#!/bin/sh
# Runs Signal K for Vela, when it is installed under server/signalk (see signalk/README.md).
#
#   server/launchd/signalk.sh        # from a launch agent (install.sh)
#
# Not installed: says so and exits cleanly, and launchd leaves it alone. Vela runs without it;
# the assistant then has no position and the fight tracker nothing to watch.

cd "$(dirname "$0")/.." || exit 1
if [ ! -x signalk/node_modules/.bin/signalk-server ]; then
    echo "Signal K is not installed under server/signalk; see signalk/README.md. Running without it."
    exit 0
fi
exec signalk/node_modules/.bin/signalk-server -c "$(pwd)/signalk/config"
