# Kiosk browser (PLAN 4.1). spawn-browser runs Chromium under bubblewrap and
# binds /usr/local/share/spawn-kiosk/browser/policies over /etc/chromium/policies,
# so that directory must exist as a mount point. Omarchy normally creates it
# (with its own managed policies, which the kiosk browser therefore does not
# see); create it here too, root-owned and empty of our files, so the admin's
# Chromium carries no Spawn Point policy. Idempotent.
install -d -o root -g root -m 0755 /etc/chromium /etc/chromium/policies
# Earlier images shipped a system-wide policy that also bound the admin's Chromium.
rm -f /etc/chromium/policies/managed/spawn-point.json
[[ -x /usr/bin/bwrap ]] || echo 'spawn-kiosk: warning: /usr/bin/bwrap missing; the kiosk browser will not start' >&2
