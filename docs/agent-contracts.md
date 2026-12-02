# Agent contracts for the PLAN.md build-out

Several agents build PLAN.md items in parallel, each in its own copy of this project. The integrator (the main session) merges every copy back into `/home/howie/spawn-kiosk-iso`. This file is the shared contract: file ownership, interfaces between components, and safety rules. Read PLAN.md for what each item must do. Read README.md and the existing code before changing anything.

## Safety rules (mandatory, no exceptions)

1. **Never act on the host.** No tests or commands that change the host's input, display, network, Wi-Fi, Bluetooth, audio, power, packages, services or configuration. Nothing runs that could reboot, suspend, or lock the host. The host is the user's daily desktop, and an earlier test that reached a real `systemctl reboot` rebooted it twice.
   - Stub every destructive action through one named seam, and make tests **fail closed**: assert the stub swap happened before launching anything.
   - Do not create uinput devices on the host. Do not start `qs` or Hyprland on the host except through the existing fail-closed `tests/menu_smoke.py` pattern, which uses the offscreen QPA with stubs.
   - Do not run `nmcli`, `bluetoothctl`, `wpctl`, `systemctl` (other than `--user` read-only queries) or `hyprctl` dispatchers against the host.
2. **No sudo, no Docker, no ISO builds, no flashing.** `./build-spawn-iso.sh --build` is integrator-only, because builds share `upstream/` and the Docker daemon. `--validate` is allowed in your own copy.
3. **No git commits** (the project isn't a git repo; don't run `git init`). Don't touch `/home/howie/spawn-kiosk-iso` itself. Work only in your copy.
4. **VMs:** QEMU/KVM is allowed (agent A only) with `-display none` or VNC on localhost, no GL or virgl (the host NVIDIA driver recently wedged), user-mode networking only, and disks inside your copy. Never pass through host USB or input devices.
5. Don't download or run code from unknown sources. Arch/Omarchy packages already in the build's offline mirror are fine to reference.

## Shared hooks (use these instead of editing shared files)

- **Target setup steps:** add `overlay/usr/local/share/spawn-kiosk/target.d/NN-<feature>.sh`. `scripts/configure-target.sh` sources them in order, inside the target chroot, as root, with `set -euo pipefail`. Each must be idempotent. Don't edit `configure-target.sh`.
- **Offline checks:** add `tests/<feature>_test.py`. `./build-spawn-iso.sh --validate` runs every `tests/*_test.py`. Each must be host-safe (rule 1), self-contained, and print one `PASS: …` line. Don't edit `tests/check_profile.py`.
- **Docs:** write user-facing README text for your items to `docs/notes/<agent-letter>-<topic>.md`. The integrator merges these into README.md. Don't edit README.md or PLAN.md.
- **Packages:** if a feature needs a package that isn't in the image, don't edit `scripts/prepare.py` (agent F owns it). Put the package names, with a reason, in your final report and in your notes file. The integrator adds them to the `extra` list.
- New overlay files under `overlay/` reach the target automatically (payload copy plus checksum manifest). Executables need mode 0755 in the overlay.

## File ownership

Only the owner edits a file. Anyone may add new files in their own namespace.

| Agent | Items | Owns |
|---|---|---|
| A | 1.1 VM harness (+ 5.1 measurement support) | `tests/kiosk-vm/**`, `vm-desktop-test/**`, `run-test-vm.sh`, new `overlay/usr/local/lib/spawn-kiosk/test-agent*`, new `overlay/etc/systemd/system/spawn-test-agent*` |
| B | 1.3 backend, 1.4, 4.1 | `overlay/usr/local/bin/spawn-open-link`, `spawn-browser`, `spawn-launch`, `overlay/usr/local/share/spawn-kiosk/applications/**`, `overlay/etc/chromium/**`, new `overlay/usr/local/share/spawn-kiosk/browser/**`, `tests/links_test.py`, `tests/browser_test.py` |
| C | 2.2, 2.3 backend, 2.4 backend | `overlay/usr/local/lib/spawn-kiosk/gamepad.py`, `tests/gamepad_smoke.py`, new `overlay/usr/local/share/spawn-kiosk/profiles/**` |
| D1 | 3.1, 3.2 | new `overlay/usr/local/lib/spawn-kiosk/{factory-reset,spawn-update}*`, new `overlay/etc/systemd/system/spawn-{factory-reset,update}*`, new `overlay/etc/polkit-1/rules.d/10-spawn-lifecycle.rules`, `tests/lifecycle_test.py`, `target.d/30-lifecycle.sh` |
| D2 | 3.3, 3.4, 4.3 | new `overlay/usr/local/lib/spawn-kiosk/{spawn-power,spawn-display,diagnostics}*`, new `overlay/etc/systemd/{system,user}/spawn-{idle,diagnostics}*`, new `overlay/etc/polkit-1/rules.d/11-spawn-diagnostics.rules`, `overlay/usr/local/share/spawn-kiosk/hyprland.lua`, `tests/system_test.py`, `target.d/40-system.sh` |
| E | All overlay UI for 1.3, 2.3, 2.4, 3.1, 3.2, 3.3, 3.4, 4.3 | `overlay/usr/local/share/spawn-kiosk/shell.qml`, `tests/menu_smoke.py` |
| F | 1.2, 5.1 boot settings, 5.2 | `scripts/prepare.py`, `iso-overlay/**`, `scripts/spawn_payload.py`, `tests/image_test.py`, `tests/check_profile.py` (only to fix assertions your changes break) |
| G | 2.1 | new `overlay/usr/local/lib/spawn-kiosk/ime/**`, `tests/ime_test.py`. Report the Electron flags needed; B adds them to `spawn-browser` and `spawn-launch` at merge. |

The polkit file `00-spawn-kiosk.rules` stays as is: it already denies everything not listed. New rule files must grant the kiosk user exactly the actions they need, under the same active-local-session check, and nothing broader.

## Interfaces

### Overlay IPC (`qs -p /usr/local/share/spawn-kiosk/shell.qml ipc call console …`), implemented by E
Existing: `toggle`, `input <up|down|left|right|accept|back>`, `open`, `close`, `isOpen`, `page`.
New:
- `openPage <name>`: returns bool. Opens the menu at `main > settings > <name>`, where name is `wifi`, `bluetooth`, `audio`, `controller`, `display`, `power`, `system`, `account` or `about`. Used by B for offline first boot (1.3).
- `notify <text>`: shows the toast for about 3 s.

### Gamepad broker socket (`$XDG_RUNTIME_DIR/spawn-point/controller.sock`, one line per message), C and E
Existing lines are unchanged (see the docstring in gamepad.py).

New, broker to overlay:
- `quick <toggle|close|up|down|left|right|accept|back>`: Guide held for at least 0.5 s toggles the quick panel. While the overlay reports it open, navigation is routed there. A Guide tap still opens the menu.
- `battery <name>\t<percent or -1>\t<charging 0|1>`: one line per controller on change, plus every 60 s.
- `lowbattery <name>\t<percent>`: once per controller at 15% or below.
- `profile <name|none>\t<auto|pinned>`: the active game key-map profile.
- `profiles <json array of {id,name,match}>`: a reply to `profiles?`.
- `gamemode <auto|manual>\t<0|1>`: auto-switch state (2.2), meaning whether the current mode was chosen automatically, and the mode.

New, overlay to broker:
- `quick 1|0`: quick panel visibility.
- `profile <id|auto|none>`: pin a profile, or return to automatic.
- `profiles?`
- `rumble 1|0`: menu rumble setting, persisted by the broker in `controller.json`.
- `automode 1|0`: automatic mouse/game switching, persisted.

### Root helpers via systemd units plus polkit (D1/D2 build, E calls)
The kiosk user starts **only** these units. Polkit allows `org.freedesktop.systemd1.manage-units` with `verb == "start"` for exactly these unit names, for the active local `spawn` session. Status goes to a JSON file the overlay reads.

| Unit | Effect | Status file |
|---|---|---|
| `spawn-factory-reset@keep-wifi.service`, `spawn-factory-reset@full.service` | roll back to the factory snapshot and reboot | `/run/spawn-point/factory-reset.json` |
| `spawn-update-check.service` | check for a newer pinned Spawn release and system updates | `/run/spawn-point/update.json` `{state, spawn:{current,available}, system:{pending}}` |
| `spawn-update-apply.service` | apply what the check found | same file |
| `spawn-diagnostics.service` | write a secret-free bundle | `/run/spawn-point/diagnostics.json` `{state, path, usb}` |

Kiosk-user helpers, with no root needed (D2 builds, E calls):
- `/usr/local/lib/spawn-kiosk/spawn-display list`: prints JSON with monitors, modes, current mode, scale and VRR.
- `spawn-display apply <output> <WxH@Hz> <scale> <vrr 0|1>` and `spawn-display revert`. They write the validated `~/.config/spawn-point/monitor.lua` that `hyprland.lua` loads from a fixed path, then apply it live through hyprctl in the kiosk session.
- `/usr/local/lib/spawn-kiosk/spawn-power get` and `spawn-power set <blank_minutes> <sleep_minutes>`. A value of 0 means never.

E must keep every new power action behind a single named seam, as with `powerCommand`, so `menu_smoke.py` can stub it fail-closed.

## Final report (every agent)
End with:
- every file you created or changed;
- the tests you added and their output;
- what's verified, as opposed to unverified or needing hardware;
- packages needed;
- any contract deviations, with reasons.

Don't claim anything you didn't run.
