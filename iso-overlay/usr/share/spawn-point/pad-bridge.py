#!/usr/bin/env python3
"""Spawn Point installer gamepad bridge: controller buttons become keystrokes.

Live ISO only. The configurator starts it in the background on its TTY (see
prepare.py); gum reads the TTY, so a virtual uinput keyboard is all it takes.
The console delivers its keys to the foreground VT, which is the installer.

  D-pad / left stick  arrows (held: repeats)   A, Start  Enter
  B                   Esc                      X         Space (multi-select toggle)
  Y                   Backspace                Select    letter picker on/off

Letter picker, for the username, password and hostname fields: a bar on the
bottom line of the TTY shows a character wheel. Up/Down turn it, Left/Right
switch between abc, ABC, 123 and symbols, A types the character, X a space,
Y deletes, Start sends Enter and closes the picker, B or Select closes it.
Characters are typed as US-layout keys.

Harmless without a controller: it watches for one, creates the virtual
keyboard only once a gamepad appears, and exits quietly when python-evdev,
/dev/uinput or the live-medium marker (/run/archiso) is missing.
"""
import fcntl
import os
import select
import sys
import time

try:
    import evdev
    from evdev import ecodes as E
except ImportError:  # python-evdev is not on this medium: nothing to do.
    evdev = E = None

NAME = 'Spawn Point installer gamepad'
LIVE_MARKER = '/run/archiso'
LOCK = '/run/spawn-pad-bridge.lock'
REPEAT_DELAY, REPEAT_RATE = 0.40, 0.09
RESCAN = 2.0
STICK_ON, STICK_OFF = 0.6, 0.4
HINT_MIN_ROWS = 30
SETS = (('abc', 'abcdefghijklmnopqrstuvwxyz'),
        ('ABC', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'),
        ('123', '0123456789'),
        ('#+=', '-_.@!#$%&*+=?/:;,~^()[]{}<>|\'"`\\'))
HINT = 'Controller: D-pad move  A select  B back  X toggle  Select letters'

# US layout: unshifted and shifted characters on each key.
US_KEYS = {
    'KEY_1': '1!', 'KEY_2': '2@', 'KEY_3': '3#', 'KEY_4': '4$', 'KEY_5': '5%',
    'KEY_6': '6^', 'KEY_7': '7&', 'KEY_8': '8*', 'KEY_9': '9(', 'KEY_0': '0)',
    'KEY_MINUS': '-_', 'KEY_EQUAL': '=+', 'KEY_LEFTBRACE': '[{', 'KEY_RIGHTBRACE': ']}',
    'KEY_SEMICOLON': ';:', 'KEY_APOSTROPHE': '\'"', 'KEY_GRAVE': '`~', 'KEY_BACKSLASH': '\\|',
    'KEY_COMMA': ',<', 'KEY_DOT': '.>', 'KEY_SLASH': '/?', 'KEY_SPACE': '  ',
}


def key_for(ch):
    """(keycode, shift) typing ch on a US layout, or None."""
    if len(ch) != 1:
        return None
    if ch.isascii() and ch.isalpha():
        return getattr(E, 'KEY_' + ch.upper()), ch.isupper()
    for name, pair in US_KEYS.items():
        if ch in pair:
            return getattr(E, name), pair.index(ch) == 1 and pair[0] != pair[1]
    return None


def nav_keys():
    """Gamepad button -> keys tapped in navigation mode."""
    return {E.BTN_SOUTH: [E.KEY_ENTER], E.BTN_START: [E.KEY_ENTER],
            E.BTN_EAST: [E.KEY_ESC], E.BTN_WEST: [E.KEY_SPACE],
            E.BTN_NORTH: [E.KEY_BACKSPACE]}


def dpad_buttons():
    return {E.BTN_DPAD_UP: 'up', E.BTN_DPAD_DOWN: 'down',
            E.BTN_DPAD_LEFT: 'left', E.BTN_DPAD_RIGHT: 'right'}


def arrow(direction):
    return {'up': E.KEY_UP, 'down': E.KEY_DOWN, 'left': E.KEY_LEFT, 'right': E.KEY_RIGHT}[direction]


def all_keys():
    keys = {E.KEY_ENTER, E.KEY_ESC, E.KEY_SPACE, E.KEY_BACKSPACE, E.KEY_LEFTSHIFT,
            E.KEY_UP, E.KEY_DOWN, E.KEY_LEFT, E.KEY_RIGHT}
    for _, chars in SETS:
        keys.update(key_for(c)[0] for c in chars)
    return sorted(keys)


class Keyboard:
    """Taps keys on a uinput device: press in order, release in reverse."""
    def __init__(self, uinput):
        self.ui = uinput

    def tap(self, keys):
        for key in keys:
            self.ui.write(E.EV_KEY, key, 1)
        self.ui.syn()
        for key in reversed(keys):
            self.ui.write(E.EV_KEY, key, 0)
        self.ui.syn()


class Status:
    """One line at the bottom of the TTY, drawn around gum's own output."""
    def __init__(self, path='/dev/tty'):
        try:
            self.fd = os.open(path, os.O_WRONLY | os.O_NOCTTY)
        except OSError:
            self.fd = None

    def rows(self):
        try:
            return os.get_terminal_size(self.fd).lines
        except (OSError, TypeError):
            return 0

    def _write(self, text):
        rows = self.rows()
        if self.fd is None or rows < 2:
            return
        try:  # Save the cursor, draw on the last row unwrapped (no scroll), restore.
            os.write(self.fd, f'\0337\033[?7l\033[{rows};1H\033[2K{text}\033[0m\033[?7h\0338'.encode())
        except OSError:
            pass

    def draw(self, text):
        self._write(text)

    def clear(self):
        self._write('')

    def hint(self):
        if self.rows() >= HINT_MIN_ROWS:
            self._write('\033[2m' + HINT)


class Bridge:
    def __init__(self, keyboard, status):
        self.kb, self.status = keyboard, status
        self.nav, self.dpad = nav_keys(), dpad_buttons()
        self.picker = False
        self.set, self.index = 0, 0
        self.held = {}  # source -> [direction, next repeat time]

    # Picker.
    def current(self):
        return SETS[self.set][1][self.index]

    def picker_bar(self):
        chars = SETS[self.set][1]
        wheel = ' '.join(chars[(self.index + d) % len(chars)] for d in range(-3, 0))
        after = ' '.join(chars[(self.index + d) % len(chars)] for d in range(1, 4))
        sets = ' '.join(f'\033[7m {n} \033[27m' if i == self.set else f' {n} ' for i, (n, _) in enumerate(SETS))
        return (f'Letters {sets}   < {wheel} \033[7m {self.current()} \033[27m {after} >   '
                'A type  X space  Y delete  Start enter  B close')

    def open_picker(self):
        self.picker = True
        self.status.draw(self.picker_bar())

    def close_picker(self):
        self.picker = False
        self.status.clear()

    def type_char(self, ch):
        code, shift = key_for(ch)
        self.kb.tap([E.KEY_LEFTSHIFT, code] if shift else [code])

    def step(self, direction):
        """One D-pad step: an arrow key, or a turn of the picker wheel."""
        if not self.picker:
            self.kb.tap([arrow(direction)])
            return
        if direction in ('up', 'down'):
            size = len(SETS[self.set][1])
            self.index = (self.index + (1 if direction == 'down' else -1)) % size
        else:
            self.set = (self.set + (1 if direction == 'right' else -1)) % len(SETS)
            self.index = 0
        self.status.draw(self.picker_bar())

    # Input.
    def direction(self, source, direction, now):
        """A held direction (button, hat axis or stick axis); None releases it."""
        if direction is None:
            self.held.pop(source, None)
            return
        if self.held.get(source, [None])[0] == direction:
            return
        self.held[source] = [direction, now + REPEAT_DELAY]
        self.step(direction)

    def button(self, code, pressed, now):
        if code in self.dpad:  # A pad passes its own source; this is for one-off use.
            self.direction(('button', code), self.dpad[code] if pressed else None, now)
            return
        if not pressed:
            return
        if code == E.BTN_SELECT:
            self.close_picker() if self.picker else self.open_picker()
        elif self.picker:
            if code == E.BTN_SOUTH:
                self.type_char(self.current())
            elif code == E.BTN_WEST:
                self.kb.tap([E.KEY_SPACE])
            elif code == E.BTN_NORTH:
                self.kb.tap([E.KEY_BACKSPACE])
            elif code == E.BTN_START:
                self.kb.tap([E.KEY_ENTER])
                self.close_picker()
            elif code == E.BTN_EAST:
                self.close_picker()
        elif code in self.nav:
            self.kb.tap(self.nav[code])

    def tick(self, now):
        """Repeat held directions; returns seconds until the next repeat."""
        wait = None
        for source, entry in list(self.held.items()):
            if now >= entry[1]:
                entry[1] = now + REPEAT_RATE
                self.step(entry[0])
            wait = entry[1] - now if wait is None else min(wait, entry[1] - now)
        return wait


class Pad:
    """One controller: turns its hat and left stick into held directions."""
    def __init__(self, dev):
        self.dev = dev
        self.ranges = {}
        for code in (E.ABS_X, E.ABS_Y):
            try:
                info = dev.absinfo(code)
                if info.max > info.min:
                    self.ranges[code] = (info.min, info.max)
            except (OSError, KeyError, TypeError, AttributeError):
                pass
        self.stick = {E.ABS_X: 0, E.ABS_Y: 0}

    def handle(self, bridge, ev_type, code, value, now):
        source = (self.dev.path, code)
        if ev_type == E.EV_KEY:
            if value not in (0, 1):  # 2 is the kernel's own autorepeat
                return
            if code in bridge.dpad:
                bridge.direction(source, bridge.dpad[code] if value else None, now)
            else:
                bridge.button(code, value == 1, now)
        elif ev_type == E.EV_ABS and code in (E.ABS_HAT0X, E.ABS_HAT0Y):
            names = ('left', 'right') if code == E.ABS_HAT0X else ('up', 'down')
            bridge.direction(source, names[0] if value < 0 else names[1] if value > 0 else None, now)
        elif ev_type == E.EV_ABS and code in self.ranges:
            lo, hi = self.ranges[code]
            x = (2 * (value - lo) / (hi - lo)) - 1
            state = self.stick[code]
            if state == 0 and abs(x) >= STICK_ON:
                state = -1 if x < 0 else 1
            elif state and abs(x) <= STICK_OFF:
                state = 0
            if state != self.stick[code]:
                self.stick[code] = state
                names = ('left', 'right') if code == E.ABS_X else ('up', 'down')
                bridge.direction(source, None if state == 0 else names[0] if state < 0 else names[1], now)


def is_gamepad(dev):
    try:
        return dev.name != NAME and E.BTN_GAMEPAD in dev.capabilities().get(E.EV_KEY, [])
    except OSError:
        return False


def log(message):
    print(f'spawn-pad-bridge: {message}', file=sys.stderr, flush=True)


def main(marker=LIVE_MARKER, lock_path=LOCK, iterations=None, tty='/dev/tty', clock=time.monotonic):
    if evdev is None:
        log('python-evdev is not installed; controller input is off')
        return 0
    if not os.path.isdir(marker):
        log(f'{marker} missing: not the live installer, refusing to run')
        return 0
    lock = open(lock_path, 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0  # Already running for this TTY.
    pads, bridge, status, last_scan = {}, None, None, None
    while iterations is None or iterations > 0:
        if iterations is not None:
            iterations -= 1
        now = clock()
        if last_scan is None or now - last_scan >= RESCAN:
            last_scan = now
            for path in evdev.list_devices():
                if path in pads:
                    continue
                try:
                    dev = evdev.InputDevice(path)
                except OSError:
                    continue
                if not is_gamepad(dev):
                    dev.close()
                    continue
                if bridge is None:
                    try:
                        keyboard = Keyboard(evdev.UInput({E.EV_KEY: all_keys()}, name=NAME))
                    except OSError as error:
                        log(f'cannot create the virtual keyboard ({error}); controller input is off')
                        return 0
                    status = Status(tty)
                    bridge = Bridge(keyboard, status)
                pads[path] = Pad(dev)
                log(f'controller: {dev.name}')
                status.hint()
        wait = bridge.tick(clock()) if bridge else None
        timeout = RESCAN if wait is None else max(0.0, min(wait, RESCAN))
        fds = {pad.dev.fd: pad for pad in pads.values()}
        if not fds:
            if iterations is None:
                time.sleep(timeout)
            continue
        ready, _, _ = select.select(list(fds), [], [], timeout)
        for fd in ready:
            pad = fds[fd]
            try:
                for event in pad.dev.read():
                    pad.handle(bridge, event.type, event.code, event.value, clock())
            except OSError:  # Unplugged.
                pads.pop(pad.dev.path, None)
                for source in [s for s in bridge.held if s[0] == pad.dev.path]:
                    bridge.held.pop(source)
                try:
                    pad.dev.close()
                except OSError:
                    pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
