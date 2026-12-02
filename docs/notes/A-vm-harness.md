# Headless kiosk test harness (PLAN 1.1, boot timing for 5.1)

`./tests/kiosk-vm/run.sh` installs the built ISO into a VM without any input, boots the installed console, and drives the real kiosk session from inside the guest: the overlay menu, the settings pages, the sign-in pane, the on-screen keyboard, the virtual mouse and L3+R3. It finishes with screenshots and a JSON summary in `output/vm-test/`.

```bash
./tests/kiosk-vm/run.sh                 # install or reuse the cache, inject the agent, run the suite
./tests/kiosk-vm/run.sh --reinstall     # discard the cached install first
./tests/kiosk-vm/run.sh --install-only
./tests/kiosk-vm/run.sh --shell         # boot without the marker disk (agent inert), keep SSH open
./tests/kiosk-vm/run.sh --no-inject     # test the agent baked into a newer ISO instead of injecting it
```

Environment variables:

| Variable | Purpose | Default |
|---|---|---|
| `KIOSK_VM_ISO` | ISO to install | `output/spawn-point.iso` |
| `KIOSK_VM_OUT` | Results directory. It must be inside the project, because it is wiped on each run. | `output/vm-test` |
| `KIOSK_VM_EXTRA_OVERLAY` | A directory laid out like `/`, copied into the guest on top of the ISO. It lets you test overlay changes without an ISO build, in a separate cached layer. | none |
| `KIOSK_VM_VNC=<n>` | Adds VNC on `127.0.0.1:590n` so you can watch | off |
| `KIOSK_VM_SSH_PORT` | Loopback SSH forward | `2441` |
| `KIOSK_VM_CPUS`, `KIOSK_VM_MEMORY` | Guest size | `4`, `8192` |
| `KIOSK_VM_SUITE_TIMEOUT` | Seconds before the run is abandoned | `1500` |

Host tools: qemu-system-x86_64, qemu-img, OVMF (`/usr/share/edk2/x64`), socat, jq, mkfs.vfat, mtools (the copy in `tests/tools/` works), ImageMagick, tesseract, ssh, openssl. The harness needs `/dev/kvm` but not sudo.

## How it works

1. **Install (cached).** The harness reuses upstream's `test/integration.d/base-test.sh` and its cidata autoinstall, as `tests/iso-smoke.sh` does. It installs into `tests/kiosk-vm/work/base.qcow2` with a test-only admin (`omarchy`/`omarchy`, plus an SSH key generated in `work/`). The cache is keyed on the ISO's sha256, so a new ISO reinstalls automatically. On this host the install takes about 76 s.
2. **Inject the agent (cached).** The ISO under test predates the agent, so the harness boots a qcow2 layer over the install and copies two files in over the guest's own SSH, using the guest admin's sudo. The files are `overlay/usr/local/lib/spawn-kiosk/test-agent` and `overlay/etc/systemd/system/spawn-test-agent.service`. The harness then enables the unit and shuts down cleanly. The result is cached as `work/agent.qcow2`, keyed on the agent's sha256. An ISO built from this overlay already contains and enables the agent (see `target.d/90-test-agent.sh`), and `--no-inject` uses that copy.
3. **Run.** Each run gets a throwaway `work/runs/<ts>/run.qcow2` over the agent layer, plus a fresh 256 MB FAT disk labelled `SPAWNTEST` holding the marker file `spawn-test` (`spawn-point-vm-test v1`, `poweroff=1`). The agent runs the scenarios, writes `results/` back to that disk, unmounts it and powers the guest off. The host then copies the results out with mtools. Each time the agent takes a screenshot it prints `SPAWN-TEST-SHOT <name>` on the serial port, and the host takes a QMP screendump of the real scanout at the same moment. So `host-shots/` exists even if grim is missing from an image. The overlay is deleted afterwards, so every run starts from the same clean installed state.

VM definition: upstream's `start_vm`, which uses `-display none`, a plain `virtio-vga` with no GL or virgl, `-netdev user` with only a `127.0.0.1` SSH forward, and no USB or input passthrough. `run.sh` checks that definition before launching anything and refuses to start if it contains GL, virgl, egl-headless, vfio, usb-host, tap or bridge, or lacks `-display none` or user networking.

## Why the test agent is safe on real consoles

The unit is shipped and enabled on every console (by `target.d/90-test-agent.sh`), but on real hardware it never runs:

- `ConditionVirtualization=vm`: on bare metal systemd skips the unit and no process starts.
- Inside a VM, the agent first checks `systemd-detect-virt --vm`. It then requires a filesystem labelled `SPAWNTEST` whose `spawn-test` file starts with the exact magic line. Without one, it logs `inactive (no SPAWNTEST marker disk)` and exits with status 0. This was verified in a VM booted with `--shell`: the agent was inactive within a second of starting.
- The power-off at the end needs both `poweroff=1` in the marker and a second VM check. The agent contains no reboot path.

`tests/kiosk_vm_test.py` (run by `--validate`) checks these gates offline, with every subprocess seam replaced by a recorder that refuses to run anything.

## Scenarios and results

The agent runs as root in the guest. It drives the kiosk session as `spawn` through `runuser` using `hyprctl -j`, `qs -p shell.qml ipc call console …`, `grim`, and a virtual gamepad created through `/dev/uinput` inside the guest (`Spawn Point VM test pad`, VID 1209). The real broker picks the pad up like any other.

| Scenario | How it is checked |
|---|---|
| Boot timing (5.1) | `systemd-analyze`, `blame`, `critical-chain`, failed units. It also records the start time of Hyprland and of `spawn-desktop`, in seconds since kernel start, from `/proc/<pid>/stat`. |
| Kiosk session up | Hyprland socket and Wayland socket present, overlay IPC answers, and whether a Spawn window is mapped |
| Menu opens over Spawn | `open` returns true and a `spawn-console` layer surface is mapped |
| Settings pages render | Each of wifi, bluetooth, audio, controller, account and about. It uses `openPage` when the overlay has it, otherwise checked `input` navigation. `page` must match and the layer must be mapped. |
| Sign-in pane appears | `xdg-open http://127.0.0.1:18734/signin` (a local test page served by the agent, not Google). Passes when the window is on `special:signin`, that special workspace is shown, and the page loads. |
| No keyring prompt | Fails if a `gcr-prompter` window appears. The agent then closes it with Hyprland's Lua dispatch so the remaining scenarios can run. |
| Virtual gamepad picked up | The broker holds `EVIOCGRAB` on the virtual pad (probe: our grab gets EBUSY) |
| On-screen keyboard types | Y opens the keyboard (`spawn-keyboard` layer). The pad then types `q`, `w`, `e`, space and `d`. The test page reports the field's value back over HTTP and must equal `qwe d`. |
| Virtual mouse moves and clicks | Left stick moves `hyprctl cursorpos` in x and y. A closed loop steers onto the page's button, then A clicks it and the page reports the click. |
| L3+R3 releases the controller | Grab state goes from grabbed to free, `controller.json` shows `mouse:false`, and the toast is shown. A second L3+R3 takes the grab back. |
| Sign-in pane goes away | `spawn-browser --close`: the window is gone and `special:signin` is no longer shown |

Results on `output/spawn-point.iso` (sha256 `c8d222e7…`), run on 2026-10-29:

- **Pristine ISO** (`output/vm-test/`): boot timing, session, menu, all six settings pages, pane appears and pane goes away all pass. Three things fail:
  1. **The broker crashes on the first gamepad event.** In `gamepad.py` (`Broker.step`), the check `if source in self.link.clients:` looks a python-evdev `InputDevice` up in a dict. That object is unhashable, so the broker raises `TypeError` and systemd restarts it every 2 s. As a result the controller never acts as a mouse, the on-screen keyboard can't be opened from the pad, and L3+R3 does nothing. Real controllers go through the same code. One-line fix (owner: C): `if isinstance(source, socket.socket) and source in self.link.clients:`. `tests/gamepad_smoke.py` misses this because its fake devices are hashable.
  2. **A keyring prompt appears over the kiosk.** When the sign-in browser starts, gnome-keyring shows "Choose password for new keyring". Cause: the kiosk account gets Omarchy's `chromium-flags.conf`, which sets `--password-store=gnome-libsecret`, and `gnome-keyring-daemon` runs in the autologin session. The same file also loads Omarchy's copy-url, yt-dlp and whatsapp-slim extensions into the sign-in browser. Suggested fix (owner: B): give `spawn-browser` `--password-store=basic` and keep Omarchy's user flags and extensions out of the kiosk profile. One open question: the prompt is a separate window and may land on workspace 1 rather than in the pane.
  3. The sign-in pane also shows Chromium's infobar "You are using an unsupported command-line flag: --enable-unsafe-webgpu". This is cosmetic, but it is the first thing a user sees in the pane (owner: B).
- **ISO plus the one-line broker fix** (`output/vm-test-broker-fix/`, injected with `KIOSK_VM_EXTRA_OVERLAY`; experiment only, not a shipped change): the keyboard, mouse and L3+R3 scenarios all pass. The only remaining failure is the keyring prompt. The screenshots show `qwe d` typed through the on-screen keyboard, the button clicked by the virtual mouse, and the "controller goes to the game" toast.

Not exercised: game rendering and Spawn's own UI. On this no-3D virtio GPU, Spawn exits about 3 s after every launch (Mesa `vdrm_device_connect failed`, radv init failure), and `spawn-app.service` restarts it continuously. So the menu runs over the bare session, not over a Spawn window. Treat that as a VM limitation until it is checked on hardware, but a crash loop with no visible fallback page could also be worth a look on unsupported GPUs.

## Boot timing (5.1 baseline, VM)

Typical run on the installed system in this VM: `Startup finished in ~0.8s (firmware) + ~2.0s (loader) + ~1.0s (kernel) + ~0.7s (userspace) = ~4.5s`. graphical.target is reached about 0.7 s into userspace. Hyprland starts about 1.9 s and `spawn-desktop` about 2.2 s after kernel start, so power-on to Spawn's process start is about 5 s. The loader share (about 2 s) is the Limine menu timeout, the target of 5.1's timeout-0 change. These numbers come from a VM (KVM, virtio disk, host page cache) and are only a before/after baseline for the same harness, not hardware numbers. Full `systemd-analyze blame` and `critical-chain` output is in `output/vm-test/`.

An observation for 5.1 and 3.4: `serial-getty@ttyS0.service` is active in the VM even though tty1–12 are masked. That is expected when the kernel console is ttyS0. pam_access still denies `spawn` there, but it is worth confirming on hardware that no serial getty starts.

## Output layout

`output/vm-test/` contains:

- `summary.json`: scenarios, boot data, page events and requests, host info
- `agent.log`
- `shots/`: guest screenshots taken with grim
- `host-shots/`: QMP scanout screenshots taken at the same moments
- `systemd-analyze*.txt` and `failed-units.txt`
- `raw/`: hyprctl dumps, kiosk process list, the kiosk user's journal, the agent journal
- `serial.log`
- `guest-tools.txt`

The process exits non-zero if any scenario fails or the agent didn't finish.

## Proposed integration (integrator)

- `./build-spawn-iso.sh --vm-test`: after a build, run `./tests/kiosk-vm/run.sh --no-inject` (or plain `run.sh`) and exit with its status.
- Add `tests/kiosk-vm/work/` to `.gitignore`: it holds about 6.3 GB of disks plus the test SSH key.
- No new packages are needed. grim, hyprctl, qs, chromium, xdg-open and python-evdev are already in the image (checked in the guest; see `output/vm-test/guest-tools.txt`).
