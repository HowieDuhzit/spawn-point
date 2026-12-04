#!/usr/bin/env bash
# Runs as root after a Spawn Point release lands (spawn-update install_point).
# Must be idempotent.
set -u
# Native controller mode: put its hook beside the installed Spawn, which a
# console updated over the air doesn't have yet. Never fails the update.
if [[ -f /opt/spawn/resources/app.asar ]]; then
  /usr/bin/python3 -I /usr/local/lib/spawn-kiosk/spawn-pad/shim /opt/spawn || true
fi
# Native controller mode's udev rules (71-spawn-gamepad.rules): controllers'
# touchpads and motion sensors, the PlayStation lightbar, Steam lizard mode.
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --action=change --subsystem-match=input --subsystem-match=leds 2>/dev/null || true
if [[ -w /sys/module/hid_steam/parameters/lizard_mode ]]; then
  echo 0 > /sys/module/hid_steam/parameters/lizard_mode || true
fi
