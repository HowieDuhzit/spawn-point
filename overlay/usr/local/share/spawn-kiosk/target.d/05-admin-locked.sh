# Easy install: the configurator creates the maintenance account "admin" with a
# random password nobody sees (iso-overlay/usr/share/spawn-point/easy-setup.sh).
# Lock it so nobody can log in as it; the kiosk, updates and factory reset never
# need it. Sourced by configure-target.sh in the target chroot; idempotent.
if id admin >/dev/null 2>&1; then
  usermod --lock admin
fi
