# Links, offline first boot and the kiosk browser (agent B: 1.3 backend, 1.4, 4.1)

README text for the integrator to merge. Dated 2026-10-28, against Spawn 0.7.49 (Electron 43.8.0).

## Spawn links open the app (1.4)

`spawn-open-link` (the kiosk's `x-scheme-handler/spawn` handler) and `spawn-browser` (its http/https handler) are thin bash launchers around one module, `/usr/local/share/spawn-kiosk/browser/spawn_links.py`. URLs only ever travel as argv elements. Nothing passes them through a shell.

**What counts as a Spawn link.** It is either a `spawn://` deep link or a page on `https://www.spawn.co` / `https://spawn.co` (http is also accepted). Validation is strict:
- ASCII only, 2 KiB at most, no whitespace, control characters or backslash, and RFC 3986 characters only.
- No userinfo, no port, no percent-encoded host, no trailing dot, no IDN or punycode lookalike.
- No dot segments (encoded or plain) and no empty segments.
- No encoded control characters.

So `spawn.co.evil.com`, `evilspawn.co`, `https://spawn.co@evil.com/`, `javascript:`, `data:`, `file:`, embedded newlines and anything over 2 KiB are all rejected (exit 2). Stored files (`/cdn/`, `/magic/`, matching the app's `isStoredFileUrl`, also checked in decoded form) are not Spawn pages and stay in the browser.

**Conversion.** `https://www.spawn.co/play/abc?x=1` becomes `spawn://play/abc?x=1`. The app's `resolveDeepLinkDestination` resolves that to `/play/abc?x=1` on `https://www.spawn.co`. A first segment that starts with `@` (user and game pages, `/@user/game`) is encoded as `%40`. Otherwise WHATWG URL parsing would read `spawn://@user/game` as userinfo and the app would open `/user/game`. All the accepted forms in the tests were checked against WHATWG `URL` (node), using the app's own expression.

**Only `spawn.co` and `www.spawn.co` are converted.** The app treats `next.spawn.co` and every `*.spawn.co` host as an in-app page, but a deep link always resolves on `https://www.spawn.co`. `https://next.spawn.co/x` or `https://kiln.spawn.co/x` would silently become a different page on www, so those hosts stay in the browser pane instead.

**Hand-off without a second Spawn.**
- *Warm:* if `spawn-app.service`'s MainPID is `/opt/spawn/spawn-desktop`, the app is past `spawn-launch`'s waits and holds its single-instance lock. `spawn-launch --forward <link>` then runs a second instance with the link. Electron passes the argv to the running app (`second-instance` → `findSpawnUrlInArgv`), and the second instance exits. If it hasn't exited after 20 s, it took the lock itself (a race with a dying app). It is killed and the cold path runs.
- *Cold* (first boot, a crash, a restart, or still waiting for the network): the link goes atomically into `$XDG_RUNTIME_DIR/spawn-point/pending-url` (directory 0700, file 0600, with a timestamp). Then `systemctl --user start --no-block spawn-app.service` runs, which does nothing if the unit is already starting. `spawn-launch` takes the file just before it execs Spawn, re-validates the link, drops it if it is more than 15 minutes old, deletes it and passes it as the last argument. Spawn then opens it through its stash path. A plain `start` is enough. A restart would only interrupt a launcher that is already going to pick the link up.
- A `spawn://` link (the sign-in pane handing back) also closes the pane. A page link doesn't.

**What `spawn-browser` does with Spawn pages.**
- A Spawn page URL that comes from anywhere *except* the app (the overlay, a test agent, `xdg-open` from a script) goes to the app.
- Spawn pages that *Spawn itself* sends to `xdg-open` stay in the pane. Spawn already navigates in-app pages internally. The only Spawn pages it sends out are the ones it means for a real browser: `/desktop-links` (its "prove links work" page), whatever the site passes to `openExternal`, and non-HTML responses. Bouncing those back would loop.
- `spawn-launch` exports `SPAWN_POINT_FROM_APP=1`. Spawn's `sanitizeChildEnv` keeps it, and `spawn-browser` strips it before Chromium starts.
- As a backstop, the same page bounced to the app twice within 30 s opens in the pane. `/desktop-links` always opens in the pane.

**Registration guard.** Before every launch, `spawn-launch` checks that `x-scheme-handler/spawn=spawn-desktop.desktop` is still in the kiosk's `~/.config/mimeapps.list` and restores it if not. Electron rewrites this entry through `xdg-mime`, using `CHROME_DESKTOP`.

**Admin desktop:** unchanged. It has no Spawn and no `spawn://` handler (kiosk-only).

## Offline first boot (1.3 backend)

`spawn-launch` still waits up to 30 s with `nm-online`. If the machine is still offline, it calls the overlay IPC `qs … ipc call console openPage wifi`, retrying about once a second for up to 2 minutes until the overlay answers `true`. The overlay starts at the same moment as the app. It then waits for NetworkManager (`nm-online`) and launches Spawn as soon as the machine is connected, closing the menu with `close`. It also launches Spawn straight away if the user closes the menu (`isOpen` returns false), so Spawn shows its own offline page. After 15 minutes it launches Spawn anyway. The Settings → Wi-Fi page itself is agent E's.

## Locked-down sign-in browser (4.1)

The kiosk browser is Arch's Chromium, run as `/usr/lib/chromium/chromium` (not the `/usr/bin/chromium` launcher, which also reads the user-writable `~/.config/chromium-flags.conf`). It runs under bubblewrap:

```
bwrap --dev-bind / / --ro-bind /usr/local/share/spawn-kiosk/browser/policies /etc/chromium/policies -- /usr/lib/chromium/chromium …
```

Only this process tree sees the kiosk policy directory as `/etc/chromium/policies`. **The system-wide `/etc/chromium/policies/managed/spawn-point.json` is gone**, and the target step `target.d/20-kiosk-browser.sh` deletes it from existing installs. So the admin account's Chromium carries no Spawn Point policy, and keeps Omarchy's own policies. The kiosk browser in turn no longer sees Omarchy's `omarchy.json` and `color.json`. `bubblewrap` (0.13.1) is in the offline mirror as a dependency of glycin, gnome-desktop and webkit2gtk. The target step creates the `/etc/chromium/policies` mount point if Omarchy didn't.

**Chromium's sandbox stays on.**
- Non-setuid bwrap runs Chromium in a user namespace with `no_new_privs` set, so the setuid `chrome-sandbox` cannot be used. Chromium prefers its user-namespace sandbox whenever it can create one, though, and bwrap doesn't block nested namespaces (we pass no `--disable-userns` and no seccomp filter).
- Checked on the build host with bwrap 0.13.1: `unshare --user --map-current-user --pid --net --mount` succeeds inside `bwrap --dev-bind / /`. Those are the namespaces Chromium's sandbox creates.
- No `--no-sandbox`-style flag is accepted; the module refuses them.
- Chromium itself was **not** run on the host. Verify in the VM (see below).

Policy (`browser/policies/managed/spawn-point-kiosk.json`):
- `URLBlocklist` is `*` plus explicit `file://*`, `chrome://*`, `chrome-untrusted://*`, `devtools://*` and `javascript://*`.
- `URLAllowlist` allows `accounts.google.com`, `accounts.youtube.com` (Google's SetSID step during sign-in), `spawn.co` and its subdomains, and `localhost` and `127.0.0.1` (tests).
- `URLAllowlist` also allows `spawn:*`. `URLBlocklist` `*` covers custom schemes too, so without it Chromium showed "This page is blocked. Your organization doesn't allow you to view this site" when Spawn's `/desktop-connect` page handed the finished sign-in to the app as a `spawn://` link (reported 2026-12-04; reproduced with headless Chromium under the kiosk policy: blocked without the entry, handed to `xdg-open` with it).
- `DeveloperToolsAvailability` 2, `DownloadRestrictions` 3, `AllowFileSelectionDialogs` false.
- Browser-level sign-in, sync, the password manager, incognito, guest and add-person are all off, and extension installs are blocked.
- The `AutoLaunchProtocolsFromOrigins` rule stays, so spawn.co can open `spawn://` with no prompt.

URL filters apply to navigations (top level and frames), not to subresources, so Google's static hosts don't need entries. Web links Spawn sends out to other sites (Discord, X and so on) now show Chromium's blocked page. That follows from 4.1's "Google sign-in and spawn.co only".

The WebGPU switches are unchanged. The 2.1 IME switches `--enable-wayland-ime --wayland-text-input-version=3` (from agent G) go in the marked extra-flags arrays in `spawn-browser` and `spawn-launch`.

## Open question: does Spawn's post-login step emit `spawn://`?

**Probably yes, by inference. Not proven.** From static reading of `app.asar` 0.7.49 and the vendored site HTML:
- The app has a "desktop links proof" with three roads: `launch`, `settings` and `sign-in`. The page calls `desktopLinks.proved()` and the app records the road as `sign-in`. That means sign-in, completed in the external browser, is one of the ways a desktop link reaches the app.
- On first launch the app opens `https://www.spawn.co/desktop-links` in the external browser so that page can fire `spawn://`.
- The site ships a `spawn-desktop-link-arrival` script. In a non-Electron tab with the `spawn_desktop_app=1` cookie, it redirects `/@…` pages to `/desktop-links?to=…`.
- The site's sign-in completion code itself isn't in the snapshots, so the exact URL it emits is unverified.

No pane URL watcher was built. If the VM round trip shows the pane only navigating to a spawn.co page, that watcher is the fallback.

## VM checks still to run (need the 1.1 harness)

- `xdg-open spawn://play/…` and `xdg-open https://www.spawn.co/…` navigate the running app with no browser window, both warm and from a cold start (`systemctl --user stop spawn-app`, then `xdg-open`).
- A non-Spawn link opens the pane.
- The sign-in round trip lands back in the app.
- Sandbox inside bwrap:
  - the renderer's `/proc/<pid>/ns/user` and `ns/pid` differ from the browser process's;
  - `Seccomp: 2` in its status;
  - no "running without the SUID sandbox" or `--no-sandbox` warning in the journal.
- Blocked: `file:///etc/passwd`, `chrome://settings`, DevTools (Ctrl+Shift+I), downloads, and `https://example.com`.
- The admin's Chromium shows no Spawn Point policy at `chrome://policy`.
- Offline boot shows Settings → Wi-Fi, and connecting continues to Spawn.

## The portal needs the applications index (1.0.16)

Chromium opens `spawn://` through the desktop portal (OpenURI) when a session bus is present. The portal offers only apps in the applications index (`mimeinfo.cache`), not apps that are merely the mimeapps.list default. The kiosk's `~/.local/share/applications` had no index, so the hand-off after sign-in showed GTK's "Open With… No Apps available". `configure-target.sh` now builds the index at install, and `spawn-launch` rebuilds it before each start when it doesn't list `spawn-desktop.desktop` (covers consoles updated over the air and factory resets). Confirmed in the desktop VM on 2026-12-04: a full Google sign-in reached Spawn (`Protocol URL: spawn://…`) with no portal dialog.
