# Spawn Point lifecycle (factory reset, updates). Sourced by configure-target.sh
# in the target chroot as root with set -euo pipefail. Idempotent. Units and
# helpers arrive with the overlay; this only enables them and makes state dirs.
install -d -m 0755 /etc/spawn-point
install -d -m 0755 /var/lib/spawn-point
install -d -m 0700 /var/lib/spawn-point/update
# The kiosk home as configure-target.sh just made it, before Spawn ever ran.
# The factory snapshot (taken after this) carries it, and a factory reset
# rebuilds /home/spawn from it: @home is not part of the snapshot.
rm -rf /var/lib/spawn-point/factory-home
install -d -m 0700 /var/lib/spawn-point/factory-home
cp -a /home/spawn /var/lib/spawn-point/factory-home/spawn
systemctl enable spawn-update-auto.timer spawn-update-check.timer spawn-update-health.service spawn-factory-reset-finish.service
