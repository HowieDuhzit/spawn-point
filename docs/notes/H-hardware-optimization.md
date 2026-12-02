# Hardware setup and OpenCode review

OpenCode is preinstalled through the Arch/Omarchy package channel. No provider credentials, model ID or personal configuration are embedded in the ISO. The reviewer calls `opencode run --standalone --agent spawn-hardware` without `--model`, using OpenCode's default for its isolated account. OpenCode 2.x is required for this permissions configuration; other major versions record `unsupported-opencode` and make no changes.

Omarchy's existing installer selects supported GPU drivers, matching NVIDIA DKMS/userspace/kernel headers, firmware and microcode. The added setup runs once on the **installed system's first boot**, after those drivers can load; a chroot cannot prove live GPU acceleration. It does not replace upstream driver selection.

The profile service collects a small hardware inventory: CPU model/count, memory, kernel, GPU vendor/device IDs and loaded drivers, graphics package versions, render-node count, CPU temperatures where supported, virtualization, AC state and advertised power profiles. It omits hostnames, serials, MACs, UUIDs, account data and logs. That curated inventory is sent to the default model. The AI review runs as `spawn-tuner`, with no administrative groups, a read-only system view, private devices and no permitted agent tools. State lives in `/var/lib/spawn-point/hardware/ai`. It cannot edit system settings or issue shell commands.

Only a validated proposal can reach the root apply service. Its entire automatic-change interface is `keep`, `balanced` or `performance`, using the existing power-profiles daemon. The profile must be advertised by that machine; performance additionally requires physical hardware, confirmed AC power and supported CPU telemetry at or below 70 °C, checked again immediately before applying. Failed profile changes attempt to restore the previous supported profile. No driver replacement, boot/kernel flags, overclock, thermal-limit changes, Chromium sandbox changes or arbitrary model-generated commands are applied. A cool idle reading is not a sustained-load guarantee; no benchmark improvement is claimed.

A missing model, exhausted free allowance, offline network, timeout or malformed proposal leaves the current profile intact. The attempt finishes once rather than repeatedly calling a remote model on every boot. The kiosk can start independently; review is bounded to four minutes and does not gate the installer or kiosk services. Root-readable report and public status:

```bash
cat /var/lib/spawn-point/hardware/hardware.json
spawn-optimize --status
sudo spawn-optimize --retry
```

`--retry` explicitly requests another bounded default-model attempt. To connect a provider later, the owner can run OpenCode authentication as the isolated reviewer account, with its own HOME and working directory (never copy the developer machine's credentials into an image):

```bash
sudo -u spawn-tuner env HOME=/var/lib/spawn-point/hardware/ai \
  XDG_CONFIG_HOME=/var/lib/spawn-point/hardware/ai/.config \
  XDG_DATA_HOME=/var/lib/spawn-point/hardware/ai/.local/share \
  XDG_CACHE_HOME=/var/lib/spawn-point/hardware/ai/.cache \
  sh -c 'cd /usr/local/share/spawn-kiosk/hardware && exec opencode auth login'
```

This is an owner-only maintenance workflow. The unauthenticated kiosk account cannot launch the optimizer's services or access provider credentials. If an owner wants to restore the recorded previous profile, inspect `status.json` and run `sudo powerprofilesctl set balanced` (or its recorded supported previous profile).

## Validation on 2026-12-01

Seven pure policy tests exercise eligible/unsupported profiles, VM/hot/battery/no-telemetry rejection, malformed/command-containing proposals, fresh telemetry before application, rollback attempt, default-model selection and quota failure. The signed Arch `opencode 2.4.3-1` package installed successfully **inside the isolated VM**. All three systemd services completed. OpenCode loaded the configuration and attempted its default model; it returned `Free usage limit reached`. The profile remained balanced and status requested owner review. No successful AI recommendation, physical-hardware tuning, representative game benchmark or full WebGPU acceleration is claimed.

Sources checked 2026-12-01: [Arch package](https://archlinux.org/packages/extra/x86_64/opencode/), [OpenCode automation](https://opencode.ai/docs/cli/commands/), [V2 permissions](https://opencode.ai/docs/permissions/).
