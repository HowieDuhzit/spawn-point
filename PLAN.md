# Spawn Point roadmap

Status as of 2026-10-29. The current image (`output/spawn-point.iso`, sha256 `c8d222e7…8d9711`) has the installer rebrand, Wi-Fi step, autologin, settings menu, sign-in pane, and controller mouse/keyboard. Nothing below is built yet.

Ground rules for every item:

- Nothing touches the host: no tests that act on the real desktop, network, Bluetooth or power. Destructive actions go through one named seam, and tests fail closed if the seam swap misses (see the reboot incident in `tests/menu_smoke.py`).
- Nothing is flashed without asking. Builds never use the host pacman cache.
- Each item lands with a test or a recorded hardware check, a README update, and a passing `./build-spawn-iso.sh --validate`.
- Upstream changes go through `scripts/prepare.py` anchored patches, never hand edits in `upstream/`.

Order: phase 1 first, because it makes everything after it verifiable before it reaches a USB stick.

---

## Phase 1: Foundation

### 1.1 Headless kiosk test harness
**Why:** the sign-in pane, virtual mouse and on-screen keyboard are untested in a real compositor. Testing on the host desktop is what rebooted it twice.

**Build:**
- `tests/kiosk-vm/`: a QEMU VM booted from the built ISO and installed unattended (extend `vm-desktop-test/` and its cidata path). Snapshot the installed disk, so each test run restores in seconds.
- Inside the VM, a test agent: a systemd unit started only when a `spawn-test` marker exists on a second virtual disk. It drives the session with `hyprctl` and grabs screenshots with `grim`, writing results back to that disk.
- Scenarios:
  - The menu opens over Spawn.
  - Settings pages render.
  - The sign-in pane appears over Spawn and goes away when the window closes.
  - The keyboard types into a focused text field.
  - The virtual mouse moves and clicks, driven by a uinput gamepad emulated inside the VM.
  - L3+R3 releases the controller.
- `./build-spawn-iso.sh --vm-test` runs the suite and collects screenshots in `output/vm-test/`.

**Done when:** the suite runs from a clean ISO with no host input, display or network side effects, and its screenshots show each scenario.

**Risks:** the VM's graphics device has no WebGPU, so Spawn games won't run there. Test the shell and plumbing, not game rendering.

### 1.2 Close remaining branding gaps
- Rename the Limine boot menu entry to "Spawn Point". `finalize_limine_boot` checks that `"Omarchy"` appears in `limine.conf`, so patch that check alongside the label.
- Brand `/etc/os-release` on the target (PRETTY_NAME), keeping ID for Arch tooling.
- **Done when:** a VM install boots with no "Omarchy" text before Spawn, except "powered by omarchy".

### 1.3 Offline first boot
- If NetworkManager isn't connected after the existing 30 s wait, open the console menu straight to Settings → Wi-Fi instead of Spawn's offline page. Launch Spawn once connected.
- **Done when:** a VM booted without a network shows the Wi-Fi page. Connecting continues to Spawn without a reboot.

### 1.4 Spawn URL handler (site links open the app)
**Why:** links to Spawn should open in the Spawn app, not a browser, whether they're `spawn://` deep links or `https://spawn.co/...` site URLs. Examples: a shared game link, the sign-in hand-back, a link Spawn sends out.

**What exists today, built but untested on hardware:**
- `spawn://` goes to `spawn-open-link` through the kiosk user's `~/.config/mimeapps.list` and `~/.local/share/applications/spawn-desktop.desktop`.
- `CHROME_DESKTOP=spawn-desktop.desktop` makes Electron's own `setAsDefaultProtocolClient("spawn")` registration land on that handler.
- Every `http(s)` link, spawn.co included, goes to the sign-in browser pane.

**Build:**
- **One handler for both forms.** `spawn-open-link` accepts `spawn://…` and Spawn page URLs, then forwards them to the running app.
  - Page hosts match the app's own list in `electron/navigation-policy.ts`: `spawn.co`, `next.spawn.co` and their subdomains, http(s) only.
  - Stored-file paths (`/cdn/`, `/magic/`) are excluded, matching the app's `isStoredFileUrl`. Those stay in the browser or download path.
  - Site URLs are converted to the deep-link form the app resolves (`resolveDeepLinkDestination`): `spawn://<path>?<query>#<hash>` becomes `<base>/<path>…` on the app's own origin. For example, `https://www.spawn.co/play/abc?x=1` becomes `spawn://play/abc?x=1`.
- **Route site links away from the browser.** `spawn-browser` sends Spawn page URLs to `spawn-open-link` instead of opening Chromium. Other hosts still open in the sign-in pane.
- **Sign-in pane hand-off.** The `AutoLaunchProtocolsFromOrigins` policy already lets spawn.co open `spawn://` from the pane without a prompt. Verify that the site's post-login step emits `spawn://` and doesn't just navigate to a spawn.co page inside the pane. If it only navigates, close the pane and forward the final spawn.co URL to the app (detect it through Chromium's window title or URL using `--app` plus a tiny extension, or poll the DevTools endpoint bound to a Unix pipe).
- **Cold start.** If Spawn isn't running (first boot, crash, restart in progress), don't start a second copy outside `spawn-app.service`. Write the URL to `$XDG_RUNTIME_DIR/spawn-point/pending-url`, then start or restart the service. `spawn-launch` passes a pending URL on launch and deletes it, so the app opens it through its `stash` path.
- **Strict validation.** Reject lookalike and trick URLs: `spawn.co.evil.com`, `evilspawn.co`, `https://spawn.co@evil.com/`, `javascript:`, `data:`, embedded newlines and control characters, anything over 2 KiB. Never pass a URL through a shell.
- **Keep the registration in place.** After the first launch, confirm that Electron's registration still points `x-scheme-handler/spawn` at `spawn-desktop.desktop`. Restore it if an app update changes the desktop name.
- **Admin desktop (decide).** Today the admin's Omarchy desktop has no Spawn and no `spawn://` handler. Either leave it that way (kiosk-only) or add a handler that opens the console session. See the open questions.

**Done when:**
- Unit tests cover conversion and rejection: every accepted form, every lookalike or trick form, and the `/cdn/` and `/magic/` exclusions.
- In the VM:
  - `xdg-open spawn://…` and `xdg-open https://www.spawn.co/…` both navigate the running app with no browser window.
  - Both work from a cold start through the service.
  - A non-Spawn link still opens the sign-in pane.
  - The sign-in round trip lands back in the app.

**Risks:** the deep-link form depends on the app's internal `resolveDeepLinkDestination`. A Spawn update could change it, so pin the check to the vendored version and re-verify on each Spawn update (3.2).

---

## Phase 2: Controller experience

### 2.1 On-screen keyboard as a Wayland input method
**Why:** the keyboard should appear by itself when a text field is focused, the closest thing to native controller typing.

**Build:**
- A small input-method client (C or Python with pywayland) implementing `zwp_input_method_v2`, which Hyprland supports.
- It reports text-field focus and content type to the overlay over the existing broker socket (new messages `ime show <hint>` and `ime hide`), and commits text through `commit_string`, without uinput.
- The current uinput typing stays as a fallback for clients without text-input-v3.
- Chromium/Electron needs `--enable-wayland-ime` on Spawn's launch and on `spawn-browser`.

**Done when:** in the VM, focusing a text field in Spawn opens the keyboard, leaving it closes it, and typed text, including non-US characters, lands correctly.

**Risks:** Electron's text-input-v3 support varies by version. Verify against the pinned Spawn release first.

### 2.2 Automatic mouse/game switching
- Detect a game that wants the controller: Chromium opens the joystick device only once a page calls `navigator.getGamepads()`. The broker watches whether Spawn's processes hold an fd on the pad's event node (via `/proc/<pid>/fd`, with no extra privileges), then switches to game mode. It switches back when the fd closes or the page navigates away.
- L3+R3 stays as a manual override that pins the mode until the next game change.
- **Done when:** unit tests with fake `/proc` cover switching both ways and the override. A recorded hardware check passes with a real Spawn gamepad game.

### 2.3 Per-game key mapping
- A profile maps controller inputs to keys and mouse for keyboard-only games (WASD, space, right stick as mouse look).
- Profiles are chosen automatically by game, using the Spawn window title from Hyprland IPC.
- Defaults ship with the image. Editing happens in Settings → Controller → Game controls.
- Stored at `~/.config/spawn-point/profiles/*.json`.
- **Done when:** broker unit tests cover profile selection and mapping, and a recorded hardware check passes.

### 2.4 Quick settings and controller feedback
- Hold Guide for about 0.5 s to open a compact quick panel: volume, Wi-Fi status, controller battery, mouse/game mode. A tap still opens the full menu.
- Rumble on menu moves (EV_FF via evdev, where the pad supports it).
- Controller battery from BlueZ `battery` or `/sys/class/power_supply/*` for wired/xpad pads.
- A notice at 15% battery.
- **Done when:** unit tests cover the hold-versus-tap timing and battery parsing, and the quick panel has a screenshot in the menu smoke test.

---

## Phase 3: Lifecycle

### 3.1 Factory reset
- Settings → System → "reset console", which needs two confirmations.
- It rolls back to the installer's factory snapshot (`create_factory_snapshot`, snapper) and reboots.
- Wi-Fi and the Spawn login are kept only if the user chooses to.
- A polkit rule allows exactly one root helper (`/usr/local/lib/spawn-kiosk/factory-reset`), and nothing else.
- **Done when:** in the VM, settings changed after install are gone after a reset, and the helper refuses to run when the snapshot is missing.

### 3.2 Controlled updates
- **Spawn:** a root-owned updater reads a pinned release manifest: URL, version and sha256, the same shape as `spawn-release.json`. It downloads, verifies, extracts into `/opt/spawn.new`, swaps atomically, and keeps one previous version for rollback. Trigger it from the menu ("check for updates") or a weekly timer.
- Turn off Electron's built-in updater in the kiosk if it tries to write into root-owned `/opt/spawn`. Check `app-update.yml` behaviour first.
- **System:** a scheduled `pacman -Syu` with a snapper pre-update snapshot. If the next boot doesn't reach the Spawn session within a timeout, roll back automatically.
- **Done when:** a VM test covers update, a failed checksum (rejected), and a forced bad boot (rolled back).

### 3.3 Sleep, wake and power
- Blank the screen after inactivity, then suspend after a longer delay. Controller input or the power button wakes it.
- Bluetooth wake: set `wakeAllowed` on paired controllers through the Bluetooth API.
- Settings → System → sleep timers.
- **Done when:** idle timers are verified in the VM, and Bluetooth wake has a recorded hardware check.

### 3.4 Display settings
- Settings → Display: resolution, refresh rate, scale and VRR, from Hyprland monitor data.
- Writes a kiosk-owned `~/.config/spawn-point/monitor.lua` that the root-owned kiosk config loads at a fixed, validated path, so no arbitrary Lua runs.
- A change reverts after 15 s unless confirmed.
- **Done when:** the menu smoke test covers the page, and the VM test covers apply and revert.

---

## Phase 4: Security and administration

### 4.1 Lock down the sign-in browser
- Restrict the kiosk browser to Google sign-in and spawn.co, with no DevTools, downloads, `file://` or `chrome://`.
- Chromium policies are system-wide and would also bind the admin's Chromium. Avoid that by shipping a separate browser for the kiosk, either a second Chromium-based browser package or a minimal WebKitGTK/WPE shell.
- The minimal shell would be an allowlisted pane with no URL bar.
- **Done when:** a VM test shows disallowed URLs blocked, sign-in still completing, and the admin's Chromium unchanged.

### 4.2 Admin access
- Settings → System → "admin desktop": asks for the admin password on the overlay through PAM, then switches the session.
- Run the admin account's Omarchy desktop in its own session through SDDM. Spawn's kiosk session stays locked.
- **Done when:** a wrong password is refused and rate-limited, a correct one reaches the admin desktop, and logging out returns to the kiosk.

### 4.3 Diagnostics
- Settings → System → "save diagnostics": bundles journal excerpts, `spawn-kiosk-setup.log`, GPU info, the Spawn version and network state.
- Secrets are filtered out: Wi-Fi keys, tokens, the browser profile.
- Writes to a USB stick if one is inserted, otherwise shows a QR code with a summary.
- **Done when:** a unit test proves the bundle contains no PSK or token.

### 4.4 NVIDIA hardening
- Test the NVIDIA path on real hardware: Electron with WebGPU on Wayland with the NVIDIA driver (`nvidia-drm.modeset`, GBM). The 3060 Ti host showed a driver wedge (2026-10-28).
- Document the known-good driver range and add a fallback (`--disable-gpu-compositing` road) if hardware testing finds problems.
- **Done when:** a recorded check on an NVIDIA machine passes, with the result in VALIDATION.md.

---

## Phase 5: Polish and pipeline

### 5.1 Boot time
- Measure with `systemd-analyze` in the VM.
- Set the Limine timeout to 0 (hold a key for the menu), drop unneeded units, and keep the splash short.
- **Done when:** boot to Spawn is measured before and after, with the numbers in README.

### 5.2 Controller-friendly installer
- Navigate the installer with a gamepad (gum reads stdin): a small evdev-to-keystroke bridge on the live ISO (TTY-only uinput), started with the configurator.
- **Done when:** the installer completes in the VM with only an emulated gamepad.

### 5.3 CI build and signed ISO
- A CI workflow (self-hosted, since archiso needs privileged Docker) runs validate, builds, runs the phase 1 VM suite, and publishes the ISO with sha256 and a signature.
- Pin builder inputs where possible. The README already notes the build isn't reproducible bit for bit.
- **Done when:** a tagged commit produces a signed ISO and VM-test screenshots without anyone at the desk.

---

## Open questions
- **2.1:** does the pinned Spawn Electron support `--enable-wayland-ime` with text-input-v3 well enough? It decides between the input-method keyboard and uinput-only.
- **3.2:** does Spawn's electron-updater need to be disabled, or does it already fail harmlessly against root-owned `/opt/spawn`?
- **4.1:** which kiosk browser engine? Options: a second Chromium build, which needs WebGPU only if Spawn pages open there, or a minimal WebKit shell.
- **4.2:** is "admin desktop" wanted at all, or is SSH enough for the owner?
- **1.4:** does Spawn's post-login step emit a `spawn://` link, or only a spawn.co page? This decides whether the pane needs URL watching.
- **1.4:** should `spawn://` links on the admin desktop open the console, or stay kiosk-only?

## Tracking
"Built" means implemented and passing offline tests against fakes. "VM" and "hardware" are the checks still open. Details for each item are in `docs/notes/`.

| # | Item | Status |
|---|------|--------|
| 1.1 | Headless kiosk test harness | **done**: `./build-spawn-iso.sh --vm-test`; 11/11 scenarios pass on the integrated ISO |
| 1.2 | Remaining branding | built: Limine entry and all 3 upstream validations, os-release, upgrade hook. VM: entry name and timeout survive limine-update |
| 1.3 | Offline first boot | built: spawn-launch opens Wi-Fi, overlay `openPage`. VM: offline boot |
| 1.4 | Spawn URL handler | built: 16 accepted, 56 rejected forms; warm/cold hand-off. VM: real xdg-open round trip |
| 2.1 | Input-method keyboard | **VM-verified in Chromium 156**: keyboard opens on field focus and commits text. Spawn's own Electron 43 fields still need hardware (no 3D in VM) |
| 2.2 | Auto mouse/game switching | built, **ships off**: Spawn's preload holds every pad open (pad-edge telemetry), so the fd signal can't tell menus from games (VM finding). L3+R3 and title-matched profiles switch |
| 2.3 | Per-game key mapping | built: profiles, socket2 title match, pick/pin in menu (profiles edited as JSON). Hardware |
| 2.4 | Quick settings and feedback | built: Guide hold, rumble, battery, low-battery toast, idle `activity`. Hardware |
| 3.1 | Factory reset | built: `@factory` clone and root swap (Omarchy's method), keep-wifi/full. VM: real btrfs/limine |
| 3.2 | Controlled updates | built: pinned manifest, atomic swap, revert; weekly pacman with boot-health rollback. OTA (2026-12-02): Spawn official feed (SHA-512) by default, minisign-signed Spawn Point releases from GitHub under the same snapshot/rollback, 6-hourly background check, Settings → Updates page (docs/notes/L-ota-updates.md). Needs: channel repo set, hardware run |
| 3.3 | Sleep, wake, power | built: Quickshell IdleMonitor (no hypridle in image), resume detection. VM/hardware |
| 3.4 | Display settings | built: validated monitor.lua (never executed), 15 s revert. VM: live mode switch |
| 4.1 | Locked-down sign-in browser | built; **VM**: pane opens/closes on special:signin, no keyring prompt. Still open: real Google sign-in round trip |
| 4.2 | Admin access | deferred: open question |
| 4.3 | Diagnostics | built: sandboxed unit, redaction (22 fake secrets), USB copy. No QR (no library in image). VM |
| 4.4 | NVIDIA hardening | hardware only |
| 5.1 | Boot time | built: Limine timeout 0.3 s with `quiet`. **VM**: 3.9 s to userspace (firmware 0.8 + loader 1.3 + kernel 1.0 + userspace 0.8). Hardware numbers pending |
| 5.2 | Controller-friendly installer | built: live-TTY uinput bridge plus letter picker; python-evdev added to live ISO. VM |
| 5.3 | CI build and signed ISO | scaffolding: self-hosted workflow plus minisign script. Needs runner and key |
