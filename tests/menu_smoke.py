"""Render and exercise the real QML with every system-changing seam replaced by a recorder.
Uses Qt's offscreen backend; never sends power, unit, display, timer or volume
requests to the host. Live host state (Wi-Fi, Bluetooth) is only read, never scanned.
"""
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import threading
import time

root = pathlib.Path(__file__).resolve().parents[1]
source = root / 'overlay/usr/local/share/spawn-kiosk'
fixture = root / 'tests/.menu-fixture'
fixture.mkdir(exist_ok=True)
for entry in ['fonts', 'spawn-logo-1.svg']:
    if (source / entry).is_dir():
        shutil.copytree(source / entry, fixture / entry, dirs_exist_ok=True)
    else:
        shutil.copy2(source / entry, fixture / entry)
original = (source / 'shell.qml').read_text()
qml = original
# Preserve content and handlers, only replace the compositor-specific surface.
qml = qml.replace('PanelWindow {', 'FloatingWindow {')
qml = qml.replace('anchors { top: true; bottom: true; left: true; right: true }', 'implicitWidth: 1280; implicitHeight: 800')
qml = '\n'.join(line for line in qml.splitlines() if 'WlrLayershell.' not in line and 'exclusionMode:' not in line
                and 'anchors { bottom: true; left: true; right: true }' not in line
                and 'anchors { top: true; right: true }' not in line
                and 'anchors { top: true; left: true; right: true }' not in line
                and 'anchors { top: true }' not in line and 'margins.top:' not in line and 'margins.right:' not in line)
qml = qml.replace('implicitHeight: 318', 'implicitWidth: 1280; implicitHeight: 318')

# ---- seams: fail closed --------------------------------------------------------
# Every system-changing action in shell.qml goes through one named seam. Each is
# swapped for a recorder here. If an anchor is missing or appears twice, or any
# real command path survives the swap, refuse to launch: an earlier version of
# this test missed the swap and really rebooted the host, twice.
record = fixture / 'power-request.txt'
record.unlink(missing_ok=True)
calls_log = fixture / 'seam-calls.jsonl'
calls_log.unlink(missing_ok=True)
status_dir = fixture / 'status'
shutil.rmtree(status_dir, ignore_errors=True)
status_dir.mkdir()
stub = fixture / 'helper-stub.py'
stub.write_text('''import json, pathlib, sys
log, seam, *args = sys.argv[1:]
with open(log, 'a') as f:
    f.write(json.dumps([seam] + args) + '\\n')
here = pathlib.Path(log).parent
if seam == 'display' and args[:1] == ['list']:
    print((here / 'display-list.json').read_text())
elif seam == 'power' and args[:1] == ['get']:
    print((here / 'power-get.json').read_text())
elif seam == 'account' and (here / 'account-status.json').exists():
    print((here / 'account-status.json').read_text())
''')
(fixture / 'display-list.json').write_text(json.dumps({'monitors': [{
    'name': 'HDMI-A-1', 'description': 'Fixture TV 55',
    'modes': ['3840x2160@60.00Hz', '3840x2160@30.00Hz', '2560x1440@120.00Hz', '1920x1080@120.00Hz', '1920x1080@60.00Hz'],
    'current': '3840x2160@60.00Hz', 'scale': 1.5, 'vrr': False}]}))
(fixture / 'power-get.json').write_text(json.dumps({'blank_minutes': 5, 'sleep_minutes': 30}))


def recorder(seam):
    return json.dumps(['/usr/bin/python3', '-I', str(stub), str(calls_log), seam])


SEAMS = {
    'account': ('readonly property var accountHelper: ["/usr/local/bin/spawn-account"]',
                'readonly property var accountHelper: ' + recorder('account')),
    'microphone': ('readonly property var microphoneHelper: ["/usr/local/lib/spawn-kiosk/spawn-microphone"]',
                   'readonly property var microphoneHelper: ' + recorder('microphone')),
    'voice': ('readonly property var voiceHelper: ["/usr/local/lib/spawn-kiosk/spawn-voice-switch"]',
              'readonly property var voiceHelper: ' + recorder('voice')),
    'speak': ('readonly property var speakHelper: ["/usr/local/lib/spawn-kiosk/spawn-speak-switch"]',
              'readonly property var speakHelper: ' + recorder('speak')),

    'power': ('readonly property var powerCommand: ["/usr/bin/systemctl"]',
              'readonly property var powerCommand: ["/usr/bin/python3", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])", "' + str(record) + '"]'),
    'unit': ('readonly property var unitCommand: root.powerCommand.concat(["start"])',
             'readonly property var unitCommand: ' + recorder('unit')),
    'display': ('readonly property var displayHelper: ["/usr/local/lib/spawn-kiosk/spawn-display"]',
                'readonly property var displayHelper: ' + recorder('display')),
    'timers': ('readonly property var powerHelper: ["/usr/local/lib/spawn-kiosk/spawn-power"]',
               'readonly property var powerHelper: ' + recorder('power')),
    'status': ('readonly property string statusDir: "/run/spawn-point"',
               'readonly property string statusDir: "' + str(status_dir) + '"'),
    'update-prefs': ('readonly property string updatePrefsPath: "/var/lib/spawn-point/update-prefs.json"',
                     'readonly property string updatePrefsPath: "' + str(status_dir / 'update-prefs.json') + '"'),
    'volume': ('''    function setVolume(node, value: real, unmute: bool): void {
        node.audio.volume = value;
        if (unmute) node.audio.muted = false;
    }''', '''    property var volumeLog: []
    function setVolume(node, value: real, unmute: bool): void { root.volumeLog = root.volumeLog.concat([value]); }'''),
    # A fixture sink, so the volume rows render without touching the host's audio.
    'sink': ('readonly property var sink: Pipewire.defaultAudioSink',
             'readonly property var sink: ({ id: -1, description: "fixture speakers", audio: { volume: 0.5, muted: false } })'),
    # Same countdown logic, shorter wait.
    'countdown': ('readonly property int displayConfirmSeconds: 15', 'readonly property int displayConfirmSeconds: 2'),
    # The menu checks start with the native home screen closed; its own section opens it.
    'home': ('readonly property bool homeAtStart: true', 'readonly property bool homeAtStart: false'),
}
for name, (anchor, replacement) in SEAMS.items():
    if original.count(anchor) != 1:
        raise SystemExit(f'menu_smoke: {name} seam anchor not found exactly once; refusing to run (it could act on the host)')
    qml = qml.replace(anchor, replacement)
real_paths = ['systemctl', 'pkexec', 'hyprctl', 'loginctl', 'nmcli', 'bluetoothctl', 'wpctl', 'poweroff"]',
              'spawn-display', 'spawn-power', '/usr/local/lib/spawn-kiosk', '/run/spawn-point', '/var/lib/spawn-point',
              'Pipewire.defaultAudioSink', 'audio.volume =']
left = [p for p in real_paths if p in qml]
if left:
    raise SystemExit(f'menu_smoke: real command paths remain in the fixture {left}; refusing to run')
# Every process the fixture can start is built from a swapped seam, or is the
# read-only address lookup. Detached launches only reach the sign-in pane.
seam_names = ('root.powerCommand', 'root.unitCommand', 'root.displayHelper', 'root.powerHelper', 'root.microphoneHelper', 'root.accountHelper',
              'root.voiceHelper', 'root.speakHelper')
for rhs in re.findall(r'\.command\s*=\s*([^;\n]+)', qml):
    if not rhs.strip().startswith(seam_names):
        raise SystemExit(f'menu_smoke: process built outside a seam ({rhs.strip()}); refusing to run')
for literal in re.findall(r'command:\s*(\[[^\]]*\])', qml):
    if not literal.startswith('["/usr/bin/ip"'):
        raise SystemExit(f'menu_smoke: literal process command {literal}; refusing to run')
for target in re.findall(r'execDetached\(\[\s*"([^"]+)"', qml):
    if target != '/usr/local/bin/spawn-browser':
        raise SystemExit(f'menu_smoke: detached launch of {target}; refusing to run')
# Sockets (controller, ime, speak), the account status file, voice.json and
# speak.json only reach the private runtime dir set below.
if qml.count('Quickshell.env("XDG_RUNTIME_DIR")') != 7 or 'path: "/' in qml.replace('path: "/etc/hostname"', '').replace('path: "/opt/spawn/spawn-desktop.desktop"', '').replace('path: "/usr/local/share/spawn-kiosk/ota/release.json"', '').replace('path: "/usr/local/share/spawn-kiosk/voice/wake-words.json"', ''):
    raise SystemExit('menu_smoke: unexpected socket or file path in the fixture; refusing to run')
qml = qml.replace('    PanelWindow {', '    FloatingWindow {')
# The wake-word list is read-only data: read the repo's copy.
qml = qml.replace('path: "/usr/local/share/spawn-kiosk/voice/wake-words.json"',
                  'path: "' + str(source / 'voice/wake-words.json') + '"')
# Never scan the host's radios: settings pages only read live state here.
for name in ('startScanning', 'stopScanning'):
    head = f'    function {name}(): void {{\n'
    start = qml.index(head) + len(head)
    qml = qml[:start] + '        return;\n' + qml[start:]
shots = root / 'output/console-settings'
shots.mkdir(parents=True, exist_ok=True)
# Test-only IPC: read state and grab surfaces. Never changes anything.
grab = lambda item, name: f'{item}.grabToImage(result => result.saveToFile("{shots}/{name}.png"))'
qml = qml.replace('    function page(): string { return root.page; }',
                  '    function page(): string { return root.page; }\n'
                  '        function osk(): void { root.focusNet = null; root.push("password"); }\n'
                  '        function typed(): string { return root.password; }\n'
                  '        function kb(): void { root.setKeyboard(true); }\n'
                  '        function kbOpen(): bool { return root.keyboardOpen; }\n'
                  '        function kbLayer(): string { return root.kbLayer; }\n'
                  '        function kbShot(name: string): void { keyboardSurface.grabToImage(result => result.saveToFile("' + str(shots) + '/" + name + ".png")); }\n'
                  '        function quickShot(): void { ' + grab('quickSurface', 'quick-panel') + '; }\n'
                  '        function toastShot(name: string): void { toastSurface.grabToImage(result => result.saveToFile("' + str(shots) + '/" + name + ".png")); }\n'
                  '        function homeGeom(): string { return shelves.count + " " + Math.round(shelves.y) + " " + Math.round(shelves.height) + " " + Math.round(shelves.contentHeight) + " " + (shelves.itemAtIndex(0) ? Math.round(shelves.itemAtIndex(0).height) + "/" + Math.round(shelves.itemAtIndex(0).width) : "none"); }\n'
                  '        function homeShot(name: string): void { homeScene.grabToImage(result => result.saveToFile("' + str(shots) + '/" + name + ".png")); }\n'
                  '        function shot(name: string): void { scene.grabToImage(result => result.saveToFile("' + str(shots) + '/" + name + ".png")); }\n'
                  '        function rowDump(): string { return JSON.stringify(root.rows.map(r => [r.kind, r.label, (r.detail || "") + (r.display ? " " + r.display : ""), r.key || ""])); }\n'
                  '        function quickDump(): string { return JSON.stringify(root.quickRows.map(r => [r.kind, r.label, r.detail || "", r.key || ""])); }\n'
                  '        function selectedKey(): string { return (root.rows[root.selected] || {}).key || ""; }\n'
                  '        function quickKey(): string { return (root.quickRows[root.quickSelected] || {}).key || ""; }\n'
                  '        function pendingKey(): string { return root.pending; }\n'
                  '        function toast(): string { return root.toastText; }\n'
                  '        function volumes(): string { return JSON.stringify(root.volumeLog); }')
qml = qml.replace('    IpcHandler {', '''    Timer {
        interval: 500; running: root.opened; repeat: false
        onTriggered: scene.grabToImage(result => result.saveToFile("''' + str(root / 'output/console-menu-preview.png') + '''"))
    }
    IpcHandler {''', 1)
(fixture / 'shell.qml').write_text(qml)

# A fake gamepad broker and a fake input-method daemon on a private runtime
# dir: they prove the overlay's half of both socket protocols without touching
# real input.
runtime = fixture / 'run'
(runtime / 'spawn-point').mkdir(parents=True, exist_ok=True)
(runtime / 'spawn-point' / 'voice.json').unlink(missing_ok=True)
(runtime / 'spawn-point' / 'speak.json').unlink(missing_ok=True)
PROFILES = [{'id': 'wasd-platformer', 'name': 'platformer (wasd)', 'match': ['Pixel Run', 'Jump*']},
            {'id': 'twin-stick', 'name': 'twin stick shooter', 'match': 'Arena*'},
            {'id': 'racing', 'name': 'racing (pinned only)', 'match': None}]
class FakeServer:
    def __init__(self, name, greeting, replies):
        path = runtime / 'spawn-point' / name
        path.unlink(missing_ok=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); self.server.bind(str(path)); self.server.listen(2)
        self.received, self.clients, self.greeting, self.replies = [], [], greeting, replies
        threading.Thread(target=self.serve, daemon=True).start()
    def serve(self):
        while True:
            try: conn, _ = self.server.accept()
            except OSError: return
            self.clients.append(conn)
            if self.greeting: conn.sendall(self.greeting.encode())
            threading.Thread(target=self.read, args=(conn,), daemon=True).start()
    def read(self, conn):
        buf = b''
        while True:
            try: data = conn.recv(4096)
            except OSError: break
            if not data: break
            buf += data
            *lines, buf = buf.split(b'\n')
            for l in lines:
                self.received.append(l.decode())
                reply = self.replies(l.decode()) if callable(self.replies) else self.replies.get(l.decode())
                if reply: conn.sendall(reply.encode())
    def say(self, line):
        for c in self.clients: c.sendall((line + '\n').encode())
    def close(self): self.server.close()
broker = FakeServer('controller.sock', 'state mouse=1 speed=1.50 rumble=1 automode=1\n',
                    {'profiles?': 'profiles ' + json.dumps(PROFILES) + '\nprofile platformer (wasd)\tauto\n'})
# Not ready at first, so the keyboard checks below cover the broker fallback.
ime = FakeServer('ime.sock', '', {'ime hello': 'ime ready 0\n'})
# A fake speech daemon: records what the overlay asks it to say.
speaker = FakeServer('speak.sock', '', {})
def said(kind=None):
    lines = [json.loads(l) for l in speaker.received]
    return [l for l in lines if kind is None or l['kind'] == kind]
received, broker_say = broker.received, broker.say
# A fake Spawn data bridge (spawn-pad/data.js): canned shelves shaped like spawn.co's.
def card(name, maker, slug, app):
    return {'game': {'app_id': app, 'games': {'name': name, 'adventure_name': slug, 'description': name + ' description'},
                     'profiles': {'username': maker}, 'box_copy': {'headline': 'Hunt folded lords', 'blurb': name + ' blurb'},
                     'genre_tags': ['action', 'shooter'], 'custom_thumbnail_url': ''}}
HOME_ROWS = {'rows': [{'label': 'staff picks', 'cards': [card('Paper Falls', '117', 'paper-falls', 'a1'), {'game': {'games': {}}},
                                                         card('The Long Road', 'j', 'the-long-road', 'a2')]},
                      {'label': 'empty', 'cards': []}, {'label': 'new', 'cards': [card('Fern', 'k', 'fern', 'a3')]}]}
def data_reply(line):
    verb, rid, path = line.split(' ', 2)
    if verb == 'open': return f'{rid} ok\n'
    if path.startswith('/api/discovery/home/rows'): body = HOME_ROWS
    elif path.startswith('/api/discovery/tab?filter=top'):
        body = {'ok': True, 'view': {'headerMeta': 'best first', 'cards': [card(f'Top {i}', 'm', f't{i}', f'b{i}') for i in range(10)]}}
    elif path.startswith('/api/games/live'): body = {'ok': True, 'counts': {'a2': 7}}
    else: return f'{rid} 0 null\n'
    return f'{rid} 200 {json.dumps(body)}\n'
data = FakeServer('spawn-data.sock', '', data_reply)
env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', XDG_RUNTIME_DIR=str(runtime))
log = (root / 'logs/menu-smoke.log').open('w')
process = subprocess.Popen(['qs', '-p', str(fixture / 'shell.qml')], env=env, stdout=log, stderr=subprocess.STDOUT)

def call(method, *args):
    return subprocess.check_output(['qs', '-p', str(fixture / 'shell.qml'), 'ipc', 'call', 'console', method, *args], env=env, text=True, stderr=subprocess.DEVNULL).strip()
def seam_calls(kind=None):
    if not calls_log.exists(): return []
    calls = [json.loads(l) for l in calls_log.read_text().splitlines() if l.strip()]
    return [c[1:] for c in calls if kind is None or c[0] == kind]
def write_status(name, text):
    """Like spawn-update's write_json: a temp file renamed over the old one
    (a new inode), never an in-place edit."""
    tmp = status_dir / f'.tmp-{name}'
    tmp.write_text(text)
    os.replace(tmp, status_dir / name)
def wait(cond, what, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond(): return
        time.sleep(.1)
    raise AssertionError('timed out waiting for ' + what + '; page ' + call('page') + ' selected ' + call('selectedKey') + '; rows: ' + labels())
def rows(): return json.loads(call('rowDump'))
def labels(): return ' | '.join(r[1] + ' ' + r[2] for r in rows())
def goto(key, quick=False):
    for _ in range(30):
        if call('quickKey' if quick else 'selectedKey') == key: return
        if quick: broker_say('quick down'); time.sleep(.12)
        else: call('input', 'down')
    raise AssertionError(f'row {key} not reachable; rows: {labels()}')
def is_true(v): return v in ('true', '1')
def shot(name):
    time.sleep(.35); call('shot', name); time.sleep(.3)

try:
    for _ in range(40):
        try:
            if call('isOpen') in ('false', '0'):
                break
        except subprocess.CalledProcessError:
            time.sleep(.1)
    else:
        raise AssertionError('QML IPC did not start; inspect logs/menu-smoke.log')
    # The broker's first state line brings a one-time tip for the mode combo.
    wait(lambda: 'L3 + R3' in call('toast'), 'pointer/game combo tip')
    assert is_true(call('toggle')), 'toggle must report the menu as open'
    assert is_true(call('isOpen'))
    time.sleep(.8)
    assert (root / 'output/console-menu-preview.png').stat().st_size > 1000
    # Settings: every page renders from live state, and back returns level by level.
    goto('settings')
    call('input', 'accept')
    assert call('page') == 'settings'
    pages = ['wifi', 'bluetooth', 'audio', 'controller', 'display', 'power', 'updates', 'system', 'account', 'about']
    for index, name in enumerate(pages):
        call('input', 'accept')
        assert call('page') == name, (name, call('page'))
        time.sleep(.4)
        call('shot', name)
        time.sleep(.3)
        assert is_true(call('input', 'back'))
        assert call('page') == 'settings'
        call('input', 'down')

    # openPage: straight to main > settings > name; back walks the real stack.
    call('close')
    assert call('openPage', 'nonsense') in ('false', '0') and call('isOpen') in ('false', '0')
    # spawn-launch (offline first boot) expects exactly "true", then polls isOpen.
    assert call('openPage', 'display') == 'true' and call('isOpen') == 'true' and call('page') == 'display'

    # Display: pick a mode, apply, then keep / time out / back out of the countdown.
    wait(lambda: call('selectedKey') == 'display-res', 'display list from the stub')
    assert '3840 × 2160' in call('rowDump') and 'Fixture TV 55' in call('rowDump')
    def apply_mode():
        call('input', 'right')                       # 3840x2160 -> 2560x1440, refresh follows to 120
        wait(lambda: '2560 × 1440' in call('rowDump') and '120 Hz' in call('rowDump'), 'draft resolution')
        goto('display-apply'); call('input', 'accept')
        wait(lambda: call('selectedKey') == 'display-keep', 'keep-this-display countdown')
    apply_mode()
    shot('display-confirm')
    assert seam_calls('display')[-1] == ['apply', 'HDMI-A-1', '2560x1440@120', '1.5', '0'], seam_calls('display')
    call('input', 'accept')                          # keep
    time.sleep(2.6)
    assert ['revert'] not in seam_calls('display'), 'keeping must not revert'
    wait(lambda: call('selectedKey') == 'display-res', 'display page after keep')
    apply_mode()                                     # no answer: reverts by itself
    wait(lambda: seam_calls('display').count(['revert']) == 1, 'timed revert', timeout=5)
    wait(lambda: call('selectedKey') == 'display-res', 'display page after revert')
    apply_mode()
    assert is_true(call('input', 'back')) and call('page') == 'display', 'back in the countdown only switches back'
    wait(lambda: seam_calls('display').count(['revert']) == 2, 'revert on back')
    assert len([c for c in seam_calls('display') if c[0] == 'apply']) == 3
    shot('display')

    # Power: timers come from the stub; each change saves through the seam.
    assert is_true(call('openPage', 'power')) and call('page') == 'power'
    wait(lambda: call('selectedKey') == 'power-blank', 'timers from the stub')
    call('input', 'right')
    wait(lambda: ['set', '10', '30'] in seam_calls('power'), 'blank timer saved')
    goto('power-sleep'); call('input', 'left')
    wait(lambda: ['set', '10', '15'] in seam_calls('power'), 'sleep timer saved')
    shot('power')

    # Updates and system: status files drive the rows; units start only through the seam.
    # A background check while nobody has the menu open: the status file is
    # replaced (new inode) and the notice must still appear over the game.
    call('close')
    write_status('update.json', json.dumps({'state': 'checking', 'spawn': {'current': '0.9.1'}, 'system': {}}))
    time.sleep(2)
    write_status('update.json', json.dumps({'state': 'idle', 'spawn': {'current': '0.9.1', 'available': '0.9.2'},
                                                        'point': {'current': '1.0.0', 'available': '1.1.0'}, 'system': {'pending': 12}}))
    wait(lambda: call('toast') == 'updates ready · press guide to install', 'update notice with the menu closed', timeout=10)
    write_status('diagnostics.json', json.dumps({'state': 'done', 'path': '/run/media/spawn/USB/spawn-diagnostics-20261028.tar.zst', 'usb': True}))
    assert is_true(call('openPage', 'updates')) and call('page') == 'updates'
    wait(lambda: '0.9.2' in call('rowDump') and 'install updates' in call('rowDump'), 'update.json read')
    assert 'spawn point  1.0.0  →  1.1.0' in call('rowDump'), call('rowDump')
    assert call('toast') == 'updates ready · press guide to install', call('toast')
    # The Guide menu's first screen offers the install and the pointer/native/game choice.
    call('close'); call('open')
    wait(lambda: 'install updates' in call('rowDump'), 'install row on the main menu')
    main = call('rowDump')
    assert 'spawn · spawn point · system' in main and '"L3 + R3 pointer","pad-mode"' in main, main
    assert main.index('settings') < main.index('pad-mode'), 'settings keeps its place'
    shot('main-updates-ready')
    goto('pad-mode'); call('input', 'accept')
    wait(lambda: 'mode native' in received, 'pointer -> native from the main menu')
    broker_say('state mouse=0 speed=1.50 rumble=1 automode=1 native=1')
    wait(lambda: '"L3 + R3 native","pad-mode"' in call('rowDump'), 'native mode shown')
    call('input', 'right')
    wait(lambda: 'mode game' in received, 'native -> game')
    broker_say('state mouse=1 speed=1.50 rumble=1 automode=1 native=0')
    call('close')
    # The quick panel (a Guide tap in game mode) shows them too and opens Updates.
    broker_say('quick toggle'); wait(lambda: is_true(call('isQuickOpen')), 'quick panel for updates')
    goto('q-updates', quick=True); broker_say('quick accept')
    wait(lambda: call('page') == 'updates' and not is_true(call('isQuickOpen')), 'quick panel opens Updates')
    wait(lambda: 'install updates' in call('rowDump'), 'back on the updates page')
    assert call('selectedKey') == 'update-check'
    call('input', 'accept')
    wait(lambda: seam_calls('unit') == [['spawn-update-check.service']], 'update check unit')
    goto('update-apply'); call('input', 'accept')
    time.sleep(.4)
    assert len(seam_calls('unit')) == 1 and call('pendingKey') == 'update-apply', 'install needs a second accept'
    call('input', 'accept')
    wait(lambda: len(seam_calls('unit')) == 2, 'update apply unit')
    # Automatic download / install / restart: each switch starts its own root unit;
    # the page follows the file that unit writes.
    assert 'installs them by itself on sunday mornings.' in call('rowDump'), call('rowDump')
    goto('auto-restart'); call('input', 'accept')
    wait(lambda: seam_calls('unit')[-1:] == [['spawn-update-set@restart-on.service']], 'auto restart unit')
    write_status('update-prefs.json', json.dumps({'restart': True, 'download': False}))
    wait(lambda: 'restarts by itself when an update needs it' in call('rowDump'), 'update-prefs.json read')
    assert 'updates download when you install them' in call('rowDump') and 'the console restarts if needed' in call('rowDump')
    # Developer setting: the branch switch arms first, then starts its unit.
    goto('update-branch'); call('input', 'accept')
    time.sleep(.4)
    assert len(seam_calls('unit')) == 3 and call('pendingKey') == 'update-branch', 'branch switch needs a second accept'
    call('input', 'accept')
    wait(lambda: seam_calls('unit')[-1:] == [['spawn-update-set@channel-dev.service']], 'dev branch unit')
    write_status('update-prefs.json', json.dumps({'restart': True, 'download': False, 'channel': 'dev'}))
    wait(lambda: 'dev · test builds' in call('rowDump'), 'dev branch shown')
    shot('updates')
    # Finished, needs a restart: the row arms like any power action; back disarms it.
    write_status('update.json', json.dumps({'state': 'done', 'spawn': {'current': '0.9.2'},
                                                        'point': {'current': '1.1.0'}, 'system': {'pending': 0, 'rebootRequired': True}}))
    wait(lambda: 'restart to finish' in call('rowDump') and 'install updates' not in call('rowDump'), 'reboot-required row')
    assert call('toast') == 'updates installed · press guide to restart', call('toast')
    goto('update-restart'); call('input', 'accept')
    assert call('pendingKey') == 'update-restart'
    shot('updates-restart-armed')
    call('input', 'back')
    assert call('page') == 'updates' and call('pendingKey') == '', 'back disarms the restart'
    assert is_true(call('input', 'back')) and call('page') == 'settings'
    call('close'); call('open')
    wait(lambda: 'restart to finish updating' in call('rowDump'), 'restart row on the main menu')
    call('close')
    assert is_true(call('openPage', 'system')) and call('page') == 'system'
    goto('diagnostics'); call('input', 'accept')
    wait(lambda: len(seam_calls('unit')) == 5, 'diagnostics unit')
    assert 'saved to the usb stick' in call('rowDump')
    shot('system')
    write_status('update.json', json.dumps({'state': 'checking', 'spawn': {'current': '0.9.1'}, 'system': {}}))
    assert is_true(call('openPage', 'updates'))
    wait(lambda: 'checking…' in call('rowDump') and 'install updates' not in call('rowDump'), 'update.json reload')
    assert is_true(call('openPage', 'system'))
    # Reset: arm, confirm, choose Wi-Fi, arm, confirm. Cancelling at any step starts nothing.
    goto('reset-console'); call('input', 'accept')
    assert call('page') == 'system' and call('pendingKey') == 'reset-console'
    shot('system-reset-armed')
    call('input', 'accept')
    assert call('page') == 'reset'
    shot('reset')
    goto('reset-full'); call('input', 'accept')
    assert call('page') == 'reset-confirm' and 'wi-fi networks included' in call('rowDump')
    goto('reset-go'); call('input', 'accept')
    assert call('pendingKey') == 'reset-go'
    call('input', 'back')
    assert call('page') == 'reset-confirm' and call('pendingKey') == '', 'back disarms first'
    call('input', 'back')
    assert call('page') == 'reset'
    goto('reset-keep'); call('input', 'accept')
    assert call('page') == 'reset-confirm' and 'wi-fi networks are kept' in call('rowDump')
    shot('reset-confirm')
    goto('reset-go'); call('input', 'accept')
    time.sleep(.4)
    assert len(seam_calls('unit')) == 5, 'arming the reset must not start it'
    shot('reset-confirm-armed')
    call('input', 'accept')
    wait(lambda: len(seam_calls('unit')) == 6, 'factory reset unit')
    units = seam_calls('unit')
    assert units == [['spawn-update-check.service'], ['spawn-update-apply.service'], ['spawn-update-set@restart-on.service'],
                     ['spawn-update-set@channel-dev.service'], ['spawn-diagnostics.service'],
                     ['spawn-factory-reset@keep-wifi.service']], units
    real_unit_command = json.loads(re.search(r'powerCommand: (\[.*\])', original).group(1)) + ['start']
    assert real_unit_command + units[-1] == ['/usr/bin/systemctl', 'start', 'spawn-factory-reset@keep-wifi.service']

    # Voice prompts (Settings > Audio): off by default; the toggle goes through
    # the voice seam only. A daemon "holding" event shows the listening notice;
    # missing packages/model start the root setup unit once, and "ready" turns
    # voice back on.
    assert is_true(call('openPage', 'audio'))
    wait(lambda: 'voice prompts' in labels() and 'the microphone is only used for voice while this is on' in labels(), 'voice rows (off)')
    assert seam_calls('voice') == [['state']], seam_calls('voice')
    goto('voice'); call('input', 'accept')
    wait(lambda: ['on'] in seam_calls('voice'), 'voice on via the seam')
    voice_file = runtime / 'spawn-point' / 'voice.json'
    def voice_event(record):  # like the daemon: atomic replace, stamped with its time
        tmp = voice_file.with_name('.voice-tmp'); tmp.write_text(json.dumps({**record, 'at': time.time()})); os.replace(tmp, voice_file)
    voice_event({'event': 'error', 'code': 'setup', 'message': 'the voice model is missing'})
    wait(lambda: ['spawn-voice-setup.service'] in seam_calls('unit'), 'voice setup unit started')
    write_status('voice-setup.json', json.dumps({'state': 'working', 'message': 'downloading the voice model (40 MB)'}))
    wait(lambda: 'downloading the voice model' in labels(), 'voice setup progress row')
    write_status('voice-setup.json', json.dumps({'state': 'ready', 'message': 'voice prompts are ready'}))
    wait(lambda: seam_calls('voice').count(['on']) == 2, 'voice restarted after setup')
    voice_event({'event': 'listening'})
    wait(lambda: 'listening for "hey savi"' in labels(), 'voice listening row')
    # Wake word: a cycle row (left/right or A), through the seam; hints follow it.
    goto('voice-wake')
    assert 'wake word  "hey savi"' in labels(), labels()
    call('input', 'right')
    wait(lambda: ['wake', 'hey-spawn'] in seam_calls('voice'), 'wake word via the seam')
    wait(lambda: 'wake word  "hey spawn"' in labels() and 'say "hey spawn", then talk' in labels()
         and 'listening for "hey spawn"' in labels(), 'wake word rows follow the choice')
    call('input', 'left')
    wait(lambda: seam_calls('voice')[-1] == ['wake', 'hey-savi'], 'wake word back to hey savi')
    shot('audio-voice')
    voice_event({'event': 'holding'})
    wait(lambda: call('toast') == 'listening · talk to spawn', 'voice listening notice')
    assert seam_calls('unit').count(['spawn-voice-setup.service']) == 1, 'setup starts once per switch-on'
    goto('voice'); call('input', 'accept')
    wait(lambda: ['off'] in seam_calls('voice'), 'voice off via the seam')
    wait(lambda: 'the microphone is only used for voice while this is on' in labels(), 'voice rows (off again)')

    # Speech (Settings > Audio): both kinds off by default, nothing sent to the
    # speech daemon. Toggles and the voice go through the speak seam only. Menu
    # reading says the focused row once focus settles, again only when what it
    # says changes; notices go out with the chosen voice; the voice-prompt
    # "listening" toast stays quiet (Spawn would hear it). A setup error starts
    # the root setup unit once.
    assert seam_calls('speak') == [['state']] and said() == [], (seam_calls('speak'), said())
    goto('speak-menu'); call('input', 'accept')
    wait(lambda: ['menu', 'on'] in seam_calls('speak'), 'menu reading on via the seam')
    wait(lambda: said('menu') and said('menu')[-1]['text'] == 'read menus aloud, on, says each item as you move', 'focused row read out')
    assert said('menu')[-1]['voice'] == 'M2'
    call('input', 'down')
    wait(lambda: said('menu')[-1]['text'] == 'speaking voice, male', 'next row read out')
    call('input', 'right')
    wait(lambda: ['voice', 'F2'] in seam_calls('speak'), 'voice via the seam')
    wait(lambda: said('menu')[-1] == {'text': 'speaking voice, female', 'kind': 'menu', 'voice': 'F2'}, 'new value read out in the new voice')
    shot('audio-speech')
    count = len(said('menu')); time.sleep(.6)
    assert len(said('menu')) == count, ('an unchanged row is not repeated', said('menu')[count:])
    call('input', 'up'); call('input', 'up')
    goto('speak-notices'); call('input', 'accept')
    wait(lambda: ['notices', 'on'] in seam_calls('speak'), 'spoken notices on via the seam')
    broker_say('toast controller connected · tap guide for quick settings')
    wait(lambda: said('notice') and said('notice')[-1] == {'text': 'controller connected. tap guide for quick settings', 'kind': 'notice', 'voice': 'F2'}, 'notice spoken')
    voice_event({'event': 'holding'})
    wait(lambda: call('toast') == 'listening · talk to spawn', 'voice listening notice again')
    time.sleep(.4)
    assert not [l for l in said('notice') if 'listening' in l['text']], said('notice')
    speak_file = runtime / 'spawn-point' / 'speak.json'
    tmp = speak_file.with_name('.speak-tmp'); tmp.write_text(json.dumps({'event': 'error', 'code': 'setup', 'at': time.time()})); os.replace(tmp, speak_file)
    wait(lambda: ['spawn-speak-setup.service'] in seam_calls('unit'), 'speech setup unit started')
    write_status('speech-setup.json', json.dumps({'state': 'working', 'message': 'downloading the speech model (8 MB)'}))
    wait(lambda: 'downloading the speech model' in labels(), 'speech setup progress row')
    write_status('speech-setup.json', json.dumps({'state': 'ready', 'message': 'speech is ready'}))
    wait(lambda: seam_calls('speak').count(['notices', 'on']) == 2, 'speech restarted after setup')
    assert seam_calls('unit').count(['spawn-speak-setup.service']) == 1, 'speech setup starts once'
    goto('speak-notices'); call('input', 'accept')
    goto('speak-menu'); call('input', 'accept')
    wait(lambda: ['notices', 'off'] in seam_calls('speak') and ['menu', 'off'] in seam_calls('speak'), 'speech off via the seam')
    count = len(said()); broker_say('toast quiet now'); time.sleep(.5)
    assert len(said()) == count, ('nothing is spoken with speech off', said()[count:])

    # Controller: battery, automatic switching, rumble, game profiles (all over the fake broker).
    broker_say('battery Fixture Pad\t80\t0'); broker_say('battery Spare Pad\t-1\t1'); broker_say('gamemode auto\t0')
    broker_say('padinfo Fixture Pad\tplaystation'); broker_say('padinfo Spare Pad\tswitch')
    assert is_true(call('openPage', 'controller'))
    wait(lambda: '✕ press' in call('rowDump') and 'single joy-con' in call('rowDump'), 'native help for the connected controllers')
    assert 'steam controller' not in call('rowDump') and 'elite paddles' not in call('rowDump'), 'only for what is connected'
    wait(lambda: 'Fixture Pad  80%' in call('rowDump') and 'Spare Pad  level unknown · charging' in call('rowDump'), 'battery rows')
    goto('automode'); call('input', 'accept')
    goto('rumble'); call('input', 'accept')
    wait(lambda: 'automode 0' in received and 'rumble 0' in received, 'automode / rumble lines')
    shot('controller-full')
    goto('controller-games'); call('input', 'accept')
    assert call('page') == 'controller-games'
    wait(lambda: 'platformer (wasd)' in call('rowDump') and 'loading' not in call('rowDump'), 'profiles reply')
    assert 'profiles?' in received
    goto('profile'); call('input', 'accept')
    goto('profile-auto'); call('input', 'accept')
    wait(lambda: 'profile wasd-platformer' in received and 'profile auto' in received, 'profile lines')
    assert received.index('profile wasd-platformer') < received.index('profile auto')
    goto('profile'); call('input', 'down')
    goto('profile'); call('input', 'accept')           # pin twin stick, show the pinned state
    wait(lambda: 'profile twin-stick' in received, 'second profile pin')
    assert 'pinned only' in call('rowDump'), 'a profile with match null is pin-only'
    shot('controller-games')
    # gamemode: 1 means game mode; the overlay follows it.
    broker_say('gamemode auto\t1')
    assert is_true(call('openPage', 'wifi')) and is_true(call('input', 'back'))
    wait(lambda: 'game mode' in call('rowDump'), 'game mode from the gamemode line')
    broker_say('gamemode manual\t0')
    wait(lambda: 'pointer mode' in call('rowDump'), 'pointer mode from the gamemode line')

    # Quick panel: toggled and driven only by broker lines; reports visibility back.
    call('close')
    broker_say('quick toggle')
    wait(lambda: is_true(call('isQuickOpen')) and 'quick 1' in received, 'quick panel open')
    assert call('quickKey') == 'q-volume'
    broker_say('quick right')
    wait(lambda: json.loads(call('volumes')) == [0.55], 'volume through its seam')
    assert 'Fixture Pad  80%' in call('quickDump')
    goto('pad-mode', quick=True)
    broker_say('quick accept')
    wait(lambda: received.count('mode native') == 2, 'mode choice from the quick panel')
    time.sleep(.3); call('quickShot'); time.sleep(.4)
    goto('q-menu', quick=True)
    broker_say('quick accept')
    wait(lambda: is_true(call('isOpen')) and call('isQuickOpen') in ('false', '0'), 'full menu from quick panel')
    assert call('page') == 'main' and received[-1] == 'quick 0', received[-3:]
    broker_say('quick toggle')                           # menu open: the panel stays shut
    time.sleep(.3)
    assert call('isQuickOpen') in ('false', '0')
    call('close')
    broker_say('quick toggle'); wait(lambda: is_true(call('isQuickOpen')), 'reopen')
    broker_say('quick back'); wait(lambda: call('isQuickOpen') in ('false', '0'), 'back closes')
    broker_say('quick toggle'); wait(lambda: is_true(call('isQuickOpen')), 'reopen')
    goto('q-wifi', quick=True); broker_say('quick accept')
    wait(lambda: call('page') == 'wifi' and call('isQuickOpen') in ('false', '0'), 'wi-fi from the quick panel')
    assert received.count('quick 1') == 4 and received.count('quick 0') >= 4  # one is the updates check above

    # Toasts: low battery from the broker, notify over IPC.
    call('close')
    broker_say('lowbattery Fixture Pad\t12')
    wait(lambda: 'battery low' in call('toast'), 'low-battery toast')
    time.sleep(.3); call('toastShot', 'toast-lowbattery'); time.sleep(.4)
    call('notify', 'connected. starting spawn…')
    assert call('toast') == 'connected. starting spawn…'

    # Back to settings for the keyboard checks below.
    assert is_true(call('openPage', 'wifi')) and is_true(call('input', 'back')) and call('page') == 'settings'
    # On-screen keyboard: D-pad to a letter, type it, shift, delete; never joins.
    call('osk')
    assert call('page') == 'password'
    for key in ['accept', 'right', 'accept', 'down', 'accept']:
        call('input', key)
    assert call('typed') == 'qws', call('typed')
    time.sleep(.3)
    call('shot', 'password')
    time.sleep(.3)
    assert is_true(call('input', 'back')) and call('page') == 'settings' and call('typed') == ''
    call('shot', 'settings')
    time.sleep(.3)
    call('kb')
    time.sleep(.5)
    call('kbShot', 'keyboard')
    time.sleep(.4)
    # Controller keys arrive from the broker; the overlay answers with keys to type
    # (input method connected but not ready, so keys fall back to the broker).
    assert 'hello' in received and 'osk 1' in received, received
    assert 'ime hello' in ime.received, ime.received
    for line in ['osk press', 'osk right', 'osk shift', 'osk press', 'osk backspace', 'osk close']:
        broker_say(line); time.sleep(.15)
    time.sleep(.3)
    typed = [l for l in received if l.startswith('key ')]
    assert typed == ['key q', 'key W', 'key backspace'], received
    assert received[-1] == 'osk 0', received
    assert not [l for l in ime.received if l != 'ime hello'], ime.received
    assert is_true(call('input', 'back')) and call('page') == 'main'
    for name in pages + ['settings', 'password', 'keyboard', 'display-confirm', 'system-reset-armed', 'reset', 'reset-confirm',
                         'reset-confirm-armed', 'controller-full', 'controller-games', 'quick-panel', 'toast-lowbattery']:
        assert (shots / f'{name}.png').stat().st_size > 1000, name
    # Back at main: restart (selected by key; the controller row sits after settings).
    goto('reboot')
    call('input', 'accept')
    assert not record.exists(), 'first click must only arm confirmation'
    call('input', 'back')
    call('input', 'accept')
    assert not record.exists(), 'back must cancel confirmation'
    call('input', 'accept')
    for _ in range(20):
        if record.exists(): break
        time.sleep(.1)
    assert record.read_text() == 'reboot'
    call('input', 'down')
    call('input', 'accept')
    call('input', 'accept')
    time.sleep(.3)
    assert record.read_text() == 'poweroff'
    # Confirming clears the armed state, so back now closes the menu.
    call('input', 'accept')
    assert is_true(call('input', 'back')), 'back after arming only cancels the confirmation'
    assert call('input', 'back') in ('false', '0'), 'input must report the menu as closed'

    # Input method: a focused field opens the keyboard (digits layer for a pin),
    # keys commit through ime.sock, and leaving the field closes it again.
    ime.say('ime ready 1')
    ime.say('ime show pin')
    wait(lambda: is_true(call('kbOpen')) and received[-1] == 'osk 1', 'keyboard opened by a field')
    assert call('kbLayer') == 'symbols'
    before = len([l for l in received if l.startswith('key ')])
    for line in ['osk press', 'osk right', 'osk press', 'osk backspace', 'osk enter']:
        broker_say(line); time.sleep(.15)
    wait(lambda: ime.received[-4:] == ['ime commit 1', 'ime commit 2', 'ime key backspace', 'ime key enter'], 'ime commits')
    assert len([l for l in received if l.startswith('key ')]) == before, 'no broker keys while the input method is ready'
    time.sleep(.2); call('kbShot', 'keyboard-ime-pin'); time.sleep(.4)
    assert (shots / 'keyboard-ime-pin.png').stat().st_size > 1000
    ime.say('ime hide')
    wait(lambda: call('kbOpen') in ('false', '0') and received[-1] == 'osk 0', 'keyboard closed with the field')
    # A keyboard opened by hand (Y) stays open when a field goes away.
    broker_say('osk toggle'); wait(lambda: is_true(call('kbOpen')), 'manual keyboard')
    ime.say('ime show text'); time.sleep(.2); ime.say('ime hide'); time.sleep(.3)
    assert is_true(call('kbOpen')), 'hide must not close a hand-opened keyboard'
    broker_say('osk close'); wait(lambda: call('kbOpen') in ('false', '0'), 'manual close')
    # The menu holds keyboard focus, so a field shown under it is ignored.
    call('open'); ime.say('ime show text'); time.sleep(.3)
    assert call('kbOpen') in ('false', '0')
    call('close')

    # Sign-in pane open: the controller's Select tap cancels it, and the menu offers it too.
    (fixture / 'account-status.json').write_text(json.dumps({'phase': 'browser', 'browser_open': True}))
    (runtime / 'spawn-point' / 'account.json').write_text(json.dumps({'phase': 'browser', 'browser_open': True}))
    call('open'); wait(lambda: 'cancel sign-in' in call('rowDump'), 'cancel sign-in on the main menu')
    shot('main-signin-open')
    call('close')
    broker_say('select')
    wait(lambda: ['cancel'] in seam_calls('account'), 'Select tap cancels the sign-in')
    assert call('toast') == 'sign-in cancelled', call('toast')
    (fixture / 'account-status.json').write_text(json.dumps({'phase': 'idle', 'browser_open': False}))
    (runtime / 'spawn-point' / 'account.json').write_text(json.dumps({'phase': 'idle', 'browser_open': False}))
    call('open'); wait(lambda: 'cancel sign-in' not in call('rowDump'), 'pane closed: no cancel row'); call('close')
    cancels = seam_calls('account').count(['cancel'])
    broker_say('select'); time.sleep(.5)
    assert seam_calls('account').count(['cancel']) == cancels, 'Select with no sign-in open does nothing'

    # Native home (dev): Spawn's shelves drawn by the shell, read through spawn-data.sock.
    assert 'readonly property bool homeAtStart: true' in original, 'the home screen is the first thing shown'
    assert call('isHomeOpen') in ('false', '0') and call('isOpen') in ('false', '0')
    assert is_true(call('home')) and is_true(call('isOpen')), 'the home screen holds the controller like the menu'
    shelves = 'staff picks:Paper Falls,The Long Road;new:Fern;more:library,search,make a game,the website'
    wait(lambda: call('homeDump') == f'ready|home|0|Paper Falls|{shelves}|', 'home shelves (unusable cards and empty shelves dropped)')
    assert any(l.startswith('get ') and '/api/games/live?ids=a1,a2,a3' in l for l in data.received), data.received
    call('input', 'right')
    wait(lambda: '|0|The Long Road|' in call('homeDump'), 'right moves along a shelf')
    call('input', 'right')
    assert '|0|The Long Road|' in call('homeDump'), 'stops at the end of a shelf'
    count, _, height, _, first = call('homeGeom').split(' ')
    assert count == '3' and int(height) > 300 and first.split('/')[0] != '0', ('shelves get the screen below the details', call('homeGeom'))
    call('homeShot', 'home'); time.sleep(.6)
    call('input', 'accept')
    wait(lambda: any(l.startswith('open ') for l in data.received), 'picking a game opens it in Spawn')
    assert [l.split(' ', 2)[2] for l in data.received if l.startswith('open ')] == ['/@j/the-long-road']
    wait(lambda: call('isHomeOpen') in ('false', '0') and call('isOpen') in ('false', '0'), 'home closes; the controller goes back to Spawn')
    # The quick panel and the main menu bring it back.
    assert ['nav', 'home', "spawn's games", 'q-home'] in json.loads(call('quickDump'))
    call('open')
    assert '"home","spawn\'s games","home"' in call('rowDump'), call('rowDump')
    goto('home'); call('input', 'accept')
    wait(lambda: is_true(call('isHomeOpen')) and call('page') == 'main' and is_true(call('isOpen')), 'main menu opens home')
    for key, want in (('down', '|1|Fern|'), ('down', '|2|library|'), ('down', '|2|library|'), ('up', '|1|Fern|')):
        call('input', key); wait(lambda: want in call('homeDump'), f'{key} -> {want}')
    call('input', 'up'); call('input', 'up')
    assert '|-1|' in call('homeDump'), 'up from the first shelf reaches the tabs'
    call('input', 'right')
    wait(lambda: call('homeDump').startswith('ready|top|0|Top 0|best first:Top 0,Top 1,Top 2,Top 3,Top 4,Top 5,Top 6,Top 7;:Top 8,Top 9|'), 'top tab')
    call('input', 'up'); call('input', 'right')
    wait(lambda: call('homeDump').startswith('error|new|'), 'a failed shelf says so')
    assert "couldn't reach spawn's games." in call('homeDump')
    call('homeShot', 'home-error'); time.sleep(.6)
    call('input', 'back')
    wait(lambda: call('isHomeOpen') in ('false', '0'), 'B leaves for the website')
    data.close()

    # Nothing reached a seam except what the test drove.
    assert {c[0] for c in seam_calls('display')} <= {'list', 'apply', 'revert'}
    assert {c[0] for c in seam_calls('power')} <= {'get', 'set'}
    errors = [l for l in (root / 'logs/menu-smoke.log').read_text().splitlines()
              if any(s in l for s in ('TypeError', 'ReferenceError', 'is not a function', 'is not defined', 'Unable to assign', 'Cannot assign'))]
    assert not errors, errors
    assert call('isOpen') in ('false', '0')
    assert is_true(call('open')) and call('close') in ('false', '0')
    broker.close(); ime.close(); speaker.close()
    print('PASS: QML load/render, fonts/logo, navigation, settings pages (live, no scanning), openPage/notify IPC, '
          'display apply/keep/timeout/back-revert, power timers, updates page (spawn/spawn point/system, restart arming), update toasts and main-menu install/restart, main-menu pointer/native/game choice + L3+R3 tip, diagnostics/status files, '
          'factory reset (two confirmations, keep-wifi), controller battery/automode/rumble/profiles/native help per controller, quick panel, '
          'low-battery toast, controller Select cancels sign-in, voice prompts toggle/setup/listening notice, speech (menu reading, spoken notices, voice, quiet listening toast, setup), keyboard ↔ broker and input-method socket protocols, reboot/poweroff confirmation (all seams stubbed)')
finally:
    process.terminate()
    try: process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill(); process.wait()
    log.close()
