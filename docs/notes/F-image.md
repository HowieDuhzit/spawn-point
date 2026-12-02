# Agent F: image branding, boot settings, controller-friendly installer

Covers PLAN.md 1.2, the boot-settings half of 5.1, and 5.2.

## Boot menu and system name (1.2)

An installed console's Limine menu entry is named **Spawn Point**, the menu header reads
"Spawn Point (powered by Omarchy)", and `/etc/os-release` says:

```
NAME="Spawn Point"
PRETTY_NAME="Spawn Point (powered by Omarchy)"
ID=omarchy
ID_LIKE=arch
```

`ID`, `ID_LIKE`, `VERSION_ID`, `BUILD_ID` and the URLs stay as Omarchy ships them, so Arch and
Omarchy tooling keeps working.

How it works:

- `/etc/limine-entry-tool.d/zz-spawn-point.conf` sets `TARGET_OS_NAME="Spawn Point"`. It sorts
  after Omarchy's `omarchy-defaults.conf` (and after the `zz-omarchy-*` drop-in a migration can
  add), so its assignment wins.
- `/usr/local/lib/spawn-kiosk/spawn-branding` rewrites `NAME`/`PRETTY_NAME` in `/etc/os-release`.
  It also sets `timeout:` and `interface_branding:` in Omarchy's limine.conf template
  (`/usr/share/omarchy/default/limine/limine.conf`, which `omarchy-refresh-limine` copies) and in
  the ESP's `limine.conf`, and renames a leftover `/+Omarchy` entry. It is idempotent. A
  symlinked `/etc/os-release` is replaced by a file, never written through.
- During install, `brand_spawn_boot` copies the drop-in and the script into the target and runs
  the script before `finalize_limine_boot`, so `limine-update` builds the entries under the new
  name. `target.d/20-branding.sh` runs it again after `limine-update` in case that rewrote any
  global option.
- On upgrades, `omarchy-settings` (or `-dev`) rewrites `/etc/os-release` from its etc-overrides
  and reinstalls the limine template. `/etc/pacman.d/hooks/10-spawn-point-branding.hook`
  (PostTransaction, on `omarchy-settings`, `omarchy-settings-dev`, `limine` and
  `limine-mkinitcpio-hook`) runs `spawn-branding` again afterwards. This is the same pattern
  as the Plymouth hook.
- The installer's checks now look for the Spawn Point entry: `finalize_limine_boot` and
  `validate_boot` match `^/+?Spawn Point( (powered by Omarchy))?$`. Upstream checked for the
  plain substring "Omarchy", which "powered by Omarchy" in the header would now pass for
  nothing. `_validate_linux_boot_entry` looks for kernel entries under the `Spawn Point`
  entry. Before, it only searched under `Omarchy`, and every install would have failed there.
  The regex also accepts the PRETTY_NAME form in case limine-entry-tool falls back to
  os-release. The docs don't say which name it uses for a fresh entry when TARGET_OS_NAME is
  set.

Remaining "Omarchy" text in the boot menu: the kernel sub-entry is the kernel package's name,
`linux-omarchy`. Renaming it would mean a custom kernel entry, so it was left alone.

## Boot settings (5.1)

- **Limine timeout: `0.3` s, not `0`.** Limine 12.9.6 (the pinned package) has no
  "hold a key at timeout 0" option. Its CONFIG.md says `timeout: 0` boots "instantly, without
  showing the menu", and `quiet: yes` reveals the menu on a key press only "if `timeout` is
  neither `0` nor `no`". A 0.3 s window with `quiet: yes` boots straight through with nothing
  on screen. A key held from power-on, or pressed in that window, opens the menu. That keeps
  the snapshot entries reachable when a boot is broken, and timeout 0 would lose them. The
  value is the single `TIMEOUT=` line in `spawn-branding`.
- Even at timeout 0, Limine honours the Boot Loader Interface one-shot variable on UEFI:
  `systemctl reboot --boot-loader-menu=10` shows the menu on the next boot.
- **Splash:** already quiet, so nothing changed. Omarchy's drop-in passes `quiet splash
  loglevel=0 systemd.show_status=false rd.udev.log_level=0 vt.global_cursor_default=0`, and
  Limine runs `quiet: yes`.
- **Units: none removed.** I couldn't prove any of them unneeded without agent A's
  `systemd-analyze` numbers. These candidates are worth measuring:
  - `cups.service`: printing on a console. It could be socket-activated or disabled.
  - `avahi-daemon.service`: mDNS. Only cups/printing discovery wants it.
  - `docker.socket`: socket-activated, so it is cheap at boot, but a console has no use for it.
  - `power-profiles-daemon.service`, `systemd-oomd.service`, `ufw`: keep unless the numbers
    show a cost.
  - Keep `NetworkManager`, `systemd-resolved`, `bluetooth` (wireless controllers) and
    `limine-snapper-sync`/`snapper-cleanup.timer` (factory snapshots and rollback).

## Controller-friendly installer (5.2)

The live installer can be driven with a gamepad. `/usr/share/spawn-point/pad-bridge.py` turns
controller buttons into keystrokes on a virtual uinput keyboard. The console delivers these to
the installer's TTY, where gum reads them.

| Controller | Key |
|---|---|
| D-pad, hat or left stick (held repeats) | arrows |
| A, Start | Enter |
| B | Esc |
| X | Space (toggles items in multi-selects) |
| Y | Backspace |
| Select | letter picker on/off |

**Letter picker** for the username, password, hostname and Wi-Fi password fields: press
Select and a bar appears on the bottom line of the screen with a character wheel.

- Up/Down turn the wheel.
- Left/Right switch between `abc`, `ABC`, `123` and symbols.
- A types the highlighted character, X types a space, Y deletes.
- Start sends Enter and closes the picker. B or Select closes it without a key.

Characters are typed as US-layout keys, so on another console keymap (for example
AZERTY/QWERTZ) some letters come out different. With a controller only, keep English (US).

Wiring and safety:

- The configurator starts the bridge in the background before its first screen, but only as
  root on a real VT (`/dev/ttyN`). A dry run in a terminal emulator never starts it. The bridge
  keeps running through the install dashboard, so A also answers the final reboot prompt. A
  lock (`/run/spawn-pad-bridge.lock`) keeps a rerun of `.automated_script.sh` to one copy.
  Its log is `/var/log/spawn-pad-bridge.log`.
- It is harmless without a controller. It creates the virtual keyboard only once a gamepad
  appears (rescanning every 2 s), and it never grabs devices. It exits quietly if
  python-evdev is missing, `/dev/uinput` can't be opened, or `/run/archiso` (the live-medium
  marker) is absent, so it refuses to run on an installed or host system.
- The bottom-line bar is drawn with save/restore cursor and line wrap off, so it never
  scrolls gum's view. The one-time "Controller:" hint is drawn only on consoles 30 or more
  rows tall, where it can't overlap gum's view. The picker bar is always drawn.
- Button names follow the kernel's positional codes (X = `BTN_WEST`, Y = `BTN_NORTH`), the
  same as `gamepad.py`. With the xpad driver, X and Y may arrive swapped (xpad reports X as
  `BTN_X` = `BTN_NORTH`), which swaps only Space and Backspace.
- Pads that report only joystick buttons (`BTN_TRIGGER` and up), with no `BTN_GAMEPAD`,
  aren't picked up.
- B is Esc, as specified. In gum's lists, Esc is "back". On some upstream screens (the disk
  picker), Esc aborts the wizard to the "run ./.automated_script.sh to retry" prompt, the same
  as on a keyboard.

## Packages for the integrator

- **Live ISO: `python-evdev`.** It isn't in the live list. The x86_64 `arch_packages` in
  `upstream/builder/build-iso.sh` (line 342) and releng don't carry it, and it is only in the
  target `extra` list. It is already in the offline mirror. Python itself is on the live medium
  because the install orchestrator runs on it. One way to add it, inside `prepare.py`:
  `patch(build, '  arch_packages=("$OMARCHY_KERNEL" linux-t2 git gum jq ', '  arch_packages=("$OMARCHY_KERNEL" linux-t2 git gum jq python-evdev ')`.
  Without it, the bridge logs one line and exits, and the installer works with a keyboard as
  before.
- Target: nothing new.

## Verification status

- Verified offline (`tests/image_test.py`, `./build-spawn-iso.sh --validate`): patched
  validations; entry-name precedence over the pinned Omarchy drop-ins; branding run against a
  scratch root built from the pinned os-release and limine.conf (idempotent, symlink case);
  timeout and quiet values; hook and payload manifest; configurator wiring and syntax. The
  bridge's key map, hat, stick hysteresis, repeat timing, picker, uinput write order and status
  escape sequences were tested on a private pty. Its no-controller, no-evdev, no-live-marker
  and lock exits were tested with a fake evdev.
- Unverified, needs the VM (agent A) or hardware: limine-entry-tool's actual entry name;
  whether `limine-update` keeps the `timeout:` line; Limine detecting a held key in the 0.3 s
  window on real firmware; gum receiving uinput keys on tty1; the picker bar rendering on the
  live console; a full controller-only install (5.2 "done when").
