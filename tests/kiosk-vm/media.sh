# Screenshots and videos for socials, recorded from the test VM.
# Sourced by run.sh --media (after its helpers and VM checks). Writes raw frames
# to $RUN_DIR and finished media to output/media/ (see make-media.sh).
#
# Part 1 installs the ISO on a blank disk the way a person does (Return only).
# Part 2 boots the cached installed console (it has the test SSH key, used only
# to start a real update check) and tours it: Spawn, the pointer, an update
# notice, the console menu, settings, updates and the controller page.
# Same host-safety rules as the rest of run.sh: headless QEMU, user networking.

MEDIA_OUT="$PROJECT_ROOT/output/media"
# The installer is a text console: recorded at 960x540 so its letters are big,
# then scaled 2x with sharp pixels. The console itself is recorded at 1080p.
INSTALL_RES=(-global virtio-vga.xres=960 -global virtio-vga.yres=540)
RES=(-global virtio-vga.xres=1920 -global virtio-vga.yres=1080)
W=1920 H=1080

rec_start() {  # rec_start NAME: record the screen until rec_stop
  REC_DIR="$RUN_DIR/frames-$1"
  rm -rf "$REC_DIR"; mkdir -p "$REC_DIR"
  python3 "$HERE/media-recorder.py" "$RUN_DIR/rec.sock" "$REC_DIR" 15 &
  REC_PID=$!
}
rec_stop() { touch "$REC_DIR/.stop"; wait "$REC_PID" 2>/dev/null || true; }
mark() { printf '%s %s\n' "$(date +%s.%N)" "$1" >>"$REC_DIR/marks"; log "media: $1"; }
shot() {  # a full-resolution still for socials
  mkdir -p "$MEDIA_OUT/screenshots"
  qmp "\"screendump\", \"arguments\": {\"filename\": \"$MEDIA_OUT/screenshots/$1.png\", \"format\": \"png\"}" >/dev/null
}
key() { press "$1"; sleep "${2:-0.6}"; }
# The console menu, driven the way the controller broker drives it: the
# overlay's own IPC (toggle; input up/down/accept/back), as the kiosk user.
# qs finds the running instance by Wayland display, so pass the kiosk's.
pad() {  # pad toggle | pad up|down|accept|back [SECONDS]
  local verb=(input "$1")
  [[ $1 == toggle ]] && verb=(toggle)
  ssh_sudo "uid=\$(id -u spawn); setpriv --reuid=\$uid --regid=\$(id -g spawn) --init-groups env LANG=C.UTF-8 XDG_RUNTIME_DIR=/run/user/\$uid WAYLAND_DISPLAY=\$(cd /run/user/\$uid; ls -1 wayland-* | grep -v lock | head -1) qs -p /usr/local/share/spawn-kiosk/shell.qml ipc call console ${verb[*]}" >/dev/null
  sleep "${2:-0.6}"
}

# Pointer through the VM's USB tablet, over its own QMP socket so a glide is
# one smooth stream of events (media-input.py).
MX=$((W / 2)) MY=$((H / 2))
glide() {  # glide X Y [SECONDS]
  python3 "$HERE/media-input.py" "$RUN_DIR/input.sock" "$W" "$H" glide "$MX" "$MY" "$1" "$2" "${3:-0.7}"
  MX=$1 MY=$2
}
button() { python3 "$HERE/media-input.py" "$RUN_DIR/input.sock" "$W" "$H" button "$@"; }

media_install() {
  local easy="$RUN_DIR/media-install"
  mkdir -p "$easy"
  qemu-img create -f qcow2 "$easy/disk.qcow2" 40G >/dev/null
  cp "$OVMF_VARS_TEMPLATE" "$easy/OVMF_VARS.4m.fd"
  ACTIVE_OVMF="$easy/OVMF_VARS.4m.fd"
  rm -f "$RUN_DIR/rec.sock"
  start_vm "$easy/disk.qcow2" "$RUN_DIR/media-install-serial.log" "${INSTALL_RES[@]}" "${VNC_ARGS[@]}" \
    -qmp "unix:$RUN_DIR/rec.sock,server,nowait" \
    -drive "file=$ISO_PATH,media=cdrom,if=none,format=raw,id=cdrom0" \
    -device ide-cd,drive=cdrom0,bootindex=2
  rec_start install
  mark boot
  wait_for_screen "this PC" 300 || return 1
  mark welcome; sleep 2.5; shot install-1-welcome; key ret 1
  wait_for_screen "English" 60 || return 1
  mark language; sleep 1.5; shot install-2-language; key ret 1
  wait_for_screen "Confirm" 180 || return 1
  mark confirm; sleep 2.5; shot install-3-confirm; key ret 1
  mark installing
  local waited=0 shot_taken=false
  until ocr_screen | grep -qi "Reboot"; do
    vm_running || return 1
    if ! $shot_taken && ((waited >= 30)); then shot install-4-progress; shot_taken=true; fi
    ((waited >= INSTALL_TIMEOUT)) && return 1
    sleep 5; ((waited += 5))
  done
  mark finished; sleep 2; shot install-5-finished; key ret 1.5
  mark end
  rec_stop
  stop_vm
  rm -f "$easy/disk.qcow2"
}

update_ready() {  # the menu shows "install updates" (same rule as the overlay)
  ssh_sudo 'python3 -c "import json,sys; u=json.load(open(\"/run/spawn-point/update.json\")); s,p,y=u.get(\"spawn\") or {},u.get(\"point\") or {},u.get(\"system\") or {}; sys.exit(0 if u.get(\"state\")==\"idle\" and ((s.get(\"available\") and s[\"available\"]!=s.get(\"current\")) or (p.get(\"available\") and p[\"available\"]!=p.get(\"current\")) or int(y.get(\"pending\") or 0)>0) else 1)"' 2>/dev/null
}

media_usage() {
  qemu-img create -f qcow2 -b "$BASE_DISK" -F qcow2 "$RUN_DIR/media-usage.qcow2" >/dev/null
  cp "$BASE_OVMF" "$RUN_DIR/media-usage-OVMF.fd"
  ACTIVE_OVMF="$RUN_DIR/media-usage-OVMF.fd"
  rm -f "$RUN_DIR/rec.sock" "$RUN_DIR/input.sock"
  start_vm "$RUN_DIR/media-usage.qcow2" "$RUN_DIR/media-usage-serial.log" "${RES[@]}" "${VNC_ARGS[@]}" \
    -qmp "unix:$RUN_DIR/rec.sock,server,nowait" -qmp "unix:$RUN_DIR/input.sock,server,nowait"
  rec_start usage
  mark poweron
  wait_for_screen "online" 240 || return 1   # Spawn's home page ("1,234 online")
  mark spawn; sleep 5; shot install-6-first-boot
  mark idle
  touch "$REC_DIR/.pause"
  wait_for_ssh 300 failure-media-ssh || return 1
  # The footage shows this tree's console overlay: what the next release ships.
  ssh_guest "cat > /tmp/shell.qml" <"$PROJECT_ROOT/overlay/usr/local/share/spawn-kiosk/shell.qml"
  ssh_sudo 'install -m 0644 /tmp/shell.qml /usr/local/share/spawn-kiosk/shell.qml && uid=$(id -u spawn) &&
    setpriv --reuid=$uid --regid=$(id -g spawn) --init-groups env XDG_RUNTIME_DIR=/run/user/$uid \
      DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus systemctl --user restart spawn-console.service'
  sleep 12
  rm -f "$REC_DIR/.pause"
  mark home; sleep 3; shot usage-1-spawn-home
  mark pointer
  glide 640 300 0.8; sleep 0.4; glide 1100 820 0.9; sleep 0.6; glide 1500 860 0.6; sleep 0.8
  button wheel-down 3; sleep 1.2; button wheel-up 3; sleep 0.8
  glide 330 840 1.0; sleep 1; shot usage-2-pointer
  # A real check (Spawn's feed and the signed Spawn Point channel), filmed in
  # full; the edit keeps only its last seconds before the notice.
  mark checkwait
  ssh_sudo 'systemctl start --no-block spawn-update-check.service' || true
  local waited=0
  sleep 2
  # A oneshot reports "activating" while it runs; done is inactive (or failed).
  local state=""
  until state=$(ssh_sudo 'systemctl show -p ActiveState --value spawn-update-check.service' 2>/dev/null)
        [[ $state == inactive || $state == failed ]]; do
    sleep 1; ((waited += 1)); ((waited > 600)) && return 1
  done
  update_ready || { echo "media: the check found nothing to install" >&2; return 1; }
  # The notice shows for ~3 s as soon as the updater writes its result, a little
  # before the unit exits: find it in the footage, start the beat just before it
  # and keep that frame as the still.
  local found at frame
  found=$(python3 "$HERE/find-notice.py" "$REC_DIR" "updates ready" "$(( $(date +%s) - 60 ))")
  [[ -n $found ]] || { capture_console failure-media-no-notice; echo "media: no update notice in the footage" >&2; return 1; }
  read -r at frame <<<"$found"
  printf '%s notice\n' "$(python3 -c "print($at - 1.0)")" >>"$REC_DIR/marks"
  cp "$REC_DIR/$frame" "$MEDIA_OUT/screenshots/usage-3-update-notice.png"
  log "media: notice found in $frame"
  mark aftercheck
  sleep 1.5
  mark menu
  pad toggle 0.5
  wait_for_screen "console menu" 15 || return 1
  sleep 1; shot usage-4-console-menu; sleep 1.5
  mark settings
  pad down; pad down; pad accept 0.5
  wait_for_screen "bluetooth" 10 || return 1
  sleep 1; shot usage-5-settings; sleep 1
  local i
  for i in 1 2 3; do pad down; done
  pad accept 0.5
  wait_for_screen "controller" 10 || true
  sleep 1.2; shot usage-6-controller; sleep 1.2
  pad back 1.5
  for i in 1 2 3; do pad down; done
  pad accept 0.5
  wait_for_screen "check for updates" 10 || return 1
  sleep 1.2; shot usage-7-updates; sleep 2
  pad back 1.2; pad back 1.2
  mark back
  pad up; pad up; pad accept 1.5
  mark end
  sleep 2
  rec_stop
  stop_vm
  rm -f "$RUN_DIR/media-usage.qcow2"
}

media_main() {
  rm -rf "$MEDIA_OUT"; mkdir -p "$MEDIA_OUT/screenshots"
  media_install || { capture_console failure-media-install; echo "media: install recording failed" >&2; exit 1; }
  media_usage || { capture_console failure-media-usage; echo "media: usage recording failed" >&2; exit 1; }
  python3 "$HERE/make-media.py" "$RUN_DIR" "$MEDIA_OUT"
  log "media: written to $MEDIA_OUT"
  finish
  exit 0
}
