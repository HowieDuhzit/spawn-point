# Spawn 7 client, GPU, audio, controller and network acceptance

## Native client

The build pins official Spawn desktop **0.7.122 / Electron 45.3.0**, independently of the engine generation. SHA256 `cbbe324c3f44f2f8c08c62b3b2bdabf1aca3a5547975d98c11f02de28aed9559`; the official SHA512 manifest was also verified. The build and updater accept both known window classes and require a regular native ELF `spawn-desktop-bin` when the launcher is a script. The wrapper is retained for upstream's controller/Steam-preload handling, while AppRun's sandbox-disable fallback is bypassed. Extracted directories are made traversable by the kiosk account; the sandbox helper remains root-owned 4755. Vendor-specific GPU switches remain the app's responsibility.

## Owner-started GPU diagnostic

From the installed owner's administrative account:

```bash
sudo spawn-health gpu --seconds 60 --warmup 20
# Or open a specific public game before the warmup:
sudo spawn-health gpu --seconds 60 --warmup 20 --url https://www.spawn.co/@retro/underground-warfare
sudo cat /var/lib/spawn-point/health/gpu.json
```

The command restarts Spawn with a temporary loopback-only random debugging port. After the warmup, actively play the game for the requested interval. It reads Spawn's own adapter report and makes a WebGPU device/buffer submission through the native application's Chromium backend. Software adapter names and fallback flags explicitly fail physical-GPU confirmation; VMs never pass that confirmation. The report includes WebGPU features/limits and Chromium GPU feature status.

Chromium compositor draw markers provide p50/p95/p99 **presentation intervals on one compositor track**. They are not the engine's simulation FPS, GPU timestamp duration or input latency. Trace JSON is parsed incrementally, discarding unrelated events. NVIDIA/AMD temperature, VRAM and utilization telemetry is sampled when the driver exposes it; unavailable telemetry stays unavailable, never zero. A game iframe count and controller samples help identify the workload, but `gameplay_verified` stays false: the owner must independently confirm actual gameplay. Menu/home rendering is not a representative-game benchmark. No raw trace, cookies, request bodies or page contents are saved.

The worker runs as `spawn`; only the owner can create the expiring root-owned enable marker. Agent/kiosk power policies do not allow starting this operation. Normal completion and error paths remove the marker, restart the app without debugging and remove DevToolsActivePort. An independent transient systemd cleanup timer covers abrupt termination of the owner command. Results are private to the owner under `/var/lib/spawn-point/health`. No Chromium sandbox-disable flag is added.

## Microphone and headset

Super+Escape → Settings → Audio:

1. Select the desired physical microphone and output headset. Check mute and volume explicitly.
2. Select **record microphone test** and speak for four seconds.
3. Select **play test through selected output**. Confirm the sample is heard on that output.
4. Change to another output/headset and repeat playback. Select **delete test recording** afterwards.

The test never unmutes an input automatically. It records only on explicit selection, stores a private WAV under the user's volatile runtime directory, and plays only on a separate explicit action. A signal reading proves capture data exists, not that it came from a real microphone: selecting an output monitor can capture system sound. Muted/silent inputs report no signal. Physical acceptance must include speech, physical headset changes and Bluetooth reconnect; synthetic PipeWire nodes cannot certify those.

## Controllers

Guide opens the OS menu. **L3+R3** switches between pointer mode for Spawn's interface and raw game mode. Automatic switching ships **off** because the client opens controllers in its menus too; an open file handle cannot reliably distinguish gameplay. In raw mode, the diagnostic records Gamepad API discovery, button presses and maximum axis movement. Test actual movement, actions, menu return, reconnect and audio/controller use together on the destination. The broker's existing synthetic tests cover mode changes, no stuck keys, Guide, remaps and menu navigation. Do not grant all keyboards or hidraw devices to the kiosk.

## Cache and reconnection policy

Normal boots, launcher restarts, app upgrades and rollbacks retain `/home/spawn/.config/@spawn/desktop` and normal per-user caches. No zero-sized cache, incognito, temporary profile or automatic cache purge is added. Factory reset and explicit sign-out remain deliberate destructive operations. App-managed cache eviction and format migration remain under Chromium's control; the OS does not promise permanent retention of every cache file.

The diagnostic records online/offline events and checks HTTP reachability afterwards, without saving URLs or account data. VM acceptance toggles only QEMU's guest NIC and always restores it. A surviving renderer context, working HTTP and a retained cache canary prove those narrow recovery paths. They do not prove multiplayer session restoration, offline cold start or fully offline operation. Test those manually in representative Spawn 7 games on the real connection.

## Acceptance evidence

- Pure policy/layout/audio-level/streaming tests: `tests/health_test.py`.
- Existing controller, lifecycle, browser/link and payload suites continue to run in `--validate`; lifecycle tests now assert cache survival through app apply and rollback.
- VM synthetic audio capture, output switch and actual playback passed; original defaults restored and sample cleared (`logs/vm-audio-acceptance.log`).
- Native VM GPU diagnostic detected SwiftShader and did not claim physical acceleration. Physical GPU/temperature/VRAM and real gameplay acceptance remain pending.
- Physical microphone/headset/Bluetooth/Xbox testing remains pending; no host device was passed through or reconfigured.

Final combined VM evidence: `vm-desktop-test/spawn7-health-acceptance.json` records a five-second NIC interruption, offline and online events, recovered HTTP, surviving renderer context, one game iframe and synthetic standard-gamepad buttons 0/6. Analog axes remained zero and are **not** accepted as tested. Compositor intervals are recorded, but this software-rendered automated game view is not representative physical gameplay. Debugging marker/port were removed. The controller's prior pointer mode and output volume were restored after removing the synthetic pad.
