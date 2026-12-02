# E: console overlay UI (PLAN 1.3, 2.1 wiring, 2.3, 2.4, 3.1, 3.2, 3.3, 3.4, 4.3)

All of this lives in `overlay/usr/local/share/spawn-kiosk/shell.qml`, and `tests/menu_smoke.py` exercises it.

## What the console menu gains

- **Settings → Display.** Resolution, refresh rate and scale are picked with left / right. Variable refresh rate is a toggle. Then choose apply. A "keep this display?" screen counts down 15 s and switches back unless you choose "keep this display". Back, or doing nothing, also switches back. The countdown keeps running if the menu is closed.
- **Settings → Sleep and power.** "Turn the screen off after" (1–60 min or never) and "sleep after" (5 min – 2 hours or never). Each change saves by itself after 0.6 s.
- **Settings → System.**
  - Updates: the current and available Spawn version and the number of pending system updates. "Check for updates", then "install updates" (select twice).
  - Diagnostics: "save diagnostics" shows where the bundle went: the USB stick, or the console with a hint to plug in a stick.
  - Reset console: select twice, choose "keep wi-fi networks" or "erase wi-fi networks too", then select "erase and restart" twice.
- **Settings → Controller.**
  - Toggles for "switch automatically" (mouse/game) and "rumble on menu moves".
  - A battery section per controller.
  - **Game controls**: choose by game (automatic), no key mapping, or pin a profile. Profiles with no `match` are shown as "pinned only". Profiles are edited as JSON in `~/.config/spawn-point/profiles`; there's no in-menu key editor.
- **Quick settings (hold Guide).** A compact panel at the top right shows volume (left / right), Wi-Fi status (opens the Wi-Fi page), controller battery, mouse/game mode, and "open full menu". B closes it. It never takes keyboard focus from the game.
- **Toasts.** A low-battery notice at 15%, and `notify` from scripts.
- **Keyboard and text fields.** When spawn-ime reports a focused text field, the on-screen keyboard opens by itself. Number, digit, phone and PIN fields open the digits/symbols layer. Keys are committed through the input method. When the field loses focus, the keyboard closes, unless it was opened by hand with Y. Without spawn-ime, keys go through the broker as before.

## Interfaces implemented

- IPC (`qs -p …/shell.qml ipc call console …`):
  - `openPage <wifi|bluetooth|audio|controller|display|power|system|account|about>` prints `true` once the page is shown (stack main > settings > name, menu open). Unknown names print `false`.
  - `notify <text>`.
  - Extra, read-only: `isQuickOpen`.
  - `isOpen` reflects the menu, as spawn-launch's offline first boot expects.
- Broker socket, read: `quick …`, `battery`, `lowbattery`, `profile`, `profiles`, `gamemode` (1 = game mode; the overlay follows it). Written: `quick 1|0`, `profile <id|auto|none>`, `profiles?`, `rumble 1|0`, `automode 1|0`.
- ime.sock: sends `ime hello` on connect, `ime commit <char>` and `ime key <name>` while `ime ready 1`. Reads `ime ready`, `ime show <hint>` (ignored while the menu is open) and `ime hide`. The keyboard still sends `osk 1|0` to the broker.
- Units are started with `systemctl start <unit>` only for the five contract unit names (an allowlist in QML as well as polkit). Status comes from `/run/spawn-point/{update,diagnostics,factory-reset}.json`, which are read with FileView watch and polled every 1.5 s while a system page is open or a unit job runs.
- `spawn-display list|apply|revert` and `spawn-power get|set`, per the contract.

## Safety seams (for reviewers)

Each system-changing action has exactly one route, and `menu_smoke.py` swaps every one for a recorder:

- `powerCommand`: reboot and poweroff.
- `unitCommand`: built on `powerCommand`, so `/usr/bin/systemctl` stays a single literal, as `check_profile.py` requires.
- `displayHelper`, `powerHelper`.
- `setVolume()`: the only writer of the output volume.
- `statusDir`: read only.

The test refuses to launch in any of these cases:

- a seam anchor is missing or duplicated;
- any of `systemctl pkexec hyprctl loginctl nmcli bluetoothctl wpctl spawn-display spawn-power /usr/local/lib/spawn-kiosk /run/spawn-point` survives in the fixture, comments included;
- a process is built outside a seam;
- a detached launch targets anything but spawn-browser.

## Assumptions to confirm at merge

- **Rumble and automode state.** The contract has no broker-to-overlay report of these two settings. The overlay reads optional `rumble=0|1 automode=0|1` fields on the `state` line and otherwise keeps its own last-sent value (default on). Proposal for C: add those fields to `state`.
- **spawn-display list JSON** isn't fixed by the contract. The parser accepts:
  - `{monitors:[…]}` or a bare list;
  - `name`/`output`, `description` or `make`+`model`;
  - `modes` or `availableModes`, as `"WxH@Hz[Hz]"` strings or `{width,height,refreshRate}` objects;
  - `current` as a string or object, or Hyprland's top-level `width`/`height`/`refreshRate`;
  - `scale`, and `vrr` as a bool or 0/1.
  
  Apply sends `WxH@<rate>`, with the rate rounded to two decimals and trailing zeros dropped (`60`, `59.94`).
- **spawn-power get** keys accepted: `blank_minutes`/`sleep_minutes`, `blank`/`sleep`, or `blankMinutes`/`sleepMinutes`.
- **update.json states** are shown by name. `checking running applying installing downloading starting` count as busy, `failed error` as failure. An `error` string is shown when present.
- **Diagnostics without a USB stick.** PLAN 4.3 asks for a QR code with a summary. That isn't built (no QR library in the image); the overlay shows the saved path instead.
- **Contract page vs. PLAN.** Sleep timers are on their own Settings → Sleep and power page (contract `power`), not under System as PLAN 3.3 words it.

## Packages

None.
