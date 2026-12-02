"""Offline checks for D2: spawn-power, spawn-display, the monitor.lua loader in
hyprland.lua, the idle QML, the diagnostics bundle's redaction, and polkit rules.

Host-safe (docs/agent-contracts.md rule 1). Every helper's external commands go
through one seam (run() or hyprctl()); each test swaps the seam for a recorder,
asserts the swap took, and also replaces the module's `subprocess` with a
poison object, so a path that bypassed the seam would raise instead of reaching
hyprctl, systemctl or mount on this machine. Hyprland only runs as
`--verify-config` (parse only, no compositor). Quickshell only runs offscreen
with its power command swapped for a recorder, as tests/menu_smoke.py does.
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB = ROOT / 'overlay/usr/local/lib/spawn-kiosk'
HYPR_LUA = ROOT / 'overlay/usr/local/share/spawn-kiosk/hyprland.lua'
RULES = ROOT / 'overlay/etc/polkit-1/rules.d'
WORK = pathlib.Path(tempfile.mkdtemp(prefix='spawn-system-test-'))
notes = []


def fail(message):
    raise SystemExit(f'system_test: FAIL: {message}')


def check(condition, message):
    if not condition:
        fail(message)


class Poison:
    """Stands in for `subprocess` inside a module under test."""
    def __getattr__(self, name):
        raise AssertionError(f'unstubbed subprocess.{name} reached; seam bypassed')


def load(name):
    path = LIB / name
    loader = importlib.machinery.SourceFileLoader(name.replace('-', '_'), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    module.subprocess = Poison()
    return module


def stub(module, attr, fake):
    setattr(module, attr, fake)
    # Fail closed: refuse to go on unless the seam is really the recorder.
    if getattr(module, attr) is not fake or not isinstance(module.subprocess, Poison):
        raise SystemExit(f'system_test: {attr} seam not stubbed; refusing to run')


def quiet(call, *args):
    stdout, stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
    try:
        code = call(*args)
        return code, sys.stdout.getvalue()
    finally:
        sys.stdout, sys.stderr = stdout, stderr


# --- spawn-power ---------------------------------------------------------------

def test_power():
    power = load('spawn-power')
    calls = []
    stub(power, 'run', lambda argv: calls.append(list(argv)) or 0)
    home = WORK / 'power-home'
    os.environ['HOME'] = str(home)
    code, out = quiet(power.main, ['get'])
    check(code == 0 and json.loads(out) == {'blank_min': 10, 'sleep_min': 60}, 'power get defaults')
    code, out = quiet(power.main, ['set', '5', '0'])
    check(code == 0 and json.loads((home / '.config/spawn-point/power.json').read_text())
          == {'blank_min': 5, 'sleep_min': 0}, 'power set writes power.json')
    check(calls == [['systemctl', '--user', 'try-restart', 'spawn-idle.service']], f'power set reload: {calls}')
    code, out = quiet(power.main, ['get'])
    check(json.loads(out) == {'blank_min': 5, 'sleep_min': 0}, 'power get after set')
    calls.clear()
    for bad in (['set', '-1', '5'], ['set', '5', '1e3'], ['set', 'abc', '5'], ['set', '99999', '5'],
                ['set', '5;reboot', '5'], ['set', ' 5', '5'], ['set', '５', '5'], ['set', '2000', '5'],
                ['set', '5'], ['action', 'reboot'], ['action', 'suspend', 'now'], ['bogus']):
        code, _ = quiet(power.main, bad)
        check(code == 2, f'power rejects {bad}')
    check(calls == [], f'rejected power input reached a command: {calls}')
    for action, argv in (('blank', ['hyprctl', 'dispatch', 'hl.dsp.dpms({ action = "disable" })']),
                         ('wake', ['hyprctl', 'dispatch', 'hl.dsp.dpms({ action = "enable" })']),
                         ('suspend', ['systemctl', 'suspend'])):
        calls.clear()
        check(quiet(power.main, ['action', action])[0] == 0 and calls == [argv], f'power action {action}')
    (home / '.config/spawn-point/power.json').write_text('{"blank_min": "x; rm -rf /", "sleep_min": true}')
    check(json.loads(quiet(power.main, ['get'])[1]) == {'blank_min': 10, 'sleep_min': 60},
          'damaged power.json falls back to defaults')


# --- spawn-display -------------------------------------------------------------

MONITORS = [
    {'name': 'DP-1', 'description': 'Fixture 27in', 'width': 2560, 'height': 1440, 'refreshRate': 143.97,
     'scale': 1.0, 'vrr': False, 'disabled': False, 'focused': True,
     'availableModes': ['2560x1440@143.97Hz', '2560x1440@59.95Hz', '1920x1080@60.00Hz', 'garbage', '1x1@1Hz"']},
    {'name': 'HDMI-A-1', 'description': 'TV', 'width': 3840, 'height': 2160, 'refreshRate': 60.0,
     'scale': 2.0, 'vrr': True, 'disabled': False, 'focused': False,
     'availableModes': ['3840x2160@60.00Hz', '1920x1080@120.00Hz']},
    # A hostile name must never be offered or written.
    {'name': 'DP-9"}) hl.exec_cmd("touch /tmp/pwn") --', 'width': 1, 'height': 1, 'refreshRate': 1,
     'availableModes': ['1920x1080@60.00Hz']},
]


def test_display():
    display = load('spawn-display')
    calls = []

    def fake(args):
        calls.append(list(args))
        if args == ['monitors', 'all', '-j']:
            return 0, json.dumps(MONITORS)
        if args[:1] == ['eval'] and len(args) == 2:
            return 0, 'ok'
        raise AssertionError(f'unexpected hyprctl call {args}')
    stub(display, 'hyprctl', fake)
    home = WORK / 'display-home'
    os.environ['HOME'] = str(home)
    lua = home / '.config/spawn-point/monitor.lua'
    prev = home / '.config/spawn-point/monitor.lua.prev'

    code, out = quiet(display.main, ['list'])
    data = json.loads(out)
    check(code == 0 and [m['name'] for m in data['monitors']] == ['DP-1', 'HDMI-A-1'], 'list drops hostile output names')
    check(data['monitors'][0]['modes'] == ['2560x1440@143.97', '2560x1440@59.95', '1920x1080@60.00'],
          f"list normalizes modes: {data['monitors'][0]['modes']}")
    check(data['monitors'][0]['mode'] == '2560x1440@143.97' and data['revertable'] is False, 'list current mode')

    calls.clear()
    # The overlay writes rates as it shows them ("60", "143.97"); the helper
    # must map that to the monitor's own key, and still refuse near misses.
    check(display.offered('1920x1080@60', ['2560x1440@143.97', '1920x1080@60.00']) == '1920x1080@60.00', 'rate 60 maps to 60.00')
    check(display.offered('2560x1440@143.97', ['2560x1440@143.97']) == '2560x1440@143.97', 'exact rate kept')
    check(display.offered('1920x1080@59', ['1920x1080@60.00']) is None, 'near-miss rate refused')
    check(display.offered('1920x1200@60', ['1920x1080@60.00']) is None, 'other resolution refused')
    check(quiet(display.main, ['apply', 'DP-1', '1920x1080@60', '1.25', '1'])[0] == 0, 'apply with overlay rate spelling')
    check('mode = "1920x1080@60.00"' in lua.read_text(), 'overlay spelling written as the monitor key')
    lua.unlink(); prev.unlink(missing_ok=True)  # back to a fresh state for the checks below
    calls.clear()
    check(quiet(display.main, ['apply', 'DP-1', '1920x1080@60.00', '1.25', '1'])[0] == 0, 'apply valid')
    line = 'hl.monitor({ output = "DP-1", mode = "1920x1080@60.00", position = "auto", scale = 1.25, vrr = 1 })'
    check(lua.read_text() == display.HEADER + line + '\n', f'monitor.lua content: {lua.read_text()!r}')
    check(calls[-1] == ['eval', line], f'apply live eval: {calls[-1]}')
    check(prev.read_text() == display.HEADER, 'previous (empty) state kept for revert')
    generated = lua.read_text()

    before = lua.read_text()
    bad_inputs = [
        ['DP-1"', '1920x1080@60.00', '1', '0'], ['DP-1\n', '1920x1080@60.00', '1', '0'],
        ['DP-1\nhl.exec_cmd("x")', '1920x1080@60.00', '1', '0'], ['DP-2', '1920x1080@60.00', '1', '0'],
        ['DP-9"}) hl.exec_cmd("touch /tmp/pwn") --', '1920x1080@60.00', '1', '0'],
        ['DP-1', '1920x1080@60.00", position = "0x0', '1', '0'], ['DP-1', '3840x2160@60.00', '1', '0'],
        ['DP-1', '1920x1080@60.00\n', '1', '0'], ['DP-1', 'preferred', '1', '0'], ['DP-1', '1x1@1', '1', '0'],
        ['DP-1', '1920x1080@60.00', '3', '0'], ['DP-1', '1920x1080@60.00', '1,5', '0'],
        ['DP-1', '1920x1080@60.00', '1.25 ', '0'], ['DP-1', '1920x1080@60.00', '0', '0'],
        ['DP-1', '1920x1080@60.00', '1', '2'], ['DP-1', '1920x1080@60.00', '1', 'true'],
        ['DP-1', '1920x1080@60.00', '1'],
    ]
    for bad in bad_inputs:
        calls.clear()
        code, _ = quiet(display.main, ['apply', *bad])
        check(code == 2, f'apply must reject {bad!r}')
        check(not any(c[0] == 'eval' for c in calls), f'rejected apply reached hyprctl eval: {bad!r}')
        check(lua.read_text() == before, f'rejected apply changed monitor.lua: {bad!r}')

    check(quiet(display.main, ['apply', 'HDMI-A-1', '1920x1080@120.00Hz', '2', '0'])[0] == 0, 'apply second output')
    check(len(display.parse(lua.read_text())) == 2, 'both outputs kept')
    calls.clear()
    check(quiet(display.main, ['revert'])[0] == 0, 'revert')
    check(lua.read_text() == generated, 'revert restores the previous file')
    check(['eval', 'hl.monitor({ output = "HDMI-A-1", mode = "preferred", position = "auto", scale = 1 })'] in calls,
          f'revert returns a dropped output to preferred: {calls}')
    check(json.loads(quiet(display.main, ['list'])[1])['configured']
          == {'DP-1': {'mode': '1920x1080@60.00', 'scale': 1.25, 'vrr': True}}, 'list reports configured')
    # A hand-edited file: only generated lines survive a rewrite.
    lua.write_text(display.HEADER + 'os.execute("touch /tmp/pwn")\n' + line + '\n')
    check(list(display.parse(lua.read_text())) == ['DP-1'], 'parse ignores non-generated lines')
    for hostile in ('DP-1"', 'DP-1\n', 'a' * 40):
        try:
            display.line_for(hostile, '1920x1080@60.00', '1', '0')
            fail(f'line_for accepted {hostile!r}')
        except ValueError:
            pass
    return generated, display


# --- hyprland.lua loader (host Lua with a recording hl stub) ---------------------

LUA_STUB = r'''
local calls = {}
local function stubber()
  return setmetatable({}, { __index = function(t, k) local v = stubber(); rawset(t, k, v); return v end,
                            __call = function() return nil end })
end
hl = stubber()
hl.monitor = function(t) calls[#calls + 1] = t end
hl.get_windows = function() return {} end
hl.get_active_monitor = function() return nil end
hl.get_workspace = function() return nil end
dofile(arg[1])
for _, c in ipairs(calls) do
  print(string.format("%s|%s|%s|%s|%s", c.output, c.mode, tostring(c.position), tostring(c.scale), tostring(c.vrr)))
end
'''


def lua_binary():
    for name in ('lua5.4', 'lua', 'luajit'):
        found = shutil.which(name)
        if found:
            return found
    return None


def loader_copy(monitor_file):
    text = HYPR_LUA.read_text()
    anchor = 'local MONITOR_FILE = "/home/spawn/.config/spawn-point/monitor.lua"'
    check(text.count(anchor) == 1, 'hyprland.lua MONITOR_FILE anchor')
    copy = WORK / f'hyprland-{monitor_file.name}.lua'
    copy.write_text(text.replace(anchor, f'local MONITOR_FILE = "{monitor_file}"'))
    return copy


def test_lua_loader(generated, display):
    lua = lua_binary()
    if not lua:
        notes.append('SKIP: no host lua; monitor.lua loader logic not exercised')
        return
    stub_file = WORK / 'stub.lua'
    stub_file.write_text(LUA_STUB)
    canary = WORK / 'lua-canary'
    hostile = [
        f'os.execute("touch {canary}")',
        f'hl.monitor({{ output = "DP-2", mode = "1920x1080@60", position = "auto", scale = 1, vrr = 1 }}) os.execute("touch {canary}")',
        'hl.monitor({ output = "DP-3", mode = "1920x1080@60", position = "0x0", scale = 1, vrr = 1 })',
        'hl.monitor({ output = "DP-4", mode = "1920x1080@60", position = "auto", scale = 3, vrr = 1 })',
        'hl.monitor({ output = "DP-5", mode = "1x1@1", position = "auto", scale = 1, vrr = 1 })',
        'hl.monitor({ output = "DP-6", mode = "1920x1080@60", position = "auto", scale = 1, vrr = 2 })',
        'hl.monitor({ output = "DP-7\\", mode = \\"x", mode = "1920x1080@60", position = "auto", scale = 1, vrr = 0 })',
        'hl.monitor({ output = "' + 'A' * 40 + '", mode = "1920x1080@60", position = "auto", scale = 1, vrr = 0 })',
        'hl.monitor({ output = "DP-8", mode = "1920x1080@60.1234", position = "auto", scale = 1, vrr = 0 })',
        '\x00\xff garbage',
    ]
    good_extra = 'hl.monitor({ output = "HDMI-A-1", mode = "3840x2160@60", position = "auto", scale = 2, vrr = 0 })'
    cases = {
        'missing': (None, ['|preferred|auto|1|nil']),
        'generated': (generated, ['|preferred|auto|1|nil', 'DP-1|1920x1080@60.00|auto|1.25|1']),
        'hostile': ('\n'.join(hostile + [good_extra]) + '\n',
                    ['|preferred|auto|1|nil', 'HDMI-A-1|3840x2160@60|auto|2|0']),
        'binary': ('\x00' * 100 + '\n\xff\xfe', ['|preferred|auto|1|nil']),
    }
    for name, (content, expected) in cases.items():
        monitor_file = WORK / f'monitor-{name}.lua'
        monitor_file.unlink(missing_ok=True)
        if content is not None:
            monitor_file.write_bytes(content.encode('latin-1'))
        result = subprocess.run([lua, str(stub_file), str(loader_copy(monitor_file))],
                                capture_output=True, text=True, timeout=20)
        check(result.returncode == 0, f'lua loader ({name}) failed: {result.stderr}')
        got = [line for line in result.stdout.splitlines() if line]
        check(got == expected, f'lua loader ({name}): {got} != {expected}')
    check(not canary.exists(), 'monitor.lua content was executed')
    # The Python writer and the Lua reader agree on every candidate line.
    for line in hostile + [good_extra, generated.splitlines()[1]]:
        py = bool(display.LINE.fullmatch(line.strip()))
        if py:
            parsed = display.parse(line)
            check(len(parsed) == 1, 'python parse')
        monitor_file = WORK / 'monitor-one.lua'
        monitor_file.write_bytes(line.encode('latin-1'))
        result = subprocess.run([lua, str(stub_file), str(loader_copy(monitor_file))],
                                capture_output=True, text=True, timeout=20)
        lua_ok = len([x for x in result.stdout.splitlines() if x]) == 2
        if py and not lua_ok:
            fail(f'Lua loader rejects a line Python writes: {line!r}')
        if lua_ok and not py:
            # Lua is allowed to be no looser than Python; it must not accept more.
            fail(f'Lua loader accepts a line Python would never write: {line!r}')


# --- Hyprland --verify-config (0.56 host, 0.57 from the image) ---------------------

def hyprland_057():
    base = WORK / 'h57'
    base.mkdir(parents=True, exist_ok=True)
    pkg_rel = 'var/cache/omarchy/mirror/offline/hyprland-0.57.0-1-x86_64.pkg.tar.zst'
    unsquashfs = ROOT / 'tests/tools/usr/bin/unsquashfs'
    sfs = ROOT / 'tests/iso-root/arch/x86_64/airootfs.sfs'
    if not shutil.which('bsdtar'):
        return None, 'bsdtar missing'
    if not sfs.exists():
        iso = ROOT / 'output/spawn-point.iso'
        if not iso.exists():
            return None, 'no tests/iso-root and no output/spawn-point.iso'
        (base / 'iso').mkdir(parents=True, exist_ok=True)
        if subprocess.run(['bsdtar', '-xf', str(iso), '-C', str(base / 'iso'), 'arch/x86_64/airootfs.sfs'],
                          capture_output=True, timeout=600).returncode != 0:
            return None, 'could not extract airootfs.sfs from the ISO'
        sfs = base / 'iso/arch/x86_64/airootfs.sfs'
    if not unsquashfs.exists():
        return None, 'tests/tools unsquashfs missing'
    if subprocess.run([str(unsquashfs), '-f', '-d', str(base / 'sfs'), str(sfs), pkg_rel],
                      capture_output=True, timeout=600).returncode != 0 or not (base / 'sfs' / pkg_rel).exists():
        return None, 'hyprland 0.57 package not found in the image'
    (base / 'pkg').mkdir(parents=True, exist_ok=True)
    if subprocess.run(['bsdtar', '-xf', str(base / 'sfs' / pkg_rel), '-C', str(base / 'pkg'), 'usr/bin'],
                      capture_output=True, timeout=120).returncode != 0:
        return None, 'could not unpack the hyprland 0.57 package'
    binary = base / 'pkg/usr/bin/Hyprland'
    return (binary, None) if binary.exists() else (None, 'Hyprland binary missing from package')


def verify(binary, config):
    env = {k: v for k, v in os.environ.items() if k not in ('WAYLAND_DISPLAY', 'HYPRLAND_INSTANCE_SIGNATURE', 'DISPLAY')}
    env['XDG_RUNTIME_DIR'] = str(WORK)
    result = subprocess.run([str(binary), '--verify-config', '-c', str(config)], capture_output=True,
                            text=True, timeout=60, env=env, cwd=str(WORK))
    text = result.stdout + result.stderr
    return text.split('Config parsing result:', 1)[-1].strip()


def test_verify_config(generated):
    monitor_file = WORK / 'monitor-verify.lua'
    monitor_file.write_text(generated)
    copy = loader_copy(monitor_file)
    # Probe: proves the loader runs inside Hyprland and its table reaches hl.monitor.
    probe = WORK / 'hyprland-probe.lua'
    text = copy.read_text()
    anchor = 'for _, entry in ipairs(entries) do hl.monitor(entry) end'
    check(text.count(anchor) == 1, 'loader anchor')
    probe.write_text(text.replace(anchor, 'for _, entry in ipairs(entries) do hl.monitor(entry); '
                                          'hl.monitor({ output = entry.output, probe_field = 1 }) end'))
    binaries = []
    if shutil.which('Hyprland'):
        binaries.append(('host', pathlib.Path(shutil.which('Hyprland'))))
    else:
        notes.append('SKIP: no host Hyprland for --verify-config')
    h57, why = hyprland_057()
    if h57:
        binaries.append(('0.57', h57))
    else:
        notes.append(f'SKIP: Hyprland 0.57 verify-config ({why})')
    for label, binary in binaries:
        version = subprocess.run([str(binary), '--version'], capture_output=True, text=True, timeout=20).stdout.split('\n')[0]
        for config in (HYPR_LUA, copy):
            result = verify(binary, config)
            check(result == 'config ok', f'{label} verify-config {config.name}: {result}')
        result = verify(binary, probe)
        check("unknown field 'probe_field'" in result, f'{label} loader probe did not reach hl.monitor: {result}')
        notes.append(f'verify-config ok: {version.split(" built")[0]}')


# --- Idle QML (offscreen, power command swapped) ------------------------------------

def test_idle_qml():
    if not shutil.which('qs'):
        notes.append('SKIP: no qs; spawn-power-idle.qml not loaded')
        return
    fixture = WORK / 'idle'
    fixture.mkdir()
    record = fixture / 'actions.txt'
    recorder = fixture / 'recorder.py'
    recorder.write_text('import sys, pathlib\n'
                        'if sys.argv[1:] == ["get"]: print(\'{"blank_min": 3, "sleep_min": 7}\')\n'
                        f'else: open({str(record)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")\n')
    qml = (LIB / 'spawn-power-idle.qml').read_text()
    real = 'readonly property var powerCommand: ["/usr/local/lib/spawn-kiosk/spawn-power"]'
    if qml.count(real) != 1:
        raise SystemExit('system_test: idle powerCommand anchor not found; refusing to run (it could suspend the host)')
    qml = qml.replace(real, f'readonly property var powerCommand: ["{sys.executable}", "-I", "{recorder}"]')
    if 'spawn-power"' in qml or 'systemctl' in qml or 'hyprctl' in qml:
        raise SystemExit('system_test: a real power path remains in the idle fixture; refusing to run')
    qml = qml.replace('        function poke(): void { root.activity(); }',
                      '        function poke(): void { root.activity(); }\n'
                      '        function fire(kind: string): void { root.act(kind); }')
    (fixture / 'shell.qml').write_text(qml)
    runtime = fixture / 'run'
    (runtime / 'spawn-point').mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k not in ('WAYLAND_DISPLAY', 'HYPRLAND_INSTANCE_SIGNATURE', 'DISPLAY')}
    env.update(QT_QPA_PLATFORM='offscreen', QT_QPA_PLATFORMTHEME='', QT_QUICK_BACKEND='software',
               XDG_RUNTIME_DIR=str(runtime))
    log = open(fixture / 'qs.log', 'w')
    process = subprocess.Popen(['qs', '-p', str(fixture / 'shell.qml')], env=env, stdout=log, stderr=subprocess.STDOUT)

    def call(*args):
        return subprocess.run(['qs', '-p', str(fixture / 'shell.qml'), 'ipc', 'call', 'spawn-idle', *args],
                              env=env, capture_output=True, text=True, timeout=10).stdout.strip()
    try:
        state = None
        for _ in range(50):
            time.sleep(0.2)
            try:
                state = json.loads(call('state') or 'null')
            except ValueError:
                state = None
            if state and state.get('loaded'):
                break
        check(state and state['loaded'] and state['blank_min'] == 3 and state['sleep_min'] == 7,
              f'idle qml did not load settings: {state}; log: {(fixture / "qs.log").read_text()[-600:]}')
        call('poke')  # not blanked: no wake
        call('fire', 'blank')
        call('poke')  # blanked: wake
        call('fire', 'suspend')
        for _ in range(25):
            time.sleep(0.2)
            if record.exists() and len(record.read_text().splitlines()) >= 3:
                break
        got = record.read_text().splitlines() if record.exists() else []
        check(got == ['action blank', 'action wake', 'action suspend'], f'idle actions: {got}')
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()


# --- Diagnostics --------------------------------------------------------------------

SECRETS = ['hunter2-wifi', 'S3cretPass!', 'tok_ABCDEF123456', 'ya29.a0AfH6SMBfixture', 'refresh-XYZ-987',
           'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmaXh0dXJlIn0.c2lnbmF0dXJlZml4dHVyZQ',
           'sessioncookie=deadbeefcookie', 'deadbeefcookie', 'apikey-0123456789', 'bearer-value-777',
           '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef', 'player@example.com',
           'aa:bb:cc:dd:ee:ff', 'AA-BB-CC-11-22-33', 'PRIVATEKEYBODY', 'oauthcode123', 'cli-pass-555',
           'browser-profile-secret', 'nm-psk-in-file', 'linked-secret', 'json-secret-value', '1//0gFixtureRefreshTokenValue']
JOURNAL = '''2026-10-28T10:00:00+0000 host NetworkManager[1]: <warn> wpa psk=hunter2-wifi for "Home"
2026-10-28T10:00:01+0000 host spawn[2]: login password: S3cretPass! failed
2026-10-28T10:00:02+0000 host spawn[2]: GET https://api.spawn.co/v1?access_token=tok_ABCDEF123456&x=1
2026-10-28T10:00:03+0000 host spawn[2]: Authorization: Bearer ya29.a0AfH6SMBfixture
2026-10-28T10:00:04+0000 host spawn[2]: {"refreshToken": "refresh-XYZ-987", "user": "ok"}
2026-10-28T10:00:05+0000 host spawn[2]: jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmaXh0dXJlIn0.c2lnbmF0dXJlZml4dHVyZQ
2026-10-28T10:00:06+0000 host spawn[2]: Cookie: sessioncookie=deadbeefcookie; other=1
2026-10-28T10:00:07+0000 host app[3]: api_key=apikey-0123456789
2026-10-28T10:00:08+0000 host app[3]: header bearer bearer-value-777
2026-10-28T10:00:09+0000 host wpa[4]: raw 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
2026-10-28T10:00:10+0000 host spawn[2]: signed in as player@example.com
2026-10-28T10:00:11+0000 host kernel: wlan0: associated with aa:bb:cc:dd:ee:ff and AA-BB-CC-11-22-33
2026-10-28T10:00:12+0000 host app[3]: -----BEGIN PRIVATE KEY-----
PRIVATEKEYBODY
-----END PRIVATE KEY-----
2026-10-28T10:00:13+0000 host spawn[2]: redirect https://spawn.co/cb?code=oauthcode123&state=1
2026-10-28T10:00:14+0000 host spawn[2]: refresh 1//0gFixtureRefreshTokenValue
2026-10-28T10:00:15+0000 host hyprland[5]: harmless warning kept
'''
SETUP_LOG = '''spawn-kiosk: running 40-system.sh
nmcli connection add type wifi ssid Home wifi-sec.key-mgmt wpa-psk wifi-sec.psk "hunter2-wifi"
helper --password cli-pass-555
setup finished ok
'''


def diagnostics_fixture(base, symlinked_config=False):
    files = {
        'var/log/spawn-kiosk-setup.log': SETUP_LOG,
        'opt/spawn/spawn-desktop.desktop': '[Desktop Entry]\nX-AppImage-Version=0.7.49\n',
        'proc/acpi/wakeup': 'XHC\t  S3\t*enabled   pci:0000:00:14.0\n',
        'proc/self/mountinfo': '22 1 0:21 / / rw,relatime - btrfs /dev/nvme0n1p2 rw\n',
        'sys/power/mem_sleep': 's2idle [deep]\n',
        'sys/bus/usb/devices/1-1/power/wakeup': 'disabled\n',
        'sys/bus/usb/devices/1-1/product': 'Fixture Pad\n',
        'etc/NetworkManager/system-connections/Home.nmconnection': '[wifi-security]\npsk=nm-psk-in-file\n',
        'etc/NetworkManager/system-connections/linked.json': '{"psk": "linked-secret"}\n',
        'home/spawn/.config/spawn-browser/Default/Cookies': 'browser-profile-secret',
        'home/spawn/.config/Spawn/Local Storage/leveldb/000003.log': 'browser-profile-secret',
    }
    if not symlinked_config:
        files.update({
            'home/spawn/.config/spawn-point/controller.json': '{"mouse": 1, "speed": 1.5}\n',
            'home/spawn/.config/spawn-point/power.json': '{"blank_min": 10, "sleep_min": 60}\n',
            'home/spawn/.config/spawn-point/account.json': '{"token": "json-secret-value", "name": "kept"}\n',
            'home/spawn/.config/spawn-point/notes.txt': 'browser-profile-secret',
        })
    for rel, text in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    config = base / 'home/spawn/.config/spawn-point'
    if symlinked_config:
        config.parent.mkdir(parents=True, exist_ok=True)
        config.symlink_to(base / 'etc/NetworkManager/system-connections')
    else:
        (config / 'evil.json').symlink_to(base / 'etc/NetworkManager/system-connections/linked.json')


def diagnostics_run(base, lsblk, mountinfo=None):
    diag = load('diagnostics')
    calls = []

    def fake(argv, timeout=60):
        calls.append(list(argv))
        tool = argv[0]
        if tool == 'journalctl':
            return 0, JOURNAL
        if tool == 'lsblk' and '-J' in argv:
            return 0, json.dumps(lsblk)
        if tool == 'Hyprland':
            return 0, 'Hyprland 0.57.0 built from branch v0.57.0 at commit fixture\n'
        if tool == 'lspci':
            return 0, '01:00.0 VGA compatible controller [0300]: Fixture GPU 3000 [10de:2486]\n'
        if tool == 'nmcli':
            return 0, 'Home:802-11-wireless:wlan0:yes\nwlan0:wifi:connected:Home\n'
        if tool == 'ip':
            return 0, 'wlan0 UP 192.168.1.5/24 link aa:bb:cc:dd:ee:ff\n'
        if tool in ('mount', 'umount', 'sync', 'lsusb', 'uname', 'pacman', 'systemctl', 'loginctl',
                    'nvidia-smi', 'lsblk'):
            return 0, f'{tool} fixture output\n'
        raise AssertionError(f'unexpected diagnostics command {argv}')
    stub(diag, 'run', fake)
    diag.ROOT = base
    diag.OUT_DIR = base / 'var/lib/spawn-point/diagnostics'
    diag.STATUS = base / 'run/spawn-point/diagnostics.json'
    diag.USB_MOUNT = base / 'run/spawn-point/usb'
    if mountinfo:
        (base / 'proc/self/mountinfo').write_text(mountinfo)
    check(diag.main() == 0, 'diagnostics main')
    status = json.loads(diag.STATUS.read_text())
    return diag, calls, status


def bundle_text(path):
    members = {}
    with tarfile.open(path, 'r:zst') as bundle:
        for member in bundle.getmembers():
            check(member.isfile() and '..' not in member.name, f'bundle member {member.name}')
            members[member.name.split('/', 1)[1]] = bundle.extractfile(member).read().decode()
    return members


def test_diagnostics():
    base = WORK / 'diag'
    diagnostics_fixture(base)
    no_usb = {'blockdevices': [{'name': '/dev/nvme0n1', 'type': 'disk', 'tran': 'nvme', 'rm': False,
                                'hotplug': False, 'fstype': None, 'mountpoints': [None],
                                'children': [{'name': '/dev/nvme0n1p1', 'type': 'part', 'fstype': 'vfat',
                                              'rm': False, 'hotplug': False, 'mountpoints': ['/boot']}]}]}
    diag, calls, status = diagnostics_run(base, no_usb)
    check(status['state'] == 'done' and status['usb'] is None and status['path'].endswith('.tar.zst'), f'status {status}')
    check(not any(c[0] in ('mount', 'umount') for c in calls), 'no USB: nothing mounted')
    check(not any('-s' in c or '--show-secrets' in c for c in calls if c[0] == 'nmcli'), 'nmcli never shows secrets')
    members = bundle_text(status['path'])
    blob = '\n'.join(members.values()) + status.get('summary', '')
    leaked = [s for s in SECRETS if s.lower() in blob.lower()]
    check(not leaked, f'secrets survived redaction: {leaked}')
    check('harmless warning kept' in members['journal-current-boot.txt'], 'journal content kept')
    check('setup finished ok' in members['spawn-kiosk-setup.log'], 'setup log kept')
    check('spawn 0.7.49' in members['versions.txt'] and 'Hyprland 0.57.0' in members['versions.txt'], 'versions')
    check('"speed": 1.5' in members['kiosk-settings/controller.json'], 'broker settings included')
    check('"name": "kept"' in members['kiosk-settings/account.json'], 'non-secret JSON fields kept')
    check(not any('evil' in n or 'notes' in n or 'Cookies' in n for n in members), f'unexpected members: {list(members)}')
    check('Fixture GPU 3000' in members['gpu.txt'] and 'Fixture Pad' in members['wake.txt'], 'gpu/wake info')
    check(status['summary'].startswith('Spawn Point diag: spawn 0.7.49, hyprland 0.57.0'), f"summary {status['summary']}")
    mode = os.stat(status['path']).st_mode & 0o777
    check(mode == 0o640, f'bundle mode {oct(mode)}')
    check(diag.clean('x eyJabcdefghijklmnop.') .startswith('[withheld'), 'canary withholds a file')

    # A symlinked ~/.config/spawn-point must not let root read elsewhere.
    base2 = WORK / 'diag-symlink'
    diagnostics_fixture(base2, symlinked_config=True)
    _, _, status2 = diagnostics_run(base2, no_usb)
    members2 = bundle_text(status2['path'])
    check(not any(n.startswith('kiosk-settings/') for n in members2), 'symlinked config dir was followed')

    # Already-mounted removable USB stick under /run/media.
    base3 = WORK / 'diag-mounted'
    diagnostics_fixture(base3)
    dev = base3 / 'sys/devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/host6/target6:0:0/6:0:0:0/block/sdb'
    (dev / 'sdb1').mkdir(parents=True)
    (dev / 'removable').write_text('1\n')
    (dev / 'sdb1/partition').write_text('1\n')
    (base3 / 'sys/class/block').mkdir(parents=True)
    (base3 / 'sys/class/block/sdb1').symlink_to(dev / 'sdb1')
    (base3 / 'run/media/spawn/STICK').mkdir(parents=True)
    mountinfo = ('22 1 0:21 / / rw,relatime - btrfs /dev/nvme0n1p2 rw\n'
                 '90 22 8:17 / /run/media/spawn/STICK rw,nosuid,nodev,relatime - vfat /dev/sdb1 rw\n')
    _, calls3, status3 = diagnostics_run(base3, no_usb, mountinfo)
    copy = base3 / 'run/media/spawn/STICK/spawn-point-diagnostics' / pathlib.Path(status3['path']).name
    check(status3['usb'] and copy.exists() and copy.read_bytes() == pathlib.Path(status3['path']).read_bytes(),
          f'mounted USB copy: {status3}')
    check(not any(c[0] == 'mount' for c in calls3), 'mounted USB: nothing mounted')

    # Unmounted stick: mounted nosuid,nodev,noexec in the unit, copied, unmounted.
    base4 = WORK / 'diag-unmounted'
    diagnostics_fixture(base4)
    dev = base4 / 'sys/devices/pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host7/target7:0:0/7:0:0:0/block/sdc'
    (dev / 'sdc1').mkdir(parents=True)
    (dev / 'removable').write_text('1\n')
    (dev / 'sdc1/partition').write_text('1\n')
    (base4 / 'sys/class/block').mkdir(parents=True)
    (base4 / 'sys/class/block/sdc1').symlink_to(dev / 'sdc1')
    stick = {'blockdevices': no_usb['blockdevices'] + [
        {'name': '/dev/sdc', 'type': 'disk', 'tran': 'usb', 'rm': True, 'hotplug': True, 'fstype': None,
         'mountpoints': [None], 'children': [{'name': '/dev/sdc1', 'type': 'part', 'fstype': 'vfat', 'rm': True,
                                              'hotplug': True, 'mountpoints': [None]}]}]}
    _, calls4, status4 = diagnostics_run(base4, stick)
    mounts = [c for c in calls4 if c[0] == 'mount']
    check(mounts == [['mount', '-o', 'nosuid,nodev,noexec,noatime', '--', '/dev/sdc1', str(base4 / 'run/spawn-point/usb')]],
          f'unmounted USB mount call: {mounts}')
    check(['umount', str(base4 / 'run/spawn-point/usb')] in calls4, 'stick unmounted again')
    check(status4['usb'] and (base4 / 'run/spawn-point/usb/spawn-point-diagnostics').is_dir(), f'usb copy {status4}')

    # A USB disk with a partition in use (e.g. a system installed on USB) is never touched.
    busy = json.loads(json.dumps(stick))
    busy['blockdevices'][1]['children'].append({'name': '/dev/sdc2', 'type': 'part', 'fstype': 'btrfs',
                                                'rm': True, 'hotplug': True, 'mountpoints': ['/']})
    base5 = WORK / 'diag-busy'
    diagnostics_fixture(base5)
    _, calls5, status5 = diagnostics_run(base5, busy)
    check(status5['usb'] is None and not any(c[0] == 'mount' for c in calls5), 'busy USB disk not mounted')


# --- Polkit rules (node, emulating polkitd's ordering) ------------------------------

POLKIT_HARNESS = r'''
const fs = require("fs");
const [files, actionId, unit, verb, user, active] = JSON.parse(process.argv[2]);
const rules = [];
const polkit = {
  Result: { YES: "yes", NO: "no", AUTH_ADMIN: "auth_admin" },
  addRule: f => rules.push(f),
  spawn: argv => {
    const a = argv.join(" ");
    if (a.includes("show-user spawn")) return "c1\n";
    if (a.includes("--property=Active")) return active + "\n";
    if (a.includes("--property=Remote")) return "no\n";
    if (a.includes("--property=Name")) return "spawn\n";
    throw new Error("unexpected spawn " + a);
  },
};
// polkitd: files sorted by name across rules.d directories; first defined result wins.
for (const f of files) new Function("polkit", fs.readFileSync(f, "utf8"))(polkit);
const action = { id: actionId, lookup: k => ({ unit: unit, verb: verb })[k] };
let result = "unhandled";
for (const r of rules) { const v = r(action, { user: user }); if (v !== undefined) { result = v; break; } }
console.log(result);
'''
# The change 00-spawn-kiosk.rules needs (integrator), plus a terminal deny file.
DELEGATE_OLD = '    if (power.indexOf(action.id) < 0 && network.indexOf(action.id) < 0) return polkit.Result.NO;'
DELEGATE_NEW = ('    // Decided by the 10-/11-spawn-*.rules files; 99-spawn-kiosk-deny.rules denies the rest.\n'
                '    var delegated = ["org.freedesktop.login1.suspend", "org.freedesktop.login1.suspend-multiple-sessions",\n'
                '                     "org.freedesktop.systemd1.manage-units"];\n'
                '    if (delegated.indexOf(action.id) >= 0) return;\n' + DELEGATE_OLD)
DENY_99 = 'polkit.addRule(function(action, subject) {\n    if (subject.user === "spawn") return polkit.Result.NO;\n});\n'


def test_polkit():
    node = shutil.which('node')
    if not node:
        notes.append('SKIP: no node; polkit rules not evaluated')
        return
    harness = WORK / 'polkit.js'
    harness.write_text(POLKIT_HARNESS)
    mine = RULES / '11-spawn-diagnostics.rules'
    shipped00 = RULES / '00-spawn-kiosk.rules'
    text00 = shipped00.read_text()
    check(text00.count(DELEGATE_OLD) == 1, '00-spawn-kiosk.rules anchor changed; update the proposed patch')
    patched00 = WORK / '00-spawn-kiosk.rules'
    patched00.write_text(text00.replace(DELEGATE_OLD, DELEGATE_NEW))
    deny99 = WORK / '99-spawn-kiosk-deny.rules'
    deny99.write_text(DENY_99)

    def ask(files, action, unit='', verb='', user='spawn', active='yes'):
        args = json.dumps([[str(f) for f in files], action, unit, verb, user, active])
        return subprocess.run([node, str(harness), args], capture_output=True, text=True, timeout=20,
                              check=True).stdout.strip()
    S, MU = 'org.freedesktop.login1.suspend', 'org.freedesktop.systemd1.manage-units'
    D = 'spawn-diagnostics.service'
    alone = [mine]
    check(ask(alone, S) == 'yes', '11 grants suspend')
    check(ask(alone, S + '-multiple-sessions') == 'yes', '11 grants suspend-multiple-sessions')
    check(ask(alone, S, active='no') == 'no', '11 denies suspend outside the active session')
    check(ask(alone, S, user='admin') == 'unhandled', '11 ignores other users')
    check(ask(alone, MU, D, 'start') == 'yes', '11 grants starting diagnostics')
    check(ask(alone, MU, D, 'stop') == 'no', '11 denies other verbs on diagnostics')
    check(ask(alone, MU, 'spawn-update-apply.service', 'start') == 'unhandled', '11 leaves other units alone')
    check(ask(alone, 'org.freedesktop.login1.suspend-ignore-inhibit') == 'unhandled', '11 does not grant ignore-inhibit')
    check(ask(alone, 'org.freedesktop.login1.hibernate') == 'unhandled', '11 does not grant hibernate')
    as_shipped = ask([shipped00, mine], S)
    if as_shipped == 'no':
        notes.append('NOTE: with 00-spawn-kiosk.rules as shipped, suspend and diagnostics are DENIED '
                     '(00 returns NO before 11 runs); integrator must apply the 00 delegation patch '
                     '(docs/notes/D2-system.md)')
    check(ask([shipped00, mine], 'org.freedesktop.login1.reboot') == 'yes', 'shipped 00 still allows reboot')
    chain = [patched00, mine, deny99]
    check(ask(chain, S) == 'yes' and ask(chain, MU, D, 'start') == 'yes', 'patched chain grants D2 actions')
    check(ask(chain, MU, 'sshd.service', 'start') == 'no', 'patched chain denies other units')
    check(ask(chain, MU, D, 'stop') == 'no', 'patched chain denies other verbs')
    check(ask(chain, 'org.freedesktop.login1.reboot') == 'yes', 'patched chain keeps reboot')
    check(ask(chain, 'org.freedesktop.login1.hibernate') == 'no', 'patched chain still denies the unlisted')
    check(ask(chain, S, active='no') == 'no', 'patched chain checks the session')


def cleanup(path):
    # Extracted squashfs directories are read-only (0555); open them up first.
    for directory, _, _ in os.walk(path):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def main():
    try:
        test_power()
        generated, display = test_display()
        test_lua_loader(generated, display)
        test_verify_config(generated)
        test_idle_qml()
        test_diagnostics()
        test_polkit()
    finally:
        cleanup(WORK)
    for note in notes:
        print(note)
    print('PASS: system (spawn-power, spawn-display + monitor.lua loader, idle QML, diagnostics redaction, polkit)')


if __name__ == '__main__':
    main()
