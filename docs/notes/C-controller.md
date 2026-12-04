# Controller: auto game mode, game key maps, quick panel, rumble, battery (agent C: 2.2, 2.3 backend, 2.4 backend)

README text for the integrator to merge into the gamepad section. The overlay UI for these features (the quick panel, Settings → Controller → Game controls) belongs to agent E. This note covers the broker (`overlay/usr/local/lib/spawn-kiosk/gamepad.py`).

## Controls

| Input | Mouse mode (default) | Game mode, no profile | Game mode with a key-map profile | Menu / quick panel open |
|---|---|---|---|---|
| Guide **tap** (released within 0.5 s) | open the menu | open the menu | open the menu | close the menu (tap over the quick panel closes it) |
| Guide **hold** (0.5 s or more) | quick panel | quick panel | quick panel | quick panel toggles |
| Select + Start | open the menu | open the menu | open the menu | menu toggles |
| L3 + R3 | switch to game mode (pinned) | switch to mouse mode (pinned) | switch to mouse mode (pinned) | nothing |
| Left stick | pointer | the game reads it | per profile (keys) | navigate |
| Right stick | scroll | the game reads it | per profile (mouse look) | nothing |
| RT / LT | faster / finer pointer | the game reads it | per profile | nothing |
| A | left click (hold to drag) | the game reads it | per profile | select |
| B | Escape | the game reads it | per profile | back |
| X | right click | the game reads it | per profile | nothing |
| Y | on-screen keyboard | the game reads it | per profile | nothing |
| D-pad | arrow keys | the game reads it | per profile | navigate |
| Start | Enter | the game reads it | per profile | nothing |
| LB / RB | Shift+Tab / Tab | the game reads it | per profile | nothing |

The menu now opens when Guide is **released**, because a press only counts as a tap or a hold once it ends or reaches 0.5 s. A held virtual key or a drag is still let go as soon as Guide goes down. The hold fires at 0.5 s, so you don't have to release Guide first. The quick panel takes navigation (D-pad, left stick, A, B) only while the overlay reports it open.

## Automatic mouse/game switching (2.2)

Controller Settings → automatic switching is **off** by default (see the correction below: the client opens controllers in its menus too). It's persisted in `~/.config/spawn-point/controller.json` as `automode`.

- About once a second, the broker checks whether a Spawn process has the controller's device open. It looks only at the kiosk user's own processes, through `/proc/<pid>/fd`, and counts a process as Spawn when `/proc/<pid>/exe` is under `/opt/spawn` or its cgroup is `spawn-app.service`. It matches the pad's event node and its joydev (`/dev/input/jsN`) and hidraw siblings from sysfs, since Chromium can hold any of them. The broker's own pid is excluded.
- Chromium opens the device when a page starts using the Gamepad API. When that happens, the console switches to **game mode** and ungrabs the controller, and a toast says so.
- When the device has been closed for two scans in a row (about 1–2 s), the console returns to **mouse mode**. The debounce keeps a page reload from flapping the mode.
- A Spawn window title that matches a key-map profile also counts as "a game wants the controller" (see below).
- **L3+R3** (or the overlay's mouse/game toggle) pins the opposite choice until the game state next changes: a game starts or stops holding the pad, or a profile starts or stops matching. After that, automatic switching resumes.
- With automatic switching off, the mode is the manual choice (`mouse` in `controller.json`), as before.

**Grab semantics (checked, with one part from memory).** While in mouse mode the broker holds `EVIOCGRAB`. A grab only decides *who receives events*: the kernel's own `struct input_dev` documentation (`include/linux/input.h`, read from this host's kernel headers) says the grabbing handle "becomes sole recipient for all input events coming from the device". Nothing in the grab touches `open()`. My recollection of `drivers/input/evdev.c` and `joydev.c` (that source isn't on this host, so this part is unverified here) is that `evdev_open`/`joydev_open` don't check the grab. So Chromium can still open the node while the controller is grabbed and simply gets no events until the broker ungrabs. That is why detection works in mouse mode. The input core delivers only to the grabbing handle, so the grab also starves `/dev/input/js*`.

## Per-game key maps (2.3, broker side)

Profiles are JSON files. The image ships defaults in `/usr/local/share/spawn-kiosk/profiles/`. User profiles go in `~/.config/spawn-point/profiles/` and override a shipped profile with the same `id`. Broken files are skipped.

```json
{
  "id": "racer",
  "name": "Turbo racer",
  "match": "(?i)turbo racer",
  "mappings": {
    "a": "up",
    "b": {"key": ["leftctrl", "z"]},
    "rt": {"mouse": "left"},
    "left_stick": {"keys": {"up": "w", "left": "a", "down": "s", "right": "d"}},
    "right_stick": {"look": {"speed": 1.0, "invert_y": false}}
  }
}
```

- `match` is a Python regular expression searched against the Spawn window's title, which comes from Hyprland's event socket. `null` means "pin only, never chosen automatically". Both shipped defaults use `null`, because no title is known to be generic.
- Inputs: `a b x y lb rb lt rt select start l3 r3 dpad_up dpad_down dpad_left dpad_right left_stick right_stick`. Guide can't be mapped.
- Outputs:
  - a key name (`"space"`, `"w"`, `"leftshift"`, `"esc"`, `"f5"`; also `shift`, `ctrl`, `alt`);
  - a chord (`{"key": [...]}`);
  - a mouse button (`{"mouse": "left|right|middle"}`);
  - for sticks, direction keys (`{"keys": {...}}`) or mouse look (`{"look": {"speed", "invert_y"}}`). Mouse look speed also follows the pointer-speed setting.
- Shipped defaults:
  - **WASD + mouse look** (`wasd-mouselook`): left stick WASD, right stick mouse look, RT/LT left/right click, A Space, B C, X R, Y E, LB Q, RB F, L3 Shift, R3 V, D-pad 1–4, Start Esc, Select Tab.
  - **Arrows + Space** (`arrows-space`): left stick and D-pad arrows, A Space, B X, X Z, Y C, LB Shift, RB Ctrl, RT left click, Start Enter, Select Esc.
- Selection:
  - by default (`auto`), the first profile whose `match` fits the active Spawn window's title;
  - the overlay can pin one (`profile <id>`), or pin `none` to force plain game mode;
  - the choice is persisted in `controller.json` as `profile`.
  - Another active window, such as the sign-in pane, means no Spawn title and so no automatic profile.
- Behaviour: when a profile is active **and** the console is in game mode, the controller stays grabbed and is translated to virtual keys and mouse. With no profile, game mode is plain and ungrabbed. A title-matched profile switches to game mode by itself when automatic switching is on, because keyboard-only games never open the controller. A pinned profile takes effect when you switch to game mode.
- The window title is event-driven: the broker reads `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock` (falling back to `/tmp/hypr/...`) for `activewindow>>class,title`. It runs one read-only `hyprctl activewindow -j` per connection to learn the starting window, and retries the connection every 5 s if Hyprland isn't there yet.

## Rumble and battery (2.4, broker side)

- **Rumble:** a short (45 ms), weak `FF_RUMBLE` on every menu and quick-panel navigation step. It's rate-limited to one every 60 ms, and only fires on pads that advertise `EV_FF`/`FF_RUMBLE`. The effect is uploaded once per pad. If the driver refuses it, rumble stops for that pad. The setting is on by default and persisted as `rumble`.
- **Battery:** the broker reads the `power_supply` that belongs to the controller. It walks up from `/sys/class/input/eventN/device` to the device that owns the supply, which covers hid-input, hid-sony/playstation/nintendo, xpadneo, xpad wireless, and BlueZ pads (through uhid). It ignores `scope=System` supplies, non-battery supplies, and supplies owned more than three levels up, such as a laptop battery or USB-C. It uses `capacity`, falling back to `capacity_level`, and treats `status=Charging` as charging. Readings are taken every 10 s. A `battery` line goes out on any change and for every pad every 60 s; a pad with no supply reports `-1`. `lowbattery` goes out once when a pad is at or below 15% and not charging. It can fire again only after the pad has been above 20%.

## Socket lines added (contract: `docs/agent-contracts.md`)

Broker to overlay:
- `quick toggle|close|up|down|left|right|accept|back`
- `battery <name>\t<percent|-1>\t<0|1>`
- `lowbattery <name>\t<percent>`
- `profile <name|none>\t<auto|pinned>`
- `profiles <json [{id,name,match}]>`
- `gamemode <auto|manual>\t<0|1>`, where **1 = game mode** and 0 = mouse mode.
- `activity`: sent whenever any pad produces input, in any mode, at most once every 20 s. Input means a button press, a stick past its deadzone, a trigger press or a D-pad move. It's for D2's idle monitor (`spawn-power-idle.qml`): in game mode the pad isn't grabbed, so Hyprland sees no input and a controller-only game would otherwise blank the screen and suspend.

`state` now carries the persisted settings after the existing fields: `state mouse=1|0|- speed=F rumble=0|1 automode=0|1`. It's re-sent after `rumble` and `automode` changes. `hello` now answers with `state`, `gamemode`, `profile` and the last `battery` lines.

Overlay to broker: `quick 1|0`, `profile <id|auto|none>`, `profiles?`, `rumble 1|0`, `automode 1|0`. `profile` and `profiles?` re-read the profile directories, so an edited file is picked up without a restart. If the overlay disconnects, the broker forgets that the quick panel was open.

## Testing

`python3 tests/gamepad_smoke.py` uses fake `/proc` and `/sys` trees in a temp directory, a fake Hyprland socket2 (a Unix socket in that directory), a fake `EV_FF` pad and an injected clock. Everything goes through one seam, `gamepad.Host`. The test fails closed: it asserts that every path is under the temp dir, that `HYPRLAND_INSTANCE_SIGNATURE` is unset, and that `subprocess` and the real overlay `Link` raise if reached, all before any broker exists.

Still needs hardware: a real Spawn Gamepad-API game (that Chromium opens the device on `getGamepads()` and closes it on navigation; see the caveat below), rumble on a real pad, battery on a real BT pad, and the actual Spawn window class and titles.

**Caveat (inference, unverified):** I believe Chromium's gamepad service keeps devices open for as long as any page has an active gamepad consumer. If Spawn's own launcher UI polls `getGamepads()` all the time, the pad would look permanently held. The hardware check must confirm this. If it happens, turn off automatic switching (`automode 0`) or narrow detection, for example with a title check.

## Packages

None new. `python-evdev` (already in the image) provides `evdev.ff`, and `hyprctl` ships with Hyprland.

## Integration finding: automatic switching ships off

The VM harness showed that Spawn's preload script listens for `gamepadconnected` on every page, for its `pad-edge` telemetry. That makes Chromium open every controller at startup and keep it open. The "Spawn holds the pad" signal is therefore always true, and it can't tell Spawn's menus from a game. With automatic switching on, the broker left mouse mode at once, so Y, the pointer and L3+R3 all failed in the VM.

`AUTOMODE_DEFAULT` is now `False`:
- mouse mode is the default;
- L3+R3 switches by hand;
- a matched game profile still switches by window title.

The owner can turn automatic switching on under Settings → Controller. It only becomes useful if Spawn stops holding pads open outside games.

## Select cancels sign-in (2026-12-02)

A Select tap is a press and release of Select with no other button in between, so it isn't part of the Select + Start menu chord. In mouse mode, or with the on-screen keyboard up, the broker then sends `select` to the overlay. If the sign-in pane is open, the overlay cancels it and shows "sign-in cancelled"; otherwise it ignores the tap. Rule for this project: every console action needs a controller path, and keyboard shortcuts are only extras.

## Guide in game mode (2026-12-02)

In game mode (normal controller, after L3 + R3 or a pinned profile), a Guide **tap** opens the quick panel and a **hold** opens the full menu. Pointer mode keeps tap for the menu and hold for the panel. With either open, a tap closes it; holding with the panel open swaps it for the menu. When updates are waiting, the quick panel shows them and opens Settings → Updates, so "press guide" in the update notices works in both modes.

## Native mode (2026-12-03)

L3 + R3 now cycles mouse → native → game. Native mode leaves the pad ungrabbed like game mode, but Spawn's pages read it through a page script that moves focus between Spawn's buttons and links. Guide works as in mouse mode, and while another window such as the sign-in pane is active the pad is a mouse again. A matched or pinned key-map profile still wins. The broker publishes the mode in `$XDG_RUNTIME_DIR/spawn-point/padmode`. Details and the research behind it are in [M-native-controller.md](M-native-controller.md).

## Per-controller native controls (2026-12-03)

Native mode is now driven by the broker. `padnative.py` reads each controller's devices (Xbox paddles, the PlayStation touchpad, gyro, lightbar, Switch A/B the Nintendo way round, Steam trackpads and grips) and sends `nav` lines that the page carries out. Codes, sources and gaps are in [M-native-controller.md](M-native-controller.md).
