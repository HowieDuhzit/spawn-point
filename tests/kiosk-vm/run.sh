#!/usr/bin/env bash
# Headless kiosk test harness (PLAN.md 1.1, boot timing for 5.1).
#
#   ./tests/kiosk-vm/run.sh            install (or reuse the cached install), inject the
#                                      test agent, boot a throwaway overlay, run the suite
#   ./tests/kiosk-vm/run.sh --reinstall  discard the cached install first
#   ./tests/kiosk-vm/run.sh --install-only
#   ./tests/kiosk-vm/run.sh --shell    boot a throwaway overlay WITHOUT the marker disk (agent stays
#                                      inert) and keep it up for SSH debugging until interrupted
#   ./tests/kiosk-vm/run.sh --no-inject  test the agent already in the ISO (a future ISO
#                                      built with overlay/usr/local/lib/spawn-kiosk/test-agent)
#   ./tests/kiosk-vm/run.sh --easy-install  install the way a person does: boot the ISO on a
#                                      blank disk with no cidata and drive the installer's own
#                                      screens by OCR, pressing only Return (a controller's A);
#                                      then check the installed console boots into the kiosk
#   ./tests/kiosk-vm/run.sh --media    record install and usage videos plus screenshots for
#                                      socials (1920x1080) into output/media (media.sh)
#
# KIOSK_VM_OUT=<dir>: write results there instead of output/vm-test.
# KIOSK_VM_EXTRA_OVERLAY=<dir>: also copy that tree (laid out like / , e.g. a working-copy
# overlay/ or a patched file) into the agent layer, to test overlay changes in the VM
# without an ISO build. Results then describe the ISO *plus* those files.
#
# Host safety: QEMU/KVM only, -display none (optional VNC on 127.0.0.1 with
# KIOSK_VM_VNC=<display number>), plain virtio-vga with no GL/virgl, user-mode
# networking with only a loopback SSH forward, no host USB/input passthrough. Every
# disk lives in tests/kiosk-vm/work/. No sudo on the host: the agent is copied in
# over the guest's own SSH with the guest's test-only admin password.
#
# Disk layers (each run starts clean):
#   work/base.qcow2    installed from the ISO via cidata (cached; keyed on the ISO sha256)
#   work/agent.qcow2   base + injected test agent (cached; keyed on the agent's sha256)
#   work/runs/<ts>/run.qcow2   throwaway overlay for one run, deleted afterwards
set -Eeuo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PROJECT_ROOT=$(cd -- "$HERE/../.." && pwd)
WORK="$HERE/work"
OUT="${KIOSK_VM_OUT:-$PROJECT_ROOT/output/vm-test}"
OUT=$(realpath -m -- "$OUT")
# Results are wiped before each run; refuse anything outside this project.
[[ $OUT == "$PROJECT_ROOT"/* ]] || { echo "KIOSK_VM_OUT must be inside $PROJECT_ROOT" >&2; exit 2; }
ISO_PATH="${KIOSK_VM_ISO:-$PROJECT_ROOT/output/spawn-point.iso}"
SUITE_TIMEOUT="${KIOSK_VM_SUITE_TIMEOUT:-1500}"
REINSTALL=false INSTALL_ONLY=false INJECT=true SHELL_MODE=false EASY_INSTALL=false MEDIA=false
for arg in "$@"; do
  case $arg in
    --reinstall) REINSTALL=true ;;
    --install-only) INSTALL_ONLY=true ;;
    --no-inject) INJECT=false ;;
    --shell) SHELL_MODE=true ;;
    --easy-install) EASY_INSTALL=true ;;
    --media) MEDIA=true ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

export PATH="$PROJECT_ROOT/tests/tools/usr/bin:$PATH"
for tool in qemu-system-x86_64 qemu-img socat jq mkfs.vfat mcopy mdir magick tesseract ssh ssh-keygen openssl sha256sum python3; do
  command -v "$tool" >/dev/null || { echo "Missing host tool: $tool" >&2; exit 1; }
done
[[ -r /dev/kvm ]] || { echo '/dev/kvm is not accessible' >&2; exit 1; }
[[ -f $ISO_PATH ]] || { echo "No ISO at $ISO_PATH" >&2; exit 1; }
mkdir -p "$WORK/tmp" "$OUT"

# upstream's helper derives its paths from the ISO name and creates them while being
# sourced; keep its QMP socket in our work dir and drop the stray dirs it makes.
export TMPDIR="$WORK/tmp"
export OMARCHY_INTEGRATION_ISO="$ISO_PATH"
export OMARCHY_INTEGRATION_SSH_PORT="${KIOSK_VM_SSH_PORT:-2441}"
export OMARCHY_INTEGRATION_MEMORY="${KIOSK_VM_MEMORY:-8192}"
export OMARCHY_INTEGRATION_INSTALL_TIMEOUT="${KIOSK_VM_INSTALL_TIMEOUT:-1800}"
export OMARCHY_INTEGRATION_NO_PREVIEW=true
SCENARIO=kiosk-vm
nproc() { echo "${KIOSK_VM_CPUS:-4}"; }
# shellcheck source=/dev/null
source "$PROJECT_ROOT/upstream/test/integration.d/base-test.sh"
rmdir "$RUN_DIR" "$BASE_DIR/runs" "$BASE_DIR" 2>/dev/null || true

BASE_DIR="$WORK"
RUN_DIR="$WORK/runs/$(date +%Y%m%d-%H%M%S)"
BASE_DISK="$WORK/base.qcow2"
BASE_OVMF="$WORK/OVMF_VARS.4m.fd"
ACTIVE_OVMF="$BASE_OVMF"
SSH_KEY="$WORK/id_ed25519"
CIDATA_IMG="$WORK/cidata.img"
PIDFILE="$RUN_DIR/qemu.pid"
AGENT_DISK="$WORK/agent.qcow2"
AGENT_OVMF="$WORK/agent-OVMF_VARS.4m.fd"
RESULTS_IMG="$RUN_DIR/results.img"
mkdir -p "$RUN_DIR"
# This VM's ISO uses the dev package channel, as tests/iso-smoke.sh does.
detect_packages() { RUNTIME_PACKAGE=omarchy-dev; SETTINGS_PACKAGE=omarchy-settings-dev; }

# Optional VNC on loopback only. Passing it through start_vm's extra arguments keeps
# upstream's device list (virtio-vga, -display none, user net) untouched.
VNC_ARGS=()
if [[ -n ${KIOSK_VM_VNC:-} ]]; then
  [[ $KIOSK_VM_VNC =~ ^[0-9]+$ ]] || { echo 'KIOSK_VM_VNC must be a display number' >&2; exit 2; }
  VNC_ARGS=(-vnc "127.0.0.1:$KIOSK_VM_VNC")
fi

# Fail closed: refuse to launch anything if the helper's VM definition ever grows
# GL, virgl, host passthrough or non-user networking.
assert_vm_definition() {
  local body
  body=$(declare -f start_vm)
  for bad in 'gl=on' 'virgl' 'virtio-vga-gl' 'egl-headless' 'vfio' 'usb-host' 'hostdev' 'tap,' 'bridge' '-display gtk' '-display sdl'; do
    if grep -qF -- "$bad" <<<"$body"; then echo "Refusing to start: VM definition contains '$bad'" >&2; exit 1; fi
  done
  grep -qF -- '-display none' <<<"$body" || { echo 'Refusing to start: VM is not headless' >&2; exit 1; }
  grep -qF -- '-netdev user' <<<"$body" || { echo 'Refusing to start: VM networking is not user-mode' >&2; exit 1; }
  grep -qF -- 'hostfwd=tcp:127.0.0.1:' <<<"$body" || { echo 'Refusing to start: SSH forward is not loopback-only' >&2; exit 1; }
}
assert_vm_definition

# --------------------------------------------------------------- social media
if $MEDIA; then
  [[ -f $BASE_DISK && $(cat "$WORK/base.iso.sha256" 2>/dev/null) == "$(sha256sum "$ISO_PATH" | cut -d' ' -f1)" ]] ||
    { echo "--media needs the cached install of this ISO; run ./build-spawn-iso.sh --vm-test first" >&2; exit 2; }
  # shellcheck source=/dev/null
  source "$HERE/media.sh"
  media_main
fi

# ------------------------------------------------------- easy install (interactive)
if $EASY_INSTALL; then
  easy="$RUN_DIR/easy"
  mkdir -p "$easy"
  qemu-img create -f qcow2 "$easy/disk.qcow2" 40G >/dev/null
  cp "$OVMF_VARS_TEMPLATE" "$easy/OVMF_VARS.4m.fd"
  ACTIVE_OVMF="$easy/OVMF_VARS.4m.fd"
  keys=()
  step_to() {  # wait for a screen, keep a picture of it, press Return
    wait_for_screen "$1" "$2" || exit 1
    capture_console "easy-$3"
    press ret; keys+=("ret")
    log "easy install: '$1' -> Return"
  }
  start_vm "$easy/disk.qcow2" "$RUN_DIR/easy-serial.log" "${VNC_ARGS[@]}" \
    -drive "file=$ISO_PATH,media=cdrom,if=none,format=raw,id=cdrom0" \
    -device ide-cd,drive=cdrom0,bootindex=2
  START=$SECONDS
  step_to "this PC" 300 1-welcome  # OCR misreads the console font's "w" and the dim hint
  step_to "English" 120 2-language
  # The VM has Ethernet and no Wi-Fi radio, so the Wi-Fi step only shows a notice.
  # One drive, so no picker: the next screen is the erase confirm, naming it.
  step_to "Confirm" 180 3-erase-confirm
  log "easy install: installing"
  waited=0
  until ocr_screen | grep -qi "Reboot"; do
    if ocr_screen | grep -qi "installation stopped"; then capture_console failure-easy-install; exit 1; fi
    vm_running || { echo "VM exited during install" >&2; exit 1; }
    ((waited >= INSTALL_TIMEOUT)) && { capture_console failure-easy-timeout; exit 1; }
    sleep 10; ((waited += 10))
  done
  capture_console easy-4-finished
  press ret; keys+=("ret")
  log "easy install: installed in $((SECONDS - START))s with keys: ${keys[*]}"
  # First boot of the installed console: autologin into the kiosk; the console
  # menu opens over it (Super+Escape stands in for the Guide button here).
  sleep 45
  menu=false
  for _ in $(seq 1 20); do
    press meta_l-esc
    if wait_for_screen "console menu" 15 2>/dev/null; then menu=true; break; fi
  done
  $menu || { capture_console failure-easy-no-menu; echo "the installed console never showed its menu" >&2; exit 1; }
  capture_console easy-5-first-boot-menu
  [[ " ${keys[*]} " == " ret ret ret ret " ]] || { echo "easy install needed more than Return: ${keys[*]}" >&2; exit 1; }
  log "PASS: easy install with Return only (4 presses): welcome, language, erase confirm, reboot; first boot reaches the kiosk menu"
  stop_vm; rm -f "$easy/disk.qcow2"  # the installed throwaway disk is several GB
  finish
  exit 0
fi

iso_sha=$(sha256sum "$ISO_PATH" | cut -d' ' -f1)
agent_files=(usr/local/lib/spawn-kiosk/test-agent etc/systemd/system/spawn-test-agent.service)

# ------------------------------------------------------------------ install (cached)
if $REINSTALL || [[ ! -f $WORK/base.iso.sha256 || $(cat "$WORK/base.iso.sha256") != "$iso_sha" ]]; then
  if [[ -f $BASE_DISK ]]; then log "Cached install is stale or --reinstall given; discarding it"; fi
  rm -f "$BASE_DISK" "$WORK"/agent*.qcow2 "$WORK"/agent*.qcow2.sha256 "$WORK/base.iso.sha256"
fi
if ! base_image_ready; then
  START=$SECONDS
  install_phase
  echo "$iso_sha" >"$WORK/base.iso.sha256"
  echo "$((SECONDS - START))" >"$WORK/install-seconds.txt"
  log "Install cached in $BASE_DISK after $((SECONDS - START))s"
else
  log "Reusing cached install $BASE_DISK (ISO ${iso_sha:0:12})"
fi
$INSTALL_ONLY && { finish; exit 0; }
agent_sha=$(cd "$PROJECT_ROOT/overlay" && cat "${agent_files[@]}" | sha256sum | cut -d' ' -f1)
EXTRA=${KIOSK_VM_EXTRA_OVERLAY:-}
if [[ -n $EXTRA ]]; then
  [[ -d $EXTRA ]] || { echo "KIOSK_VM_EXTRA_OVERLAY is not a directory: $EXTRA" >&2; exit 2; }
  EXTRA=$(cd "$EXTRA" && pwd)
  extra_sha=$(cd "$EXTRA" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
  agent_sha="$agent_sha+extra:$extra_sha"
  # A separate cached layer, so the pristine-ISO layer stays reusable.
  AGENT_DISK="$WORK/agent-extra.qcow2" AGENT_OVMF="$WORK/agent-extra-OVMF_VARS.4m.fd"
fi
AGENT_STAMP="$AGENT_DISK.sha256"

# ------------------------------------------------------------- inject agent (cached)
if ! $INJECT; then
  AGENT_DISK="$BASE_DISK" AGENT_OVMF="$BASE_OVMF"
elif [[ ! -f $AGENT_DISK || ! -f $AGENT_STAMP || $(cat "$AGENT_STAMP") != "$agent_sha" ]]; then
  log "Injecting the test agent into a layer over the installed disk"
  rm -f "$AGENT_DISK" "$AGENT_DISK.building"
  qemu-img create -f qcow2 -b "$BASE_DISK" -F qcow2 "$AGENT_DISK.building" >/dev/null
  cp "$BASE_OVMF" "$AGENT_OVMF"
  ACTIVE_OVMF="$AGENT_OVMF"
  start_vm "$AGENT_DISK.building" "$RUN_DIR/inject-serial.log" "${VNC_ARGS[@]}"
  wait_for_ssh 300 failure-inject-ssh
  tar -C "$PROJECT_ROOT/overlay" --owner=0 --group=0 -cf - "${agent_files[@]}" | ssh_guest 'cat > /tmp/spawn-test-agent.tar'
  ssh_sudo 'set -e
    tar -xf /tmp/spawn-test-agent.tar -C / --no-same-owner
    chown root:root /usr/local/lib/spawn-kiosk/test-agent /etc/systemd/system/spawn-test-agent.service
    chmod 0755 /usr/local/lib/spawn-kiosk/test-agent
    chmod 0644 /etc/systemd/system/spawn-test-agent.service
    systemctl daemon-reload
    systemctl enable spawn-test-agent.service
    rm -f /tmp/spawn-test-agent.tar
    sync'
  if [[ -n $EXTRA ]]; then
    log "Also injecting KIOSK_VM_EXTRA_OVERLAY=$EXTRA"
    (cd "$EXTRA" && find . -type f | sed 's|^\./||' | sort) >"$AGENT_DISK.extra-files.txt"
    tar -C "$EXTRA" --owner=0 --group=0 -cf - . | ssh_guest 'cat > /tmp/spawn-extra.tar'
    ssh_sudo 'tar -xf /tmp/spawn-extra.tar -C / --no-same-owner --no-overwrite-dir && rm -f /tmp/spawn-extra.tar && systemctl daemon-reload && sync'
  fi
  # Inventory what the harness depends on, so a missing package is reported plainly.
  ssh_guest 'for c in grim hyprctl qs chromium xdg-open python3 systemd-analyze runuser; do printf "%s=%s\n" "$c" "$(command -v "$c" || echo MISSING)"; done
             python3 -c "import evdev; print(\"python-evdev=ok\")" 2>/dev/null || echo python-evdev=MISSING' \
    >"$WORK/guest-tools.txt" || true
  stop_vm
  mv "$AGENT_DISK.building" "$AGENT_DISK"
  echo "$agent_sha" >"$AGENT_STAMP"
else
  log "Reusing cached agent layer $AGENT_DISK"
fi

if $SHELL_MODE; then
  trap 'cleanup; rm -f "$RUN_DIR/run.qcow2"' EXIT
  qemu-img create -f qcow2 -b "$AGENT_DISK" -F qcow2 "$RUN_DIR/run.qcow2" >/dev/null
  cp "$AGENT_OVMF" "$RUN_DIR/OVMF_VARS.4m.fd"
  ACTIVE_OVMF="$RUN_DIR/OVMF_VARS.4m.fd"
  start_vm "$RUN_DIR/run.qcow2" "$RUN_DIR/serial.log" "${VNC_ARGS[@]}"
  wait_for_ssh 300 failure-shell-ssh
  log "Debug VM up (no marker disk; the agent is inert). Ctrl-C powers it off and discards the overlay."
  echo "ssh -i $SSH_KEY -p $SSH_PORT -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $GUEST_USER@127.0.0.1   (test-only password: $GUEST_PASSWORD)"
  while vm_running; do sleep 2; done
  rm -f "$RUN_DIR/run.qcow2"
  exit 0
fi

# ---------------------------------------------------------------------- the suite
log "Booting a throwaway overlay with the SPAWNTEST marker disk"
qemu-img create -f qcow2 -b "$AGENT_DISK" -F qcow2 "$RUN_DIR/run.qcow2" >/dev/null
cp "$AGENT_OVMF" "$RUN_DIR/OVMF_VARS.4m.fd"
ACTIVE_OVMF="$RUN_DIR/OVMF_VARS.4m.fd"
truncate -s 256M "$RESULTS_IMG"
mkfs.vfat -n SPAWNTEST "$RESULTS_IMG" >/dev/null
printf 'spawn-point-vm-test v1\npoweroff=1\n' >"$RUN_DIR/spawn-test"
mcopy -i "$RESULTS_IMG" "$RUN_DIR/spawn-test" ::/spawn-test
start_vm "$RUN_DIR/run.qcow2" "$RUN_DIR/serial.log" \
  -drive "file=$RESULTS_IMG,format=raw,if=none,id=results" \
  -device virtio-blk-pci,drive=results "${VNC_ARGS[@]}"

# The agent prints "SPAWN-TEST-SHOT <name>" on the serial port before each guest
# screenshot; take a QMP screendump of the real scanout at the same moment. These
# host shots don't depend on grim being in the image.
mkdir -p "$RUN_DIR/host-shots"
seen=0 started=$SECONDS
while vm_running; do
  if ((SECONDS - started > SUITE_TIMEOUT)); then
    log "Suite timed out after ${SUITE_TIMEOUT}s"
    capture_console host-shots/timeout
    break
  fi
  if [[ -f $RUN_DIR/serial.log ]]; then
    mapfile -t marks < <(grep -ao 'SPAWN-TEST-SHOT [A-Za-z0-9_.-]*' "$RUN_DIR/serial.log" || true)
    while ((seen < ${#marks[@]})); do
      name=${marks[seen]#SPAWN-TEST-SHOT }
      screendump "$RUN_DIR/host-shots/.shot.ppm"
      [[ -s $RUN_DIR/host-shots/.shot.ppm ]] && magick "$RUN_DIR/host-shots/.shot.ppm" "$RUN_DIR/host-shots/$name.png" 2>/dev/null || true
      rm -f "$RUN_DIR/host-shots/.shot.ppm"
      ((seen += 1))
    done
  fi
  sleep 0.5
done
stop_vm

# ------------------------------------------------------------------- collect output
log "Collecting results"
rm -rf "$OUT"
mkdir -p "$OUT"
if mdir -i "$RESULTS_IMG" ::/results >/dev/null 2>&1; then
  mcopy -s -n -i "$RESULTS_IMG" "::/results/*" "$OUT/"
fi
[[ -d $RUN_DIR/host-shots ]] && cp -r "$RUN_DIR/host-shots" "$OUT/host-shots"
cp "$RUN_DIR/serial.log" "$OUT/serial.log" 2>/dev/null || true
cp "$WORK/guest-tools.txt" "$OUT/guest-tools.txt" 2>/dev/null || true
if [[ -n $EXTRA && -f $AGENT_DISK.extra-files.txt ]]; then cp "$AGENT_DISK.extra-files.txt" "$OUT/extra-overlay-files.txt"; fi
status=0
python3 - "$OUT" "$iso_sha" "$agent_sha" "$INJECT" "$EXTRA" <<'PY' || status=$?
import json, sys, pathlib
out, iso, agent, inject, extra = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
path = out / 'summary.json'
try:
    summary = json.loads(path.read_text())
except (OSError, ValueError):
    summary = {'agent': 'no result written', 'scenarios': []}
summary['host'] = {'iso_sha256': iso, 'agent_sha256': agent, 'agent_injected_from_host': inject == 'true',
                   'extra_overlay': extra or None,
                   'host_shots': sorted(p.name for p in (out / 'host-shots').glob('*.png'))}
path.write_text(json.dumps(summary, indent=2) + '\n')
results = summary.get('scenarios', [])
for s in results:
    print(f"{s.get('status','?'):5} {s.get('name')}: {s.get('detail','')}")
failed = [s for s in results if s.get('status') == 'fail']
if not results or failed or summary.get('agent') != 'finished':
    print(f"suite: {len(failed)} failed, agent={summary.get('agent')}")
    sys.exit(1)
print(f"suite: all {len(results)} scenarios passed or skipped")
PY
rm -f "$RUN_DIR/run.qcow2"
log "Results in $OUT (run dir $RUN_DIR)"
exit $status
