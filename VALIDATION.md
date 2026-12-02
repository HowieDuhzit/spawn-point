# Validation — 2026-10-24

Built ISO: `output/omarchy-spawn-kiosk.iso` (6,918,176,768 bytes).

SHA-256: `6a23350213bfc19e708ac02578cfea95784e862a15dc783835f220e14b4c5a23`.

The official builder completed with the pinned local Omarchy sources. The ISO checksum and ten critical embedded files match the prepared profile. QML rendering/navigation/confirmation tests and the payload corruption regression test pass.

A fresh UEFI QEMU install completed and rebooted into the installed system. The final acceptance run passed 11 assertions, including all 104 deployed file hashes, the restricted account, native process startup, Hyprland parsing, xpad availability, and **actual reboot and poweroff through the QuickShell IPC callback and logind/polkit**. Tests did not send power commands to the host.

Runtime fullscreen is explicitly **pending**: Spawn created no client window with QEMU's unaccelerated virtio GPU. Destination hardware must still pass native-window fullscreen, GPU/WebGPU acceleration, real controller and game acceptance. Legacy BIOS was included by upstream but only UEFI was boot-tested.

Full record: `output/build-receipt.json`. VM evidence: `/home/howie/spawn-kiosk-iso/upstream/test-runs/omarchy-spawn-kiosk-integration/runs/20261024-222740-spawn-kiosk[0m`. Final log: `logs/iso-smoke-acceptance.log`.

During the build and VM validation, no host configuration changes, package installations, physical disk flashes, or Git commits were performed.

## Subsequent USB flash

At the user’s explicit request, the 32 GB SanDisk Cruzer Glide was overwritten with the ISO. Caligula input-checksum and full read-back verification completed successfully (exit 0). Its detected label is `OMARCHY_202610`. The USB was unmounted and powered off safely. Internal NVMe drives were not modified. See `output/flash-receipt.json`.

## Installed desktop VM follow-up — 2026-12-01

See `vm-desktop-test/README.md`. This older installed guest now starts via `start-hyprland`, maps native Spawn fullscreen (state 2), and renders the branded power overlay. Guest screenshots are clear after disabling experimental Venus in favor of standard VirGL. The user-reported host-window corruption still needs visual confirmation after that change. Full WebGPU/game acceleration remains unverified. Existing ISO/USB artifacts were not rebuilt with the launcher/fullscreen corrections; current overlay source has additional later changes not deployed in this VM.

## OpenCode hardware setup rebuild — 2026-12-01

New image: `output/spawn-point.iso`, 7,504,590,848 bytes; SHA256 `a7a3b67b168a369b20ac15317ae925efc3809ee5b191c99d9de6012ad2df00cf`. Official build finished; 14 critical embedded files match the profile, and target OpenCode manifest/archive are present for offline installation. All build checks passed; seven hardware-policy tests passed separately. OpenCode 2.4.3 installed in the existing VM, configuration loaded and three services completed. Its default-model request returned Free usage limit reached; profile remained balanced. No successful AI tuning or GPU/game benchmark is claimed. The old USB was not reflashed. The image retains Spawn 0.7.49; candidate 0.7.122 was inspected separately for the Spawn 7 review, not deployed. See docs/notes/H-hardware-optimization.md and I-spawn-7-compatibility.md.

The rebuilt ISO subsequently booted via UEFI to the Spawn Point installer splash in a diskless QEMU test (`vm-iso-boot-check/boot.png`). That test VM was stopped; it had no installable disks. A fresh full install of this rebuilt ISO was not run.

## Spawn 0.7.122 and native account flow

The current `output/spawn-point.iso` has SHA-256 `ca3b7e8c1ed8793fa8fb65b8a817653f0ff3e63fdf2b3786868923199d6ecb8a`. The package builder finished, the checksum passed, and 20 critical embedded files match the prepared profile. A clean UEFI QEMU installation rebooted directly into native Spawn. Evidence: `tests/kiosk-vm/work/runs/20261201-123731/success-install-first-boot.png` and `logs/signin-fresh-install.log`.

The account flow reached Google's credential screen from Spawn's sign-in sheet. Cancel and an unauthenticated `spawn://` return closed the browser pane. A signed-in Google session still requires owner testing. Synthetic audio capture, output switching, recorder timeout, button delivery, cache preservation and HTTP recovery passed. Physical graphics, controller axes, actual voice with a headset and multiplayer rejoin remain unverified. See `docs/notes/J-native-health-acceptance.md` and `docs/notes/K-native-signin.md`.

## Over-the-air updates — 2026-12-02

Repository: https://github.com/HowieDuhzit/spawn-point. Spawn Point OTA releases v1.0.0–v1.0.4 are published as signed GitHub releases.

A VM installed from the ISO and pointed at the live channel did the following:
- pulled, verified and installed each Spawn Point release, three of which fixed bugs this run exposed in the updater;
- upgraded system packages under snapper;
- restarted, and passed the boot-health check;
- installed Spawn 0.7.123 from Spawn's official feed.

Details: docs/notes/L-ota-updates.md.
