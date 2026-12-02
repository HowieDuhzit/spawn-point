"""Image checks for items 1.2, 5.1 (boot settings) and 5.2 against the prepared
upstream tree: the Limine entry name and its validation, the os-release and
limine.conf branding (run against a scratch root, never the host), the boot
menu timeout, and the installer gamepad bridge, unit-tested with a fake evdev.

Host-safe: the bridge is loaded with a fake evdev module whose codes come from
the kernel header; no /dev/input, no /dev/uinput, no TTY. The branding script
only ever sees SPAWN_BRANDING_ROOT pointing into a temporary directory.
"""
import ast
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import types
sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[1]
live = root / 'upstream/configs/airootfs'
payload = live / 'usr/share/spawn-kiosk-payload'
impl = (live / 'usr/share/omarchy-iso/orchestrator/phases_impl.py').read_text()
ast.parse(impl)

# 1.2: finalize_limine_boot validates the Spawn Point entry, not Omarchy.
final = impl[impl.index('def finalize_limine_boot('):impl.index('def _strip_shell_quotes(')]
assert '"Omarchy" not in limine_conf' not in final and 'has no Spawn Point entry' in final
pattern = ast.literal_eval(re.search(r'^SPAWN_LIMINE_ENTRY = (r".*")$', impl, re.M).group(1))
for good in ('/+Spawn Point', '/Spawn Point', '/+Spawn Point (powered by Omarchy)'):
    assert re.search(pattern, f'timeout: 0.3\n{good}\n    comment: machine-id=x\n', re.M), good
for bad in ('/+Omarchy', '/+Spawn Pointless', 'interface_branding: Spawn Point'):
    assert not re.search(pattern, bad + '\n', re.M), bad
boot = impl[impl.index('def validate_boot('):impl.index('_validate_platform_boot_entries(limine_conf_text')]
assert '"Omarchy" not in' not in boot and 're.search(SPAWN_LIMINE_ENTRY, limine_conf_text' in boot
assert 'startswith("Omarchy")' not in impl and 'in_omarchy = header.group(2).startswith("Spawn Point")' in impl
brand = impl[impl.index('def brand_spawn_boot('):]
assert '"SPAWN_BRANDING_ROOT": str(ctx.target)' in brand and 'zz-spawn-point.conf' in brand

# The entry name: our drop-in sorts after Omarchy's and wins (last assignment).
dropins = {p.name: p.read_text() for p in (root / 'sources/omarchy/etc/limine-entry-tool.d').glob('*.conf')}
dropins['zz-omarchy-dgx-spark.conf'] = ''  # an Omarchy migration's late drop-in
ours = (payload / 'etc/limine-entry-tool.d/zz-spawn-point.conf').read_text()
dropins['zz-spawn-point.conf'] = ours
name = None
for key in sorted(dropins):
    for line in dropins[key].splitlines():
        if m := re.match(r'^\s*TARGET_OS_NAME\s*=\s*"(.*)"\s*$', line):
            name = m.group(1)
assert name == 'Spawn Point', name

# Payload wiring: script, hook, drop-in and target.d snippet ship and are hashed.
manifest = json.loads((payload / 'payload-sha256.json').read_text())
for relative in ('etc/limine-entry-tool.d/zz-spawn-point.conf', 'etc/pacman.d/hooks/10-spawn-point-branding.hook',
                 'usr/local/lib/spawn-kiosk/spawn-branding', 'usr/local/share/spawn-kiosk/target.d/20-branding.sh'):
    assert relative in manifest, relative
assert 'file_permissions["/usr/share/spawn-kiosk-payload/usr/local/lib/spawn-kiosk/spawn-branding"]="0:0:755"' in \
    (root / 'upstream/configs/profiledef.sh').read_text()
hook = (payload / 'etc/pacman.d/hooks/10-spawn-point-branding.hook').read_text()
assert all(f'Target = {t}\n' in hook for t in ('omarchy-settings', 'omarchy-settings-dev', 'limine'))
assert 'When = PostTransaction' in hook and 'Exec = /bin/bash /usr/local/lib/spawn-kiosk/spawn-branding' in hook
script = payload / 'usr/local/lib/spawn-kiosk/spawn-branding'
for f in (script, payload / 'usr/local/share/spawn-kiosk/target.d/20-branding.sh'):
    subprocess.run(['bash', '-n', str(f)], check=True)

# 1.2 + 5.1: run the branding script against a scratch root built from the
# pinned upstream os-release (omarchy-settings-dev's heredoc) and limine.conf.
pkgbuild = (root / 'sources/omarchy-pkgs/pkgbuilds/omarchy-settings-dev/PKGBUILD').read_text()
upstream_osr = re.search(r'etc-overrides/os-release" <<EOF\n(.*?)\nEOF\n', pkgbuild, re.S).group(1).replace('$pkgver', '4.0.0')
template = (root / 'sources/omarchy/default/limine/limine.conf').read_text()
assert 'timeout: 1' in template and 'interface_branding: Omarchy Bootloader' in template, 'upstream limine.conf changed'


def brand(scratch):
    scratch = pathlib.Path(scratch).resolve()
    tmp = pathlib.Path(tempfile.gettempdir()).resolve()
    assert scratch != pathlib.Path('/') and tmp in scratch.parents, 'branding must only see a scratch root'
    env = {'PATH': '/usr/bin:/bin', 'SPAWN_BRANDING_ROOT': str(scratch)}
    subprocess.run(['bash', str(script)], check=True, env=env)


with tempfile.TemporaryDirectory() as scratch:
    s = pathlib.Path(scratch)
    for d in ('etc/default', 'usr/share/omarchy/default/limine', 'usr/lib', 'boot'):
        (s / d).mkdir(parents=True)
    (s / 'etc/os-release').write_text(upstream_osr + '\n')
    (s / 'usr/share/omarchy/default/limine/limine.conf').write_text(template)
    (s / 'etc/default/limine').write_text('ESP_PATH="/boot"\n\nKERNEL_CMDLINE[default]+="root=x"\n')
    (s / 'boot/limine.conf').write_text(template + '\n/+Omarchy\n    comment: machine-id=abc\n    //linux-omarchy\n')
    brand(s)
    once = {p: (s / p).read_text() for p in ('etc/os-release', 'boot/limine.conf', 'usr/share/omarchy/default/limine/limine.conf')}
    brand(s)
    assert once == {p: (s / p).read_text() for p in once}, 'branding is not idempotent'
    osr = dict(line.split('=', 1) for line in once['etc/os-release'].splitlines() if '=' in line)
    assert osr['NAME'] == '"Spawn Point"' and osr['PRETTY_NAME'] == '"Spawn Point (powered by Omarchy)"'
    assert osr['ID'] == 'omarchy' and osr['ID_LIKE'] == 'arch' and osr['VERSION_ID'] == '"4.0.0"'
    for conf in (once['boot/limine.conf'], once['usr/share/omarchy/default/limine/limine.conf']):
        assert re.search(r'^timeout: 0\.3$', conf, re.M) and re.search(r'^quiet: yes$', conf, re.M)
        assert 'interface_branding: Spawn Point (powered by Omarchy)' in conf
        assert 'Omarchy' not in conf.replace('powered by Omarchy', '').replace('linux-omarchy', '')
    assert re.search(pattern, once['boot/limine.conf'], re.M)
    # Apple-Silicon-style symlinked os-release is replaced, not written through.
    (s / 'usr/lib/os-release').write_text('NAME="Arch Linux"\nID=arch\n')
    (s / 'etc/os-release').unlink()
    (s / 'etc/os-release').symlink_to('../usr/lib/os-release')
    brand(s)
    assert not (s / 'etc/os-release').is_symlink() and (s / 'usr/lib/os-release').read_text() == 'NAME="Arch Linux"\nID=arch\n'
    assert 'PRETTY_NAME="Spawn Point (powered by Omarchy)"' in (s / 'etc/os-release').read_text()
# Without a root prefix and without root, it refuses rather than touching /etc.
if os.geteuid() != 0:
    r = subprocess.run(['bash', str(script)], env={'PATH': '/usr/bin:/bin'}, capture_output=True)
    assert r.returncode == 1, 'branding script must refuse an unprefixed non-root run'

# 5.2: the bridge ships on the live medium and starts with the configurator.
bridge_path = live / 'usr/share/spawn-point/pad-bridge.py'
assert bridge_path.read_bytes() == (root / 'iso-overlay/usr/share/spawn-point/pad-bridge.py').read_bytes()
ast.parse(bridge_path.read_text())
configurator = (live / 'root/configurator').read_text()
subprocess.run(['bash', '-n', str(live / 'root/configurator')], check=True)
start = configurator.index('SPAWN_PAD_BRIDGE="${SPAWN_PAD_BRIDGE:-/usr/share/spawn-point/pad-bridge.py}"')
assert start < configurator.index('\ngreeter\n') and configurator.count('python3 "$SPAWN_PAD_BRIDGE"') == 1
wiring = configurator[start:configurator.index('\nwait_for_stable_terminal\n')]
assert '$EUID == 0' in wiring and '/dev/tty[0-9]*' in wiring and '</dev/null' in wiring and ' &\n' in wiring

# Bridge unit test with a fake evdev: kernel-header codes, a recording uinput.
header = pathlib.Path('/usr/include/linux/input-event-codes.h').read_text()
E = types.SimpleNamespace(**{m[1]: int(m[2], 0) for m in re.finditer(
    r'#define\s+((?:EV|BTN|KEY|ABS|SYN)_[A-Z0-9_]+)\s+(0x[0-9a-fA-F]+|\d+)', header)})


class FakeUInput:
    created = []
    def __init__(s, events, name=''):
        s.events, s.name, s.log = events, name, []
        FakeUInput.created.append(s)
    def write(s, t, c, v): s.log.append((t, c, v))
    def syn(s): s.log.append('syn')


class Info:
    def __init__(s, lo, hi): s.min, s.max = lo, hi


class FakeDev:
    def __init__(s, path, name, keys):
        s.path, s.name, s.keys = path, name, keys
        s.r, s.w = os.pipe()
        s.fd = s.r
    def capabilities(s): return {E.EV_KEY: s.keys}
    def absinfo(s, code): return Info(-32768, 32767)
    def read(s): return iter(())
    def close(s):
        for fd in (s.r, s.w):
            try: os.close(fd)
            except OSError: pass


devices = {}
fake = types.ModuleType('evdev')
fake.ecodes, fake.UInput = E, FakeUInput
fake.InputDevice = lambda path: devices[path]()
fake.list_devices = lambda: list(devices)
sys.modules['evdev'] = fake
spec = importlib.util.spec_from_file_location('pad_bridge', bridge_path)
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)
assert pb.evdev is fake and pb.E is E, 'bridge must run against the fake evdev only'
assert not hasattr(pb.evdev, 'uinput'), 'real python-evdev leaked in'
logged = []
pb.log = logged.append


class Keys:
    def __init__(s): s.taps = []
    def tap(s, keys): s.taps.append(tuple(keys))


class Bar:
    def __init__(s): s.drawn, s.cleared, s.hints = [], 0, 0
    def draw(s, text): s.drawn.append(text)
    def clear(s): s.cleared += 1
    def hint(s): s.hints += 1


def fresh():
    keys, bar = Keys(), Bar()
    return pb.Bridge(keys, bar), keys, bar, pb.Pad(FakeDev('/dev/input/event90', 'pad', [E.BTN_SOUTH]))


b, keys, bar, pad = fresh()
press = lambda code, t=0.0: (pad.handle(b, E.EV_KEY, code, 1, t), pad.handle(b, E.EV_KEY, code, 0, t))
# Navigation: the contract's mapping.
for code, want in ((E.BTN_SOUTH, E.KEY_ENTER), (E.BTN_EAST, E.KEY_ESC), (E.BTN_WEST, E.KEY_SPACE),
                   (E.BTN_START, E.KEY_ENTER), (E.BTN_NORTH, E.KEY_BACKSPACE), (E.BTN_DPAD_UP, E.KEY_UP),
                   (E.BTN_DPAD_DOWN, E.KEY_DOWN), (E.BTN_DPAD_LEFT, E.KEY_LEFT), (E.BTN_DPAD_RIGHT, E.KEY_RIGHT)):
    keys.taps.clear()
    press(code)
    assert keys.taps == [(want,)], (code, keys.taps)
keys.taps.clear()
pad.handle(b, E.EV_KEY, E.BTN_SOUTH, 2, 0)  # kernel autorepeat value: ignored
pad.handle(b, E.EV_KEY, E.BTN_MODE, 1, 0)   # unmapped buttons do nothing
assert keys.taps == []
# Hat: arrows on change; centre releases.
for code, value, want in ((E.ABS_HAT0Y, -1, E.KEY_UP), (E.ABS_HAT0Y, 1, E.KEY_DOWN),
                          (E.ABS_HAT0X, -1, E.KEY_LEFT), (E.ABS_HAT0X, 1, E.KEY_RIGHT)):
    keys.taps.clear()
    pad.handle(b, E.EV_ABS, code, value, 0)
    pad.handle(b, E.EV_ABS, code, 0, 0)
    assert keys.taps == [(want,)], (code, value, keys.taps)
assert b.held == {}
# Held direction repeats after the delay at the rate, then stops on release.
keys.taps.clear()
pad.handle(b, E.EV_KEY, E.BTN_DPAD_DOWN, 1, 10.0)
assert abs(b.tick(10.1) - (pb.REPEAT_DELAY - 0.1)) < 1e-9
assert keys.taps == [(E.KEY_DOWN,)]
b.tick(10.0 + pb.REPEAT_DELAY)
b.tick(10.0 + pb.REPEAT_DELAY + pb.REPEAT_RATE)
assert keys.taps == [(E.KEY_DOWN,)] * 3
pad.handle(b, E.EV_KEY, E.BTN_DPAD_DOWN, 0, 11.0)
assert b.tick(12.0) is None and len(keys.taps) == 3
# Left stick: past 60% presses, back under 40% releases (hysteresis).
keys.taps.clear()
for v in (-10000, -25000, -20000, -15000, -5000, 25000):
    pad.handle(b, E.EV_ABS, E.ABS_Y, v, 0)
assert keys.taps == [(E.KEY_UP,), (E.KEY_DOWN,)], keys.taps
pad.handle(b, E.EV_ABS, E.ABS_Y, 0, 0)
assert b.held == {}

# Letter picker: Select opens; Up/Down turn; Left/Right switch sets; A types.
b, keys, bar, pad = fresh()
press(E.BTN_SELECT)
assert b.picker and bar.drawn and keys.taps == []
press(E.BTN_DPAD_DOWN); press(E.BTN_DPAD_DOWN)
assert b.current() == 'c' and '\033[7m c \033[27m' in bar.drawn[-1]
press(E.BTN_SOUTH)
press(E.BTN_DPAD_UP); press(E.BTN_DPAD_UP); press(E.BTN_DPAD_UP)
assert b.current() == 'z'                       # wraps
press(E.BTN_DPAD_RIGHT); press(E.BTN_SOUTH)     # ABC -> 'A'
press(E.BTN_DPAD_RIGHT); press(E.BTN_DPAD_DOWN); press(E.BTN_SOUTH)  # 123 -> '1'
press(E.BTN_DPAD_RIGHT); press(E.BTN_DPAD_DOWN); press(E.BTN_DPAD_DOWN); press(E.BTN_DPAD_DOWN)
assert b.current() == '@'
press(E.BTN_SOUTH)
press(E.BTN_WEST); press(E.BTN_NORTH)
assert keys.taps == [(E.KEY_C,), (E.KEY_LEFTSHIFT, E.KEY_A), (E.KEY_1,), (E.KEY_LEFTSHIFT, E.KEY_2),
                     (E.KEY_SPACE,), (E.KEY_BACKSPACE,)], keys.taps
press(E.BTN_DPAD_LEFT)
assert b.set == 2
press(E.BTN_START)                              # Enter, and the picker closes
assert not b.picker and keys.taps[-1] == (E.KEY_ENTER,) and bar.cleared == 1
press(E.BTN_SELECT); press(E.BTN_EAST)          # B closes without a key
assert not b.picker and keys.taps[-1] == (E.KEY_ENTER,) and bar.cleared == 2
press(E.BTN_SELECT); press(E.BTN_SELECT)
assert not b.picker and bar.cleared == 3
press(E.BTN_SOUTH)
assert keys.taps[-1] == (E.KEY_ENTER,)          # back in navigation mode
# Every picker character has a US key; shifted ones carry Shift.
for _, chars in pb.SETS:
    for ch in chars:
        code, shift = pb.key_for(ch)
        assert code in pb.all_keys() and shift == (ch.isupper() or ch in '!@#$%^&*()_+{}|:"<>?~'), ch
assert pb.key_for('é') is None and pb.key_for('ab') is None
# Real uinput writes: press in order, release in reverse, a syn after each.
ui = FakeUInput({}, name='t')
pb.Keyboard(ui).tap([E.KEY_LEFTSHIFT, E.KEY_A])
assert ui.log == [(E.EV_KEY, E.KEY_LEFTSHIFT, 1), (E.EV_KEY, E.KEY_A, 1), 'syn',
                  (E.EV_KEY, E.KEY_A, 0), (E.EV_KEY, E.KEY_LEFTSHIFT, 0), 'syn']
FakeUInput.created.clear()
# The status bar on a private pty: last row, wrap off (no scroll), cursor kept;
# the controller hint only on a console tall enough to sit below gum.
import fcntl, struct, termios
master, slave = os.openpty()
try:
    for rows, hinted in ((40, True), (24, False)):
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', rows, 100, 0, 0))
        st = pb.Status(os.ttyname(slave))
        st.draw('picker')
        out = os.read(master, 4096)
        assert out == f'\0337\033[?7l\033[{rows};1H\033[2Kpicker\033[0m\033[?7h\0338'.encode(), out
        st.hint()
        os.write(slave, b'.')
        # Read up to the '.' marker: one read can stop short, and a leftover
        # byte would otherwise prefix the next iteration's output.
        seen = b''
        while not seen.endswith(b'.'):
            seen += os.read(master, 4096)
        assert (pb.HINT.encode() in seen) == hinted
        os.close(st.fd)
finally:
    os.close(master); os.close(slave)

# main(): harmless without a controller, outside the live medium, or twice.
with tempfile.TemporaryDirectory() as tmp:
    t = pathlib.Path(tmp)
    marker, lock, tty = t / 'archiso', t / 'lock', t / 'tty'
    tty.write_text('')
    pb.RESCAN = 0.01
    assert pb.main(marker=str(marker), lock_path=str(lock), iterations=3, tty=str(tty)) == 0
    assert not lock.exists(), 'ran without the live-medium marker'
    marker.mkdir()
    keyboard = FakeDev('/dev/input/event91', 'AT keyboard', [E.KEY_A, E.KEY_ENTER])
    devices['/dev/input/event91'] = lambda: keyboard
    assert pb.main(marker=str(marker), lock_path=str(lock), iterations=3, tty=str(tty)) == 0
    assert FakeUInput.created == [], 'virtual keyboard created with no controller present'
    gamepad = FakeDev('/dev/input/event92', 'Xbox Wireless Controller', [E.BTN_SOUTH, E.BTN_EAST, E.BTN_START])
    devices['/dev/input/event92'] = lambda: gamepad
    assert pb.main(marker=str(marker), lock_path=str(lock), iterations=3, tty=str(tty)) == 0
    assert len(FakeUInput.created) == 1 and FakeUInput.created[0].name == pb.NAME
    assert set(FakeUInput.created[0].events[E.EV_KEY]) >= {E.KEY_ENTER, E.KEY_ESC, E.KEY_SPACE, E.KEY_BACKSPACE, E.KEY_UP}
    # Its own virtual device is never treated as a controller.
    assert not pb.is_gamepad(FakeDev('/dev/input/event93', pb.NAME, [E.BTN_SOUTH]))
    # A second copy exits at once while the lock is held.
    import fcntl
    with open(lock, 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        FakeUInput.created.clear()
        assert pb.main(marker=str(marker), lock_path=str(lock), iterations=3, tty=str(tty)) == 0
        assert FakeUInput.created == []
    for d in (keyboard, gamepad):
        d.close()
# Without python-evdev it exits 0 before touching anything.
pb.evdev = None
assert pb.main(marker='/nonexistent', lock_path='/nonexistent/lock', iterations=1) == 0
assert any('missing: not the live installer' in m for m in logged) and any('controller: Xbox' in m for m in logged)
print('PASS: Limine entry "Spawn Point" + validation, os-release/limine.conf branding (idempotent, upgrade hook), timeout 0.3 quiet; gamepad bridge wired before the first configurator screen; key map, hat/stick, repeat, letter picker, no-controller/no-evdev/no-live/lock exits')
