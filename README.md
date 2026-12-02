# Spawn Point (powered by Omarchy)

An isolated customization of the official [omacom/omarchy-iso](https://github.com/omacom/omarchy-iso) installer. It builds Omarchy packages from pinned source checkouts and installs the official native Spawn Linux application with a dedicated Hyprland kiosk session.

**The ISO boots the Spawn Point installer, a rebranded Omarchy installer. After installation, the hardware signs in by itself and boots directly into Spawn.** This is not a persistent live gaming USB or a raw installed disk image. Writing the ISO to USB does not install onto another disk until you select that disk in the installer. No automatic target disk selection is baked in.

## Build

Use an x86_64 Linux host with Git, curl, Python 3, Docker and a running Docker daemon. No host packages or desktop configurations are installed or changed by these scripts. If Docker access needs sudo, arrange access first (`sudo -v`); the unattended build uses `sudo -n docker` and fails rather than hanging on a password prompt.

```bash
cd ~/spawn-kiosk-iso
./build-spawn-iso.sh --prepare   # download, check hash, inject, validate
./build-spawn-iso.sh --build     # same preparation, then official ISO builder
```

Output:

```text
output/spawn-point.iso
output/spawn-point.iso.sha256
output/source-lock.json
output/Spawn.AppImage.sha256
output/console-menu-preview.png
```

Verify with `cd output && sha256sum -c spawn-point.iso.sha256`. Flash with your preferred imaging tool, selecting the intended USB drive carefully. The script does not flash any device. Boot the USB on the dedicated machine (Secure Boot off, per upstream), select its installation drive, and create an administrator with a name other than `spawn`. Deferred-owner provisioning is unsupported.

Installer flow: language → keyboard → **Wi-Fi** → account → disk. The Wi-Fi step scans with iwd, connects, confirms an IPv4 address and a reachable internet, and saves that network as a root-only NetworkManager profile (`/etc/NetworkManager/system-connections/spawn-wifi-*.nmconnection`) on the target, so the console is online on first boot. Choose **Skip, I'm using Ethernet** for wired setups (it's listed first when a wired default route is already up). Open and WPA/WPA2-personal networks, including hidden ones, are supported; 802.1X enterprise and WEP networks are not listed.

Pressing Return at the hostname prompt names the machine `SpawnPoint`.

The disk step defaults to an **unencrypted** install so the console boots without a passphrase prompt. Press Ctrl+C on the confirm screen to switch to LUKS encryption; that install still autologins into Spawn, but only after the passphrase is typed at every boot.

The script invokes `./bin/omarchy-iso-make --keep-pkg-cache --no-boot-offer --local-source ...` inside `upstream/`. The local source mode uses Omarchy's edge package channel for dependencies; Omarchy runtime/settings are built from the commits in `source-lock.json`. This is intentionally a development image, not an official signed Omarchy release.

Source pinning covers the ISO, Omarchy and package recipe repositories. Arch/Omarchy repository contents, the builder base image and some upstream build-time downloads remain mutable; this is traceable, not a bit-for-bit reproducible build. Keep the package cache, logs, source lock and output together. Refresh revisions explicitly and review `scripts/prepare.py` anchors before changing them. `spawn-release.json` pins the URL, version and SHA-256 of the vendor binary; it checks file integrity, not an independent vendor signature. To change Spawn version, update `spawn-release.json` intentionally (the versioned URL and vendor checksum should be reviewed together). The current source is the Linux link on [Spawn's download page](https://www.spawn.co/download).

## Isolation

All source clones, target overlays, downloaded package cache, logs, VM disks and outputs are under this directory. The patched builder cannot purge or bind-mount `/var/cache/pacman/pkg`; its offline cache is `upstream/.cache/`. It does not call the host package manager or reload the host compositor.

Upstream uses **privileged Docker** for archiso/chroot mounts. That is not a security sandbox against malicious source code. Docker stores its container layers/images in its existing daemon storage; Docker's configuration is unchanged. Only this project's directories are bind-mounted into the build. The CPU quota defaults to six cores, and squashfs compression uses six workers. Set `SPAWN_BUILD_CPUS=4` to reduce the build-container CPU quota further. No filesystem cleanup, host upgrades, bootloader changes or disk flashing runs automatically.

## Installed console

The administrator created by the installer is retained. A separate password-locked `spawn` account autologins through SDDM. It has no wheel/sudo membership, no broad `input` group access, and no usable console/SSH login. Its compositor uses a root-owned standalone configuration; it imports no Omarchy desktop bindings, shell, launcher, bar or workspace gestures. Text VTs are masked in the installed image.

Spawn is extracted into `/opt/spawn`, owned by root, and launched as the native Electron binary with `--ozone-platform=wayland --class=Spawn`. No external Chromium browser wraps the website. Chromium's sandbox stays enabled; the bundled sandbox helper is root-owned mode 4755. The vendor's AppRun fallback that adds `--no-sandbox` is bypassed. Spawn still controls its own GPU-process sandbox policy internally; the launcher does not override it. systemd user units restart Spawn and the overlay if they exit.

Rules match Spawn's supplied `StartupWMClass` and explicit launch class: fullscreen, floating, workspace 1, borderless, no rounding or shadows, and suppressed fullscreen/maximize requests. No move/resize/close/terminal/workspace/session-exit shortcuts exist. This is a controlled console interface, not a guarantee against a compromised application or a physical attacker with firmware access. App-internal dialogs and external-link behavior require acceptance testing with the actual Spawn release.

## GPU and controllers

The image retains Omarchy's base manifest and bundles Mesa, Intel/AMD Vulkan, the Vulkan loader and 32-bit graphics libraries. Upstream's optional offline mirror carries NVIDIA open/proprietary DKMS families and matching userspace libraries. Omarchy's hardware setup selects the compatible NVIDIA family and kernel headers on the destination, then builds the matching modules and enables DRM KMS. Conflicting NVIDIA families are not all installed together. Unsupported legacy GPUs are not made compatible by bundling packages.

`xpad` is a kernel module supplied by the installed kernel, not a separate package. It is requested at target boot, with USB gamepad firmware supplied by `linux-firmware`. Xbox USB controllers are supported by xpad. Xbox proprietary wireless dongles need additional drivers such as xone; Bluetooth models may need xpadneo for their full feature set. Neither is silently promised here.

The gamepad broker (`gamepad.py`, a systemd user service of the kiosk account) opens only joystick-tagged input devices through the dedicated `spawn-gamepad` group. It never reads keyboards or mice. Spawn's interface has no controller support, so the broker creates its own **virtual mouse and keyboard through uinput** (`/dev/uinput`, group `spawn-gamepad` via udev). Spawn, the sign-in pane and everything else see them as ordinary input. Modes, highest priority first:

- **Menu** (Guide, KEY_HOMEPAGE on some Bluetooth pads, or hold Select/Back/View and press Start): D-pad or left stick navigates, ← → adjust, A selects, B backs out.
- **On-screen keyboard** (Y in mouse mode, or Settings → Controller): a bottom-docked overlay that never takes keyboard focus. D-pad or stick moves, A types, B deletes, X space, Y closes, Start Enter, LB shift, RB symbols. It also works with a pointer. Keys are typed through the virtual keyboard with a US layout, matching the kiosk compositor.
- **Mouse mode** (default): left stick moves the pointer (deadzone and squared response), right stick scrolls (high-resolution wheel), RT faster, LT finer. A left click (hold to drag), X right click, B Escape, D-pad arrow keys, Start Enter, LB/RB Shift+Tab/Tab.
- **Game mode**: the controller is left ungrabbed, so games read it through the Gamepad API. Guide and Select+Start still open the menu.

**L3 + R3** switches mouse and game mode, with a brief on-screen notice. The choice and the pointer speed persist in `~/.config/spawn-point/controller.json` and can be changed under Settings → Controller. In every mode except game mode the controller is grabbed, and any held virtual key or button is released on a mode change. The overlay and the broker talk over a user-only socket at `$XDG_RUNTIME_DIR/spawn-point/controller.sock`. Without `/dev/uinput`, the controller still drives the menu. A Guide event may also reach the game before the grab becomes active. Super+Escape works from a keyboard. It is bound with `dont_inhibit`, so a fullscreen game holding the keyboard-shortcuts inhibitor (Chromium Keyboard Lock) cannot swallow it.

Native controller navigation inside Spawn itself would have to come from Spawn: it is a web app in Electron, and patching its bundle would break the pinned checksum and its updates. uinput is the OS-level route and works for any page.

## QuickShell menu and branding

`overlay/usr/local/share/spawn-kiosk/shell.qml` is the editable menu. It uses [Spawn's site](https://www.spawn.co/) pixel mark, its gold sparkle (`#ffd9a0`), Geist Pixel Square lettering, Instrument Sans supporting text, near-black surfaces (`#070708`, `#131314`), and teal focus accents (`#1d96a0`). Font files and OFL notices are bundled locally. The original SVG was extracted from the site's navigation; source snapshots are retained in `vendor/`. This is a private custom console build, not an official Spawn product.

Installer and boot branding: the USB volume label is `SPAWNPOINT_YYYYMM`. The Plymouth boot splash (`spawn-point` theme) is Omarchy's splash script with the Spawn Point logo (`iso-overlay/usr/share/spawn-point/plymouth/logo.png`) on both the live medium and the installed system, including the LUKS prompt. It is selected before the final UKI build. A pacman hook (`10-spawn-point-plymouth.hook`) re-selects it after `omarchy-settings` upgrades reset `plymouthd.conf`. Running `omarchy-plymouth-set` from the admin account switches it back to Omarchy. The install progress screen fills the Spawn mark (from `spawn-logo-1.svg`) from the bottom up.

Super+Escape / Guide opens it over fullscreen Spawn. The main menu has return to game, settings, restart and shut down. Return to game dismisses it.

**Settings** (all controller-navigable; ← → adjust sliders and toggles):
- **Wi-Fi**: turn Wi-Fi on or off, scan, join (open, WPA/WPA2/WPA3-personal), disconnect, forget. Passwords use an on-screen keyboard (D-pad + A), or type on a keyboard. It uses Quickshell's NetworkManager backend. The polkit rule grants the active local `spawn` session only `network-control`, `enable-disable-wifi`, `wifi.scan` and `settings.modify.system/own`.
- **Bluetooth**: power, live discovery while the page is open, pair (Just Works devices such as controllers, headsets and speakers; a new device is trusted so it reconnects), connect, disconnect, forget. PIN-entry devices are not supported.
- **Audio**: output volume and mute, choose the output device, microphone volume and mute, choose the microphone (PipeWire).
- **Spawn account** opens the native sign-in sheet. Choose Google to continue in a focused browser pane over Spawn, then follow the prompts to return to the app. Use **Super + Backspace** to cancel. The pane uses a private profile and a kiosk policy scoped to that browser. [Account flow and troubleshooting](docs/notes/K-native-signin.md).
- **About**: hostname, network and addresses, Spawn version. Restart System runs `systemctl reboot`; Shut Down System runs `systemctl poweroff`. Select either power option twice to confirm; Escape/B cancels. In the menu: Up/Down/Tab/Shift+Tab, D-pad or left stick move; Left/Right adjust; Enter/Space/A select; Escape/B back; the mouse also works. Polkit permits only active local `spawn` sessions to request the specific power actions; other polkit actions are denied to that account. Power errors appear inline.

## Feature reference

Each PLAN.md item has a detailed note, covering behaviour, interfaces, safety design and what still needs a VM or hardware check:

| Area | Note |
|---|---|
| Headless VM test suite (`./build-spawn-iso.sh --vm-test`), boot timing | [docs/notes/A-vm-harness.md](docs/notes/A-vm-harness.md) |
| Spawn links open the app, offline first boot, locked-down sign-in browser | [docs/notes/B-links-browser.md](docs/notes/B-links-browser.md) |
| Controller: auto mouse/game, per-game key maps, quick panel, rumble, battery | [docs/notes/C-controller.md](docs/notes/C-controller.md) |
| Factory reset and controlled updates with rollback | [docs/notes/D1-lifecycle.md](docs/notes/D1-lifecycle.md) |
| Sleep/wake, display settings, diagnostics | [docs/notes/D2-system.md](docs/notes/D2-system.md) |
| Console menu pages, quick panel, input-method wiring | [docs/notes/E-overlay.md](docs/notes/E-overlay.md) |
| Boot menu and os-release branding, Limine timeout, controller-driven installer | [docs/notes/F-image.md](docs/notes/F-image.md) |
| On-screen keyboard as a Wayland input method | [docs/notes/G-ime.md](docs/notes/G-ime.md) |
| First-boot hardware profile and OpenCode default-model review | [docs/notes/H-hardware-optimization.md](docs/notes/H-hardware-optimization.md) |
| Spawn 0.7.122, WebGPU/frame diagnostics, microphone test, controller/network/cache acceptance | [docs/notes/J-native-health-acceptance.md](docs/notes/J-native-health-acceptance.md) |
| Native Spawn/Google account sheet, secure-browser pane, cancellation and return | [docs/notes/K-native-signin.md](docs/notes/K-native-signin.md) |
| Over-the-air updates: Spawn feed, signed Spawn Point releases, Settings → Updates, publishing | [docs/notes/L-ota-updates.md](docs/notes/L-ota-updates.md) |

How the kiosk account's privileges fit together:
- **Polkit chain:** `00-spawn-kiosk.rules` (power and Wi-Fi) hands suspend and unit starts to `10-spawn-lifecycle.rules` and `11-spawn-diagnostics.rules`, which grant exact units only. `99-spawn-kiosk-deny.rules` denies everything else to the kiosk account.
- **Install steps:** feature setup runs from `overlay/usr/local/share/spawn-kiosk/target.d/*.sh`.
- **Offline checks:** `--validate` runs `tests/*_test.py` plus the pure smoke tests. `tests/menu_smoke.py` (offscreen qs, fail-closed seams) is a separate manual run.

## Validation

```bash
./build-spawn-iso.sh --validate
Hyprland --verify-config -c "$PWD/upstream/configs/airootfs/usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/hyprland.lua"
python3 tests/menu_smoke.py
python3 tests/gamepad_smoke.py
python3 tests/wifi_smoke.py
python3 scripts/test-tools.py  # optional test tools extracted only inside this project
./tests/iso-smoke.sh
```

The QML test uses Qt offscreen rendering, a fixture window and a stub recorder in place of systemctl. It tests both confirmations and cancellation without rebooting the development host. It writes the menu preview in `output/`.

`tests/iso-smoke.sh` uses upstream's QEMU installation helpers with an isolated virtual disk, test-only admin credentials/SSH key and port 2432. It never touches a physical disk or installs host dependencies. QEMU, OVMF, socat, jq, mtools, ImageMagick and Tesseract must already be available. Results are in `upstream/test-runs/`. Its normal virtio GPU is a **software-rendered boot/installation test**, not hardware GPU acceleration certification. Spawn may create no window on this GPU; the test explicitly marks runtime fullscreen verification as pending rather than claiming it passed. The test-only key and credentials are not embedded in the shipped ISO.

Before deployment on each GPU/controller model, verify on the destination:

- `lsmod` shows the correct GPU driver and `xpad`; check `modinfo xpad` and `/dev/dri/`.
- `glxinfo -B` (Xwayland) and `vulkaninfo --summary` identify the physical GPU, not llvmpipe/lavapipe/SwiftShader. GLX alone does not prove Chromium acceleration.
- Confirm Spawn WebGL/WebGPU and video paths use the hardware GPU. For an owner-only diagnostic run, launch Spawn with a temporary loopback remote-debugging port and query Chromium CDP `SystemInfo.getInfo`; require accelerated GPU features and a physical renderer. Remove the flag afterward. Do not expose a debugging port in the kiosk session.
- Test real games, fullscreen persistence, app crash recovery, HDMI audio, hotplug, controller Guide/D-pad/A/B, suspend policies and network reconnect.
- Verify restart and shutdown from the menu on the destination, with no authentication agent or terminal exposed.

No full-acceleration claim is valid until those checks pass on the destination hardware.

Payload installation uses buffered writes, fsync, and source/destination SHA-256 verification. A mismatch stops installation. Earlier failed VM installs were powered off abruptly by the test harness; a recovered disk had zero-filled executable pages. The exact cause (copy offload versus unflushed writes at power loss) was not established. The final pipeline verifies all deployed payload bytes. Owner verification (root is required to read polkit policy): run `sudo python3 scripts/verify-target.py /path/to/mounted/target` from this project, or copy that script to the console and run it there. The installed manifest is `/usr/local/share/spawn-kiosk/payload-sha256.json`.
