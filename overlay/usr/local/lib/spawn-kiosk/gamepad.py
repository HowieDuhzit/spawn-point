"""Controller broker for the Spawn Point console. Runs as the kiosk user.

Spawn's interface has little controller support of its own, so by default
the controller is a mouse and keyboard: virtual uinput devices that Spawn, the
sign-in pane and everything else see as ordinary input. Modes, highest
priority first:

- quick panel open (hold Guide 0.5 s in mouse mode; tap Guide in game mode):
  navigation goes to the quick panel.
- menu open (tap Guide in mouse mode, hold it in game mode, or Select +
  Start): it drives the console menu.
- on-screen keyboard open (Y in mouse mode): it drives the keyboard, which
  types through the virtual keyboard.
- mouse mode (default): left stick points, right stick scrolls, RT faster,
  LT finer; A left click (hold to drag), X right click, B Escape, Y keyboard,
  D-pad arrow keys, Start Enter, LB/RB Shift+Tab/Tab. A Select tap (not part
  of Select + Start) tells the overlay "select", which cancels an open sign-in;
  it works with the on-screen keyboard up too.
- game mode with a key-map profile: the controller is grabbed and mapped to
  keys, mouse buttons and mouse look, for keyboard-only games.
- native mode: the controller is left alone, so games and Spawn's own
  in-world rail read it as in game mode, and padnative.py turns each
  controller's controls (sticks, touchpads, gyro, paddles) into actions that
  spawn-pad/preload.js carries out on Spawn's pages: "nav ..." lines on this
  socket, which spawn-pad/main.js passes on. Guide works as in mouse mode.
  While another window is active (the sign-in pane), the controller is a
  mouse again. The mode is published in
  $XDG_RUNTIME_DIR/spawn-point/padmode (mouse, native, native-paused or
  game), which spawn-pad/main.js passes on to the pages.
- game mode: the controller is left alone so games read it directly.

Automatic switching (off by default): when a Spawn process opens the pad's
device node (Chromium does so once a page calls navigator.getGamepads()), or
the Spawn window title matches a profile, the broker leaves mouse mode (for
native or game mode, whichever was last chosen), and returns to it when that
ends. L3 + R3 cycles mouse, native and game mode by hand and pins the choice
until the next change. In every mode but native and plain game mode the
controller is grabbed (EVIOCGRAB), so nothing else sees its raw
buttons. A grab withholds events only: other processes can still open the
node, which is what makes detection work in mouse mode. The broker never
reads keyboards or mice; it only creates its own two virtual devices.

The overlay talks to the broker over a user-only Unix socket, one line per
message:
  overlay -> broker: "key NAME", "osk 1|0", "mouse 1|0", "mode mouse|native|game",
                     "buzz" (spawn-pad: the page moved the focus; a short rumble),
                     "speed F", "hello",
                     "quick 1|0", "profile ID|auto|none", "profiles?",
                     "rumble 1|0", "automode 1|0"
  broker -> overlay: "state mouse=1|0|- speed=F rumble=0|1 automode=0|1 native=0|1"
                     (native: leaving mouse mode means native mode, not game mode),
                     "osk ACTION", "toast TEXT",
                     "select" (a Select tap in mouse or keyboard mode),
                     "quick toggle|close|up|down|left|right|accept|back",
                     "battery NAME\tPERCENT|-1\tCHARGING", "lowbattery NAME\tPERCENT",
                     "profile NAME|none\tauto|pinned", "profiles JSON",
                     "gamemode auto|manual\t0|1" (1 = not mouse mode: game or native),
                     "nav ACTION" (native mode: padnative.py),
                     "padinfo NAME\tFAMILY" (xbox, playstation, switch, steam, generic),
                     "activity" (any pad input, in any mode, at most once per
                     20 s: the idle monitor's only sign of a controller-only
                     game, since an ungrabbed pad gives Hyprland no input)
"""
import json
import math
import os
import re
import select
import socket
import subprocess
import sys
import time
from evdev import InputDevice, list_devices, ecodes as E

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import padnative  # noqa: E402  (beside this file)

try:
    from evdev import UInput
except ImportError:  # pragma: no cover - python-evdev always ships it
    UInput = None
try:
    from evdev import ff
except ImportError:  # pragma: no cover - python-evdev always ships it
    ff = None

CONFIG = '/usr/local/share/spawn-kiosk/shell.qml'
SPAWN_DIR = '/opt/spawn'
SPAWN_UNIT = 'spawn-app.service'
SPAWN_CLASSES = {'Spawn', 'spawn-desktop'}
SYSTEM_PROFILES = '/usr/local/share/spawn-kiosk/profiles'
HOLD = 0.5            # seconds: a longer Guide press is a hold (quick panel)
WATCH_EVERY = 1.0     # seconds between /proc scans for a game holding the pad
RELEASE_AFTER = 1.0   # two closed scans in a row before mouse mode returns
BATTERY_EVERY = 10.0  # sysfs reads; lines go out on change and every BATTERY_REPORT
BATTERY_REPORT = 60.0
LOW_BATTERY = 15
ACTIVITY_EVERY = 20.0  # seconds between 'activity' lines
GUIDE = {E.BTN_MODE, E.KEY_HOMEPAGE}
MENU_ACTIONS = {E.BTN_SOUTH: 'accept', E.BTN_EAST: 'back',
                E.BTN_DPAD_UP: 'up', E.BTN_DPAD_DOWN: 'down',
                E.BTN_DPAD_LEFT: 'left', E.BTN_DPAD_RIGHT: 'right'}
OSK_ACTIONS = {E.BTN_SOUTH: 'press', E.BTN_EAST: 'backspace', E.BTN_WEST: 'space',
               E.BTN_NORTH: 'close', E.BTN_START: 'enter', E.BTN_TL: 'shift', E.BTN_TR: 'symbols',
               E.BTN_DPAD_UP: 'up', E.BTN_DPAD_DOWN: 'down',
               E.BTN_DPAD_LEFT: 'left', E.BTN_DPAD_RIGHT: 'right'}
# Mouse mode: buttons held through to the virtual devices.
MOUSE_BUTTONS = {E.BTN_SOUTH: E.BTN_LEFT, E.BTN_WEST: E.BTN_RIGHT}
MOUSE_KEYS = {E.BTN_EAST: [E.KEY_ESC], E.BTN_START: [E.KEY_ENTER],
              E.BTN_DPAD_UP: [E.KEY_UP], E.BTN_DPAD_DOWN: [E.KEY_DOWN],
              E.BTN_DPAD_LEFT: [E.KEY_LEFT], E.BTN_DPAD_RIGHT: [E.KEY_RIGHT],
              E.BTN_TL: [E.KEY_LEFTSHIFT, E.KEY_TAB], E.BTN_TR: [E.KEY_TAB]}
HAT_KEYS = {(E.ABS_HAT0X, -1): E.KEY_LEFT, (E.ABS_HAT0X, 1): E.KEY_RIGHT,
            (E.ABS_HAT0Y, -1): E.KEY_UP, (E.ABS_HAT0Y, 1): E.KEY_DOWN}

# Profile inputs. Guide is never mappable: it always reaches the menu.
BUTTON_INPUTS = {'a': E.BTN_SOUTH, 'b': E.BTN_EAST, 'x': E.BTN_WEST, 'y': E.BTN_NORTH,
                 'lb': E.BTN_TL, 'rb': E.BTN_TR, 'lt': E.BTN_TL2, 'rt': E.BTN_TR2,
                 'select': E.BTN_SELECT, 'start': E.BTN_START, 'l3': E.BTN_THUMBL, 'r3': E.BTN_THUMBR,
                 'dpad_up': E.BTN_DPAD_UP, 'dpad_down': E.BTN_DPAD_DOWN,
                 'dpad_left': E.BTN_DPAD_LEFT, 'dpad_right': E.BTN_DPAD_RIGHT}
BUTTON_NAMES = {code: name for name, code in BUTTON_INPUTS.items()}
HAT_DPAD = {(E.ABS_HAT0X, -1): 'dpad_left', (E.ABS_HAT0X, 1): 'dpad_right',
            (E.ABS_HAT0Y, -1): 'dpad_up', (E.ABS_HAT0Y, 1): 'dpad_down'}
TRIGGER_AXES = {E.ABS_Z: 'lt', E.ABS_RZ: 'rt'}
STICKS = {'left_stick': (E.ABS_X, E.ABS_Y), 'right_stick': (E.ABS_RX, E.ABS_RY)}
AXIS_STICK = {axis: (stick, i) for stick, axes in STICKS.items() for i, axis in enumerate(axes)}
MOUSE_NAMES = {'left': E.BTN_LEFT, 'right': E.BTN_RIGHT, 'middle': E.BTN_MIDDLE}

# US layout, matching the kiosk compositor's kb_layout.
NAMED = {'space': (E.KEY_SPACE, False), 'enter': (E.KEY_ENTER, False),
         'backspace': (E.KEY_BACKSPACE, False), 'tab': (E.KEY_TAB, False),
         'esc': (E.KEY_ESC, False), 'left': (E.KEY_LEFT, False), 'right': (E.KEY_RIGHT, False),
         'up': (E.KEY_UP, False), 'down': (E.KEY_DOWN, False)}
PLAIN = {'`': 'GRAVE', '-': 'MINUS', '=': 'EQUAL', '[': 'LEFTBRACE', ']': 'RIGHTBRACE',
         '\\': 'BACKSLASH', ';': 'SEMICOLON', "'": 'APOSTROPHE', ',': 'COMMA', '.': 'DOT', '/': 'SLASH'}
SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', '`1234567890-=[]\\;\',./'))
# Extra keys for game profiles (modifiers, navigation, function keys).
EXTRA_KEYS = ['LEFTCTRL', 'RIGHTCTRL', 'LEFTALT', 'RIGHTALT', 'RIGHTSHIFT', 'CAPSLOCK',
              'HOME', 'END', 'PAGEUP', 'PAGEDOWN', 'INSERT', 'DELETE'] + [f'F{n}' for n in range(1, 13)]
KEY_ALIASES = {'shift': 'leftshift', 'ctrl': 'leftctrl', 'control': 'leftctrl', 'alt': 'leftalt',
               'escape': 'esc', 'return': 'enter'}


def key_for(name):
    """(keycode, shift) for a key name or a single printable character."""
    if name in NAMED:
        return NAMED[name]
    if len(name) != 1:
        return None
    if name.isascii() and name.isalpha():
        return getattr(E, 'KEY_' + name.upper()), name.isupper()
    if name.isdigit():
        return getattr(E, 'KEY_' + name), False
    if name in PLAIN:
        return getattr(E, 'KEY_' + PLAIN[name]), False
    if name in SHIFTED:
        base = SHIFTED[name]
        code, _ = key_for(base)
        return code, True
    return None


KEYBOARD_KEYS = sorted({key_for(c)[0] for c in
                        'abcdefghijklmnopqrstuvwxyz0123456789' + ''.join(PLAIN) + ''.join(SHIFTED)}
                       | {code for code, _ in NAMED.values()} | {E.KEY_LEFTSHIFT}
                       | {getattr(E, 'KEY_' + n) for n in EXTRA_KEYS if hasattr(E, 'KEY_' + n)})
KEYBOARD_SET = set(KEYBOARD_KEYS)


def profile_key(name):
    """One unshifted keycode the virtual keyboard can send, or None."""
    if not isinstance(name, str) or not name:
        return None
    if len(name) == 1:
        found = key_for(name.lower() if name.isascii() and name.isalpha() else name)
        return found[0] if found and not found[1] else None
    name = KEY_ALIASES.get(name.lower(), name.lower())
    if name in NAMED:
        return NAMED[name][0]
    code = getattr(E, 'KEY_' + name.upper(), None)
    return code if code in KEYBOARD_SET else None


def ipc(method, *args):
    try:
        p = subprocess.run(['qs', '-p', CONFIG, 'ipc', 'call', 'console', method, *args],
                           capture_output=True, text=True, timeout=1)
        return p.stdout.strip() if p.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def is_true(reply):
    return reply in ('true', '1')


def clean(text):
    """A field safe inside a tab-separated socket line."""
    return ' '.join(str(text).split()) or 'controller'


# -- the host seam -----------------------------------------------------------
def hyprctl_active():
    """(class, title) of the active window, from one read-only hyprctl query."""
    try:
        p = subprocess.run(['hyprctl', 'activewindow', '-j'], capture_output=True, text=True, timeout=1)
        data = json.loads(p.stdout) if p.returncode == 0 else {}
        return (str(data.get('class', '')), str(data.get('title', ''))) if isinstance(data, dict) else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


class Host:
    """Everything the broker reads outside its own devices, in one seam: /proc,
    /sys, the Hyprland event socket and query, the profile directories, the
    runtime directory (the padmode file it writes), and who we are. tests/gamepad_smoke.py replaces the module-level HOST."""
    def __init__(self, proc='/proc', sys='/sys', hypr_socket=None, hyprctl=hyprctl_active,
                 profile_dirs=None, uid=None, pid=None, runtime=None):
        self.proc, self.sys = proc, sys
        self._runtime = runtime
        self.hypr_socket = hypr_socket
        self.hyprctl = hyprctl
        self._profile_dirs = profile_dirs
        self.uid = os.getuid() if uid is None else uid
        self.pid = os.getpid() if pid is None else pid

    def profile_dirs(self):
        if self._profile_dirs is not None:
            return list(self._profile_dirs)
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
        return [SYSTEM_PROFILES, os.path.join(base, 'spawn-point', 'profiles')]

    def runtime(self):
        """$XDG_RUNTIME_DIR/spawn-point: the padmode file."""
        if self._runtime is not None:
            return self._runtime
        base = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
        return os.path.join(base, 'spawn-point')

    def hypr_path(self):
        if self.hypr_socket:
            return self.hypr_socket
        sig = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE')
        if not sig:
            return None
        runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
        for base in (os.path.join(runtime, 'hypr'), '/tmp/hypr'):
            path = os.path.join(base, sig, '.socket2.sock')
            if os.path.exists(path):
                return path
        return None


HOST = Host()


def device_nodes(host, path):
    """The pad's evdev node plus its joydev (js*) and hidraw siblings: Chromium
    may hold any of them while a page reads the Gamepad API."""
    nodes = {path}
    base = os.path.join(host.sys, 'class', 'input', os.path.basename(path), 'device')
    try:
        nodes.update('/dev/input/' + e for e in os.listdir(base) if e.startswith('js') and e[2:].isdigit())
    except OSError:
        pass
    try:
        nodes.update('/dev/' + e for e in os.listdir(os.path.join(base, 'device', 'hidraw'))
                     if e.startswith('hidraw'))
    except OSError:
        pass
    return nodes


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ''


LEVELS = {'Critical': 5, 'Low': 15, 'Normal': 50, 'High': 80, 'Full': 100}


def read_battery(host, path):
    """(percent or -1, charging) from the power_supply that belongs to this pad.
    A HID driver (hid-input, hid-sony, hid-playstation, hid-nintendo, xpadneo,
    and BlueZ pads through uhid) or xpad registers it on the device that is the
    input device's parent, so it is found by walking up from the input node."""
    try:
        input_dir = os.path.realpath(os.path.join(host.sys, 'class', 'input', os.path.basename(path), 'device'))
        supplies = sorted(os.listdir(os.path.join(host.sys, 'class', 'power_supply')))
    except OSError:
        return None
    for entry in supplies:
        supply = os.path.realpath(os.path.join(host.sys, 'class', 'power_supply', entry))
        owner = os.path.dirname(os.path.dirname(supply))
        if not input_dir.startswith(owner + os.sep) or input_dir[len(owner):].count(os.sep) > 3:
            continue
        if read_text(os.path.join(supply, 'scope')) == 'System':
            continue
        if read_text(os.path.join(supply, 'type')) not in ('', 'Battery'):
            continue
        capacity = read_text(os.path.join(supply, 'capacity'))
        if capacity.lstrip('-').isdigit():
            percent = max(-1, min(100, int(capacity)))
        else:
            percent = LEVELS.get(read_text(os.path.join(supply, 'capacity_level')), -1)
        return percent, read_text(os.path.join(supply, 'status')) == 'Charging'
    return None


class GameWatch:
    """Does a Spawn process hold one of the pads' device nodes open? Reads
    /proc/<pid>/fd of our own uid's processes only; same-user fd links need no
    privilege (PTRACE_MODE_READ, which Yama does not restrict). Non-dumpable
    processes refuse the read and are skipped."""
    def __init__(self, host):
        self.host = host
        self.known = {}  # pid -> (ctime of /proc/pid, is a Spawn process)

    def is_spawn(self, base):
        try:
            exe = os.readlink(os.path.join(base, 'exe'))
        except OSError:
            exe = ''
        if exe == SPAWN_DIR or exe.startswith(SPAWN_DIR + '/'):
            return True
        return SPAWN_UNIT in read_text(os.path.join(base, 'cgroup'))

    def spawn_pids(self):
        try:
            names = os.listdir(self.host.proc)
        except OSError:
            return []
        found, seen = [], set()
        for name in names:
            if not name.isdigit() or int(name) == self.host.pid:
                continue
            base = os.path.join(self.host.proc, name)
            try:
                st = os.stat(base)
            except OSError:
                continue
            if st.st_uid != self.host.uid:
                continue
            pid = int(name)
            seen.add(pid)
            cached = self.known.get(pid)
            if not cached or cached[0] != st.st_ctime_ns:
                cached = self.known[pid] = (st.st_ctime_ns, self.is_spawn(base))
            if cached[1]:
                found.append(pid)
        for pid in list(self.known):
            if pid not in seen:
                del self.known[pid]
        return found

    def holds(self, nodes):
        if not nodes:
            return False
        for pid in self.spawn_pids():
            fd_dir = os.path.join(self.host.proc, str(pid), 'fd')
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            for fd in fds:
                try:
                    if os.readlink(os.path.join(fd_dir, fd)) in nodes:
                        return True
                except OSError:
                    continue
        return False


class Hypr:
    """The kiosk session's Hyprland event socket (socket2): the active window.
    Event-driven; one hyprctl query per connection gives the starting window."""
    def __init__(self, host):
        self.host = host
        self.sock = None
        self.buffer = b''
        self.next_try = 0.0
        self.active = None  # (class, title)

    def connect(self, now):
        if self.sock is not None or now < self.next_try:
            return False
        self.next_try = now + 5
        path = self.host.hypr_path()
        if not path:
            return False
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(path)
        except OSError:
            s.close()
            return False
        s.setblocking(False)
        self.sock, self.buffer = s, b''
        start = self.host.hyprctl() if self.host.hyprctl else None
        if start:
            self.active = start
        return True

    def read(self):
        """Consume events; True when the active window changed."""
        try:
            data = self.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            data = b''
        if not data:
            self.close()
            return False
        *lines, self.buffer = (self.buffer + data).split(b'\n')
        changed = False
        for raw in lines:
            event, _, payload = raw.decode('utf-8', 'replace').partition('>>')
            if event == 'activewindow':
                cls, _, title = payload.partition(',')
                if (cls, title) != self.active:
                    self.active, changed = (cls, title), True
        return changed

    def close(self):
        if self.sock is not None:
            self.sock.close()
        self.sock = None

    @property
    def title(self):
        """The Spawn window's title while it is active, else None."""
        if self.active and self.active[0] in SPAWN_CLASSES:
            return self.active[1]
        return None


# -- profiles ----------------------------------------------------------------
def output_for(spec):
    """('key', [codes]) or ('mouse', button) from a mapping value, or None."""
    if isinstance(spec, str):
        spec = {'key': spec}
    if not isinstance(spec, dict):
        return None
    if 'mouse' in spec:
        code = MOUSE_NAMES.get(spec['mouse'])
        return ('mouse', code) if code else None
    keys = spec.get('key')
    keys = [keys] if isinstance(keys, str) else keys
    if not isinstance(keys, list) or not keys:
        return None
    codes = [profile_key(k) for k in keys]
    return None if None in codes else ('key', codes)


class Profile:
    """A per-game key map. JSON: {"id", "name", "match": regex on the Spawn
    window title or null (pin only), "mappings": {input: output}}. Inputs are
    the BUTTON_INPUTS names and left_stick/right_stick. A button maps to a key
    ("space"), a chord ({"key": ["leftctrl", "c"]}) or a mouse button
    ({"mouse": "left"}); a stick to direction keys
    ({"keys": {"up": "w", "left": "a", "down": "s", "right": "d"}}) or to
    mouse look ({"look": {"speed": 1.0, "invert_y": false}})."""
    def __init__(self, data):
        if not isinstance(data, dict) or not isinstance(data.get('id'), str) or not data['id'].strip():
            raise ValueError('profile needs an id')
        self.id = clean(data['id'])
        self.name = clean(data.get('name') or self.id)
        match = data.get('match')
        self.match = match if isinstance(match, str) and match else None
        try:
            self.regex = re.compile(self.match) if self.match else None
        except re.error as error:
            raise ValueError(f'bad match: {error}') from None
        self.buttons, self.sticks = {}, {}
        mappings = data.get('mappings') or {}
        if not isinstance(mappings, dict):
            raise ValueError('mappings must be an object')
        for name, spec in mappings.items():
            if name in BUTTON_INPUTS:
                out = output_for(spec)
                if out:
                    self.buttons[name] = out
            elif name in STICKS and isinstance(spec, dict):
                if isinstance(spec.get('keys'), dict):
                    dirs = {d: output_for(v) for d, v in spec['keys'].items() if d in ('up', 'down', 'left', 'right')}
                    self.sticks[name] = ('keys', {d: o for d, o in dirs.items() if o})
                elif 'look' in spec:
                    look = spec['look'] if isinstance(spec['look'], dict) else {}
                    try:
                        speed = min(5.0, max(0.1, float(look.get('speed', 1.0))))
                    except (TypeError, ValueError):
                        speed = 1.0
                    self.sticks[name] = ('look', speed, bool(look.get('invert_y', False)))

    def matches(self, title):
        return bool(self.regex and title is not None and self.regex.search(title))

    def summary(self):
        return {'id': self.id, 'name': self.name, 'match': self.match}


def load_profiles(dirs):
    """Profiles by id, in file-name order; a later directory overrides an id."""
    profiles = {}
    for directory in dirs:
        try:
            names = sorted(n for n in os.listdir(directory) if n.endswith('.json'))
        except OSError:
            continue
        for name in names:
            try:
                with open(os.path.join(directory, name)) as f:
                    profile = Profile(json.load(f))
            except (OSError, ValueError):
                continue  # a broken file never takes the broker down
            profiles.pop(profile.id, None)
            profiles[profile.id] = profile
    return profiles


def rumble_effect():
    """A short, weak rumble."""
    return ff.Effect(E.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(45, 0),
                     ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=0, weak_magnitude=0x3000)))


class Axis:
    """An absolute axis normalised to -1..1 (sticks) or 0..1 (triggers)."""
    def __init__(self, dev, code, trigger=False):
        self.value = 0.0
        self.trigger = trigger
        self.lo = self.hi = None
        try:
            info = dev.absinfo(code)
            if info.max > info.min:
                self.lo, self.hi = info.min, info.max
        except (OSError, KeyError):
            pass

    def update(self, raw):
        if self.lo is None:
            return
        span = self.hi - self.lo
        self.value = (raw - self.lo) / span if self.trigger else (raw - self.lo) / span * 2 - 1


def curve(value, deadzone=0.14):
    """Deadzone, then a squared response: fine control near the centre."""
    mag = abs(value)
    if mag <= deadzone:
        return 0.0
    return math.copysign(((mag - deadzone) / (1 - deadzone)) ** 2, value)


class Stick:
    """One left-stick axis as a one-step-per-push D-pad, with hysteresis."""
    def __init__(self, minus, plus):
        self.pushed = 0
        self.minus, self.plus = minus, plus

    def step(self, value):
        if self.pushed and abs(value) < 0.3:
            self.pushed = 0
        elif not self.pushed and value <= -0.7:
            self.pushed = -1
            return self.minus
        elif not self.pushed and value >= 0.7:
            self.pushed = 1
            return self.plus
        return None


class Pad:
    def __init__(self, dev, nodes=None):
        self.dev = dev
        self.held = set()
        self.axes = {E.ABS_X: Axis(dev, E.ABS_X), E.ABS_Y: Axis(dev, E.ABS_Y),
                     E.ABS_RX: Axis(dev, E.ABS_RX), E.ABS_RY: Axis(dev, E.ABS_RY),
                     E.ABS_Z: Axis(dev, E.ABS_Z, trigger=True), E.ABS_RZ: Axis(dev, E.ABS_RZ, trigger=True)}
        self.nav = {E.ABS_X: Stick('left', 'right'), E.ABS_Y: Stick('up', 'down')}
        self.hat = {E.ABS_HAT0X: 0, E.ABS_HAT0Y: 0}
        self.nodes = set(nodes) if nodes else {getattr(dev, 'path', '')}
        self.name = clean(getattr(dev, 'name', '') or 'controller')
        self.guide_down = None    # clock time Guide went down
        self.guide_fired = False  # the hold already fired
        self.select_tap = False   # Select went down alone; a release then is a tap
        self.battery = None       # (percent, charging) last reported
        self.low_sent = False
        self.trig = {}            # profile: 'lt'/'rt' pressed through the analog axis
        self.dirs = {}            # profile: stick axis -> -1/0/1
        self.effect = None
        try:
            self.ff = ff is not None and E.FF_RUMBLE in dev.capabilities().get(E.EV_FF, [])
        except (OSError, AttributeError):
            self.ff = False
        info = getattr(dev, 'info', None)
        vendor, product = getattr(info, 'vendor', 0), getattr(info, 'product', 0)
        self.family = padnative.family(vendor, product, self.name)
        self.source = padnative.Source(dev, 'pad', self.family, product)
        self.source.pad = self

    def trigger(self, axis, button):
        return 1.0 if button in self.held else self.axes[axis].value

    def rumble(self):
        if not self.ff:
            return
        try:
            if self.effect is None:
                self.effect = self.dev.upload_effect(rumble_effect())
            self.dev.write(E.EV_FF, self.effect, 1)
        except (OSError, AttributeError, TypeError):
            self.ff = False  # the driver refused; stop trying


class Extra:
    """A controller's other input device: a PlayStation touchpad, or motion
    sensors (PlayStation, Switch, Steam). Read in native mode; the touchpad
    is grabbed then, so it doesn't also move the desktop pointer."""
    def __init__(self, dev, kind, parent):
        self.dev, self.parent = dev, parent
        info = getattr(dev, 'info', None)
        fam = padnative.family(getattr(info, 'vendor', 0), getattr(info, 'product', 0))
        self.source = padnative.Source(dev, kind, fam, getattr(info, 'product', 0))
        self.source.pad = None


def hid_parent(host, path):
    """The HID device a pad's input devices share (its gamepad, touchpad and
    motion sensors are siblings under it), and that device's driver."""
    try:
        parent = os.path.realpath(os.path.join(host.sys, 'class', 'input', os.path.basename(path), 'device', 'device'))
    except OSError:
        return None, ''
    driver = os.path.join(parent, 'driver')
    return parent, os.path.basename(os.path.realpath(driver)) if os.path.exists(driver) else ''


LIGHTBAR = {'mouse': (0, 64, 255), 'native': (170, 0, 255), 'game': (0, 200, 80)}


def set_lightbar(host, path, rgb):
    """A PlayStation pad's lightbar, by controller mode. hid-playstation names
    the LEDs after the gamepad's input device: inputN:rgb:indicator (DualSense,
    multicolour) or inputN:red / :green / :blue (DualShock 4). udev gives the
    kiosk group write access (71-spawn-gamepad.rules)."""
    try:
        name = os.path.basename(os.path.realpath(os.path.join(host.sys, 'class', 'input', os.path.basename(path), 'device')))
        leds = os.path.join(host.sys, 'class', 'leds')
        entries = [e for e in os.listdir(leds) if e.startswith(name + ':')]
    except OSError:
        return
    for entry in entries:
        base = os.path.join(leds, entry)
        try:
            if os.path.exists(os.path.join(base, 'multi_intensity')):
                with open(os.path.join(base, 'multi_intensity'), 'w') as f:
                    f.write('%d %d %d' % rgb)
                with open(os.path.join(base, 'brightness'), 'w') as f:
                    f.write('255')
            elif entry.rsplit(':', 1)[-1] in ('red', 'green', 'blue'):
                with open(os.path.join(base, 'brightness'), 'w') as f:
                    f.write(str(rgb[('red', 'green', 'blue').index(entry.rsplit(':', 1)[-1])]))
        except OSError:
            continue


# Automatic mouse/game switching watches which processes hold the pad. Spawn's
# preload listens for gamepadconnected on every page (its pad-edge telemetry),
# so Chromium opens every controller at startup and keeps it open: "Spawn holds
# the pad" is always true and cannot tell its menus from a game (seen in the VM
# harness). So it ships off; L3+R3 switches by hand, and a matched game profile
# still switches by window title. The owner can turn it on in Settings.
AUTOMODE_DEFAULT = False


class Settings:
    def __init__(self):
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
        self.path = os.path.join(base, 'spawn-point', 'controller.json')
        self.mouse, self.speed = True, 1.0
        self.automode, self.rumble, self.profile = AUTOMODE_DEFAULT, True, 'auto'
        self.native = False  # leaving mouse mode goes to native mode, not game mode
        try:
            with open(self.path) as f:
                data = json.load(f)
            self.mouse = bool(data.get('mouse', True))
            self.speed = min(3.0, max(0.25, float(data.get('speed', 1.0))))
            self.automode = bool(data.get('automode', AUTOMODE_DEFAULT))
            self.rumble = bool(data.get('rumble', True))
            self.native = bool(data.get('native', False))
            profile = data.get('profile', 'auto')
            self.profile = profile if isinstance(profile, str) and profile else 'auto'
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + '.tmp', 'w') as f:
                json.dump({'mouse': self.mouse, 'speed': self.speed, 'automode': self.automode,
                           'rumble': self.rumble, 'profile': self.profile, 'native': self.native}, f)
            os.replace(self.path + '.tmp', self.path)
        except OSError:
            pass


class Virtual:
    """The virtual mouse and keyboard. Absent if /dev/uinput is unavailable."""
    def __init__(self):
        self.mouse = self.keyboard = None
        self.down = set()  # virtual buttons and keys currently held
        if UInput is None:
            return
        try:
            self.mouse = UInput({E.EV_KEY: [E.BTN_LEFT, E.BTN_RIGHT, E.BTN_MIDDLE],
                                 E.EV_REL: [E.REL_X, E.REL_Y, E.REL_WHEEL, E.REL_HWHEEL,
                                            E.REL_WHEEL_HI_RES, E.REL_HWHEEL_HI_RES]},
                                name='Spawn Point controller mouse')
            self.keyboard = UInput({E.EV_KEY: KEYBOARD_KEYS}, name='Spawn Point controller keyboard')
        except (OSError, PermissionError):
            self.mouse = self.keyboard = None

    @property
    def ready(self):
        return self.mouse is not None and self.keyboard is not None

    def move(self, dx, dy):
        if dx:
            self.mouse.write(E.EV_REL, E.REL_X, dx)
        if dy:
            self.mouse.write(E.EV_REL, E.REL_Y, dy)
        self.mouse.syn()

    def scroll(self, hi_v, ticks_v, hi_h, ticks_h):
        for code, value in ((E.REL_WHEEL_HI_RES, hi_v), (E.REL_WHEEL, ticks_v),
                            (E.REL_HWHEEL_HI_RES, hi_h), (E.REL_HWHEEL, ticks_h)):
            if value:
                self.mouse.write(E.EV_REL, code, value)
        self.mouse.syn()

    def button(self, code, down):
        self.mouse.write(E.EV_KEY, code, 1 if down else 0)
        self.mouse.syn()
        (self.down.add if down else self.down.discard)(code)

    def keys(self, codes, down):
        for code in (codes if down else reversed(codes)):
            self.keyboard.write(E.EV_KEY, code, 1 if down else 0)
            (self.down.add if down else self.down.discard)(code)
        self.keyboard.syn()

    def type(self, name):
        found = key_for(name)
        if not found:
            return
        code, shift = found
        codes = [E.KEY_LEFTSHIFT, code] if shift else [code]
        self.keys(codes, True)
        self.keys(codes, False)

    def emit(self, output, down):
        kind, codes = output
        if kind == 'mouse':
            self.button(codes, down)
        else:
            self.keys(codes, down)

    def release_all(self):
        """Let go of anything held, so a mode change never leaves a stuck key."""
        if not self.ready or not self.down:
            return
        buttons = [c for c in self.down if c in (E.BTN_LEFT, E.BTN_RIGHT, E.BTN_MIDDLE)]
        for code in buttons:
            self.button(code, False)
        held = [c for c in self.down if c not in buttons]
        if held:
            self.keys(held, False)


class Link:
    """The overlay socket: a listening Unix socket and its connected clients."""
    def __init__(self):
        runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
        directory = os.path.join(runtime, 'spawn-point')
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        self.path = os.path.join(directory, 'controller.sock')
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(4)
        self.server.setblocking(False)
        self.clients = {}

    def accept(self):
        try:
            conn, _ = self.server.accept()
        except BlockingIOError:
            return None
        conn.setblocking(False)
        self.clients[conn] = b''
        return conn

    def read(self, conn):
        try:
            data = conn.recv(4096)
        except (BlockingIOError, InterruptedError):
            return []
        except OSError:
            data = b''
        if not data:
            self.drop(conn)
            return []
        buffer = self.clients[conn] + data
        *lines, self.clients[conn] = buffer.split(b'\n')
        return [line.decode('utf-8', 'replace') for line in lines]

    def send(self, line):
        for conn in list(self.clients):
            try:
                conn.sendall((line + '\n').encode())
            except OSError:
                self.drop(conn)

    def drop(self, conn):
        self.clients.pop(conn, None)
        conn.close()


class Broker:
    def __init__(self, virtual=None, link=None, settings=None, host=None, clock=None):
        self.host = host if host is not None else HOST
        self.clock = clock or time.monotonic
        self.settings = settings or Settings()
        self.virtual = virtual if virtual is not None else Virtual()
        self.link = link if link is not None else Link()
        self.pads = {}
        self.extras = {}         # path -> Extra
        self.grabbed = set()
        self.menu = False
        self.osk = False
        self.quick = False
        now = self.clock()
        self.next_scan = self.next_poll = self.next_watch = self.next_battery = 0.0
        self.next_report = now + BATTERY_REPORT
        self.next_rumble = 0.0
        self.next_activity = 0.0
        self.last_tick = now
        self.carry = [0.0, 0.0, 0.0, 0.0]  # pointer x/y, scroll v/h remainders
        self.notches = [0, 0]  # high-resolution scroll not yet a whole notch
        self.mouse_held = set()
        self.profile_held = {}  # profile source name -> output held down
        # The effective mouse/game choice, separate from the persisted manual
        # preference (settings.mouse) that applies while automode is off.
        self.mouse = self.settings.mouse
        self.manual = False      # a hand-made choice, pinned until the next game change
        self.game_signal = None  # a game holds the pad, or a profile matched the title
        self.held = False        # a Spawn process holds the pad (debounced)
        self.released_at = None
        self.watch = GameWatch(self.host)
        self.hypr = Hypr(self.host)
        self.profiles = load_profiles(self.host.profile_dirs())
        self.active = None
        self.profile_sent = None
        self.padmode = None      # what the padmode file says
        self.native = padnative.Native(self.link.send, self.quick_toggle, self.clock)
        self.native_on = False   # native route at the last loop
        self.refresh_profile(announce=False)

    # -- modes ---------------------------------------------------------------
    @property
    def mouse_mode(self):
        return self.mouse and self.virtual.ready

    @property
    def profile_mode(self):
        """A key-map profile wins over native mode too: it says this game wants keys."""
        return not self.mouse_mode and self.virtual.ready and self.active is not None

    @property
    def native_mode(self):
        return not self.mouse_mode and self.settings.native and not self.profile_mode

    def mode_name(self):
        return 'mouse' if self.mouse_mode else 'native' if self.settings.native else 'game'

    def route(self):
        if self.quick:
            return 'quick'
        if self.menu:
            return 'menu'
        if self.osk:
            return 'osk'
        if self.mouse_mode:
            return 'mouse'
        if self.profile_mode:
            return 'profile'
        if self.native_mode:
            if self.virtual.ready and self.hypr.active and self.hypr.title is None:
                return 'mouse'  # the sign-in pane: Spawn's page script can't drive it
            return 'native'
        return 'game'

    def wants_grab(self):
        return self.route() not in ('game', 'native')

    def publish_mode(self):
        """Tell Spawn's pages (spawn-pad/main.js) whether native mode is on:
        native-paused while the menu, keyboard, quick panel or sign-in pointer
        holds the pad (Chromium's view of a grabbed pad is frozen)."""
        if self.native_mode:
            mode = 'native' if self.route() == 'native' else 'native-paused'
        else:
            mode = self.mode_name()
        if mode == self.padmode:
            return
        for path, pad in self.pads.items():
            if pad.family == 'playstation':
                set_lightbar(self.host, path, LIGHTBAR[self.mode_name()])
        directory = self.host.runtime()
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            with open(os.path.join(directory, '.padmode'), 'w') as f:
                f.write(mode + '\n')
            os.replace(os.path.join(directory, '.padmode'), os.path.join(directory, 'padmode'))
            self.padmode = mode
        except OSError:
            pass

    def state_line(self):
        mouse = '-' if not self.virtual.ready else ('1' if self.mouse else '0')
        return (f'state mouse={mouse} speed={self.settings.speed:.2f} '
                f'rumble={int(self.settings.rumble)} automode={int(self.settings.automode)} '
                f'native={int(self.settings.native)}')

    def gamemode_line(self):
        how = 'auto' if self.settings.automode and not self.manual else 'manual'
        return f'gamemode {how}\t{0 if self.mouse_mode else 1}'

    def profile_line(self):
        how = 'auto' if self.settings.profile == 'auto' else 'pinned'
        return f'profile {self.active.name if self.active else "none"}\t{how}'

    def battery_line(self, pad):
        percent, charging = pad.battery or (-1, False)
        return f'battery {pad.name}\t{percent}\t{1 if charging else 0}'

    def status(self):
        self.link.send(self.state_line())
        self.link.send(self.gamemode_line())
        self.link.send(self.profile_line())
        for pad in self.pads.values():
            self.link.send(f'padinfo {pad.name}\t{pad.family}')
            if pad.battery is not None:
                self.link.send(self.battery_line(pad))

    def toast_mode(self):
        self.link.send('toast ' + {
            'mouse': 'controller is a mouse · L3+R3 for native controls',
            'native': 'controller drives spawn · L3+R3 for game controls',
            'game': 'controller goes to the game · L3+R3 for mouse'}[self.mode_name()])

    def set_mouse(self, on, announce=True):
        self.set_mode('mouse' if on else 'native' if self.settings.native else 'game', announce)

    def cycle_mode(self):
        """L3 + R3: mouse, native, game, and round again (no mouse without uinput)."""
        following = {'mouse': 'native', 'native': 'game', 'game': 'mouse'}[self.mode_name()]
        self.set_mode('native' if following == 'mouse' and not self.virtual.ready else following)

    def set_mode(self, mode, announce=True):
        """A hand-made choice (L3+R3, or the overlay): persisted, and pinned
        until the next change in whether a game wants the controller."""
        on = mode == 'mouse'
        self.settings.mouse = on
        if not on:
            self.settings.native = mode == 'native'
        self.settings.save()
        self.manual = self.settings.automode
        self.mouse = on
        self.release_held()
        self.link.send(self.gamemode_line())
        self.link.send(self.state_line())
        if announce:
            self.toast_mode()

    def apply_auto(self, force=False):
        """Follow the game signal unless automode is off or a choice is pinned."""
        if not self.settings.automode or self.manual or self.game_signal is None:
            return
        want = not self.game_signal
        changed = want != self.mouse
        if not changed and not force:
            return
        self.mouse = want
        if changed:
            self.release_held()
        self.link.send(self.gamemode_line())
        self.link.send(self.state_line())
        if changed:
            self.toast_mode()

    def update_auto(self):
        auto_profile = self.settings.profile == 'auto' and self.active is not None
        signal = self.held or auto_profile
        if signal == self.game_signal:
            return
        self.game_signal = signal
        self.manual = False  # a pinned choice lasts until the game state changes
        self.apply_auto(force=True)

    def release_held(self):
        self.virtual.release_all()
        self.mouse_held.clear()
        self.profile_held.clear()
        for pad in self.pads.values():
            pad.trig.clear()
            pad.dirs.clear()
        self.carry = [0.0, 0.0, 0.0, 0.0]
        self.notches = [0, 0]

    # -- profiles --------------------------------------------------------------
    def pick_profile(self):
        pin = self.settings.profile
        if pin == 'none':
            return None
        if pin != 'auto' and pin in self.profiles:
            return self.profiles[pin]
        title = self.hypr.title
        return next((p for p in self.profiles.values() if p.matches(title)), None)

    def refresh_profile(self, announce=True):
        new = self.pick_profile()
        if new is not self.active:
            if self.profile_mode:
                self.release_held()
            self.active = new
        line = self.profile_line()
        if line != self.profile_sent:
            self.profile_sent = line
            if announce:
                self.link.send(line)

    def reload_profiles(self):
        self.profiles = load_profiles(self.host.profile_dirs())
        if self.active is not None:
            self.active = self.profiles.get(self.active.id)

    def on_window(self):
        if self.native_mode:
            self.release_held()  # native mode is a mouse over the sign-in pane only
        self.refresh_profile()
        self.update_auto()

    # -- overlay messages ------------------------------------------------------
    def on_line(self, line):
        verb, _, arg = line.strip().partition(' ')
        if verb == 'key' and self.virtual.ready:
            self.virtual.type(arg)
        elif verb == 'osk':
            self.osk = arg == '1'
            self.release_held()
        elif verb == 'quick':
            self.quick = arg == '1'
            self.release_held()
        elif verb == 'mouse':
            self.set_mouse(arg == '1')
        elif verb == 'mode' and arg in ('mouse', 'native', 'game'):
            self.set_mode(arg)
        elif verb == 'speed':
            try:
                self.settings.speed = min(3.0, max(0.25, float(arg)))
                self.settings.save()
                self.link.send(self.state_line())
            except ValueError:
                pass
        elif verb == 'rumble':
            self.settings.rumble = arg == '1'
            self.settings.save()
            self.link.send(self.state_line())
        elif verb == 'automode':
            self.settings.automode = arg == '1'
            self.settings.save()
            self.manual = False
            if self.settings.automode:
                self.next_watch = 0.0  # look again now; nothing was watched while off
                self.apply_auto(force=True)
            self.link.send(self.state_line())
            self.link.send(self.gamemode_line())
        elif verb == 'profile':
            self.reload_profiles()
            if arg in ('auto', 'none') or arg in self.profiles:
                self.settings.profile = arg
                self.settings.save()
            self.profile_sent = None  # always answer
            self.refresh_profile()
            self.update_auto()
        elif verb == 'profiles?':
            self.reload_profiles()
            self.refresh_profile()
            self.link.send('profiles ' + json.dumps([p.summary() for p in self.profiles.values()],
                                                    separators=(',', ':'), ensure_ascii=False))
        elif verb == 'hello':
            self.status()
        elif verb == 'buzz':
            last = self.native.last
            self.rumble(last.pad if last is not None else None)

    # -- devices ---------------------------------------------------------------
    def adopt(self, path, dev):
        pad = self.pads[path] = Pad(dev, device_nodes(self.host, path))
        pad.parent = hid_parent(self.host, path)[0]
        self.next_battery = 0.0
        self.link.send(f'padinfo {pad.name}\t{pad.family}')
        if pad.family == 'playstation':
            set_lightbar(self.host, path, LIGHTBAR[self.mode_name()])
        return pad

    def adopt_extra(self, path, dev):
        """A controller's touchpad or motion sensors (padnative.classify), if
        it belongs to one of the controller drivers; else None."""
        parent, driver = hid_parent(self.host, path)
        try:
            caps, props = dev.capabilities(), set(dev.input_props())
        except (OSError, AttributeError):
            return None
        kind = padnative.classify(getattr(dev, 'name', ''), caps, props, driver)
        if kind not in ('touchpad', 'motion'):
            return None
        extra = self.extras[path] = Extra(dev, kind, parent)
        return extra

    def owner(self, extra):
        return next((p for p in self.pads.values() if getattr(p, 'parent', None) == extra.parent), None)

    def scan(self):
        for path in list_devices():
            if path in self.pads:
                continue
            try:
                if path in self.extras:
                    continue
                dev = InputDevice(path)
                if E.BTN_GAMEPAD in dev.capabilities().get(E.EV_KEY, []):
                    self.adopt(path, dev)
                elif not self.adopt_extra(path, dev):
                    dev.close()
            except OSError:
                continue

    def drop(self, path):
        pad = self.pads.pop(path, None) or self.extras.pop(path, None)
        self.grabbed.discard(path)
        if pad:
            try:
                pad.dev.close()
            except OSError:
                pass

    def sync_grabs(self):
        want = self.wants_grab()
        for path, pad in list(self.pads.items()):
            try:
                if want and path not in self.grabbed:
                    pad.dev.grab(); self.grabbed.add(path)
                elif not want and path in self.grabbed:
                    pad.dev.ungrab(); self.grabbed.discard(path)
            except OSError:
                self.drop(path)
        # Native mode: the PlayStation touchpad is the page's, not the desktop pointer's.
        native = self.route() == 'native'
        for path, extra in list(self.extras.items()):
            want = native and extra.source.kind == 'touchpad'
            try:
                if want and path not in self.grabbed:
                    extra.dev.grab(); self.grabbed.add(path)
                elif not want and path in self.grabbed:
                    extra.dev.ungrab(); self.grabbed.discard(path)
            except OSError:
                self.drop(path)

    # -- timers ----------------------------------------------------------------
    def timers(self, now):
        for pad in self.pads.values():
            if pad.guide_down is not None and not pad.guide_fired and now - pad.guide_down >= HOLD:
                pad.guide_fired = True
                self.guide_hold()
        if now >= self.next_watch:
            self.next_watch = now + WATCH_EVERY
            self.watch_pads(now)
        if now >= self.next_battery:
            self.next_battery = now + BATTERY_EVERY
            self.check_batteries(now)
        if self.hypr.connect(now):
            self.on_window()

    def watch_pads(self, now):
        if not self.settings.automode:
            return
        nodes = set().union(*(p.nodes for p in self.pads.values()))
        if self.watch.holds(nodes):
            self.held, self.released_at = True, None
        elif self.held:
            # Debounce: a page reload closes and reopens the device.
            if self.released_at is None:
                self.released_at = now
            elif now - self.released_at >= RELEASE_AFTER:
                self.held, self.released_at = False, None
        self.update_auto()

    def check_batteries(self, now):
        report = now >= self.next_report
        if report:
            self.next_report = now + BATTERY_REPORT
        for path, pad in self.pads.items():
            reading = read_battery(self.host, path) or (-1, False)
            if report or reading != pad.battery:
                pad.battery = reading
                self.link.send(self.battery_line(pad))
            percent, charging = reading
            if 0 <= percent <= LOW_BATTERY and not charging and not pad.low_sent:
                pad.low_sent = True
                self.link.send(f'lowbattery {pad.name}\t{percent}')
            elif percent > LOW_BATTERY + 5:
                pad.low_sent = False  # charged again: warn again next time

    # -- input -----------------------------------------------------------------
    def rumble(self, pad):
        now = self.clock()
        if pad is None or not self.settings.rumble or now < self.next_rumble:
            return
        self.next_rumble = now + 0.06
        pad.rumble()

    def menu_input(self, action, pad=None):
        self.menu = is_true(ipc('input', action))
        self.rumble(pad)

    def quick_input(self, action, pad=None):
        self.link.send('quick ' + action)
        self.rumble(pad)

    def toggle_menu(self):
        self.release_held()
        self.menu = is_true(ipc('toggle'))
        self.next_poll = self.clock() + 1

    def quick_toggle(self):
        self.release_held()
        self.link.send('quick toggle')

    def guide_tap(self):
        """Pointer and native mode: the full menu. Game mode: the quick panel,
        the thing a player reaches for mid-game; holding Guide then opens the
        full menu."""
        if self.quick:
            self.link.send('quick close')
        elif self.menu or self.mouse_mode or self.native_mode:
            self.toggle_menu()
        else:
            self.quick_toggle()

    def guide_hold(self):
        """The other one of the two: pointer and native mode, the quick panel;
        game mode, the full menu."""
        if self.mouse_mode or self.native_mode or self.menu:
            self.quick_toggle()
        else:
            if self.quick:
                self.link.send('quick close')
            self.toggle_menu()

    def guide_event(self, pad, value):
        """A tap (released within HOLD) and a hold do different things (see
        guide_tap / guide_hold). The hold fires from timers() at HOLD, not at
        the release."""
        if value == 1:
            pad.guide_down, pad.guide_fired = self.clock(), False
            self.release_held()
        elif value == 0 and pad.guide_down is not None:
            if not pad.guide_fired:
                if self.clock() - pad.guide_down < HOLD:
                    self.guide_tap()
                else:
                    self.guide_hold()
            pad.guide_down, pad.guide_fired = None, False

    def activity(self):
        """Tell the idle monitor someone is playing, at most once per ACTIVITY_EVERY."""
        now = self.clock()
        if now >= self.next_activity:
            self.next_activity = now + ACTIVITY_EVERY
            self.link.send('activity')

    def key_event(self, pad, code, value):
        if value == 1:
            self.activity()
        if code in GUIDE:
            self.guide_event(pad, value)
            return
        if value == 0:
            pad.held.discard(code)
            mode = self.route()
            if code == E.BTN_SELECT and pad.select_tap:
                pad.select_tap = False
                if mode in ('mouse', 'osk'):
                    self.link.send('select')
            if mode == 'mouse':
                self.mouse_release(code)
            elif mode == 'profile':
                self.profile_release(BUTTON_NAMES.get(code))
            elif mode == 'native':
                self.native.key(pad.source, code, 0)
            return
        if value != 1:
            return
        pad.held.add(code)
        pad.select_tap = code == E.BTN_SELECT  # any other press makes it a chord
        if code in (E.BTN_START, E.BTN_SELECT) and {E.BTN_START, E.BTN_SELECT} <= pad.held:
            pad.select_tap = False
            self.toggle_menu()
            return
        if (code in (E.BTN_THUMBL, E.BTN_THUMBR) and {E.BTN_THUMBL, E.BTN_THUMBR} <= pad.held
                and not self.menu and not self.quick):
            if self.osk:
                self.link.send('osk close')
            self.cycle_mode()
            return
        mode = self.route()
        if mode in ('quick', 'menu'):
            action = MENU_ACTIONS.get(code)
            if action:
                (self.quick_input if mode == 'quick' else self.menu_input)(action, pad)
        elif mode == 'osk':
            action = OSK_ACTIONS.get(code)
            if action:
                self.link.send('osk ' + action)
        elif mode == 'mouse':
            self.mouse_press(code)
        elif mode == 'profile':
            name = BUTTON_NAMES.get(code)
            self.profile_press(name, self.active.buttons.get(name))
        elif mode == 'native':
            self.native.key(pad.source, code, 1)

    def mouse_press(self, code):
        if code == E.BTN_NORTH:
            self.link.send('osk toggle')
        elif code in MOUSE_BUTTONS:
            self.virtual.button(MOUSE_BUTTONS[code], True)
            self.mouse_held.add(code)
        elif code in MOUSE_KEYS:
            self.virtual.keys(MOUSE_KEYS[code], True)
            self.mouse_held.add(code)

    def mouse_release(self, code):
        if code not in self.mouse_held:
            return
        self.mouse_held.discard(code)
        if code in MOUSE_BUTTONS:
            self.virtual.button(MOUSE_BUTTONS[code], False)
        elif code in MOUSE_KEYS:
            self.virtual.keys(MOUSE_KEYS[code], False)

    def profile_press(self, source, output):
        if source is None or output is None or source in self.profile_held:
            return
        self.profile_held[source] = output
        self.virtual.emit(output, True)

    def profile_release(self, source):
        output = self.profile_held.pop(source, None) if source else None
        if output:
            self.virtual.emit(output, False)

    def profile_axis(self, pad, code):
        if code in TRIGGER_AXES:
            name, value = TRIGGER_AXES[code], pad.axes[code].value
            if not pad.trig.get(name) and value >= 0.6:
                pad.trig[name] = True
                self.profile_press(name, self.active.buttons.get(name))
            elif pad.trig.get(name) and value <= 0.4:
                pad.trig[name] = False
                self.profile_release(name)
            return
        if code not in AXIS_STICK:
            return
        stick, index = AXIS_STICK[code]
        mapping = self.active.sticks.get(stick)
        if not mapping or mapping[0] != 'keys':
            return
        value, current = pad.axes[code].value, pad.dirs.get(code, 0)
        new = -1 if value <= -0.5 else 1 if value >= 0.5 else (0 if abs(value) < 0.35 else current)
        if new == current:
            return
        names = ('left', 'right') if index == 0 else ('up', 'down')
        if current:
            self.profile_release(f'{stick}.{names[current > 0]}')
        pad.dirs[code] = new
        if new:
            direction = names[new > 0]
            self.profile_press(f'{stick}.{direction}', mapping[1].get(direction))

    def abs_event(self, pad, code, value):
        if code in pad.axes:
            pad.axes[code].update(value)
            axis = pad.axes[code]
            if (axis.value > 0.14) if axis.trigger else abs(curve(axis.value)) > 0:
                self.activity()  # past the deadzone, or a trigger pressed
        elif code in pad.hat and value:
            self.activity()
        mode = self.route()
        if mode == 'native':
            self.native.axis(pad.source, code, value)
            if code in pad.hat:
                pad.hat[code] = value
            return
        if code in pad.hat:
            previous, pad.hat[code] = pad.hat[code], value
            if mode == 'mouse':
                if previous and (code, previous) in HAT_KEYS:
                    self.virtual.keys([HAT_KEYS[(code, previous)]], False)
                if value and (code, value) in HAT_KEYS:
                    self.virtual.keys([HAT_KEYS[(code, value)]], True)
                return
            if mode == 'profile':
                if previous and (code, previous) in HAT_DPAD:
                    self.profile_release(HAT_DPAD[(code, previous)])
                if value and (code, value) in HAT_DPAD:
                    name = HAT_DPAD[(code, value)]
                    self.profile_press(name, self.active.buttons.get(name))
                return
        elif mode == 'profile':
            self.profile_axis(pad, code)
            return
        action = None
        if code == E.ABS_HAT0Y and value:
            action = 'up' if value < 0 else 'down'
        elif code == E.ABS_HAT0X and value:
            action = 'left' if value < 0 else 'right'
        elif code in pad.nav and code in pad.axes:
            action = pad.nav[code].step(pad.axes[code].value)
        if action and mode == 'quick':
            self.quick_input(action, pad)
        elif action and mode == 'menu':
            self.menu_input(action, pad)
        elif action and mode == 'osk':
            self.link.send('osk ' + action)

    def looks(self):
        """The profile's mouse-look sticks: (x axis, y axis, speed, invert_y)."""
        if self.route() != 'profile':
            return []
        return [(*STICKS[name], m[1], m[2]) for name, m in self.active.sticks.items() if m[0] == 'look']

    def moving(self):
        mode = self.route()
        if mode == 'native':
            return self.native.busy()
        if mode == 'profile':
            return any(abs(curve(p.axes[x].value)) > 0 or abs(curve(p.axes[y].value)) > 0
                       for p in self.pads.values() for x, y, _, _ in self.looks())
        if mode != 'mouse':
            return False
        return any(abs(curve(p.axes[a].value)) > 0 for p in self.pads.values()
                   for a in (E.ABS_X, E.ABS_Y, E.ABS_RX, E.ABS_RY))

    def tick(self, now):
        dt, self.last_tick = min(0.05, now - self.last_tick), now
        native = self.route() == 'native'
        if native != self.native_on:
            self.native_on = native
            self.native.reset()  # leaving or pausing: nothing held carries over
        if native:
            motions = {}
            for extra in self.extras.values():
                owner = self.owner(extra)
                extra.source.pad = owner
                if owner is not None and extra.source.kind == 'motion':
                    motions[id(owner)] = extra.source
                    extra.source.family = owner.family
            self.native.tick(now, dt, [(p.source, p) for p in self.pads.values()], motions)
            return
        if not self.moving():
            self.carry = [0.0, 0.0, 0.0, 0.0]
            self.notches = [0, 0]
            return
        c = self.carry
        if self.route() == 'profile':
            for pad in self.pads.values():
                for x, y, speed, invert in self.looks():
                    rate = 1100 * self.settings.speed * speed
                    c[0] += curve(pad.axes[x].value) * rate * dt
                    c[1] += curve(pad.axes[y].value) * rate * dt * (-1 if invert else 1)
            dx, dy = int(c[0]), int(c[1])
            c[0] -= dx; c[1] -= dy
            if dx or dy:
                self.virtual.move(dx, dy)
            return
        px = py = sv = sh = 0.0
        for pad in self.pads.values():
            boost = 1 + 1.6 * pad.trigger(E.ABS_RZ, E.BTN_TR2) - 0.65 * pad.trigger(E.ABS_Z, E.BTN_TL2)
            rate = 1100 * self.settings.speed * max(0.2, boost)
            px += curve(pad.axes[E.ABS_X].value) * rate * dt
            py += curve(pad.axes[E.ABS_Y].value) * rate * dt
            # Up on the stick scrolls up; 120 high-resolution units are one notch.
            sv += -curve(pad.axes[E.ABS_RY].value) * 14 * 120 * dt
            sh += curve(pad.axes[E.ABS_RX].value) * 14 * 120 * dt
        c[0] += px; c[1] += py; c[2] += sv; c[3] += sh
        dx, dy = int(c[0]), int(c[1])
        c[0] -= dx; c[1] -= dy
        if dx or dy:
            self.virtual.move(dx, dy)
        hv, hh = int(c[2]), int(c[3])
        if hv or hh:
            c[2] -= hv; c[3] -= hh
            # Whole notches too, for clients without high-resolution scrolling.
            n = self.notches
            n[0] += hv; n[1] += hh
            tv, th = int(n[0] / 120), int(n[1] / 120)
            n[0] -= tv * 120; n[1] -= th * 120
            self.virtual.scroll(hv, tv, hh, th)

    # -- loop ------------------------------------------------------------------
    def step(self, timeout=None):
        now = self.clock()
        if now >= self.next_poll:
            # The keyboard can open or close the menu too; catch up periodically.
            self.next_poll = now + 1
            self.menu = is_true(ipc('isOpen'))
        if now >= self.next_scan:
            self.next_scan = now + 2
            self.scan()
        self.timers(now)
        self.sync_grabs()
        self.publish_mode()
        sources = ([p.dev for p in self.pads.values()] + [x.dev for x in self.extras.values()]
                   + [self.link.server] + list(self.link.clients))
        if self.hypr.sock is not None:
            sources.append(self.hypr.sock)
        wait = timeout if timeout is not None else (0.008 if self.moving() else 0.05)
        for pad in self.pads.values():
            if pad.guide_down is not None and not pad.guide_fired:
                wait = max(0.0, min(wait, pad.guide_down + HOLD - now))
        ready, _, _ = select.select(sources, [], [], wait)
        for source in ready:
            if source is self.link.server:
                if self.link.accept():
                    self.link.send(self.state_line())
                continue
            # python-evdev's InputDevice is unhashable: test the type before
            # any dict lookup, or the first pad event crashes the broker.
            if isinstance(source, socket.socket) and source in self.link.clients:
                for line in self.link.read(source):
                    self.on_line(line)
                if not self.link.clients:
                    self.quick = False  # the overlay went away, and its panel with it
                continue
            if source is self.hypr.sock:
                if self.hypr.read():
                    self.on_window()
                continue
            path = source.path
            pad = self.pads.get(path)
            if not pad:
                if path in self.extras:
                    self.extra_events(self.extras[path])
                continue
            try:
                for event in source.read():
                    if event.type == E.EV_KEY:
                        self.key_event(pad, event.code, event.value)
                    elif event.type == E.EV_ABS:
                        self.abs_event(pad, event.code, event.value)
            except OSError:
                self.drop(path)
        self.tick(self.clock())

    def extra_events(self, extra):
        """A touchpad's or motion sensors' events: only native mode uses them."""
        try:
            events = extra.dev.read()
        except OSError:
            self.drop(extra.dev.path)
            return
        if self.route() != 'native':
            return
        for event in events:
            if event.type == E.EV_KEY:
                if event.value == 1:
                    self.activity()
                self.native.key(extra.source, event.code, event.value)
            elif event.type == E.EV_ABS:
                self.native.axis(extra.source, event.code, event.value)
            elif event.type == E.EV_SYN:
                self.native.syn(extra.source)

    def run(self):
        while True:
            self.step()


if __name__ == '__main__':
    Broker().run()
