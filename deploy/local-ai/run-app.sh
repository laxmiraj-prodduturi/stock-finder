#!/bin/bash
# Started by launchd (com.stockfinder.app). The app reads ~/stockfinder/.env itself.
# caffeinate -i keeps the Mac from idle-sleeping while the app runs, so the weekly research
# and its push are not cut off (-s: also while on AC power with the display asleep).
# A closed laptop lid still sleeps the Mac unless it is on power with an external display.
# The app listens on 127.0.0.1:8001 only; lan-relay.py (com.stockfinder.relay) serves it to the
# home network on port 8000, because the macOS firewall blocks this Python for incoming connections.
cd "$HOME/stockfinder" || exit 1
mkdir -p "$HOME/stockfinder-data"
exec /usr/bin/caffeinate -is "$HOME/stockfinder/.venv/bin/uvicorn" api.main:app \
  --host 127.0.0.1 --port 8001 --workers 1
