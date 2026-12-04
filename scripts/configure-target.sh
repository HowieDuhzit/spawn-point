#!/usr/bin/env bash
# Runs exclusively through arch-chroot against the selected installation.
set -euo pipefail
[[ $EUID == 0 && -f /usr/local/share/spawn-kiosk/.install-target ]] || { echo 'Not an ISO target chroot' >&2; exit 1; }
getent group spawn-gamepad >/dev/null || groupadd --system spawn-gamepad
if ! id spawn >/dev/null 2>&1; then
  useradd --create-home --shell /usr/bin/nologin --groups audio,video,render,spawn-gamepad spawn
fi
# No usable password and no wheel/input/sudo membership for the kiosk account.
usermod --lock --shell /usr/bin/nologin spawn
install -d -o spawn -g spawn -m 0700 /home/spawn
chown -R root:root /opt/spawn
chmod 4755 /opt/spawn/chrome-sandbox
[[ ! -f /opt/spawn/spawn-desktop-bin ]] || chmod 0755 /opt/spawn/spawn-desktop-bin
chmod +x /opt/spawn/spawn-desktop /opt/spawn/AppRun /usr/local/bin/spawn-*
install -d /usr/share/wayland-sessions /etc/sddm.conf.d
cat > /usr/share/wayland-sessions/spawn-kiosk.desktop <<'DESKTOP'
[Desktop Entry]
Name=Spawn Point
Exec=/usr/local/bin/spawn-session
Type=Application
DesktopNames=Hyprland
DESKTOP
cat > /etc/sddm.conf.d/zz-spawn-kiosk.conf <<'SDDM'
[Autologin]
User=spawn
Session=spawn-kiosk.desktop
Relogin=true
[Users]
HideUsers=spawn
SDDM
# SDDM launches the session via the account's shell; retain bash for SDDM,
# deny non-SDDM PAM logins separately. Password stays locked.
usermod --shell /bin/bash spawn
cat > /etc/security/spawn-access.conf <<'ACCESS'
-:spawn:ALL
ACCESS
for service in login sshd su su-l; do
  if [[ -f /etc/pam.d/$service ]]; then
    sed -i '1a account required pam_access.so accessfile=/etc/security/spawn-access.conf' "/etc/pam.d/$service"
  fi
done
install -d /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/70-spawn-console.conf <<'LOGIND'
[Login]
NAutoVTs=0
ReserveVT=0
LOGIND
# Keep the installer-created administrator; the unauthenticated account cannot
# reach a console via a compositor hotkey. Root recovery remains an owner task.
for tty in {1..12}; do systemctl mask "getty@tty${tty}.service"; done
# Web links and Google sign-in open in the kiosk browser; spawn:// links (the
# sign-in hand-back) go to the running Spawn. Kiosk account only.
install -d -o spawn -g spawn -m 0755 /home/spawn/.config /home/spawn/.local /home/spawn/.local/share /home/spawn/.local/share/applications
install -o spawn -g spawn -m 0644 /usr/local/share/spawn-kiosk/applications/*.desktop /home/spawn/.local/share/applications/
cat > /home/spawn/.config/mimeapps.list <<'MIME'
[Default Applications]
x-scheme-handler/http=spawn-browser.desktop
x-scheme-handler/https=spawn-browser.desktop
text/html=spawn-browser.desktop
x-scheme-handler/spawn=spawn-desktop.desktop
MIME
chown spawn:spawn /home/spawn/.config/mimeapps.list
# Index them (mimeinfo.cache): the desktop portal, which Chromium uses for
# spawn:// links, offers only indexed apps. spawn-launch keeps it current.
update-desktop-database /home/spawn/.local/share/applications
chown spawn:spawn /home/spawn/.local/share/applications/mimeinfo.cache
systemctl enable sddm.service
# Feature setup steps ship as snippets in the payload, one file per feature, run in
# name order with this script's strict mode. Each must be idempotent.
for snippet in /usr/local/share/spawn-kiosk/target.d/*.sh; do
  [[ -f $snippet ]] || continue
  echo "spawn-kiosk: running ${snippet##*/}"
  # shellcheck source=/dev/null
  source "$snippet"
done
rm -f /usr/local/share/spawn-kiosk/.install-target
