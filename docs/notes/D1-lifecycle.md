# Factory reset and controlled updates (PLAN 3.1, 3.2)

## How a restore actually lands on the next boot

Omarchy boots Limine UKIs whose kernel command line pins `rootflags=subvol=@`.
Whatever subvolume is named `@` at the btrfs top level is the one that boots.
`snapper rollback` only changes the btrfs *default* subvolume, so on this layout
it would change nothing. The installer's factory snapshot is not a snapper
snapshot either: `create_factory_snapshot` makes a read-only top-level
subvolume `@factory`, outside `.snapshots`.

Spawn Point therefore restores the same way Omarchy's own
`omarchy-system-factory-reset` does, and the same way limine-snapper-sync does
with its configured `RESTORE_METHOD=replace`:

1. Clone the source (`@factory`, or the pre-update snapper snapshot
   `@/.snapshots/N/snapshot`) into a writable `@spawn-next`.
2. Edit it: Wi-Fi profiles, plus a marker for the first boot.
3. Rebuild the boot files from inside it (`chroot @spawn-next limine-update`,
   with the ESP and `/proc /sys /dev /run` bound in), so the UKI's kernel
   matches that root's `/usr/lib/modules`. Then check every blake2b hash in this
   machine's `limine.conf` entry. Before the rebuild, the ESP's `limine.conf`,
   `EFI/Linux`, `EFI/limine` and `EFI/BOOT` are copied, and they are put back if
   anything fails.
4. Rename `@` to `@spawn-old-<time>` and `@spawn-next` to `@`, then reboot.
   limine-snapper-sync is runtime-masked during this, as Omarchy's reset does,
   and unmasked again if the attempt fails.
5. On the first boot, `spawn-factory-reset-finish.service` runs early, before
   swap and the display manager. It moves the `/swap` subvolume (and, after a
   rollback, `/.snapshots`) from the old root into the new one, deletes the old
   root, and recreates `/.snapshots` after a factory reset. After a factory
   reset it also rebuilds the kiosk home.

## Factory reset (Settings → System → reset console)

The overlay starts one of these units, after its two confirmations:

- `spawn-factory-reset@keep-wifi.service` keeps the Wi-Fi profiles and the
  Spawn sign-in.
- `spawn-factory-reset@full.service` keeps neither.

Both return the root filesystem (packages, `/etc`, `/opt/spawn`) to its state at
install, and rebuild `/home/spawn` from a copy taken at install. Settings made
in the kiosk (controller, display and so on) are removed.

- **Wi-Fi:** every Wi-Fi-type profile in `/etc/NetworkManager/system-connections`
  is carried over. That includes `spawn-wifi-*` and networks joined from the menu,
  which NetworkManager names after the SSID. Profiles keep mode 0600 and root
  ownership. `full` also removes the installer's Wi-Fi profile from the factory
  copy. Ethernet profiles are left alone.
- **Spawn sign-in:** this is Electron's userData directory,
  `~/.config/@spawn/desktop` (taken from the package name; see "Unverified").
  `~/.config/Spawn`, `~/.config/spawn-desktop` and `~/.local/share/keyrings` are
  kept too, if they exist.
- **Not touched:** the administrator's home, `/var/log` and the pacman cache.
  These are separate subvolumes.
- **Refusals:** the reset refuses, and changes nothing, if `@factory` is
  missing, if it is not read-only, if root is not on `subvol=@`, if the factory
  root has no `limine-update`, or if another update or reset is running. The
  overlay sees `state: "refused"` with a message.

Status is written to `/run/spawn-point/factory-reset.json` as
`{state: starting|staging|rebooting|refused|error, mode, message, error, wifi_kept, updated_at}`.

## Updates

> Since 2026-12-02 Spawn follows its official feed by default and Spawn Point's own files update from signed releases; see L-ota-updates.md. `SPAWN_MANIFEST_URL` below still pins Spawn when set.

All settings live in `/etc/spawn-point/update.conf`. This file is optional, and
the owner creates it as root. It uses `KEY=value` lines and is parsed, never
sourced:

```
# Pinned Spawn release manifest, same shape as spawn-release.json:
#   {"url": "https://…/Spawn-X.Y.Z.AppImage", "version": "X.Y.Z", "sha256": "<64 hex>"}
SPAWN_MANIFEST_URL="https://example.org/spawn-point/spawn-release.json"
SYSTEM_UPDATES=yes          # weekly pacman -Syu
AUTO_APPLY_SPAWN=yes        # the weekly timer also installs a staged Spawn
HEALTH_TIMEOUT_MINUTES=10   # an update boot must reach the Spawn session within this
HEALTH_STABLE_SECONDS=30    # ...and stay there this long
SPAWN_START_SECONDS=90      # a new Spawn must be running this soon, or it is reverted
```

With no `SPAWN_MANIFEST_URL` (the default), checks report "no update source
configured" and Spawn is never changed. Only `https://` URLs are accepted, for
the manifest and for the AppImage.

- **`spawn-update-check.service`** (from the menu) downloads the manifest and,
  if it names a newer version, downloads the AppImage to
  `/var/lib/spawn-point/update/staging`, which is root-only. It verifies the
  sha256. A file that fails is kept as `Spawn.AppImage.rejected` and nothing is
  installed. The check then extracts the AppImage the way the payload does
  (`--appimage-extract`), but as `nobody` (`setpriv`) in an unguessable
  directory. It sets the tree to root ownership with `chrome-sandbox` at 4755,
  then applies the same structural checks as `prepare.py`. The check also refuses
  a release whose `app.asar` reports a different version, and one that ships
  `resources/package-type`. The result is staged as `/opt/spawn.new`. Pending
  system updates are counted with `checkupdates`, which uses a private copy of
  the sync database.
- **`spawn-update-apply.service`** (from the menu) swaps `/opt/spawn.new` and
  `/opt/spawn` atomically (`renameat2(RENAME_EXCHANGE)`). The replaced release
  is kept as `/opt/spawn.prev`, and the kiosk's `spawn-app.service` is restarted.
  If Spawn does not stay running within `SPAWN_START_SECONDS`, the old release is
  swapped back once, and that version is not offered again. For system updates,
  apply takes `snapper -c root create --type pre`, arms the boot-health check,
  runs `pacman -Syu --noconfirm`, and then takes the matching post snapshot. The
  status then reports `system.rebootRequired: true`. Updates do not reboot on
  their own unless auto restart is on (see L-ota-updates.md, automatic switches).
- **`spawn-update-auto.timer`** runs check and apply every Sunday at 04:00, with
  up to an hour of random delay. It is persistent, so a missed run happens later.
- **Owner rollback of Spawn:** run
  `sudo /usr/local/lib/spawn-kiosk/spawn-update rollback-spawn` as the
  administrator. It swaps `/opt/spawn.prev` back in.

### Boot health and why it cannot loop

The apply step writes the marker `/var/lib/spawn-point/update/health-pending.json`
(the pre-snapshot number, the boot ID of the boot that ran the update, and the
upgrade set). On the next boot, `spawn-update-health.service` waits for the
kiosk user's active local session with `spawn-app.service` running. If that
happens, the marker is removed. If it doesn't happen within the timeout:

1. Before anything else changes, it writes `rollback_attempted` into the marker
   and syncs it to disk. A marker that carries this flag never starts another
   rollback; it only reports an error for the owner.
2. It restores the pre-update snapshot, using the swap described above, and
   reboots.
3. The restored root was snapshotted *before* the marker existed, so it has no
   marker and nothing to check. A system-hold record is written into it.
   Updates with the same package set are skipped until the repositories offer
   different versions.

The result is at most one automatic rollback per update, and a restored system
never re-runs the same failing upgrade.

This check cannot catch a kernel or initramfs that fails before userspace
starts. For that case, the Limine "Snapshots" boot menu (limine-snapper-sync)
remains the manual recovery.

Status is written to `/run/spawn-point/update.json` as
`{state, message, error, notice, spawn:{current, available, staged, source}, system:{pending, held, rebootRequired, rollback}, updated_at}`.
The `state` field takes one of these values: `checking`, `downloading`,
`staging`, `idle`, `applying`, `updating-system`, `done`, `verifying`,
`rolling-back`, `rebooting`, or `error`.

### Spawn's built-in updater

Spawn 0.7.49 bundles electron-updater 6.8.9, and its `resources/app-update.yml`
names the generic feed `https://spawnfile.io/desktop/releases`. On Linux,
electron-updater uses `AppImageUpdater`, and `isUpdaterActive()` returns false
unless `APPIMAGE` is set. `spawn-launch` sets only `APPDIR`, so
`checkForUpdates()` resolves `null`. Spawn's own code then reports
`unsupported-install` and stops: nothing is downloaded and nothing is written to
`/opt/spawn`. (Even if it ran, the AppImage updater replaces the `$APPIMAGE`
file, and `/opt/spawn` is root-owned.) The only remaining risk is a release that
ships `resources/package-type`, which would switch it to the deb/rpm/pacman
updaters. The updater refuses such a release. Recommendation for `spawn-launch`
(agent B's file): add `unset APPIMAGE` as a belt-and-braces guard.

## Polkit

`10-spawn-lifecycle.rules` returns `polkit.Result.YES` only when all of these
hold: the action is `org.freedesktop.systemd1.manage-units`,
`action.lookup("verb") === "start"`, `action.lookup("unit")` is one of the four
units (the two factory-reset instances, `spawn-update-check` and
`spawn-update-apply`), and the request comes from the active local `spawn`
session, checked the same way as in 00. For anything else, including a failed
session check, it returns nothing. It never returns NO.

This fits the integrator's chain:

- `00-spawn-kiosk.rules` hands manage-units on.
- The 1x feature rules (10 lifecycle, 11 diagnostics) grant only their own units.
- `99-spawn-kiosk-deny.rules` returns NO for `spawn`.

Because 10 stays silent on anything it does not grant, D2's
`spawn-diagnostics.service` is still reachable. `tests/lifecycle_test.py` checks
the rule on its own (YES or nothing) and in a simulated 00/10/11/99 chain:

- my four units are allowed;
- diagnostics passes through to 11;
- stop, restart, other units, unknown template instances and
  inactive/remote/no-session requests are denied by 99.

11 and 99 are simulated from the agreed contract, and so is 00's hand-off when
this copy still has the old 00.

## Unverified (needs a VM or hardware)

- A real reset and a real rollback end to end: the btrfs renames while `@` is
  mounted, `limine-update` in the chroot, the Limine hash format, and booting the
  rebuilt UKI. This includes encrypted installs.
- Moving the `/swap` and `/.snapshots` subvolumes into the new root on the first
  boot, and limine-snapper-sync pruning stale snapshot entries afterwards.
- Electron's userData path (`~/.config/@spawn/desktop`) and whether the sign-in
  survives a keep-wifi reset.
- Whether the `--appimage-extract` runtime works under `setpriv` as `nobody` on
  the target.
- systemd ordering of the finish unit, and the health service's detection of the
  Spawn session (`systemctl --user --machine=spawn@.host`).
- Running `pacman -Syu --noconfirm` against live Omarchy repositories.

No extra packages are needed. `btrfs-progs`, `snapper`, `limine-snapper-sync`,
`pacman-contrib` (`checkupdates`), `util-linux` (`setpriv`) and `curl` are
already in the Omarchy base.
