# Native controller mode (third controller mode)

L3 + R3 now cycles **pointer → native → game**. In native mode the controller is left alone (like game mode) and a page script inside Spawn reads it through the Gamepad API: the d-pad moves focus between Spawn's buttons and links, A presses, B goes back or closes, Y searches, LB/RB page, the right stick scrolls. Games still read the controller directly, and Spawn's own in-world menu (Select) keeps working.

## What Spawn already does (research, 2026-12-03)

Sources: the live site www.spawn.co (home, /makers, /mods, /moments, /guilds, /library, /settings, /create, and the game /@j/the-long-road) in a throwaway headless Chromium; the pinned app (0.7.122, `research/spawn-0.7.122/asar`). REA (`analyze_web_bundle`, `inspect_electron_fuses`) plus direct CDP probes.

| Question | Answer | Evidence |
|---|---|---|
| Are Spawn's pages navigable without a mouse? | Yes, structurally. Every page uses real `<a href>`/`<button>`s (292 on home, 221 on /makers); not one click-only `div`. Game shelves are horizontal `overflow-x` rows; search is an `input[role=combobox]` opening a `role=dialog`; the site has `:focus-visible` styles. | DOM survey script over CDP |
| Does Spawn read gamepads itself? | Only in a world/game: chunk `4vmfx2dcmu.js` polls `getGamepads()` every 80 ms for its **rail** (`[data-testid="rail-room"]`): Select (button 8) toggles it (unless the game bound `Gamepad:Button8`), B closes, A clicks, up/down move, left/right switch rooms. Elsewhere (home, makers, guilds, mods) there is no gamepad navigation. | `scr_` sources, `t(open,toggle,close,across)` |
| Where do games run? | In an `<iframe>` filling the window (`www.spawn.co/core/<id>`, `play.spawn.co/session/...`). Spawn also keeps a **warm game frame** over every page while browsing: fixed, full window, topmost, but `inert`, `aria-hidden`, `pointer-events: none`. | iframe attributes on home |
| Routes | `/`, `/create`, `/library`, `/makers`, `/mods`, `/moments`, `/guilds`, `/settings`, `/@maker/game`; dynamic ones string-built. | `analyze_web_bundle` routes view |
| App structure | One BrowserWindow, default session, `contextIsolation`, `sandbox: true`, `nodeIntegrationInSubFrames: true`, preload `dist/preload.js`. Spawn's preload adds WebHID "kept" pads to `getGamepads()` in the **main world** only. | `main.js` 18944, `preload.js` pad-keep shim |

## How the page script gets into Spawn

Rejected, with evidence:
- **`NODE_OPTIONS=--require`**: the `EnableNodeOptionsEnvironmentVariable` fuse is on, but the binary carries "Most NODE_OPTIONs are not supported in packaged apps."; `--require` is dropped.
- **`--remote-debugging-pipe`** from the launcher: CDP over the pipe works (Browser.getVersion answered), and it isn't a port. But Spawn relaunches itself after a failed GPU probe with the same argv, and the relaunched copy has no pipe: tested with the flag and fds 3/4 closed, Chromium read whatever was on fd 3 (an ELF) and wrote CDP replies at fd 4. On a console, fd 4 could be any open file.
- **`resources/app` beside `app.asar`**: Electron 45.3.0 opens `resources/app.asar` straight away and never looks at `resources/app` (strace), whatever the `OnlyLoadAppFromAsar` fuse says.

Chosen: **`spawn-pad/shim`** renames Spawn's `app.asar` to `spawn.asar` (bytes unchanged) and writes `resources/app/{package.json,boot.js}`. With no `app.asar`, Electron loads `resources/app`; `boot.js` loads `spawn-pad/main.js`, then `app.setAppPath(spawn.asar)` and requires Spawn's own `main`. `package.json` is Spawn's (name, version, settings folder unchanged) with `main: boot.js`. Checked end to end on a scratch copy of 0.7.122 (scratch HOME): Spawn starts and loads www.spawn.co/desktop as usual, the page gets the script, and writing `padmode` switches it on and off live.

Guards, because a wrong rename would stop Spawn starting:
- only for Electron majors tested here (`TESTED_ELECTRON = {45}`), read from the release's own binary;
- only with the `OnlyLoadAppFromAsar` fuse readable and off (fuse wire after the sentinel, index 5);
- otherwise, or on any error, the tree goes back to stock (`app.asar`, no `resources/app`). `shim --remove` does the same by hand.
- A Spawn release that ships its own `resources/app` is refused by `spawn-update`.

Where it runs: `prepare.py` (ISO payload), `spawn-update` for each new Spawn release before it goes live, and `ota/post-install.sh` on consoles updated over the air (the reboot that finishes the update starts Spawn with it). `spawn-update` and `spawn-health` read Spawn's version from `app.asar`, else `spawn.asar`.

## Per-controller support (1.0.12)

The first version read the controller in the page through the Gamepad API. That only covers what Chromium maps to its "standard" layout: nothing from a PlayStation touchpad, any gyro, Steam trackpads or grips, and Chromium doesn't map the Steam Controller at all. So the broker now drives native mode. It reads every controller's evdev devices directly, which it does anyway, and `padnative.py` turns them into actions (`nav up|down|left|right|press|back|search`, `nav page ±1`, `nav scroll DX DY`, `nav point X Y`, `nav point end`). These go out on the broker socket; `spawn-pad/main.js` relays them to the page, and the page answers `buzz` after a real move. Spawn's own rail and games still read the pad through the Gamepad API, because it stays ungrabbed.

Event codes come from the kernel driver sources (master, read 2026-12-03); recorded in `padnative.py`:

| Controller | Driver | What native mode uses |
|---|---|---|
| Xbox (One/Series, Elite) | xpad, hid-microsoft | standard codes; Elite paddles `BTN_GRIPL/R/L2/R2`; Series Share is `KEY_RECORD` (unused); rumble |
| DualShock 4, DualSense (Edge) | hid-playstation | gamepad plus separate `… Touchpad` (MT slots, `BTN_LEFT` click, `INPUT_PROP_BUTTONPAD`) and `… Motion Sensors` (gyro `ABS_RX/RY/RZ`, 1024 per °/s); Edge paddles `BTN_TRIGGER_HAPPY3/4`; lightbar `inputN:rgb:indicator` (DualSense) or `inputN:red/green/blue` (DS4); rumble |
| Switch Pro, Joy-Con (L)/(R), NSO pads | hid-nintendo | **positional**: A is `BTN_EAST`, B is `BTN_SOUTH`. ZL/ZR digital. `… (IMU)` motion device (gyro 14247 per °/s; X toward the triggers, Y left, Z up, so yaw is `ABS_RZ`). A lone Joy-Con (L): SL/SR are `BTN_TR`/`BTN_TR2`. A lone Joy-Con (R): its stick is `ABS_RX/RY`. Rumble |
| Switch 2 Pro, Joy-Con 2, GameCube | Switch 2 driver (upstream Oct–Nov 2026, "preliminary") | **by label**: A is `BTN_SOUTH`. Grips `BTN_GRIPL/R`, Joy-Con 2 (L) SL/SR `BTN_GRIPR/GRIPR2`. No IMU device yet. **Not in the console's kernel (7.2.8) today.** |
| Steam Controller (2015) | hid-steam | left pad as `BTN_DPAD_*`; right pad `ABS_RX/RY` + `BTN_THUMB2` touch; grips `BTN_GRIPL/R`; triggers `ABS_HAT2X/Y`; `Steam Controller Motion Sensors`. No rumble through the kernel |
| Steam Controller (2026), Steam Deck | hid-steam | pads `ABS_HAT0` (left) and `ABS_HAT1` (right); four grips; quick access `BTN_BASE`; rumble. **2026 controller (28de:1302–1305) not in the console's kernel today**; with lizard mode on it only reports after holding Start, so udev turns `hid_steam.lizard_mode` off |

Access: udev already opened joystick nodes to the kiosk group. `71-spawn-gamepad.rules` now also opens input devices whose parent driver is `playstation|sony|nintendo|steam`, so a laptop touchpad is never included (the broker checks the driver too). It makes the PlayStation lightbar writable and turns hid-steam's lizard mode off. The OTA post-install reloads the rules.

Untested on hardware: everything here. In particular the gyro direction and scale for PlayStation and Steam (pitch `ABS_RX`, yaw `ABS_RY` is a guess from the axis order), the trackpad step size and trackball feel, and whether Spawn games also react to the touchpad (it is grabbed in native mode, so the desktop pointer doesn't move).

## Pieces

- `gamepad.py`: native mode = ungrabbed, nothing emitted, Guide as in pointer mode; a mouse again while another window (the sign-in pane) is active; a key-map profile still wins. Writes `mouse|native|native-paused|game` to `$XDG_RUNTIME_DIR/spawn-point/padmode`; `native-paused` while the menu, keyboard, quick panel or sign-in pointer holds the pad, because Chromium's view of a grabbed pad is frozen at the grab (a held d-pad would keep repeating). The page doesn't use `document.hasFocus()` for this: removing a focused game frame leaves it false until something is clicked. Overlay verb `mode mouse|native|game`; `state … native=0|1`.
- `spawn-pad/main.js` (Spawn's main process): `session.registerPreloadScript` for `preload.js`; `spawn-point:pad` IPC answers and announces the mode, from `padmode` (stat-polled every 200 ms).
- `spawn-pad/preload.js` (top frame on spawn.co only): acts on the broker's `nav` lines (until 1.0.12 it polled the Gamepad API itself); spatial focus (nearest ahead, sideways miss weighted 4×; left/right stay in the row); dialogs keep the focus and close on B (Escape, then their close button); stands aside for pointer lock, fullscreen, Spawn's rail, a focused game frame, or a live game frame on top in the middle of the window. The broker lets go of everything held when native mode pauses or ends.
- `shell.qml`: one "controller" choice (pointer / native / game) in the main menu, Settings → Controller and the quick panel, and a native-mode help section.

## Tests

`tests/padnative_test.py`: each controller family's codes through `padnative.py`. `tests/pad_test.py`: the shim on a temp tree (stand-in binary with the version string and fuse wire), `main.js` under node with a fake `electron`, and `preload.js` in headless Chromium over a CDP pipe against a local fixture page with no network. `tests/gamepad_smoke.py` covers the cycle, the padmode file and the sign-in fallback; `tests/menu_smoke.py` the menu choice.

## Still needs a console

A real controller through Chromium's Gamepad API in the kiosk (the tests use a fake pad); how it feels at TV distance; Spawn's rail and games in native mode; whether a game page focuses its frame on its own when it starts (the stand-aside rule assumes the frame has focus or sits on top).
