"""Native controller mode on Spawn's side: spawn-pad/{shim,main.js,preload.js}.

Host-safe throughout:
- the shim works on a temp tree: a hand-built app.asar and a stand-in
  binary carrying Electron's version string and fuse wire;
- main.js runs under node with a fake `electron` module and a temp
  XDG_RUNTIME_DIR;
- preload.js runs in a headless Chromium with a temp profile and no network
  (every host resolves to nothing), driven over a CDP pipe, not a port. It
  gets a local fixture page shaped like spawn.co (header, search sheet,
  shelves, Spawn's warm click-through game frame), a fake ipcRenderer and a
  fake standard gamepad. Without chromium that part is skipped, loudly.
"""
import importlib.machinery
import json
import os
import pathlib
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PAD = ROOT / 'overlay/usr/local/lib/spawn-kiosk/spawn-pad'
SHIM, MAIN, PRELOAD = PAD / 'shim', PAD / 'main.js', PAD / 'preload.js'

# ---- wiring ----------------------------------------------------------------------
for script in (MAIN, PRELOAD):
    subprocess.run(['node', '--check', str(script)], check=True)
preload = PRELOAD.read_text()
assert not any(s in preload for s in ('fetch(', 'XMLHttpRequest', 'WebSocket', 'eval(', 'new Function', 'innerHTML')), \
    'the page script reads the controller and moves focus, nothing else'
assert "require('electron')" in preload and preload.count('require(') == 1
assert 'registerPreloadScript' in MAIN.read_text() and "'spawn-point:pad'" in MAIN.read_text()
update = (ROOT / 'overlay/usr/local/lib/spawn-kiosk/spawn-update').read_text()
assert 'install_pad_shim(tree)\n    fix_ownership(tree)' in update, 'each new Spawn release gets the hook'
assert "lexists(os.path.join(tree, 'resources/app'))" in update, 'a release with its own resources/app is refused'
hook = (ROOT / 'ota/post-install.sh').read_text()
assert '/usr/bin/python3 -I /usr/local/lib/spawn-kiosk/spawn-pad/shim /opt/spawn || true' in hook
subprocess.run(['bash', '-n', str(ROOT / 'ota/post-install.sh')], check=True)
assert "spawn-pad/shim'" in (ROOT / 'scripts/prepare.py').read_text()
gamepad = (ROOT / 'overlay/usr/local/lib/spawn-kiosk/gamepad.py').read_text()
assert "'padmode'" in gamepad and "self.set_mode(arg)" in gamepad

# ---- shim -------------------------------------------------------------------------
def asar(files):
    """A minimal asar: pickled JSON header, then the file bytes."""
    entries, blob = {}, b''
    for name, data in files.items():
        entries[name] = {'size': len(data), 'offset': str(len(blob))}
        blob += data
    header = json.dumps({'files': entries}).encode()
    padded = header + b'\0' * (-len(header) % 4)
    return struct.pack('<4I', 4, 8 + len(padded), 4 + len(padded), len(header)) + padded + blob


def electron_bin(major=45, only_asar='0'):
    """A stand-in spawn-desktop-bin: over 1 MB, Electron's version string and fuse wire."""
    fuses = b'10110' + only_asar.encode() + b'011'  # as shipped: 101100011, index 5 OnlyLoadAppFromAsar
    return (b'\x7fELF' + b'\0' * (1 << 20) + f'Electron/{major}.3.0'.encode() + b'\0' * 64
            + b'dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX' + bytes([1, len(fuses)]) + fuses + b'\0' * 64)


with tempfile.TemporaryDirectory() as tmp:
    tree = pathlib.Path(tmp, 'spawn')
    res = tree / 'resources'
    res.mkdir(parents=True)
    package = {'name': '@spawn/desktop', 'version': '0.7.122', 'main': 'dist/entry.js', 'private': True}
    archive = asar({'package.json': json.dumps(package).encode()})
    (res / 'app.asar').write_bytes(archive)
    (tree / 'spawn-desktop-bin').write_bytes(electron_bin())
    run = lambda *a: subprocess.run([sys.executable, '-I', str(SHIM), *a], capture_output=True, text=True)
    listing = lambda: sorted(p.name for p in res.iterdir())
    first = run(str(tree))
    assert first.returncode == 0 and first.stdout.strip() == 'spawn-pad shim: installed', first
    assert listing() == ['app', 'spawn.asar'], 'Electron 45 reads resources/app only without an app.asar'
    assert (res / 'spawn.asar').read_bytes() == archive, 'Spawn\'s archive is renamed, not changed'
    written = json.loads((res / 'app/package.json').read_text())
    assert written == {**package, 'main': 'boot.js'}, 'name, version and settings folder stay Spawn\'s'
    boot = (res / 'app/boot.js').read_text()
    assert 'require("/usr/local/lib/spawn-kiosk/spawn-pad/main.js")' in boot and 'catch (error)' in boot
    assert "path.join(process.resourcesPath, 'spawn.asar')" in boot and boot.index('main.js') < boot.index('setAppPath'), \
        'hook first, then Spawn'
    assert oct((res / 'app').stat().st_mode & 0o777) == '0o755'
    assert run(str(tree)).stdout.strip() == 'spawn-pad shim: current'
    # Readers of Spawn's version find it either way.
    loader = importlib.machinery.SourceFileLoader('shim', str(SHIM))
    shim = types.ModuleType('shim'); loader.exec_module(shim)
    assert shim.spawn_asar(str(tree)).endswith('resources/spawn.asar')
    # A newer archive: package.json follows it.
    (res / 'spawn.asar').write_bytes(asar({'package.json': json.dumps({**package, 'version': '0.7.130'}).encode()}))
    assert run(str(tree)).stdout.strip() == 'spawn-pad shim: installed'
    assert json.loads((res / 'app/package.json').read_text())['version'] == '0.7.130'
    # --remove: stock again, and again is a no-op.
    assert run('--remove', str(tree)).stdout.strip() == 'spawn-pad shim: removed' and listing() == ['app.asar']
    assert run('--remove', str(tree)).stdout.strip() == 'spawn-pad shim: already stock'
    # Untested Electron, or the fuse on, or no fuse found: stock, even if the hook was in.
    for binary, why in ((electron_bin(major=46), 'Electron 46 is not a tested version'),
                        (electron_bin(only_asar='1'), 'the OnlyLoadAppFromAsar fuse is on'),
                        (b'\x7fELF' + b'\0' * (1 << 20) + b'Electron/45.3.0\0', 'the OnlyLoadAppFromAsar fuse could not be read')):
        (tree / 'spawn-desktop-bin').write_bytes(electron_bin())
        assert run(str(tree)).stdout.strip() == 'spawn-pad shim: installed'
        (tree / 'spawn-desktop-bin').write_bytes(binary)
        got = run(str(tree))
        assert got.stdout.strip() == 'spawn-pad shim: unsupported: ' + why, (why, got)
        assert listing() == ['app.asar'], (why, listing())
    # Not ours: left alone.
    (tree / 'spawn-desktop-bin').write_bytes(electron_bin())
    (res / 'app').mkdir()
    (res / 'app/index.js').write_text('// someone else\'s')
    assert run(str(tree)).returncode == 1 and listing() == ['app', 'app.asar'], 'a resources/app that isn\'t the hook'
    shutil.rmtree(res / 'app')
    (res / 'app').symlink_to(tmp)
    assert run(str(tree)).returncode == 1, 'a symlinked resources/app is refused'
    assert run().returncode == 2

# ---- main.js under node, with a fake electron ----------------------------------------
FAKE_MAIN = r'''
const Module = require('module');
const calls = [];
const sent = [];
let ready;
const fake = {
  app: { whenReady: () => ({ then: (f) => { ready = f; } }) },
  ipcMain: { handle: (channel, f) => calls.push(['handle', channel, f]) },
  session: { defaultSession: { registerPreloadScript: (s) => calls.push(['preload', s]) } },
  webContents: { getAllWebContents: () => [{ isDestroyed: () => false, send: (c, v) => sent.push([c, v]) }] },
};
const resolve = Module._resolveFilename;
Module._resolveFilename = function (request, ...rest) { return request === 'electron' ? 'electron' : resolve.call(this, request, ...rest); };
require.cache.electron = { id: 'electron', filename: 'electron', loaded: true, exports: fake };
require(process.argv[2]);
const fs = require('fs');
const mode = process.env.XDG_RUNTIME_DIR + '/spawn-point/padmode';
(async () => {
  const handle = calls.find((c) => c[0] === 'handle');
  const out = { channel: handle[1], before: handle[2]() };
  ready();
  out.preload = calls.find((c) => c[0] === 'preload')[1];
  fs.mkdirSync(process.env.XDG_RUNTIME_DIR + '/spawn-point', { recursive: true });
  fs.writeFileSync(mode + '.tmp', 'native\n'); fs.renameSync(mode + '.tmp', mode);
  await new Promise((r) => setTimeout(r, 1500));
  out.after = handle[2]();
  out.sent = sent.slice();
  fs.writeFileSync(mode + '.tmp', 'game\n'); fs.renameSync(mode + '.tmp', mode);
  await new Promise((r) => setTimeout(r, 1500));
  out.sent2 = sent.slice();
  console.log(JSON.stringify(out));
  process.exit(0);
})();
'''
with tempfile.TemporaryDirectory() as tmp:
    (pathlib.Path(tmp) / 'fake-main.js').write_text(FAKE_MAIN)
    env = {'PATH': '/usr/bin:/bin', 'XDG_RUNTIME_DIR': tmp, 'HOME': tmp}
    result = subprocess.run(['node', str(pathlib.Path(tmp) / 'fake-main.js'), str(MAIN)], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out['channel'] == 'spawn-point:pad' and out['before'] is False, out
    assert out['preload'] == {'type': 'frame', 'id': 'spawn-point-pad', 'filePath': str(PRELOAD)}, out
    assert out['after'] is True and out['sent'] == [['spawn-point:pad', True]], out
    assert out['sent2'] == [['spawn-point:pad', True], ['spawn-point:pad', False]], out

# ---- preload.js in headless Chromium --------------------------------------------------
FIXTURE = '''<!doctype html><html><head><meta charset="utf-8"><style>
body { margin: 0; background: #111; color: #eee; font: 16px sans-serif; }
header { display: flex; gap: 24px; padding: 16px 32px; height: 40px; align-items: center; }
.shelf { display: flex; gap: 24px; overflow-x: auto; padding: 16px 32px; margin-top: 40px; }
.shelf a { flex: 0 0 260px; height: 320px; background: #333; display: block; }
#sheet { display: none; position: fixed; top: 80px; left: 25%; width: 50%; background: #222; padding: 24px; }
#warm { position: fixed; inset: 0; width: 100%; height: 100%; border: 0; pointer-events: none; opacity: .999; z-index: 9999; }
footer { padding: 400px 32px 32px; }
</style></head><body>
<header><a id="home" href="#home-page">spawn</a><a id="play" href="#play">play</a>
<input id="search" role="combobox" aria-label="Search"><a id="login" href="#login">log in</a></header>
<div id="sheet" role="dialog" aria-label="Search"><button id="r1">first result</button><button id="r2">second</button></div>
<div class="shelf" id="s1"></div><div class="shelf" id="s2"></div>
<footer><a id="about" href="#about">about</a></footer>
<iframe id="warm" srcdoc="warm" tabindex="-1" aria-hidden="true" inert></iframe>
<script>
for (const s of ['s1', 's2']) for (let i = 0; i < 9; i++) {
  const a = document.createElement('a'); a.id = s + 'c' + i; a.href = '#' + s + 'c' + i; document.getElementById(s).append(a);
}
const sheet = document.getElementById('sheet'), search = document.getElementById('search');
search.addEventListener('click', () => { sheet.style.display = 'block'; });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && sheet.style.display === 'block') { sheet.style.display = 'none'; search.focus(); } });
</script></body></html>'''

HARNESS = '''
window.__pad = { buttons: Array(17).fill(false), axes: [0, 0, 0, 0] };
window.__native = false;
Navigator.prototype.getGamepads = () => [{ index: 0, connected: true, mapping: 'standard', axes: __pad.axes,
  buttons: __pad.buttons.map((p) => ({ pressed: p, value: p ? 1 : 0 })) }];
const fakeElectron = { ipcRenderer: {
  invoke: async (channel) => channel === 'spawn-point:pad' && window.__native,
  on: (channel, f) => { if (channel === 'spawn-point:pad') window.__setNative = (v) => f({}, v); },
} };
(function (require, location) {
%s
})(() => fakeElectron, { hostname: 'www.spawn.co' });
'''


def chromium():
    for name in ('chromium', 'google-chrome-stable', 'google-chrome'):
        if path := shutil.which(name):
            return path
    return None


class Pipe:
    """CDP over --remote-debugging-pipe (fd 3 in, fd 4 out): no port at all."""
    def __init__(self, browser, profile):
        to_r, self.to_w = os.pipe()
        self.from_r, from_w = os.pipe()
        def fds():
            os.dup2(to_r, 3); os.dup2(from_w, 4)
        self.proc = subprocess.Popen(
            [browser, '--headless=new', '--remote-debugging-pipe', f'--user-data-dir={profile}', '--no-first-run',
             '--host-resolver-rules=MAP * ~NOTFOUND', '--window-size=1600,1000', 'about:blank'],
            preexec_fn=fds, pass_fds=(3, 4), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={'PATH': '/usr/bin:/bin', 'HOME': profile})
        os.close(to_r); os.close(from_w)
        self.buf, self.next_id, self.session = b'', 0, None

    def send(self, method, **params):
        self.next_id += 1
        message = {'id': self.next_id, 'method': method, 'params': params}
        if self.session and not method.startswith('Target.'):
            message['sessionId'] = self.session
        os.write(self.to_w, json.dumps(message).encode() + b'\0')
        end = time.time() + 20
        while time.time() < end:
            ready, _, _ = select.select([self.from_r], [], [], 0.5)
            if ready:
                data = os.read(self.from_r, 1 << 20)
                assert data, 'browser closed the pipe'
                self.buf += data
                *messages, self.buf = self.buf.split(b'\0')
                for raw in messages:
                    reply = json.loads(raw)
                    if reply.get('id') == self.next_id:
                        assert 'error' not in reply, reply
                        return reply['result']
        raise AssertionError(f'no reply to {method}')

    def js(self, expression):
        result = self.send('Runtime.evaluate', expression=expression, returnByValue=True, awaitPromise=True)
        assert 'exceptionDetails' not in result, result
        return result['result'].get('value')

    def close(self):
        os.close(self.to_w)
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


browser = chromium()
if not browser:
    print('SKIP: native controller page script: no chromium on this host')
else:
    with tempfile.TemporaryDirectory() as tmp:
        page = pathlib.Path(tmp, 'spawn.html')
        page.write_text(FIXTURE)
        cdp = Pipe(browser, str(pathlib.Path(tmp, 'profile')))
        try:
            target = cdp.send('Target.createTarget', url=page.as_uri())['targetId']
            cdp.session = cdp.send('Target.attachToTarget', targetId=target, flatten=True)['sessionId']
            time.sleep(1)
            assert cdp.js('location.protocol') == 'file:', 'the local fixture, never the network'
            cdp.js(HARNESS % preload)
            active = lambda: cdp.js('document.activeElement.id || document.activeElement.tagName')
            def press(index, hold=0.06):
                cdp.js(f'__pad.buttons[{index}] = true'); time.sleep(hold)
                cdp.js(f'__pad.buttons[{index}] = false'); time.sleep(0.25)
            UP, DOWN, LEFT, RIGHT, A, B, Y, SELECT = 12, 13, 14, 15, 0, 1, 3, 8

            press(DOWN)
            assert active() == 'BODY', 'native mode off: the page script does nothing'
            cdp.js('__native = true; __setNative(true)'); time.sleep(0.2)
            assert cdp.js("document.documentElement.classList.contains('spawn-point-pad')")
            press(DOWN)
            assert active() == 'home', ('first press: the first thing in reading order, past the warm game frame', active())
            press(RIGHT); press(RIGHT)
            assert active() == 'search', active()
            press(DOWN)
            assert active() == 's1c0', ('down from the search box: the card under it', active())
            press(RIGHT); press(RIGHT)
            assert active() == 's1c2', active()
            press(LEFT); press(LEFT)
            assert active() == 's1c0', active()
            press(LEFT)
            assert active() == 's1c0', 'left at the start of a shelf goes nowhere'
            press(DOWN)
            assert active() == 's2c0', ('down: the next shelf, same column', active())
            press(RIGHT, hold=0.9)
            moved = int(active()[3:])
            assert moved >= 3, ('holding right repeats', active())
            for _ in range(9):
                press(RIGHT)
            assert active() == 's2c8', ('the far end of the shelf, scrolled into view', active())
            assert cdp.js("document.getElementById('s2').scrollLeft") > 0, 'the shelf scrolled to the focus'
            press(RIGHT)
            assert active() == 's2c8', 'right at the end of a shelf stays in the row'
            press(UP)
            assert active().startswith('s1c'), active()
            press(A)
            assert cdp.js('location.hash') == '#' + active(), 'A follows the link'
            press(B)
            assert cdp.js('location.hash') == '', 'B goes back'
            # Y: search, a dialog; moves stay inside it; B closes it and lets go of the text box.
            press(Y)
            assert active() == 'search' and cdp.js("getComputedStyle(sheet).display") == 'block', 'Y opens search'
            press(DOWN)
            assert active() in ('r1', 'r2'), ('the open dialog holds the focus', active())
            press(B); time.sleep(0.2)
            assert cdp.js("getComputedStyle(sheet).display") == 'none', 'B closes the dialog'
            assert active() == 'BODY', ('no text box left focused (no surprise keyboard)', active())
            # Stands aside: Spawn's own rail, a live game frame with the focus.
            press(DOWN); start = active()
            cdp.js("const r = document.createElement('div'); r.dataset.testid = 'rail-room'; r.style.cssText = 'width:200px;height:200px';"
                   "r.id = 'rail'; document.body.prepend(r)")
            press(DOWN); press(A)
            assert active() == start and cdp.js('location.hash') == '', 'the rail has the controller'
            cdp.js("document.getElementById('rail').remove()")
            cdp.js("const g = document.createElement('iframe'); g.id = 'game'; g.srcdoc = 'game';"
                   "g.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;border:0;z-index:10000';"
                   "document.body.append(g); g.focus()")
            press(DOWN); press(B)
            assert active() == 'game', ('a game has the controller', active())
            cdp.js("document.getElementById('game').remove(); document.body.focus()"); time.sleep(0.2)
            press(DOWN)
            assert active() != 'BODY', ('back to the page once the game is gone', active())
            # A button already down when native mode starts is no press.
            cdp.js('__setNative(false)'); time.sleep(0.1)
            cdp.js('__pad.buttons[0] = true; __setNative(true)'); time.sleep(0.3)
            cdp.js('__pad.buttons[0] = false'); time.sleep(0.2)
            assert cdp.js('location.hash') == '', 'held A from before does not click'
            # A direction held through a pause (Chromium's view of a grabbed
            # pad is frozen) moves nothing until it is let go and pressed again.
            cdp.js('__setNative(false)'); time.sleep(0.1); held = active()
            cdp.js(f'__pad.buttons[{DOWN}] = true; __setNative(true)'); time.sleep(0.8)
            assert active() == held, ('a stale held d-pad does not repeat', active())
            cdp.js(f'__pad.buttons[{DOWN}] = false'); time.sleep(0.1)
            press(DOWN)
            assert active() != held, 'pressed again, it moves'
            # Off again: nothing moves, the focus ring style goes.
            cdp.js('__setNative(false)'); before = active()
            press(DOWN)
            assert active() == before and not cdp.js("document.documentElement.classList.contains('spawn-point-pad')")
            press(SELECT)
        finally:
            cdp.close()
    print('PASS: native controller page script (headless chromium, CDP pipe, local fixture): off until the broker says '
          'native, reading-order start past the warm game frame, shelves (down keeps the column, left/right stay in the '
          'row, hold repeats, scrolls to the focus), A follows, B back, Y search dialog holds focus and B closes it without '
          'a keyboard, stands aside for the rail and a focused game, buttons and directions held through a pause ignored')

print('PASS: native controller hook: shim (app.asar renamed spawn.asar unchanged + resources/app, version follows, '
      'idempotent, --remove, stock for an untested Electron or the asar-only fuse, other resources/app left alone), main.js (preload registered, padmode relayed over IPC), wiring (spawn-update, OTA hook, '
      'prepare.py, broker padmode)')
