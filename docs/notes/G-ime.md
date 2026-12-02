# G: On-screen keyboard as a Wayland input method (PLAN 2.1)

## What it does

When a text field in Spawn or the sign-in browser gets focus, the on-screen
keyboard opens by itself, with a layout hint for the kind of field (password,
email, URL, number, ...). When focus leaves the field, the keyboard closes.
Typed text is committed through the Wayland input-method protocol, so any
Unicode character lands as typed, not only what a US uinput keyboard can
produce. Enter, arrows, Tab and Escape stay real key presses through the
gamepad broker's virtual keyboard, so Enter still submits forms. If the
compositor or app has no input-method support, the keyboard keeps working
the old way (Y opens it, keys go through uinput).

## Research (2026-10-28, from files in this copy and the host)

| Question | Answer | Evidence |
|---|---|---|
| Pinned Spawn Electron/Chromium | Electron 43.8.0, Chromium 150.0.7871.250 | `strings vendor/squashfs-root/spawn-desktop`: `Chrome/150.0.7871.250 Electron/43.8.0` |
| Text-input-v3 in that Chromium | Yes. It ships `ui/ozone/platform/wayland/host/wayland_input_method_context.cc`, `zwp_text_input_v3`, `zwp_text_input_manager_v3`, the switches `enable-wayland-ime`, `disable-wayland-ime` and `wayland-text-input-version`, and the message "--wayland-text-input-version should have a value of either 1 or 3 and --enable-wayland-ime should be present. Defaulting to text-input-v3." | binary strings, as above |
| Does Spawn's main.js touch IME switches? | No. It appends WebGPU/GPU switches and `enable-features`/`disable-features` only. No `wayland-ime` or `text-input` switch appears in `app.asar`. | `strings resources/app.asar` |
| spawn-browser Chromium | chromium 156.0.8078.73 in the offline mirror. Same switches (the flag landed well before 150). | mirror file listing |
| Hyprland protocols | Hyprland 0.56.2 (host) advertises `zwp_input_method_manager_v2`/`zwp_input_method_v2`, `zwp_input_method_keyboard_grab_v2`, `zwp_input_popup_surface_v2`, `zwp_text_input_manager_v3`, `zwp_text_input_manager_v1` and `zwp_virtual_keyboard_manager_v1`. The image's mirror has hyprland 0.57.0. | `strings /usr/bin/Hyprland`; `/usr/include/hyprland/protocols/input-method-unstable-v2.hpp` (request and event order) |
| Protocol definitions | text-input-v3: `/usr/share/wayland-protocols/unstable/text-input/text-input-unstable-v3.xml` (wayland-protocols 1.49). input-method-v2 isn't in wayland-protocols (it comes from wlroots). Its message order was taken from Hyprland's generated header: requests commit_string, set_preedit_string, delete_surrounding_text, commit, get_input_popup_surface, grab_keyboard, destroy; events activate, deactivate, surrounding_text, text_change_cause, content_type, done, unavailable. | files listed |
| python-pywayland | Not in the offline mirror. It is in Arch `extra` (0.4.19-1). It would also need input-method-v2 XML vendored and bindings generated. | `ls` of the mirror; `pacman -Si python-pywayland` |
| C toolchain | `gcc`, `make` and `pkgconf` are in the mirror, but building at image time inside `configure-target.sh` adds a compiler to the kiosk image, or a separate build step. Rejected. | mirror listing |
| Another IME in the kiosk session? | fcitx5 is in the Omarchy base, but the standalone kiosk Hyprland config starts nothing but the Spawn units. Only one input method can bind per seat. If one ever does, this daemon gets `unavailable` and reports `ime ready 0`. | `overlay/usr/local/share/spawn-kiosk/hyprland.lua`, `spawn-kiosk-start` |

**Decision:** feasible, with **no new packages**. The daemon speaks the
Wayland wire protocol directly in pure Python (`wlwire.py`, about 120 lines,
standard library only). An input method needs no file descriptors and only
about a dozen messages, so a binding library would be more code to ship than
it saves. Virtual-keyboard-v1 isn't used: it needs a keymap fd, and the
broker's uinput keyboard already does that job for non-text keys.

## Files

- `overlay/usr/local/lib/spawn-kiosk/ime/spawn_ime.py` (0755): the daemon. It refuses to run as any user but `spawn`, so it can never replace the owner's input method on a desktop.
- `overlay/usr/local/lib/spawn-kiosk/ime/wlwire.py`: the wire codec and connection.
- `overlay/etc/systemd/user/spawn-ime.service`: `Restart=on-failure`. Exit 0, meaning the compositor has no input-method manager, leaves it stopped.
- `tests/ime_test.py`: a fake compositor on a socketpair.

## Messages (exact lines)

Overlay socket `$XDG_RUNTIME_DIR/spawn-point/ime.sock`, owned by spawn-ime,
mode 0600, one UTF-8 line per message, many clients.

Daemon to overlay:
- `ime ready 1` / `ime ready 0`: an input method is bound or not. Sent on bind, on `unavailable`, and in reply to `ime hello`.
- `ime show <hint>`: a text field is focused. Sent on focus, on every field-to-field change, and when the content type changes. `<hint>` is one of `text alpha digits number phone url email name password pin date time datetime terminal`. Hidden or sensitive fields report `password`, unless they are `pin`.
- `ime hide`: no text field is focused.

Overlay to daemon:
- `ime hello`
- `ime commit <text>`: everything after `ime commit ` is committed verbatim (spaces included). Newlines can't appear; use `ime key enter`.
- `ime key <name>`, where name is `backspace enter space tab esc left right up down`.

Behaviour:
- **Active field:** text goes through `commit_string` and `commit(serial)`, where serial is the number of `done` events received. Text is split at code points into pieces of at most 4000 bytes.
- **`space`:** committed as `" "`.
- **`backspace`:** `delete_surrounding_text(<bytes of the previous code point>, 0)` when the surrounding text is known and there is no selection. Otherwise it is a real Backspace.
- **`enter`, `tab`, `esc`, arrows:** real keys. The daemon sends `wl_display.sync` and, when it completes, sends `key <name>` to the broker's `controller.sock`. That way the key lands after any text committed before it. Enter is always a key event. A committed newline would not submit a form, and in a textarea the key inserts a newline anyway.
- **No active field, or before bind:** `ime commit` and `ime key` turn into broker `key <char>` lines (space becomes `key space`). The overlay can therefore send everything to ime.sock whenever it is connected, and use the broker directly otherwise.
- Committed text is never logged.

### For E (shell.qml), the integrator wires this in

- Add a second `Socket` to `ime.sock` with the same reconnect timer pattern. On connect, send `ime hello`.
- `ime show <hint>`: if the console menu isn't open, call `setKeyboard(true)` and record `imeOpened = true`. Pick the layer from the hint: `number digits phone pin` go to the symbols/digits layer, the rest to lower.
  - While the menu is open, ignore it. The menu takes exclusive keyboard focus, so Spawn's field loses focus anyway.
  - Quickshell's own Qt text fields could also raise text-input. Ignore `show` while `opened`.
- `ime hide`: if `imeOpened`, call `setKeyboard(false)`. A keyboard opened manually with Y stays open.
- In `kbPress` and `keyboardAction`, when `ime.sock` is connected and the last `ready` was 1:
  - send `ime commit <char>` for a character;
  - send `ime key backspace|space|enter|left|right` for the named keys;
  - otherwise keep `brokerSend("key …")`.
- `setKeyboard` keeps sending `osk 1|0` to the broker, which is what routes the pad buttons to the keyboard.

### For B (spawn-launch, spawn-browser)

Add exactly `--enable-wayland-ime --wayland-text-input-version=3` to:
- `spawn-launch`: `exec ./spawn-desktop --ozone-platform=wayland --enable-wayland-ime --wayland-text-input-version=3 --class=Spawn "$@"`
- `spawn-browser`: the `chromium …` exec line, next to `--ozone-platform=wayland`.

The version flag only makes the binary's default explicit. Don't add an `enable-features` switch: Spawn's main.js reads and merges `enable-features`, and none is needed.

### For the integrator

- `overlay/usr/local/bin/spawn-kiosk-start` (shared): add `spawn-ime.service` to the `systemctl --user restart …` line.

## Verification status

- **Verified on the host:** `python3 tests/ime_test.py` prints `PASS: input method protocol, fallback and sockets (fake compositor)`. It covers:
  - the wire codec, including split-message buffering;
  - the handshake request bytes;
  - show/hide/hint transitions and the field-to-field change;
  - serial counting, UTF-8 commits and byte-exact delete_surrounding_text;
  - sync-ordered broker keys and the fallback when no field is active;
  - `unavailable`, protocol errors, a missing manager and a closed connection;
  - the overlay and broker sockets in a temporary directory, and the kiosk-user guard.
- **Unverified (VM or hardware needed):**
  - that Spawn's Chromium 150 actually enables text-input-v3 on field focus with these flags under Hyprland 0.57;
  - that Hyprland relays activate/done as the protocol says;
  - that Chromium sends surrounding text (if it doesn't, Backspace falls back to uinput, which still works);
  - the end-to-end "Done when" check in PLAN 2.1.

## Packages

None. The daemon uses only the Python standard library. `python` is already in the image.
