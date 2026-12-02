# D2 system items: idle blanking/suspend (3.3), display settings (3.4),
# diagnostics (4.3). Sourced by configure-target.sh as root in the target
# chroot with set -euo pipefail. Idempotent.
chmod 0755 /usr/local/lib/spawn-kiosk/spawn-power /usr/local/lib/spawn-kiosk/spawn-display \
  /usr/local/lib/spawn-kiosk/diagnostics
chmod 0644 /usr/local/lib/spawn-kiosk/spawn-power-idle.qml \
  /etc/systemd/user/spawn-idle.service /etc/systemd/system/spawn-diagnostics.service \
  /etc/polkit-1/rules.d/11-spawn-diagnostics.rules /usr/lib/tmpfiles.d/spawn-diagnostics.conf
# spawn-idle.service rides along whenever spawn-kiosk-start (re)starts the overlay.
systemctl --global enable spawn-idle.service
# spawn-diagnostics.service is started on demand only (polkit: 11-spawn-diagnostics.rules).
install -d -o root -g root -m 0755 /var/lib/spawn-point
install -d -o root -g spawn -m 0750 /var/lib/spawn-point/diagnostics
