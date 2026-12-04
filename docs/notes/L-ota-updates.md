# Over-the-air updates (Settings → Updates)

A console pulls three kinds of update. All three show on one menu page.

| What | Where from | How it's trusted | How it's applied |
|---|---|---|---|
| **Spawn** (the app) | Spawn's own feed, `https://spawnfile.io/desktop/releases/latest-linux.yml` | the feed's SHA-512 for the AppImage, served from the feed's own https host | atomic swap of `/opt/spawn`, Spawn restarts, reverted if it doesn't stay running |
| **Spawn Point** (menu, broker, scripts, units, configs) | this project's GitHub releases | minisign signature by the release key baked into the console | files installed under one snapper pre-snapshot; boot-health rollback |
| **System** (Omarchy and Arch packages) | the configured pacman repos | pacman's package signatures | `pacman -Syu` under the same pre-snapshot; boot-health rollback |

## On the console

**Settings → Updates** shows:
- the installed and available versions of Spawn and Spawn Point;
- the number of pending system packages;
- **check for updates** and **install updates**;
- **restart to finish**, after an update that needs a reboot. It arms first and needs a second press.

A toast says "updates are ready" when the background check finds something. About shows the Spawn Point version.

**Background behaviour:**
- `spawn-update-check.timer` checks 10 minutes after boot and every 6 hours after that. It downloads, verifies and stages what it finds, but installs nothing.
- `spawn-update-auto.timer` installs on Sunday at 04:00, with up to an hour of random delay.

**Automatic switches** (Settings → Updates, 1.0.13): auto download (default on), auto install (on), auto restart (off). Each menu switch starts `spawn-update-set@<download|install|restart>-<on|off>.service` (polkit allows exactly those six), which runs `spawn-update set` and stores only that choice in `/var/lib/spawn-point/update-prefs.json` (root-owned, 0644 so the menu can read it). A choice made in the menu wins; otherwise `AUTO_DOWNLOAD` / `AUTO_INSTALL` / `AUTO_RESTART` in update.conf apply, then the defaults. Effects:
- download off: `check` (timer and menu) reports versions without staging; `apply` runs a downloading check first.
- install off: the weekly run only checks.
- restart on: `apply` reboots after it installed into the root (packages or Spawn Point) with no errors, so the boot-health check runs. A failed install is left for someone to look at.

**Install order** (`spawn-update apply`):
1. A staged Spawn is swapped in and restarted.
2. Then one snapper pre-snapshot is taken, and the boot-health marker is armed with both the package set and the Spawn Point version.
3. The Spawn Point files land.
4. `pacman -Syu` runs.

If the next boot doesn't reach a running Spawn session, the console restores the snapshot once and holds that Spawn Point release and that package set. A newer release, or newer packages, are tried normally. See D1-lifecycle.md for the rollback mechanism.

## Branches: main and dev (1.0.14)

Settings → Updates → developer → **update branch** picks which Spawn Point branch a console follows. It starts `spawn-update-set@channel-main|channel-dev.service`, which stores `channel` in `update-prefs.json` and runs a check.
- **main**: `POINT_FEED_URL`, the latest GitHub release (`v<VERSION>`).
- **dev**: `POINT_DEV_FEED_URL`, the rolling GitHub pre-release tagged `dev`. Built from the `dev` git branch with `scripts/make-ota.py build --channel dev`, version `<VERSION>-dev.<UTC YYYYMMDDHHMM>`, signed with the same key.
- The signed manifest and the bundle's release.json both carry `channel`. A feed serving the other branch's release, or a bundle naming another branch, is refused. A manifest without `channel` is main (releases up to 1.0.13).
- Within one branch an older version is never installed (`X.Y.Z-dev.N` sorts before `X.Y.Z`). Moving to the other branch installs its current release whatever the version, and the files the old branch had and the new one doesn't are removed as usual.
- release.json on the console records the installed `channel`; a staged bundle from the other branch is never installed.

Publishing a dev build (from the `dev` branch):
```
./scripts/make-ota.py build --channel dev --repo HowieDuhzit/spawn-point --key <(op document get "Spawn Point OTA signing key" --vault Private)
gh release delete dev --cleanup-tag --yes   # if one exists
gh release create dev --prerelease --target dev --title "Spawn Point dev" output/ota/spawn-point-<v>.tar.xz output/ota/spawn-point-ota.json output/ota/spawn-point-ota.json.minisig
```
A pre-release never becomes "latest", so main consoles never see it.

## Overrides in `/etc/spawn-point/update.conf` (optional, root-owned)

```
SPAWN_MANIFEST_URL="https://…/spawn-release.json"   # pin Spawn to your own manifest instead of the feed
SPAWN_FEED_URL=                                     # empty: never update Spawn
POINT_FEED_URL="https://…/spawn-point-ota.json"     # another Spawn Point channel
POINT_DEV_FEED_URL="https://…/spawn-point-ota.json" # another dev branch feed
POINT_UPDATES=no                                    # never update Spawn Point
SYSTEM_UPDATES=no                                   # never run pacman
AUTO_APPLY_SPAWN=no                                 # Sunday run stages Spawn but leaves installing to the menu
AUTO_DOWNLOAD=no                                    # default for the menu's auto download switch
AUTO_INSTALL=no                                     # default for auto install
AUTO_RESTART=yes                                    # default for auto restart
```

## Publishing a Spawn Point release

The first time:
- `scripts/make-ota.py keygen` writes the secret key to `~/.config/spawn-point/ota.key` (mode 0600, outside the project) and the public key to `ota/minisign.pub`.
- `scripts/make-ota.py channel OWNER/REPO` writes `ota/channel.conf`.

Both files are baked into the next ISO build, and into every bundle.

Each release:
```
echo 1.0.1 > VERSION
./build-spawn-iso.sh --validate
scripts/make-ota.py build --repo OWNER/REPO --key <(op document get "Spawn Point OTA signing key" --vault Private)
gh release create v1.0.1 output/ota/* --repo OWNER/REPO --title "Spawn Point 1.0.1"
```

Consoles fetch `releases/latest/download/spawn-point-ota.json` and its `.minisig`, and verify the signature with `minisign -V`. They take only a version newer than the one installed, so a replayed older release is ignored. Next they download the bundle the manifest names (pinned to its `v<version>` release), check its SHA-256, and validate the bundle:
- every entry is a plain file or directory;
- every path is under the allowed prefixes;
- no file is setuid and no file is group/other-writable;
- each file matches its hash in `release.json`.

Files the previous release had and this one doesn't are removed. `ota/post-install.sh`, if it exists, ships in the bundle and runs as root after the files land. It must be idempotent.

The CI workflow does the build-and-publish on a `v<VERSION>` tag, given the `SPAWN_OTA_KEY` secret.

**Key handling:**
- This project's key is kept only in 1Password (Private vault, Document "Spawn Point OTA signing key"); it is not on the build machine's disk.
- Back up `ota.key` offline. Losing it means existing consoles can only be updated by reflashing.
- Leaking it lets anyone push code that runs as root on every console. Never commit it, and never put it in the vault.
- To rotate, ship the new `ota/minisign.pub` in a release signed by the old key.

## Not covered over the air

These only change with a reflash:
- the installer;
- the boot splash;
- `configure-target.sh` and the `target.d` install snippets, which run once at install. Use `post-install.sh` for migrations.

Overlay files must stay under `POINT_PREFIXES` in `spawn-update`. The build refuses an overlay file outside them.

## Verified, and not yet verified

**Verified offline:**
- `lifecycle_test` covers feed parsing, rejection of a SHA-512 mismatch and of off-host URLs, and the stage-and-apply flow.
- Spawn Point bundles are rejected when they are unsigned, altered, out of area, contain a symlink or a `..` path, are setuid, or don't match their version.
- Install, removal of dropped files and the hook all run inside one snapshot.
- Older releases are refused, and a rollback holds the release.
- The status stays correct when pacman fails after Spawn Point installed.
- Pinned in tests:
  - pacman runs with the Omarchy marker and pulls the keyring first;
  - `--machine` is never used, and the kiosk user manager is reached as that user;
  - an extracted 0700 tree is opened up.
- Mutation checks: removing the signature check, the area check, or the permission fix each makes the test fail.
- `menu_smoke` covers the Updates page and the arming of the restart.
- `links_test` covers the launcher adopting a relaunched Spawn, `--stop`, and warm hand-off to a relaunched copy.
- Signatures from `make-ota.py` verify with real minisign 0.12, run in a container, and a tampered manifest fails.

**Verified end to end in the VM** (2026-12-02), on an install from the ISO against the live GitHub channel and Spawn's live feed:
- **Check:** the channel was fetched, its signature verified by the console's own minisign, and the release reported as up to date. Spawn 0.7.123 was downloaded from the official feed, matched its SHA-512, was extracted as `nobody`, and was staged.
- **Spawn Point:** releases 1.0.1 → 1.0.2 → 1.0.3 → 1.0.4 were pulled and installed. In each case the release that fixed a bug was delivered by the updater that still had that bug.
- **System:** 11 packages were upgraded under a snapper pre/post pair.
- **Restart and health:** after the restart, the boot-health check reported "update verified" and removed its marker.
- **Spawn 0.7.123:** swapped in and stayed up after relaunching itself onto software rendering, with 0 unit restarts.

That run found three bugs in the original Spawn updater. All three are fixed in 1.0.2–1.0.4:
1. **The probe couldn't reach the kiosk user's systemd.** `systemctl --user --machine=spawn@.host` needs systemd-machined, which isn't running on the image. Every new Spawn was reverted, and every boot after a system update would have rolled back.
2. **An OTA-installed Spawn was unreadable.** AppImage extraction left `/opt/spawn` at mode 0700, so the kiosk user couldn't open it.
3. **pacman was blocked.** Omarchy's pacman guard refuses a bare `-Syu`. Upgrades now carry `OMARCHY_UPDATE_PACMAN=1`, the marker `omarchy-update-pacman` uses, and refresh the keyring first. `omarchy migrate` (desktop-user migrations) is deliberately not run: the kiosk doesn't use Omarchy's desktop config.

It also found an interaction between Spawn and our unit. Spawn's `app.relaunch()` moves the relaunched copy into its own scope, outside `spawn-app.service`. `spawn-launch` now adopts and waits on that copy, and the unit's stop also stops those scopes.

**Not yet verified:** a real install on hardware, with a real GPU, real Wi-Fi and a full health rollback on real hardware. In the VM, the rollback path is covered by `lifecycle_test`, not by a real failed boot.

## CI

The `build-iso` workflow is **disabled** on GitHub until a self-hosted runner exists; otherwise every tag would leave a job queued. Releases are published from the build machine with `make-ota.py build` and `gh release create`, as above.
