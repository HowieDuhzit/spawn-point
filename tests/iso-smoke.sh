#!/usr/bin/env bash
# No package installs, physical drives, host session changes, or GUI automation.
set -Eeuo pipefail
PROJECT_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$PROJECT_ROOT"
export PATH="$PROJECT_ROOT/tests/tools/usr/bin:$PATH"
for tool in qemu-system-x86_64 qemu-img socat jq mkfs.vfat mcopy magick tesseract ssh ssh-keygen; do
  command -v "$tool" >/dev/null || { echo "Missing test tool: $tool (install in a disposable test environment)" >&2; exit 1; }
done
export OMARCHY_INTEGRATION_ISO="$PROJECT_ROOT/output/spawn-point.iso"
export OMARCHY_INTEGRATION_SSH_PORT=2432
export OMARCHY_INTEGRATION_MEMORY=8192
export OMARCHY_INTEGRATION_INSTALL_TIMEOUT=1200
export OMARCHY_INTEGRATION_NO_PREVIEW=true
SCENARIO=spawn-kiosk
# Limit this disposable VM independently of the host CPU count.
nproc() { echo 4; }
source "$PROJECT_ROOT/upstream/test/integration.d/base-test.sh"
mkdir -p "$RUN_DIR/checks"
check() {
  local description="$1"; shift
  local name=${description//[^a-zA-Z0-9]/-}
  if "$@" >"$RUN_DIR/checks/$name.txt" 2>&1; then
    printf 'ok - %s\n' "$description"
  else
    printf 'not ok - %s\n' "$description"
    tail -n 20 "$RUN_DIR/checks/$name.txt"
    ((FAILURES += 1))
  fi
}
detect_packages() { RUNTIME_PACKAGE=omarchy-dev; SETTINGS_PACKAGE=omarchy-settings-dev; }
if [[ ${1:-} != --reuse-base ]] || ! base_image_ready; then install_phase; fi
start_vm_from_base
wait_for_ssh 300 failure-spawn-ssh
# Let SDDM and the native application initialize; bounded polling.
for attempt in {1..60}; do
  if ssh_sudo 'pgrep -u spawn -x spawn-desktop >/dev/null' 2>/dev/null; then break; fi
  sleep 2
done
sleep 8
ssh_sudo 'cat /etc/sddm.conf.d/zz-spawn-kiosk.conf; id spawn; pgrep -a -u spawn; journalctl -b _UID=$(id -u spawn) --no-pager -n 100' > "$RUN_DIR/spawn-session.txt"
check 'separate kiosk account exists' ssh_guest 'id spawn'
check 'kiosk account is not an administrator' ssh_guest '! id -nG spawn | tr " " "\n" | grep -Ex "wheel|sudo|input"'
check 'native Spawn process is running' ssh_sudo 'pgrep -u spawn -x spawn-desktop'
check 'root-owned Chromium sandbox helper retains setuid' ssh_guest 'test "$(stat -c %u:%a /opt/spawn/chrome-sandbox)" = 0:4755'
check 'xpad module available in installed kernel' ssh_guest 'modinfo xpad'
check 'kiosk compositor config parses' ssh_sudo 'uid=$(id -u spawn); runuser -u spawn -- env XDG_RUNTIME_DIR=/run/user/$uid Hyprland --verify-config -c /usr/local/share/spawn-kiosk/hyprland.lua'
check 'branded font installed' ssh_guest 'test -s /usr/local/share/spawn-kiosk/fonts/GeistPixel-Square.ttf'
check 'kiosk SDDM session configured' ssh_guest 'grep -q Session=spawn-kiosk.desktop /etc/sddm.conf.d/zz-spawn-kiosk.conf'
ssh_guest 'cat > /tmp/spawn-verify.py' < "$PROJECT_ROOT/scripts/verify-target.py"
check 'all installed payload hashes match' ssh_sudo 'python3 /tmp/spawn-verify.py'
uid=$(ssh_guest 'id -u spawn')
spawn_ipc() {
  local args
  printf -v args '%q ' "$@"
  ssh_sudo "runuser -u spawn -- env LANG=C.UTF-8 LC_ALL=C.UTF-8 XDG_RUNTIME_DIR=/run/user/$uid DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus qs -p /usr/local/share/spawn-kiosk/shell.qml ipc --any-display call console $args"
}
ssh_sudo "runuser -u spawn -- env XDG_RUNTIME_DIR=/run/user/$uid hyprctl -i 0 -j clients" > "$RUN_DIR/clients.json"
if python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])) else 1)' "$RUN_DIR/clients.json"; then
  check 'Spawn window is fullscreen' python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); assert any(w.get("class") in ("Spawn", "spawn-desktop") and w.get("fullscreen") == 2 for w in c)' "$RUN_DIR/clients.json"
else
  echo 'skip - fullscreen runtime: Spawn created no window on this unaccelerated virtual GPU; validate on destination hardware' | tee "$RUN_DIR/fullscreen-hardware-pending.txt"
fi
# Exercise the real overlay's power callback in the disposable VM only.
old_boot=$(ssh_guest 'cat /proc/sys/kernel/random/boot_id')
spawn_ipc toggle
capture_console success-spawn-console
spawn_ipc input down
spawn_ipc input accept
spawn_ipc input accept || true
changed=false
for attempt in {1..90}; do
  new_boot=$(ssh_guest 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null || true)
  if [[ -n $new_boot && $new_boot != "$old_boot" ]]; then changed=true; break; fi
  sleep 2
done
check 'menu restarted the guest through logind/polkit' test "$changed" = true
if ! $changed; then stop_vm; finish; fi
wait_for_ssh 180 failure-spawn-reboot
sleep 10
spawn_ipc toggle
vm_pid=$(cat "$PIDFILE")
spawn_ipc input down
spawn_ipc input down
spawn_ipc input accept
spawn_ipc input accept || true
for attempt in {1..30}; do vm_running || break; sleep 2; done
check 'menu powered off the guest through logind/polkit' bash -c '! kill -0 "$1" 2>/dev/null' _ "$vm_pid"
stop_vm
finish
