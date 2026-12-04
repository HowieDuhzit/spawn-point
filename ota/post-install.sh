#!/usr/bin/env bash
# Runs as root after a Spawn Point release lands (spawn-update install_point).
# Must be idempotent.
set -u
# Native controller mode: put its hook beside the installed Spawn, which a
# console updated over the air doesn't have yet. Never fails the update.
if [[ -f /opt/spawn/resources/app.asar ]]; then
  /usr/bin/python3 -I /usr/local/lib/spawn-kiosk/spawn-pad/shim /opt/spawn || true
fi
