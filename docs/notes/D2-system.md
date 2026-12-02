# D2: sleep and wake (3.3), display settings (3.4), diagnostics (4.3)

## Sleep timers (3.3)

Spawn Point blanks the screen after a period of inactivity, then suspends after a
longer one. Both timers live in `~/.config/spawn-point/power.json` for the kiosk
account. The defaults are 10 minutes to blank and 60 minutes to suspend, and 0
means never.

- `/usr/local/lib/spawn-kiosk/spawn-power get` prints `{"blank_min": N, "sleep_min": N}`.
- `spawn-power set <blank_min> <sleep_min>` takes whole minutes from 0 to 1440,
  writes the file atomically and runs `systemctl --user try-restart spawn-idle.service`.
  Bad input exits 2 and changes nothing.
- `spawn-idle.service` (a user unit) runs a small headless Quickshell instance,
  `/usr/local/lib/spawn-kiosk/spawn-power-idle.qml`. It watches the session
  with two `IdleMonitor`s, one per timer, with `respectInhibitors: true`, so a
  Wayland idle inhibitor (video playback, for example) holds both timers off.
  When the blank timer fires it runs `spawn-power action blank`, which calls
  `hyprctl dispatch 'hl.dsp.dpms({ action = "disable" })'`. On activity it runs
  `action wake`. When the sleep timer fires it runs `action suspend`, which
  calls `systemctl suspend`.
- `hyprland.lua` sets `misc.key_press_enables_dpms` and `mouse_move_enables_dpms`,
  so any key press or pointer motion, including the controller's virtual
  mouse and keyboard, turns the screen back on immediately.
- Waking from suspend by power button produces no input, so the screen would
  otherwise stay dark. The idle QML handles this case. It compares the wall
  clock against Qt's monotonic timer every 5 s. A jump of more than 30 s means
  the machine resumed. The QML then wakes the screen and re-arms both timers.
- IPC: `qs -p /usr/local/lib/spawn-kiosk/spawn-power-idle.qml ipc call spawn-idle state|poke`.

**Why not hypridle:** hypridle is not in the image or the offline mirror
(`omarchy-base.packages` has no entry for it), and Omarchy Quattro removed it
in favour of Quickshell's `IdleMonitor` (`sources/omarchy/shell/plugins/services/idle`,
`omarchy-upgrade-to-quattro`). Quickshell is already in the image, so this
design needs no new package.

**Controller input in game mode is a known gap (C's broker needs a change).**
In game mode the broker leaves the controller ungrabbed, so Hyprland sees no
input. A game played only with a controller will blank after `blank_min`
unless Spawn holds an idle inhibitor. The idle QML already connects to the
broker socket and treats a line `activity` as user activity: it wakes the
screen and restarts both timers. The broker should send `activity`, at most
about every 20 s, whenever a pad produces input in game mode. Another
option is `qs -p /usr/local/lib/spawn-kiosk/spawn-power-idle.qml ipc call spawn-idle poke`.
This is a new broker-to-client line that the contract does not list yet.

**Polkit:** suspend needs `org.freedesktop.login1.suspend`. It also needs
`suspend-multiple-sessions` while the admin is logged in. The polkit
section below explains why this currently fails.

### Wake sources (documented, not verified on hardware)

- **Power button:** on ACPI PCs, the power button wakes the machine from
  both S3 (`deep`) and `s2idle`. While the machine is awake, logind's default
  `HandlePowerKey=poweroff` applies. Setting it to `suspend` would make the
  button behave like a console rest mode. That is a product decision, so I
  did not ship it.
- **USB keyboard and mouse:** these usually wake the machine. The kernel
  enables `power/wakeup` on USB HID keyboards, and the xHCI controller has to
  be `*enabled` in `/proc/acpi/wakeup`.
- **USB controllers:** `power/wakeup` usually defaults to `disabled`. Turning
  it on needs a udev rule on the pad's USB device. Whether a button press
  sends a remote wakeup depends on the device. I shipped no rule because I
  have no hardware to check one against.
- **Bluetooth controllers:** waking needs three things. The adapter's USB
  `power/wakeup` must be enabled. BlueZ `WakeAllowed=true` must be set on the
  paired device; E's overlay is responsible for that, and the current
  shell.qml does not set it yet. The controller must also reconnect on a
  button press. Results vary by adapter, by controller and by `s2idle` versus
  `deep`.
- The diagnostics bundle includes `wake.txt` (`/proc/acpi/wakeup`, `power/wakeup`
  for every USB device, and `/sys/power/mem_sleep`) to support the hardware
  check that PLAN 3.3 calls for.

## Display settings (3.4)

- `/usr/local/lib/spawn-kiosk/spawn-display list` prints
  `{"monitors":[{name, description, mode, modes[], scale, vrr, disabled, focused}],
  "scales":[1,1.25,1.5,2], "configured":{output:{mode,scale,vrr}}, "revertable":bool}`,
  built from `hyprctl monitors all -j`. Modes look like `2560x1440@143.97`
  (Hyprland's `availableModes` without the `Hz`). Outputs whose names are not
  plain connector names are left out.
- `spawn-display apply <output> <WxH@Hz> <scale> <vrr 0|1>` validates strictly:
  - the output must be listed, and its name must match `[A-Za-z0-9][A-Za-z0-9._-]{0,31}`;
  - the mode must be one of that output's reported modes;
  - the scale must be one of 1, 1.25, 1.5 or 2;
  - VRR must be 0 or 1.

  It then writes `~/.config/spawn-point/monitor.lua`, keeps the old file as
  `monitor.lua.prev`, and applies the same generated line live with
  `hyprctl eval`. Exit codes: 2 means rejected, with nothing written. 1 means
  the file was written but the live apply failed, and the overlay should then
  call `revert`.
- `spawn-display revert` swaps `.prev` back in and applies it live. An output
  that is no longer listed goes back to `preferred`. A second revert redoes
  the change.
- The overlay (E) owns the 15 s confirmation. When it is not confirmed, the
  overlay calls `revert`. This works even if the screen shows nothing,
  because the overlay's timer does not depend on the display.
- **No user Lua runs.** `hyprland.lua` does not `dofile` the file. It reads
  `/home/spawn/.config/spawn-point/monitor.lua` from that fixed path, and only
  if the file exists. It matches each line against the exact generated form,
  checks the values again (output name, mode shape, scale allowlist,
  VRR 0/1), and calls `hl.monitor` itself. All of this runs inside `pcall`.
  Any other line is ignored, and the catch-all `preferred` line always comes
  first, so a damaged file falls back to the preferred mode.

## Diagnostics (4.3)

- `systemctl start spawn-diagnostics.service` (root oneshot, sandboxed:
  `ProtectSystem=strict`, `ProtectHome=read-only`) runs `/usr/local/lib/spawn-kiosk/diagnostics`.
- It writes `/var/lib/spawn-point/diagnostics/<UTC>.tar.zst` as root:spawn 0640
  and keeps the newest five.
- Contents:
  - warnings and above from the journal, for the current and previous boot (20000 lines max each);
  - `/var/log/spawn-kiosk-setup.log`;
  - `lspci -nnk`, `lsusb` and `lsusb -t`;
  - GPU: `lspci` display classes, `nvidia-smi`, `/proc/driver/nvidia/version`;
  - versions: Spawn (`X-AppImage-Version`), `Hyprland --version`, `uname`, and the key packages;
  - NetworkManager: `nmcli` general, device and connection status, names and states only, plus `ip -brief address`;
  - failed units, sessions and `lsblk`;
  - wake sources;
  - `~/.config/spawn-point/*.json` and `monitor.lua`, which hold the broker, power and display settings.
- **Secrets:**
  - It never reads NetworkManager connection files and never runs `nmcli -s`.
  - It never reads the browser or Spawn profiles.
  - It reads only the kiosk settings directory. Because the kiosk account
    controls that directory, the script walks it with `O_NOFOLLOW` and reads
    only regular, singly linked files that the kiosk account owns, so a
    planted symlink or hard link reads nothing.
  - Every collected file then goes through redaction. Redacted values:
    `psk=`, password, passphrase, secret, token, cookie and API-key values;
    `Authorization`/`Bearer`; nmcli `wifi-sec.*`/`802-1x.*` arguments;
    `--password`-style flags; OAuth `code=` and signature parameters; JWTs;
    Google `ya29.`/`1//` tokens; private-key blocks; 64-hex raw PSKs;
    e-mail addresses; MAC addresses (`REDACT_MACS`, on by default).
  - If a file still looks secret after redaction, the script withholds it
    whole. `MANIFEST.txt` lists what was withheld.
- **USB:**
  - If a removable USB filesystem is already mounted read-write under
    `/run/media`, `/media` or `/mnt`, the bundle is copied to
    `spawn-point-diagnostics/` on it.
  - Otherwise, the script looks for exactly one unmounted vfat or exfat
    partition on a removable USB disk, where no other part of the disk is in
    use. Requiring an unused disk excludes a system installed on USB. If it
    finds one, it mounts it `nosuid,nodev,noexec,noatime` inside the unit's
    private mount namespace at `/run/spawn-point/usb`, writes one file, syncs,
    and unmounts.
  - Nothing else is ever mounted, formatted or repaired.
  - I chose this because the kiosk session has no automounter, so a stick
    would otherwise never be mounted.
- Status: `/run/spawn-point/diagnostics.json` holds
  `{"state":"running|done|error","path":..., "usb": "<where>"|null, "summary": "...", "error": ..., "time": ...}`.
  `summary` is a short, secret-free line for the overlay's QR code when no
  stick is present.

## Polkit ordering finding (needs the integrator)

`00-spawn-kiosk.rules` returns `polkit.Result.NO` for every action it does
not list. polkitd runs every `rules.d` file in filename order and stops at
the first rule that returns a value. As shipped, `11-spawn-diagnostics.rules`,
and D1's `10-spawn-lifecycle.rules` too, is **never reached** for suspend or
`manage-units`. `tests/system_test.py` evaluates the chain under node with
polkitd's ordering and prints a `NOTE:` line while the problem remains.

Suggested fix, which I checked in the test:

1. In `00-spawn-kiosk.rules`, immediately before the existing
   `if (power.indexOf(action.id) < 0 && network.indexOf(action.id) < 0) return polkit.Result.NO;`, add:
   ```js
   // Decided by the 10-/11-spawn-*.rules files; 99-spawn-kiosk-deny.rules denies the rest.
   var delegated = ["org.freedesktop.login1.suspend", "org.freedesktop.login1.suspend-multiple-sessions",
                    "org.freedesktop.systemd1.manage-units"];
   if (delegated.indexOf(action.id) >= 0) return;
   ```
2. Add `99-spawn-kiosk-deny.rules`, owned by the integrator:
   ```js
   polkit.addRule(function(action, subject) {
       if (subject.user === "spawn") return polkit.Result.NO;
   });
   ```
3. D1's `10-spawn-lifecycle.rules` must return nothing (not NO) for units
   it doesn't own. Otherwise it blocks `spawn-diagnostics.service` in 11.
   `11-spawn-diagnostics.rules` already does this for other agents' units.

With that change in place, the test's checks show:
- the kiosk can suspend and start `spawn-diagnostics.service`;
- any other verb on that unit is denied, and so is any other unit;
- `suspend-ignore-inhibit` and hibernate stay denied;
- everything depends on the active local `spawn` session;
- reboot and Wi-Fi keep working.

Another option is to fold both grants into 00 directly, which also works,
but 00's list check has to understand `unit`/`verb` for `manage-units`.

## Setup

`target.d/40-system.sh` does the following:
- sets file modes;
- runs `systemctl --global enable spawn-idle.service`
  (`WantedBy=spawn-console.service`, so `spawn-kiosk-start`'s restart of the
  overlay pulls it in after the Wayland environment has been imported);
- creates `/var/lib/spawn-point/diagnostics` (root:spawn 0750).

`/usr/lib/tmpfiles.d/spawn-diagnostics.conf` creates `/run/spawn-point` and
`/var/lib/spawn-point/diagnostics` at boot. If D1 ships the same `d` lines,
systemd-tmpfiles logs a duplicate-line notice, which is harmless. You could
add `spawn-idle.service` to `spawn-kiosk-start`'s restart list instead of
`WantedBy`, which is more explicit, but that file isn't mine.

## Packages

None. Quickshell, Python 3.14 (tarfile `w:zst`), pciutils, usbutils,
util-linux and NetworkManager are already in the image.
