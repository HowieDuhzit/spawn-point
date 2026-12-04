"""Drive gamepad.py's broker with fake devices, a recording uinput and a fake
overlay link; no /dev/input, no /dev/uinput, no overlay socket, no qs, no
hyprctl. /proc, /sys, the Hyprland event socket and the profile directories
are temp-dir fakes passed through the broker's single Host seam; the test
fails closed if that swap did not happen. Key codes come from the kernel
header, so python-evdev need not be installed.
"""
import importlib.util
import json
import os
import pathlib
import re
import select
import socket
import sys
import tempfile
import types
sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[1]
header = pathlib.Path('/usr/include/linux/input-event-codes.h').read_text()
header += pathlib.Path('/usr/include/linux/input.h').read_text()  # FF_* codes
E = types.SimpleNamespace(**{m[1]: int(m[2], 0) for m in re.finditer(
    r'#define\s+((?:EV|BTN|KEY|ABS|REL|FF|SYN|INPUT_PROP)_[A-Z0-9_]+)\s+(0x[0-9a-fA-F]+|\d+)\b', header)})
assert E.EV_FF == 0x15 and E.FF_RUMBLE == 0x50


class Info:
    def __init__(s, lo, hi): s.min, s.max = lo, hi


class Dev:
    """A fake evdev device. select() needs a real fd: a pipe, written only by
    feed(). Unhashable like python-evdev's InputDevice (it defines __eq__ and
    no __hash__), so a dict or set lookup of a device fails here as it does on
    a real console; the VM harness caught exactly that crash."""
    __hash__ = None
    def __init__(s, path='/dev/input/event99', name='Fake Pad', ff=False):
        s.path, s.name, s.ff, s.grabbed = path, name, ff, False
        s._r, s._w = os.pipe()
        s.effects, s.writes, s.queue = [], [], []
    def __eq__(s, other): return other is s
    def feed(s, *events):
        s.queue.extend(events); os.write(s._w, b'x')
    def capabilities(s):
        caps = {E.EV_KEY: [E.BTN_SOUTH, E.BTN_EAST, E.BTN_MODE, E.BTN_START, E.BTN_SELECT]}
        if s.ff:
            caps[E.EV_FF] = [E.FF_RUMBLE, E.FF_GAIN]
        return caps
    def absinfo(s, code):
        if code in (E.ABS_Z, E.ABS_RZ): return Info(0, 255)
        if code in (E.ABS_HAT0X, E.ABS_HAT0Y): return Info(-1, 1)  # a d-pad hat
        return Info(-32768, 32767)
    def grab(s): s.grabbed = True
    def ungrab(s): s.grabbed = False
    def fileno(s): return s._r
    def read(s):
        try: os.read(s._r, 4096)
        except BlockingIOError: pass
        out, s.queue = s.queue, []
        return out
    def upload_effect(s, effect): s.effects.append(effect); return 7
    def write(s, t, c, v): s.writes.append((t, c, v))
    def close(s): pass


class FakeUInput:
    created = []
    def __init__(s, events, name=''):
        s.name, s.events, s.log = name, events, []
        FakeUInput.created.append(s)
    def write(s, t, c, v): s.log.append((t, c, v))
    def syn(s): pass


fake = types.ModuleType('evdev')
fake.ecodes, fake.UInput = E, FakeUInput
fake.InputDevice = Dev
fake.list_devices = lambda: []
fake.ff = types.SimpleNamespace(
    Effect=lambda *a: ('effect',) + a, Trigger=lambda *a: a, Replay=lambda *a: ('replay',) + a,
    Rumble=lambda **k: k, EffectType=lambda **k: k)
sys.modules['evdev'] = fake
# Never the host compositor: without a signature the seam has no fallback socket.
os.environ.pop('HYPRLAND_INSTANCE_SIGNATURE', None)
spec = importlib.util.spec_from_file_location('gp', root / 'overlay/usr/local/lib/spawn-kiosk/gamepad.py')
gp = importlib.util.module_from_spec(spec); spec.loader.exec_module(gp)
# The shipped default (automatic switching off) is checked at the end; the
# auto-switch sections below exercise the feature with it turned on.
SHIPPED_AUTOMODE = gp.AUTOMODE_DEFAULT
gp.AUTOMODE_DEFAULT = True

menu = {'open': False, 'log': []}
def ipc(method, *args):
    menu['log'].append((method, *args))
    if method == 'toggle': menu['open'] = not menu['open']
    if method == 'input' and args[0] == 'back': menu['open'] = False
    return 'true' if menu['open'] else 'false'
gp.ipc = ipc


def refuse(*args, **kwargs):
    raise AssertionError(f'the test reached a host command or socket: {args}')
gp.subprocess = types.SimpleNamespace(run=refuse, TimeoutExpired=TimeoutError)
gp.Link = refuse  # the real overlay socket is never created


class Link:
    """The overlay link, recorded. server is a never-readable socketpair end so step() can select()."""
    def __init__(s):
        s.sent = []
        s.server, s._peer = socket.socketpair()
        s.clients = {}
    def send(s, line): s.sent.append(line)


class Clock:
    def __init__(s, t=1000.0): s.t = t
    def __call__(s): return s.t


def keys(dev): return [(c, v) for t, c, v in dev.log if t == E.EV_KEY]
def rel(dev, code): return sum(v for t, c, v in dev.log if t == E.EV_REL and c == code)


# key_for: the US-layout table the on-screen keyboard types through.
assert gp.key_for('z') == (E.KEY_Z, False) and gp.key_for('Z') == (E.KEY_Z, True)
assert gp.key_for('!') == (E.KEY_1, True) and gp.key_for('"') == (E.KEY_APOSTROPHE, True)
assert gp.key_for('/') == (E.KEY_SLASH, False) and gp.key_for('backspace') == (E.KEY_BACKSPACE, False)
assert gp.key_for('é') is None and gp.key_for('bogus') is None
assert gp.profile_key('W') == E.KEY_W and gp.profile_key('leftctrl') == E.KEY_LEFTCTRL
assert gp.profile_key('shift') == E.KEY_LEFTSHIFT and gp.profile_key('F5') == E.KEY_F5
assert gp.profile_key('!') is None and gp.profile_key('KEY_POWER') is None and gp.profile_key('power') is None

with tempfile.TemporaryDirectory() as tmp:
    tmp = pathlib.Path(os.path.realpath(tmp))
    # ---- fake /sys: a HID pad with js0, hidraw3 and a battery; a pad with none;
    # a laptop battery and a far-ancestor USB-C supply that must not match.
    sysfs = tmp / 'sys'
    hid = sysfs / 'devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/0003:054C:0CE6.0001'
    (hid / 'input/input42/js0').mkdir(parents=True)
    (hid / 'hidraw/hidraw3').mkdir(parents=True)
    (hid / 'input/input42/device').symlink_to(hid)  # as in real sysfs: inputN/device is the parent
    supply = hid / 'power_supply/ps-controller-battery-aa'
    supply.mkdir(parents=True)
    for name, value in (('capacity', '80'), ('status', 'Discharging'), ('scope', 'Device'), ('type', 'Battery')):
        (supply / name).write_text(value + '\n')
    plain = sysfs / 'devices/virtual/input/input50'
    plain.mkdir(parents=True)
    laptop = sysfs / 'devices/LNXSYSTM:00/PNP0C0A:00/power_supply/BAT0'
    laptop.mkdir(parents=True)
    (laptop / 'capacity').write_text('50\n'); (laptop / 'scope').write_text('System\n')
    ucsi = sysfs / 'devices/pci0000:00/power_supply/ucsi-source-psy-1'
    ucsi.mkdir(parents=True)
    (ucsi / 'capacity').write_text('100\n'); (ucsi / 'type').write_text('USB\n')
    (sysfs / 'class/input/event99').mkdir(parents=True)
    (sysfs / 'class/input/event99/device').symlink_to(hid / 'input/input42')
    (sysfs / 'class/input/event98').mkdir(parents=True)
    (sysfs / 'class/input/event98/device').symlink_to(plain)
    (sysfs / 'class/power_supply').mkdir(parents=True)
    for target in (supply, laptop, ucsi):
        (sysfs / 'class/power_supply' / target.name).symlink_to(target)

    # ---- fake /proc: Spawn's browser process (by exe), a Spawn helper (by
    # cgroup only), a non-Spawn process holding the pad, and "us".
    proc = tmp / 'proc'
    def process(pid, exe=None, cgroup='0::/user.slice/app.slice/other.service'):
        base = proc / str(pid)
        (base / 'fd').mkdir(parents=True)
        if exe:
            (base / 'exe').symlink_to(exe)
        (base / 'cgroup').write_text(cgroup + '\n')
        (base / 'fd/0').symlink_to('/dev/null')
        return base / 'fd'
    spawn_fd = process(100, exe='/opt/spawn/spawn-desktop')
    helper_fd = process(101, cgroup='0::/user.slice/user@1000.service/app.slice/spawn-app.service')
    other_fd = process(200, exe='/usr/bin/qs')
    self_fd = process(4242, exe='/opt/spawn/spawn-desktop')
    (other_fd / '9').symlink_to('/dev/input/event99')   # not Spawn: ignored
    (self_fd / '9').symlink_to('/dev/input/event99')    # the broker itself: ignored
    (proc / 'self').mkdir()                             # non-numeric entries are skipped

    # ---- profile directories: the shipped defaults plus a user directory.
    shipped = root / 'overlay/usr/local/share/spawn-kiosk/profiles'
    user = tmp / 'config/spawn-point/profiles'
    user.mkdir(parents=True)
    (user / 'racer.json').write_text(json.dumps({
        'id': 'racer', 'name': 'Turbo racer', 'match': '(?i)turbo racer',
        'mappings': {'a': 'up', 'b': {'key': ['leftctrl', 'z']}, 'rt': {'mouse': 'left'},
                     'left_stick': {'keys': {'left': 'left', 'right': 'right'}}, 'guide': 'x'}}))
    (user / 'broken.json').write_text('{not json')
    (user / 'badregex.json').write_text(json.dumps({'id': 'bad', 'match': '(', 'mappings': {}}))
    (user / 'noid.json').write_text(json.dumps({'name': 'nameless'}))

    # ---- the Hyprland event socket: a listening Unix socket in the temp dir.
    hypr_path = str(tmp / 'h.sock')
    hypr_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    hypr_server.bind(hypr_path); hypr_server.listen(1)
    hyprctl_calls = []
    def hyprctl():
        hyprctl_calls.append(1)
        return ('Spawn', 'Spawn')

    gp.HOST = gp.Host(proc=str(proc), sys=str(sysfs), hypr_socket=str(tmp / 'absent.sock'), hyprctl=hyprctl,
                      profile_dirs=[str(shipped), str(user)], uid=os.getuid(), pid=4242,
                      runtime=str(tmp / 'run'))
    # Fail closed: every outside path goes through the seam, into the temp dir.
    h = gp.HOST
    for path in (h.proc, h.sys, h.hypr_path(), h.runtime(), *h.profile_dirs()):
        assert path.startswith(str(tmp)) or path == str(shipped), f'not faked: {path}'
    assert h.hyprctl is hyprctl and gp.UInput is FakeUInput and gp.Link is refuse
    assert 'HYPRLAND_INSTANCE_SIGNATURE' not in os.environ

    configs = iter(range(100))
    def make_broker(**kw):
        os.environ['XDG_CONFIG_HOME'] = str(tmp / f'home{next(configs)}')
        link = Link()
        broker = gp.Broker(link=link, **kw)
        assert broker.host is gp.HOST
        return broker, link, FakeUInput.created[-2], FakeUInput.created[-1]

    # ================= existing behaviour =================
    os.environ['XDG_CONFIG_HOME'] = home = str(tmp / 'home')
    link = Link()
    clock = Clock()
    broker = gp.Broker(link=link, clock=clock)
    mouse, keyboard = FakeUInput.created[-2:]
    assert broker.virtual.ready and broker.mouse_mode, 'mouse mode is the default'
    pad = gp.Pad(Dev())
    broker.pads[pad.dev.path] = pad
    broker.sync_grabs()
    assert pad.dev.grabbed, 'mouse mode grabs the controller'

    def press(code, p=None): broker.key_event(p or pad, code, 1)
    def release(code, p=None): broker.key_event(p or pad, code, 0)

    # Left stick points; RT speeds it up.
    broker.abs_event(pad, E.ABS_X, 32767)
    broker.last_tick = 0.0; broker.tick(0.05)
    slow = rel(mouse, E.REL_X)
    assert slow > 0 and rel(mouse, E.REL_Y) == 0, mouse.log
    mouse.log.clear()
    broker.abs_event(pad, E.ABS_RZ, 255)
    broker.last_tick = 0.0; broker.tick(0.05)
    assert rel(mouse, E.REL_X) > slow * 2, 'RT boosts the pointer'
    broker.abs_event(pad, E.ABS_X, 0); broker.abs_event(pad, E.ABS_RZ, 0)
    mouse.log.clear()
    broker.abs_event(pad, E.ABS_X, 2000)  # inside the deadzone
    broker.last_tick = 0.0; broker.tick(0.05)
    assert not mouse.log, 'deadzone ignores drift'
    # Right stick up scrolls up, in high-resolution units and whole notches.
    broker.abs_event(pad, E.ABS_X, 0); broker.abs_event(pad, E.ABS_RY, -32768)
    for t in range(1, 30):
        broker.last_tick = (t - 1) * 0.05; broker.tick(t * 0.05)
    assert rel(mouse, E.REL_WHEEL_HI_RES) > 0 and rel(mouse, E.REL_WHEEL) >= 1, mouse.log[-6:]
    broker.abs_event(pad, E.ABS_RY, 0)
    mouse.log.clear()

    # A is a held left button (drag), X right click, D-pad arrow keys, B escape.
    press(E.BTN_SOUTH); release(E.BTN_SOUTH); press(E.BTN_WEST); release(E.BTN_WEST)
    assert keys(mouse) == [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0), (E.BTN_RIGHT, 1), (E.BTN_RIGHT, 0)], keys(mouse)
    broker.abs_event(pad, E.ABS_HAT0X, -1); broker.abs_event(pad, E.ABS_HAT0X, 0)
    press(E.BTN_EAST); release(E.BTN_EAST)
    press(E.BTN_TL); release(E.BTN_TL)
    assert keys(keyboard) == [(E.KEY_LEFT, 1), (E.KEY_LEFT, 0), (E.KEY_ESC, 1), (E.KEY_ESC, 0),
                              (E.KEY_LEFTSHIFT, 1), (E.KEY_TAB, 1), (E.KEY_TAB, 0), (E.KEY_LEFTSHIFT, 0)], keys(keyboard)
    keyboard.log.clear(); mouse.log.clear()

    # Y opens the keyboard; once the overlay confirms, the pad drives it.
    press(E.BTN_NORTH); release(E.BTN_NORTH)
    assert link.sent[-1] == 'osk toggle'
    broker.on_line('osk 1')
    for code in (E.BTN_SOUTH, E.BTN_EAST, E.BTN_WEST, E.BTN_START, E.BTN_TL):
        press(code); release(code)
    broker.abs_event(pad, E.ABS_Y, 32767); broker.abs_event(pad, E.ABS_Y, 0)
    assert link.sent[-6:] == ['osk press', 'osk backspace', 'osk space', 'osk enter', 'osk shift', 'osk down'], link.sent
    assert not keys(mouse) and not keys(keyboard), 'keyboard mode emits nothing itself'
    broker.on_line('key A'); broker.on_line('key backspace')
    assert keys(keyboard) == [(E.KEY_LEFTSHIFT, 1), (E.KEY_A, 1), (E.KEY_A, 0), (E.KEY_LEFTSHIFT, 0),
                              (E.KEY_BACKSPACE, 1), (E.KEY_BACKSPACE, 0)], keys(keyboard)
    broker.on_line('osk 0')
    keyboard.log.clear()

    # Guide opens the menu, which outranks everything; D-pad and A go to it.
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert broker.menu
    broker.abs_event(pad, E.ABS_HAT0Y, 1); broker.abs_event(pad, E.ABS_HAT0Y, 0)
    press(E.BTN_SOUTH); release(E.BTN_SOUTH)
    press(E.BTN_EAST); release(E.BTN_EAST)
    assert menu['log'][-4:] == [('toggle',), ('input', 'down'), ('input', 'accept'), ('input', 'back')], menu['log']
    assert not broker.menu and not keys(mouse) and not keys(keyboard)
    link.sent.clear()
    press(E.BTN_SELECT); press(E.BTN_START); release(E.BTN_SELECT); release(E.BTN_START)
    assert broker.menu and menu['log'][-1] == ('toggle',), 'Select + Start opens the menu'
    assert 'select' not in link.sent, 'the menu chord is not a Select tap'
    press(E.BTN_SELECT); release(E.BTN_SELECT)
    assert 'select' not in link.sent, 'in the menu, Select is not a cancel'
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu

    # A Select tap (cancels an open sign-in) in mouse mode and with the keyboard up;
    # Start pressed before Select, or another button during it, makes no tap.
    press(E.BTN_SELECT); release(E.BTN_SELECT)
    assert link.sent[-1] == 'select' and not keys(mouse) and not keys(keyboard), link.sent
    broker.on_line('osk 1')
    press(E.BTN_SELECT); release(E.BTN_SELECT)
    assert link.sent.count('select') == 2, 'Select taps cancel with the keyboard up too'
    broker.on_line('osk 0')
    press(E.BTN_SELECT); press(E.BTN_SOUTH); release(E.BTN_SOUTH); release(E.BTN_SELECT)
    assert link.sent.count('select') == 2, 'Select + another button is no tap'
    press(E.BTN_START); press(E.BTN_SELECT); release(E.BTN_SELECT); release(E.BTN_START)
    assert link.sent.count('select') == 2 and broker.menu, 'Start + Select is the menu, not a tap'
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu
    keyboard.log.clear(); mouse.log.clear()

    # L3 + R3 cycles mouse, native and game mode. Native: ungrabbed, nothing
    # through uinput but "nav" lines for the page, Guide still a menu tap, and
    # the padmode file says so for Spawn.
    def l3r3(): press(E.BTN_THUMBL); press(E.BTN_THUMBR); release(E.BTN_THUMBL); release(E.BTN_THUMBR)
    padmode = pathlib.Path(gp.HOST.runtime(), 'padmode')
    broker.publish_mode()
    assert padmode.read_text() == 'mouse\n'
    l3r3()
    assert broker.native_mode and broker.route() == 'native' and link.sent[-1] == 'toast controller drives spawn · L3+R3 for game controls'
    assert link.sent[-2] == 'state mouse=0 speed=1.00 rumble=1 automode=1 native=1', link.sent[-2]
    broker.sync_grabs(); broker.publish_mode()
    assert not pad.dev.grabbed and padmode.read_text() == 'native\n', 'native mode leaves the pad to Spawn'
    mouse.log.clear(); keyboard.log.clear()
    press(E.BTN_SOUTH); release(E.BTN_SOUTH); broker.abs_event(pad, E.ABS_HAT0Y, 1); broker.abs_event(pad, E.ABS_HAT0Y, 0)
    assert not mouse.log and not keyboard.log, 'native mode emits nothing through uinput'
    assert [l for l in link.sent if l.startswith('nav ')][-2:] == ['nav press', 'nav down'], link.sent[-4:]
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert broker.menu and menu['log'][-1] == ('toggle',), 'Guide tap opens the menu in native mode'
    broker.publish_mode()
    assert padmode.read_text() == 'native-paused\n', 'the page stops while the menu holds the pad'
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu
    broker.publish_mode()
    assert padmode.read_text() == 'native\n'
    # Another window (the sign-in pane): a mouse again, until Spawn is back.
    broker.hypr.active = ('chromium', 'Sign in - Google Accounts')
    assert broker.route() == 'mouse' and broker.wants_grab()
    press(E.BTN_SOUTH); release(E.BTN_SOUTH)
    assert keys(mouse) == [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0)], keys(mouse)
    press(E.BTN_SELECT); release(E.BTN_SELECT)
    assert link.sent[-1] == 'select', 'Select cancels the sign-in from native mode'
    broker.hypr.active = ('Spawn', 'Spawn')
    assert broker.route() == 'native' and not broker.wants_grab()
    broker.hypr.active = None
    mouse.log.clear()
    # Native preference survives a restart; L3 + R3 again: plain game mode.
    assert gp.Broker(link=Link()).native_mode
    l3r3()
    assert not broker.mouse_mode and not broker.native_mode and link.sent[-1].startswith('toast controller goes to the game')
    broker.sync_grabs(); broker.publish_mode()
    assert not pad.dev.grabbed and padmode.read_text() == 'game\n', 'game mode releases the controller'
    broker.on_line('mode native'); assert broker.native_mode, 'the overlay picks a mode by name'
    broker.on_line('mode bogus'); assert broker.native_mode
    broker.on_line('mode game'); assert not broker.native_mode and not broker.mouse_mode
    mouse.log.clear(); keyboard.log.clear()
    press(E.BTN_SOUTH); release(E.BTN_SOUTH); broker.abs_event(pad, E.ABS_X, 32767)
    broker.last_tick = 0.0; broker.tick(0.05); broker.abs_event(pad, E.ABS_X, 0)
    assert not mouse.log and not keyboard.log
    assert json.loads(pathlib.Path(home, 'spawn-point/controller.json').read_text())['mouse'] is False
    # The setting survives a restart; the overlay can switch it back and set speed.
    assert not gp.Broker(link=Link()).settings.mouse
    broker.on_line('mouse 1'); broker.on_line('speed 9')
    assert broker.mouse_mode and broker.settings.speed == 3.0 and link.sent[-1] == 'state mouse=1 speed=3.00 rumble=1 automode=1 native=0'
    broker.sync_grabs()
    assert pad.dev.grabbed
    # A drag in progress is let go as soon as Guide goes down: no stuck button.
    # (The menu itself opens on release, once the press is known to be a tap.)
    mouse.log.clear()
    press(E.BTN_SOUTH); press(E.BTN_MODE)
    assert keys(mouse) == [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0)], keys(mouse)
    release(E.BTN_MODE)
    assert broker.menu
    release(E.BTN_SOUTH)
    assert keys(mouse) == [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0)], 'no second release after the menu took over'
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu

    # ================= 2.4: Guide tap versus hold, quick panel =================
    link.sent.clear()
    toggles = sum(1 for m in menu['log'] if m == ('toggle',))
    press(E.BTN_MODE); clock.t += 0.49; release(E.BTN_MODE)
    assert broker.menu and sum(1 for m in menu['log'] if m == ('toggle',)) == toggles + 1, 'a 0.49 s press is a tap'
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu
    # A hold fires at 0.5 s from the timers, before the release; the release adds nothing.
    press(E.BTN_MODE); clock.t += 0.3; broker.timers(clock.t)
    assert 'quick toggle' not in link.sent
    clock.t += 0.25; broker.timers(clock.t)
    assert link.sent.count('quick toggle') == 1
    broker.timers(clock.t + 0.1); release(E.BTN_MODE)
    assert link.sent.count('quick toggle') == 1 and not broker.menu, 'one hold, one toggle, no menu'
    # A release past 0.5 s that beat the timer still counts as a hold.
    press(E.BTN_MODE); clock.t += 0.7; release(E.BTN_MODE)
    assert link.sent.count('quick toggle') == 2 and not broker.menu
    # Game mode swaps them: a tap opens the quick panel, a hold the full menu.
    broker.on_line('mouse 0')
    link.sent.clear()
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert link.sent == ['quick toggle'] and not broker.menu, link.sent
    broker.on_line('quick 1')
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert link.sent[-1] == 'quick close' and not broker.menu, 'a tap closes the open panel'
    broker.on_line('quick 0')
    toggles = sum(1 for m in menu['log'] if m == ('toggle',))
    press(E.BTN_MODE); clock.t += 0.3; broker.timers(clock.t); clock.t += 0.25; broker.timers(clock.t)
    assert broker.menu and sum(1 for m in menu['log'] if m == ('toggle',)) == toggles + 1, 'a hold opens the menu'
    release(E.BTN_MODE)
    assert broker.menu, 'the release after a hold adds nothing'
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu, 'a tap closes the menu'
    broker.on_line('quick 1'); link.sent.clear()
    press(E.BTN_MODE); clock.t += 0.6; release(E.BTN_MODE)
    assert link.sent[0] == 'quick close' and broker.menu, 'holding with the panel open swaps it for the menu'
    broker.on_line('quick 0')
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert not broker.menu
    broker.on_line('mouse 1')
    # While the overlay reports the panel open, navigation is routed there and it is grabbed.
    broker.on_line('quick 1')
    broker.on_line('mouse 0'); broker.sync_grabs()
    assert pad.dev.grabbed, 'the quick panel grabs even in game mode'
    link.sent.clear(); mouse.log.clear(); keyboard.log.clear()
    broker.abs_event(pad, E.ABS_HAT0Y, 1); broker.abs_event(pad, E.ABS_HAT0Y, 0)
    broker.abs_event(pad, E.ABS_X, 32767); broker.abs_event(pad, E.ABS_X, 0)
    for code in (E.BTN_SOUTH, E.BTN_EAST, E.BTN_DPAD_LEFT):
        press(code); release(code)
    assert link.sent == ['quick down', 'quick right', 'quick accept', 'quick back', 'quick left'], link.sent
    assert not mouse.log and not keyboard.log
    press(E.BTN_THUMBL); press(E.BTN_THUMBR); release(E.BTN_THUMBL); release(E.BTN_THUMBR)
    assert broker.settings.mouse is False, 'L3+R3 does nothing over the quick panel'
    toggles = sum(1 for m in menu['log'] if m == ('toggle',))
    press(E.BTN_MODE); release(E.BTN_MODE)
    assert link.sent[-1] == 'quick close' and sum(1 for m in menu['log'] if m == ('toggle',)) == toggles, \
        'a tap over the quick panel closes it instead of opening the menu'
    broker.on_line('quick 0'); broker.sync_grabs()
    assert not pad.dev.grabbed
    broker.on_line('mouse 1')

    # ================= idle monitor: activity =================
    ib, ilink, _, _ = make_broker(clock=Clock())
    ipad = ib.adopt('/dev/input/event99', Dev())
    ib.on_line('mouse 0')  # game mode: ungrabbed, so Hyprland would see nothing
    ilink.sent.clear()
    ib.abs_event(ipad, E.ABS_X, 2000)  # drift inside the deadzone is not activity
    ib.abs_event(ipad, E.ABS_Z, 5)     # nor is a resting trigger
    assert 'activity' not in ilink.sent
    for _ in range(5):
        ib.key_event(ipad, E.BTN_SOUTH, 1); ib.key_event(ipad, E.BTN_SOUTH, 0)
        ib.abs_event(ipad, E.ABS_X, 32767); ib.abs_event(ipad, E.ABS_HAT0X, 1)
    assert ilink.sent.count('activity') == 1, 'a burst is one line'
    ib.clock.t += 19.9; ib.abs_event(ipad, E.ABS_RZ, 255)
    assert ilink.sent.count('activity') == 1, 'rate-limited to once per 20 s'
    ib.clock.t += 0.1; ib.abs_event(ipad, E.ABS_RZ, 255)
    assert ilink.sent.count('activity') == 2, 'a trigger press after 20 s sends another'
    ib.clock.t += 20; ib.key_event(ipad, E.BTN_MODE, 1)
    assert ilink.sent.count('activity') == 3, 'any mode, any key'

    # ================= 2.4: rumble =================
    rb, rlink, _, _ = make_broker(clock=Clock())
    ffdev = Dev(ff=True)
    rpad = rb.adopt(ffdev.path, ffdev)
    assert rpad.ff and not gp.Pad(Dev()).ff
    rb.toggle_menu()
    assert rb.menu
    rb.key_event(rpad, E.BTN_DPAD_DOWN, 1); rb.key_event(rpad, E.BTN_DPAD_DOWN, 0)
    assert len(ffdev.effects) == 1 and ffdev.writes == [(E.EV_FF, 7, 1)], ffdev.writes
    effect = ffdev.effects[0]
    assert effect[1] == E.FF_RUMBLE and effect[6]['ff_rumble_effect']['strong_magnitude'] == 0
    assert effect[5][1] <= 60 and effect[6]['ff_rumble_effect']['weak_magnitude'] <= 0x4000, 'short and weak'
    rb.key_event(rpad, E.BTN_DPAD_DOWN, 1)
    assert len(ffdev.writes) == 1, 'rate-limited within 60 ms'
    rb.clock.t += 0.1
    rb.abs_event(rpad, E.ABS_HAT0Y, -1); rb.abs_event(rpad, E.ABS_HAT0Y, 0)
    assert len(ffdev.writes) == 2 and len(ffdev.effects) == 1, 'the effect is uploaded once'
    rb.toggle_menu(); rb.on_line('quick 1'); rb.clock.t += 0.1
    rb.key_event(rpad, E.BTN_SOUTH, 1)
    assert len(ffdev.writes) == 3 and rlink.sent[-1] == 'quick accept', 'quick navigation rumbles too'
    rb.on_line('rumble 0'); rb.clock.t += 0.1
    rb.key_event(rpad, E.BTN_SOUTH, 1)
    assert len(ffdev.writes) == 3, 'rumble off'
    assert json.loads(pathlib.Path(rb.settings.path).read_text())['rumble'] is False
    assert 'state mouse=1 speed=1.00 rumble=0 automode=1 native=0' in rlink.sent, 'state reports the setting'
    assert gp.Settings().rumble is False, 'persisted'

    # ================= 2.4: battery =================
    assert gp.read_battery(gp.HOST, '/dev/input/event99') == (80, False)
    assert gp.read_battery(gp.HOST, '/dev/input/event98') is None, 'the laptop and USB-C supplies are not the pad'
    assert gp.read_battery(gp.HOST, '/dev/input/event5') is None, 'unknown nodes are harmless'
    bclock = Clock()
    bb, blink, _, _ = make_broker(clock=bclock)
    bpad = bb.adopt('/dev/input/event99', Dev())
    bb.adopt('/dev/input/event98', Dev('/dev/input/event98', name='Wired\tPad\n'))
    bb.timers(bclock.t)
    assert [l for l in blink.sent if l.startswith('battery')] == \
        ['battery Fake Pad\t80\t0', 'battery Wired Pad\t-1\t0'], blink.sent
    blink.sent.clear()
    bclock.t += 10; bb.timers(bclock.t)
    assert not [l for l in blink.sent if l.startswith(('battery', 'lowbattery'))], 'unchanged: quiet'
    (supply / 'capacity').write_text('14\n')
    bclock.t += 10; bb.timers(bclock.t)
    assert 'battery Fake Pad\t14\t0' in blink.sent and blink.sent.count('lowbattery Fake Pad\t14') == 1, blink.sent
    (supply / 'capacity').write_text('13\n')
    bclock.t += 10; bb.timers(bclock.t)
    assert 'battery Fake Pad\t13\t0' in blink.sent and len([l for l in blink.sent if l.startswith('lowbattery')]) == 1
    (supply / 'status').write_text('Charging\n')
    bclock.t += 10; bb.timers(bclock.t)
    assert blink.sent[-1] == 'battery Fake Pad\t13\t1' or 'battery Fake Pad\t13\t1' in blink.sent
    blink.sent.clear()
    bclock.t += 25; bb.timers(bclock.t)  # 65 s since start: the periodic report
    assert [l for l in blink.sent if l.startswith('battery')] == \
        ['battery Fake Pad\t13\t1', 'battery Wired Pad\t-1\t0'], blink.sent
    # Recharged above 20%, then low again: a fresh notice.
    (supply / 'capacity').write_text('60\n'); (supply / 'status').write_text('Discharging\n')
    bclock.t += 10; bb.timers(bclock.t)
    (supply / 'capacity').write_text('9\n')
    bclock.t += 10; bb.timers(bclock.t)
    assert blink.sent.count('lowbattery Fake Pad\t9') == 1
    # capacity_level only (some HID drivers), and hello repeats the last readings.
    (supply / 'capacity').unlink(); (supply / 'capacity_level').write_text('High\n')
    assert gp.read_battery(gp.HOST, '/dev/input/event99') == (80, False)
    (supply / 'capacity_level').unlink(); (supply / 'capacity').write_text('80\n')
    blink.sent.clear(); bb.on_line('hello')
    assert [l for l in blink.sent if not l.startswith('padinfo ')][:3] == ['state mouse=1 speed=1.00 rumble=1 automode=1 native=0', 'gamemode auto\t0', 'profile none\tauto'], blink.sent
    assert 'battery Fake Pad\t9\t0' in blink.sent

    # ================= 2.2: automatic mouse/game switching =================
    assert gp.device_nodes(gp.HOST, '/dev/input/event99') == {'/dev/input/event99', '/dev/input/js0', '/dev/hidraw3'}
    assert gp.device_nodes(gp.HOST, '/dev/input/event98') == {'/dev/input/event98'}
    assert sorted(gp.GameWatch(gp.HOST).spawn_pids()) == [100, 101], 'Spawn by exe or cgroup; never ourselves'
    assert not gp.GameWatch(gp.Host(proc=str(proc), uid=os.getuid() + 1, pid=4242)).spawn_pids(), 'own uid only'
    assert not gp.GameWatch(gp.HOST).holds({'/dev/input/event99'}), 'qs and the broker itself do not count'
    aclock = Clock()
    ab, alink, amouse, akeyboard = make_broker(clock=aclock)
    apad = ab.adopt('/dev/input/event99', Dev())
    def tick_watch(seconds):
        aclock.t += seconds; ab.timers(aclock.t); ab.sync_grabs()
    tick_watch(0)
    assert ab.mouse_mode and [l for l in alink.sent if not l.startswith('padinfo ')][:2] == ['gamemode auto\t0', 'state mouse=1 speed=1.00 rumble=1 automode=1 native=0'], alink.sent
    assert apad.dev.grabbed
    # Chromium opens the joydev node while we hold the grab (open is not blocked by EVIOCGRAB).
    (spawn_fd / '31').symlink_to('/dev/input/js0')
    tick_watch(1.0)
    assert not ab.mouse_mode and 'gamemode auto\t1' in alink.sent and alink.sent[-1].startswith('toast ')
    assert not apad.dev.grabbed, 'a game holding the pad gets it ungrabbed'
    # L3+R3 pins mouse mode while the game still holds the pad.
    ab.key_event(apad, E.BTN_THUMBL, 1); ab.key_event(apad, E.BTN_THUMBR, 1)
    ab.key_event(apad, E.BTN_THUMBL, 0); ab.key_event(apad, E.BTN_THUMBR, 0)
    assert ab.mouse_mode and 'gamemode manual\t0' in alink.sent
    tick_watch(1.0); tick_watch(1.0)
    assert ab.mouse_mode and apad.dev.grabbed, 'the manual choice holds while nothing changes'
    # The page closes the device: debounced, then auto resumes (mouse) and the pin is gone.
    (spawn_fd / '31').unlink()
    tick_watch(1.0)
    assert ab.held, 'one closed scan is not a release (page reloads reopen it)'
    alink.sent.clear(); tick_watch(1.0)
    assert not ab.held and ab.mouse_mode and [l for l in alink.sent if not l.startswith('padinfo ')][:2] == ['gamemode auto\t0', 'state mouse=1 speed=1.00 rumble=1 automode=1 native=0'], alink.sent
    # A reload inside the debounce window does not flap.
    (helper_fd / '12').symlink_to('/dev/hidraw3')
    tick_watch(1.0)
    assert not ab.mouse_mode, 'a Spawn helper (cgroup) holding hidraw counts'
    (helper_fd / '12').unlink(); tick_watch(1.0)
    (helper_fd / '12').symlink_to('/dev/hidraw3'); tick_watch(1.0)
    assert not ab.mouse_mode and ab.held
    # L3+R3 from game mode pins mouse; the release then is a change, back to auto.
    ab.key_event(apad, E.BTN_THUMBL, 1); ab.key_event(apad, E.BTN_THUMBR, 1)
    ab.key_event(apad, E.BTN_THUMBL, 0); ab.key_event(apad, E.BTN_THUMBR, 0)
    assert ab.mouse_mode and ab.manual
    (helper_fd / '12').unlink(); tick_watch(1.0); tick_watch(1.0)
    assert ab.mouse_mode and not ab.manual and ab.gamemode_line() == 'gamemode auto\t0'
    # automode 0: persisted, and a game no longer moves the mode.
    ab.on_line('automode 0')
    assert alink.sent[-2:] == ['state mouse=1 speed=1.00 rumble=1 automode=0 native=0', 'gamemode manual\t0'], alink.sent[-2:]
    assert gp.Broker(link=Link()).state_line() == 'state mouse=1 speed=1.00 rumble=1 automode=0 native=0', 'persisted and reported'
    assert json.loads(pathlib.Path(ab.settings.path).read_text())['automode'] is False
    (spawn_fd / '31').symlink_to('/dev/input/event99')
    tick_watch(1.0)
    assert ab.mouse_mode, 'automode off: no switch'
    ab.on_line('automode 1'); tick_watch(0)
    assert not ab.mouse_mode and alink.sent[-3] == 'gamemode auto\t1', alink.sent[-6:]
    assert gp.Settings().automode is True
    (spawn_fd / '31').unlink(); tick_watch(1.0); tick_watch(1.0)
    assert ab.mouse_mode

    # ================= 2.3: profiles =================
    pb, plink, pmouse, pkeyboard = make_broker(clock=Clock())
    assert list(pb.profiles) == ['arrows-space', 'wasd-mouselook', 'racer'], list(pb.profiles)
    racer = pb.profiles['racer']
    assert 'guide' not in racer.buttons and racer.buttons['b'] == ('key', [E.KEY_LEFTCTRL, E.KEY_Z])
    plink.sent.clear(); pb.on_line('profiles?')
    reply = plink.sent[-1]
    assert reply.startswith('profiles ') and '\n' not in reply
    assert json.loads(reply[len('profiles '):]) == [
        {'id': 'arrows-space', 'name': 'Arrows + Space', 'match': None},
        {'id': 'wasd-mouselook', 'name': 'WASD + mouse look', 'match': None},
        {'id': 'racer', 'name': 'Turbo racer', 'match': '(?i)turbo racer'}], reply
    ppad = pb.adopt('/dev/input/event99', Dev())
    def pkeys(): return keys(pkeyboard)
    # Pin WASD: nothing changes in mouse mode, then L3+R3 gives a grabbed, mapped game mode.
    pb.on_line('profile wasd-mouselook')
    assert 'profile WASD + mouse look\tpinned' in plink.sent and pb.mouse_mode
    assert json.loads(pathlib.Path(pb.settings.path).read_text())['profile'] == 'wasd-mouselook'
    pb.key_event(ppad, E.BTN_THUMBL, 1); pb.key_event(ppad, E.BTN_THUMBR, 1)
    pb.key_event(ppad, E.BTN_THUMBL, 0); pb.key_event(ppad, E.BTN_THUMBR, 0)
    pb.sync_grabs()
    assert pb.profile_mode and ppad.dev.grabbed, 'a profile keeps the controller grabbed in game mode'
    pkeyboard.log.clear(); pmouse.log.clear()
    pb.abs_event(ppad, E.ABS_Y, -32768); pb.abs_event(ppad, E.ABS_Y, -20000); pb.abs_event(ppad, E.ABS_Y, 0)
    pb.abs_event(ppad, E.ABS_X, 32767); pb.abs_event(ppad, E.ABS_X, -32768); pb.abs_event(ppad, E.ABS_X, 0)
    assert pkeys() == [(E.KEY_W, 1), (E.KEY_W, 0), (E.KEY_D, 1), (E.KEY_D, 0), (E.KEY_A, 1), (E.KEY_A, 0)], pkeys()
    pkeyboard.log.clear()
    pb.key_event(ppad, E.BTN_SOUTH, 1); pb.key_event(ppad, E.BTN_SOUTH, 0)
    pb.abs_event(ppad, E.ABS_HAT0Y, -1); pb.abs_event(ppad, E.ABS_HAT0Y, 0)
    pb.key_event(ppad, E.BTN_THUMBL, 1); pb.key_event(ppad, E.BTN_THUMBL, 0)
    assert pkeys() == [(E.KEY_SPACE, 1), (E.KEY_SPACE, 0), (E.KEY_1, 1), (E.KEY_1, 0),
                       (E.KEY_LEFTSHIFT, 1), (E.KEY_LEFTSHIFT, 0)], pkeys()
    # RT (analog) and LT (digital) are mouse buttons.
    pb.abs_event(ppad, E.ABS_RZ, 255); pb.abs_event(ppad, E.ABS_RZ, 200); pb.abs_event(ppad, E.ABS_RZ, 0)
    pb.key_event(ppad, E.BTN_TL2, 1); pb.key_event(ppad, E.BTN_TL2, 0)
    assert keys(pmouse) == [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0), (E.BTN_RIGHT, 1), (E.BTN_RIGHT, 0)], keys(pmouse)
    # Right stick is mouse look; the left stick does not move the pointer.
    pmouse.log.clear()
    pb.abs_event(ppad, E.ABS_RX, 32767); pb.abs_event(ppad, E.ABS_RY, -32768)
    assert pb.moving()
    pb.last_tick = 0.0; pb.tick(0.05)
    assert rel(pmouse, E.REL_X) > 0 and rel(pmouse, E.REL_Y) < 0 and rel(pmouse, E.REL_WHEEL) == 0, pmouse.log
    pb.abs_event(ppad, E.ABS_RX, 0); pb.abs_event(ppad, E.ABS_RY, 0)
    pmouse.log.clear(); pb.abs_event(ppad, E.ABS_X, 32767); pb.last_tick = 0.0; pb.tick(0.05)
    assert not [e for e in pmouse.log if e[0] == E.EV_REL], 'left stick is keys, not pointer'
    # Held keys are let go when the menu opens; Guide and Select+Start still reach it.
    pkeyboard.log.clear()
    assert pkeys() == [] and E.KEY_D in pb.virtual.down
    pb.key_event(ppad, E.BTN_MODE, 1)
    assert pkeys() == [(E.KEY_D, 0)], pkeys()
    pb.key_event(ppad, E.BTN_MODE, 0)
    assert plink.sent[-1] == 'quick toggle' and not pb.menu, 'game mode: a Guide tap is the quick panel'
    pb.on_line('quick 0')
    pb.abs_event(ppad, E.ABS_X, 0)
    pb.key_event(ppad, E.BTN_MODE, 1); pb.clock.t += 0.6; pb.key_event(ppad, E.BTN_MODE, 0)
    assert pb.menu, 'game mode: holding Guide opens the full menu'
    pb.toggle_menu()
    assert not pb.menu
    pkeyboard.log.clear()
    pb.key_event(ppad, E.BTN_SELECT, 1); pb.key_event(ppad, E.BTN_START, 1)
    assert pb.menu and pkeys() == [(E.KEY_TAB, 1), (E.KEY_TAB, 0)], 'Select+Start: menu, and the held Tab let go'
    pb.key_event(ppad, E.BTN_SELECT, 0); pb.key_event(ppad, E.BTN_START, 0)
    pb.toggle_menu()
    # "none" pins plain game mode: ungrabbed, nothing emitted.
    pb.on_line('profile none'); pb.sync_grabs()
    assert plink.sent[-1] == 'profile none\tpinned' and not pb.profile_mode and not ppad.dev.grabbed
    pkeyboard.log.clear(); pb.key_event(ppad, E.BTN_SOUTH, 1); pb.key_event(ppad, E.BTN_SOUTH, 0)
    assert not pkeys()
    pb.on_line('profile does-not-exist')
    assert plink.sent[-1] == 'profile none\tpinned' and pb.settings.profile == 'none', 'unknown ids are ignored'
    pb.on_line('profile auto')
    assert plink.sent[-1] == 'profile none\tauto'

    # ================= 2.3: window title from the Hyprland event socket =================
    pb.on_line('mouse 1')
    assert pb.mouse_mode and pb.manual
    gp.HOST.hypr_socket = hypr_path; pb.hypr.next_try = 0.0
    pb.clock.t += 10
    pb.step(timeout=0)  # connects (one hyprctl query), scans /proc, nothing else yet
    assert pb.hypr.sock is not None and hyprctl_calls == [1] and pb.hypr.title == 'Spawn'
    conn, _ = hypr_server.accept()
    def hypr_event(data):
        conn.sendall(data)
        select.select([pb.hypr.sock], [], [], 2)
        pb.step(timeout=0)
    plink.sent.clear()
    hypr_event(b'workspace>>1\nactivewindow>>Spawn,Turbo Racer - Spaw')
    assert pb.active is None, 'a partial line waits for the rest'
    hypr_event(b'n\n')
    assert pb.active.id == 'racer' and 'profile Turbo racer\tauto' in plink.sent, plink.sent
    pb.sync_grabs()
    assert not pb.mouse_mode and pb.profile_mode and ppad.dev.grabbed, \
        'a matched profile is a game change: it clears the manual pin and maps the pad'
    assert 'gamemode auto\t1' in plink.sent
    pkeyboard.log.clear(); pmouse.log.clear()
    pb.key_event(ppad, E.BTN_SOUTH, 1); pb.key_event(ppad, E.BTN_SOUTH, 0)
    pb.key_event(ppad, E.BTN_EAST, 1); pb.key_event(ppad, E.BTN_EAST, 0)
    pb.abs_event(ppad, E.ABS_X, -32768); pb.abs_event(ppad, E.ABS_X, 0)
    assert pkeys() == [(E.KEY_UP, 1), (E.KEY_UP, 0), (E.KEY_LEFTCTRL, 1), (E.KEY_Z, 1), (E.KEY_Z, 0),
                       (E.KEY_LEFTCTRL, 0), (E.KEY_LEFT, 1), (E.KEY_LEFT, 0)], pkeys()
    # Another window (the sign-in pane) is active: no Spawn title, no profile, mouse mode.
    hypr_event(b'activewindow>>spawn-browser,Turbo Racer - Sign in\n')
    assert pb.active is None and pb.mouse_mode and plink.sent[-1].startswith('toast '), plink.sent[-4:]
    # Commas in a title survive; a non-matching Spawn title stays in mouse mode.
    hypr_event(b'activewindow>>Spawn,Hello, world\n')
    assert pb.hypr.title == 'Hello, world' and pb.active is None and pb.mouse_mode
    # Hyprland goes away: the socket closes and reconnects later without crashing.
    conn.close()
    select.select([pb.hypr.sock], [], [], 2)
    pb.step(timeout=0)
    assert pb.hypr.sock is None
    hypr_server.close()
    pb.clock.t += 10
    pb.step(timeout=0)
    assert pb.hypr.sock is None, 'no socket, no crash'
    # A real pad event through the select loop: the device is a ready source
    # alongside the sockets, and must reach the pad handlers without a dict
    # lookup of the (unhashable) device.
    class Ev:
        def __init__(s, t, c, v): s.type, s.code, s.value = t, c, v
    pb.on_line('mouse 1'); pmouse.log.clear()
    ppad.dev.feed(Ev(E.EV_KEY, E.BTN_SOUTH, 1), Ev(E.EV_KEY, E.BTN_SOUTH, 0))
    pb.step(timeout=0.5)
    assert [(c, v) for t, c, v in pmouse.log if t == E.EV_KEY] == [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0)], pmouse.log

    # ---- native mode across a controller's devices (padnative.py): a DualSense
    # gamepad and its touchpad and motion sensors share one HID parent, the
    # touchpad is read (and grabbed) only in native mode, a laptop touchpad
    # never; the lightbar follows the mode; buzz rumbles the pad that moved.
    hid = sysfs / 'devices/hid/0005:054C:0CE6.0001'
    (hid / 'driver').parent.mkdir(parents=True)
    (sysfs / 'bus/hid/drivers/playstation').mkdir(parents=True)
    (hid / 'driver').symlink_to(sysfs / 'bus/hid/drivers/playstation')
    laptop_hid = sysfs / 'devices/i2c/SYNA0001'
    laptop_hid.mkdir(parents=True)
    (sysfs / 'bus/i2c/drivers/i2c_hid_acpi').mkdir(parents=True)
    (laptop_hid / 'driver').symlink_to(sysfs / 'bus/i2c/drivers/i2c_hid_acpi')
    for n, parent in ((60, hid), (61, hid), (62, hid), (63, laptop_hid)):
        (parent / f'input{n}').mkdir()
        (sysfs / 'class/input' / f'event{n}').mkdir(parents=True)
        (sysfs / 'class/input' / f'event{n}' / 'device').symlink_to(parent / f'input{n}')
        (parent / f'input{n}' / 'device').symlink_to(parent)
    leds = sysfs / 'class/leds'
    (leds / 'input60:rgb:indicator').mkdir(parents=True)
    for f in ('multi_intensity', 'brightness'):
        (leds / 'input60:rgb:indicator' / f).write_text('0')
    (leds / 'input61:white:player-1').mkdir()  # another device's LED: untouched
    class Rich(Dev):
        def __init__(s, path, name, caps, props=(), vendor=0x054c, product=0x0ce6, ranges=None):
            super().__init__(path, name, ff=True)
            s._caps, s._props, s.ranges = caps, list(props), ranges or {}
            s.info = types.SimpleNamespace(vendor=vendor, product=product)
        def capabilities(s): return s._caps
        def input_props(s): return s._props
        def absinfo(s, code):
            return Info(*s.ranges[code]) if code in s.ranges else Dev.absinfo(s, code)
    nb, nlink, nmouse, nkeyboard = make_broker()
    sense = Rich('/dev/input/event60', 'DualSense Wireless Controller',
                 {E.EV_KEY: [E.BTN_SOUTH, E.BTN_EAST, E.BTN_MODE], E.EV_FF: [E.FF_RUMBLE]})
    dpad = nb.adopt(sense.path, sense)
    assert dpad.family == 'playstation' and 'padinfo DualSense Wireless Controller\tplaystation' in nlink.sent
    assert (leds / 'input60:rgb:indicator/multi_intensity').read_text() == '0 64 255', 'pointer mode: blue'
    touch = Rich('/dev/input/event61', 'DualSense Wireless Controller Touchpad',
                 {E.EV_KEY: [E.BTN_LEFT], E.EV_ABS: [E.ABS_MT_SLOT, E.ABS_MT_POSITION_X, E.ABS_MT_POSITION_Y]},
                 [E.INPUT_PROP_BUTTONPAD], ranges={E.ABS_MT_POSITION_X: (0, 1919), E.ABS_MT_POSITION_Y: (0, 1079)})
    motion = Rich('/dev/input/event62', 'DualSense Wireless Controller Motion Sensors',
                  {E.EV_ABS: [E.ABS_X, E.ABS_RX, E.ABS_RY, E.ABS_RZ]}, [E.INPUT_PROP_ACCELEROMETER])
    laptop = Rich('/dev/input/event63', 'SYNA0001 Touchpad',
                  {E.EV_KEY: [E.BTN_LEFT], E.EV_ABS: [E.ABS_MT_POSITION_X]}, [E.INPUT_PROP_BUTTONPAD], vendor=0x06cb)
    assert nb.adopt_extra(touch.path, touch).source.kind == 'touchpad'
    assert nb.adopt_extra(motion.path, motion).source.kind == 'motion'
    assert nb.adopt_extra(laptop.path, laptop) is None and laptop.path not in nb.extras, 'a laptop touchpad is never read'
    assert nb.owner(nb.extras[touch.path]) is dpad, 'the touchpad belongs to the pad beside it'
    nb.sync_grabs()
    assert dpad.dev.grabbed and not touch.grabbed, 'pointer mode: the touchpad stays the desktop\'s'
    nb.on_line('mode native'); nb.sync_grabs(); nb.publish_mode(); nb.tick(nb.clock())
    assert not dpad.dev.grabbed and touch.grabbed, 'native mode: the pad is Spawn\'s, the touchpad the page\'s'
    assert (leds / 'input60:rgb:indicator/multi_intensity').read_text() == '170 0 255', 'native mode: purple'
    assert (leds / 'input61:white:player-1').is_dir() and not (leds / 'input61:white:player-1/brightness').exists()
    class Ev:
        def __init__(s, t, c, v): s.type, s.code, s.value = t, c, v
    touch.feed(Ev(E.EV_KEY, E.BTN_LEFT, 1), Ev(E.EV_KEY, E.BTN_LEFT, 0), Ev(E.EV_SYN, 0, 0))
    nb.extra_events(nb.extras[touch.path])
    assert nlink.sent[-1] == 'nav press', 'a touchpad click reaches the page'
    nb.key_event(dpad, E.BTN_EAST, 1); nb.key_event(dpad, E.BTN_EAST, 0)
    assert nlink.sent[-1] == 'nav back', 'the pad itself reaches the page too'
    writes = len(sense.writes)
    nb.on_line('buzz')
    assert len(sense.writes) == writes + 1 and sense.writes[-1][0] == E.EV_FF, 'buzz: a rumble on the pad that moved'
    nb.on_line('mode game'); nb.sync_grabs(); nb.publish_mode(); nb.tick(nb.clock())
    assert not touch.grabbed and (leds / 'input60:rgb:indicator/multi_intensity').read_text() == '0 200 80', 'game: green'
    count = len(nlink.sent)
    touch.feed(Ev(E.EV_KEY, E.BTN_LEFT, 1)); nb.extra_events(nb.extras[touch.path])
    assert len(nlink.sent) == count, 'outside native mode the touchpad tells the page nothing'
    nb.drop(touch.path)
    assert touch.path not in nb.extras
    # Steam quick access opens the quick panel, through the broker.
    nb.on_line('mode native')
    steam = Rich('/dev/input/event70', 'Steam Controller', {E.EV_KEY: [E.BTN_SOUTH, E.BTN_BASE]}, vendor=0x28de, product=0x1302)
    spad = nb.adopt(steam.path, steam)
    nb.key_event(spad, E.BTN_BASE, 1); nb.key_event(spad, E.BTN_BASE, 0)
    assert nlink.sent[-1] == 'quick toggle', 'quick access: the console\'s quick settings'

    # Shipped default: automatic switching off, because Spawn's own pages hold
    # every pad open (pad-edge telemetry). A Spawn process holding the pad at
    # startup must leave mouse mode alone; only L3+R3 changes it.
    assert SHIPPED_AUTOMODE is False
    gp.AUTOMODE_DEFAULT = SHIPPED_AUTOMODE
    dclock = Clock()
    db, dlink, dmouse, dkeyboard = make_broker(clock=dclock)
    assert db.settings.automode is False and 'automode=0' in db.state_line()
    (spawn_fd / '31').symlink_to('/dev/input/event99')
    dpad = db.adopt('/dev/input/event99', Dev())
    for _ in range(3):
        dclock.t += 1.0; db.timers(dclock.t); db.sync_grabs()
    assert db.mouse_mode and dpad.dev.grabbed, 'Spawn holding the pad does not drop mouse mode by default'
    db.key_event(dpad, E.BTN_THUMBL, 1); db.key_event(dpad, E.BTN_THUMBR, 1)
    db.key_event(dpad, E.BTN_THUMBL, 0); db.key_event(dpad, E.BTN_THUMBR, 0)
    db.sync_grabs()
    assert not db.mouse_mode and not dpad.dev.grabbed, 'L3+R3 still hands the pad to the game'
    (spawn_fd / '31').unlink()

    for b in (broker, ib, rb, bb, ab, pb, db, nb):
        b.link.server.close(); b.link._peer.close()

print('PASS: controller broker: mouse mode (point, RT boost, deadzone, scroll, click/drag, keys), '
      'on-screen keyboard routing and typing, menu priority, no stuck buttons, L3+R3 mouse/native/game cycle '
      '(native: ungrabbed, nav lines, padmode file, a mouse over the sign-in pane; a DualSense touchpad and motion '
      'sensors by HID parent, never a laptop touchpad, touchpad grabbed only in native, lightbar by mode, buzz rumble, '
      'Steam quick access), persisted settings; '
      'Guide tap/hold timing (game mode: tap quick panel, hold menu) and quick-panel routing, rumble (FF_RUMBLE, rate limit, setting), '
      'idle activity (rate-limited), battery parsing and low-battery notice (fake sysfs), auto mouse/game switching with debounce '
      'and manual pin (fake /proc), profiles (load, override, pin, mapping, mouse look) chosen from '
      'fake Hyprland socket2 events')
