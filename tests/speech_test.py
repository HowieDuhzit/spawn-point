"""Speech: spoken notices and menu reading (spawn-speak, spawn-speak-switch).

Host-safe parts always run: wiring, and the switch against a temp HOME with
systemctl stubbed. The daemon needs docker: it runs with --output (WAV files
instead of the speakers) in a throwaway Arch container holding the real nodejs
package and the pinned model, read-only, and what it said is checked by ear:
the wake-word recognizer's model transcribes each clip. Nothing touches the
host's audio, packages or services.
"""
import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB = ROOT / 'overlay/usr/local/lib/spawn-kiosk'
DAEMON, SWITCH, RUNTIME = LIB / 'spawn-speak.mjs', LIB / 'spawn-speak-switch', LIB / 'tiny-voca'
IMAGE = 'archlinux:base'

subprocess.run(['bash', '-n', str(SWITCH)], check=True)
pin = json.loads((ROOT / 'overlay/usr/local/share/spawn-kiosk/speech/model.json').read_text())
assert pin['packages'] == ['nodejs'] and len(pin['sha256']) == 64 and '/resolve/' in pin['url'] and '/main/' not in pin['url'], 'pinned to a revision'
unit = (ROOT / 'overlay/etc/systemd/user/spawn-speak.service').read_text()
assert 'ConditionPathExists=|%h/.config/spawn-point/speak-notices' in unit and 'ConditionPathExists=|%h/.config/spawn-point/speak-menu' in unit
assert 'ExecStart=/usr/bin/node /usr/local/lib/spawn-kiosk/spawn-speak.mjs' in unit and 'RestartPreventExitStatus=2' in unit
assert 'ExecStart=/usr/bin/python3 -I /usr/local/lib/spawn-kiosk/spawn-voice-setup speech' in (ROOT / 'overlay/etc/systemd/system/spawn-speak-setup.service').read_text()
assert 'spawn-speak.service' in (ROOT / 'overlay/usr/local/bin/spawn-kiosk-start').read_text()
assert '"spawn-speak-setup.service"' in (ROOT / 'overlay/etc/polkit-1/rules.d/10-spawn-lifecycle.rules').read_text()
# The vendored runtime: tiny-voca's plain-JS files and its license, nothing that
# reaches the network or starts processes. Only the daemon plays audio.
vendored = sorted(p.relative_to(RUNTIME).as_posix() for p in RUNTIME.rglob('*') if p.is_file())
assert {'LICENSE', 'SOURCE', 'tiny-voca.js', 'text.js', 'dizione/engine.js'} <= set(vendored), vendored
for name in vendored:
    if name.endswith('.js'):
        text = (RUNTIME / name).read_text()
        assert not any(s in text for s in ('fetch(', 'require(', 'node:', 'child_process', 'eval(', 'new Function')), name
daemon = DAEMON.read_text()
assert daemon.count('spawn(') == 1 and 'spawn("pw-play"' in daemon and 'fetch(' not in daemon

# ---- switch, with a temp HOME and systemctl stubbed -----------------------------
with tempfile.TemporaryDirectory() as tmp:
    t = pathlib.Path(tmp)
    (t / 'bin').mkdir()
    # is-active answers from a file, so "already running" can be both ways.
    (t / 'bin/systemctl').write_text('#!/bin/sh\necho "$*" >> "$LOG"\n'
                                     'case "$*" in *is-active*) [ -e "$ACTIVE" ] ;; esac\n')
    (t / 'bin/systemctl').chmod(0o755)
    env = {'PATH': f'{t}/bin:/usr/bin:/bin', 'HOME': str(t / 'home'), 'LOG': str(t / 'log'), 'ACTIVE': str(t / 'active')}
    sw = lambda *a: subprocess.run([str(SWITCH), *a], env=env, capture_output=True, text=True)
    state = lambda: json.loads(sw('state').stdout)
    log = lambda: (t / 'log').read_text().splitlines() if (t / 'log').exists() else []
    assert state() == {'notices': False, 'menu': False, 'voice': 'M2'}
    assert sw('voice', 'F2').returncode == 0 and state()['voice'] == 'F2' and log() == [], 'a voice change needs no restart'
    assert sw('notices', 'on').returncode == 0 and state() == {'notices': True, 'menu': False, 'voice': 'F2'}
    assert log() == ['--user is-active --quiet spawn-speak.service', '--user restart spawn-speak.service'], log()
    (t / 'active').touch()
    assert sw('menu', 'on').returncode == 0 and state()['menu'] is True
    assert log()[-1] == '--user is-active --quiet spawn-speak.service', 'already running: not restarted'
    assert sw('notices', 'off').returncode == 0 and log()[-1] == '--user is-active --quiet spawn-speak.service', 'menu reading keeps it running'
    assert sw('menu', 'off').returncode == 0 and log()[-1] == '--user stop spawn-speak.service' and state()['menu'] is False
    for bad in (('voice', 'X9'), ('voice', 'M2"; rm -rf ~'), ('voice',), ('notices', 'maybe'), ('menu',), ('nonsense',), ()):
        assert sw(*bad).returncode == 2, bad
    assert state()['voice'] == 'F2'
    (t / 'home/.config/spawn-point/speak-voice').write_text('"; injected\n')
    assert state()['voice'] == 'M2', 'a bad voice file reads as the default'

print('PASS: speech host-safe: units/polkit/session wiring, pinned model revision, vendored runtime (no network or processes), '
      'switch notices/menu on/off (runs while either is on, no needless restart), voice (validated, no restart), state')

# ---- the daemon, in a container --------------------------------------------------
if subprocess.run(['sudo', '-n', 'docker', 'info'], capture_output=True).returncode:
    print('SKIP: speech daemon (needs docker)')
    sys.exit(0)
sys.path.insert(0, str(ROOT / 'scripts'))
from voice_model import fetch, fetch_speech
model, asr = fetch_speech(), fetch()

CLIENT = r'''
import json, os, pathlib, socket, sys, time
rt = pathlib.Path("/tmp/rt/spawn-point"); out = pathlib.Path("/out")
for _ in range(100):
    if (rt / "speak.sock").exists(): break
    time.sleep(.1)
s = socket.socket(socket.AF_UNIX); s.connect(str(rt / "speak.sock"))
def send(*lines): s.sendall(b"".join(json.dumps(l).encode() + b"\n" if isinstance(l, dict) else l for l in lines))
def clips(): return sorted(out.glob("*.wav"))
def settle(n, timeout=20):
    end = time.time() + timeout
    while time.time() < end and len(clips()) < n: time.sleep(.1)
    time.sleep(1.2)  # past the speaking marker's tail
def voice(event):
    tmp = rt / ".v"; tmp.write_text(json.dumps({"event": event, "at": time.time()})); os.replace(tmp, rt / "voice.json")
# A notice, then scrolling through five rows at once, then a second notice in
# the other voice: the five collapse to the last; malformed lines are dropped.
send({"text": "Updates are ready.", "kind": "notice", "voice": "M2"},
     *({"text": t, "kind": "menu"} for t in ["wi-fi", "bluetooth", "audio", "controller", "display"]),
     {"text": "Controller battery low.", "kind": "notice", "voice": "F2"},
     b"not json\n", {"text": "", "kind": "menu"}, {"kind": "notice"})
settle(3)
print("phase1", len(clips()), (rt / "speaking").exists())
# Voice prompts hold Spawn's talk button: a notice waits, a menu line is dropped.
voice("holding")
send({"text": "Your game is saved.", "kind": "notice"}, {"text": "mute", "kind": "menu"})
time.sleep(1.5)
print("held", len(clips()))
voice("listening")
settle(4)
print("phase2", len(clips()))
'''

TRANSCRIBE = r'''
import ctypes, json, struct, sys, wave
lib = ctypes.CDLL("libvosk.so"); lib.vosk_set_log_level(-1)
lib.vosk_model_new.restype = ctypes.c_void_p; lib.vosk_model_new.argtypes = [ctypes.c_char_p]
lib.vosk_recognizer_new.restype = ctypes.c_void_p; lib.vosk_recognizer_new.argtypes = [ctypes.c_void_p, ctypes.c_float]
lib.vosk_recognizer_accept_waveform.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
lib.vosk_recognizer_final_result.restype = ctypes.c_char_p; lib.vosk_recognizer_final_result.argtypes = [ctypes.c_void_p]
m = lib.vosk_model_new(b"/asr")
for path in sys.argv[1:]:
    w = wave.open(path); rate = w.getframerate(); raw = w.readframes(w.getnframes())
    x = struct.unpack("<%dh" % (len(raw) // 2), raw)
    n = int(len(x) * 16000 / rate)  # linear resample to the recognizer's 16 kHz
    y = [int(x[min(int(i * rate / 16000), len(x) - 1)]) for i in range(n)]
    y = [0] * 4000 + y + [0] * 8000; pcm = struct.pack("<%dh" % len(y), *y)
    r = lib.vosk_recognizer_new(m, 16000.0)
    lib.vosk_recognizer_accept_waveform(r, pcm, len(pcm))
    print(json.dumps({"clip": path.split("/")[-1], "text": json.loads(lib.vosk_recognizer_final_result(r))["text"]}))
'''

with tempfile.TemporaryDirectory() as tmp:
    t = pathlib.Path(tmp)
    t.chmod(0o755)
    (t / 'out').mkdir(); (t / 'out').chmod(0o777)
    (t / 'client.py').write_text(CLIENT); (t / 'transcribe.py').write_text(TRANSCRIBE)
    script = ('pacman -Sy --noconfirm --needed nodejs vosk-api python >/dev/null 2>&1 || exit 90; '
              'node /speak/spawn-speak.mjs --model /model.gguf --output /out --runtime /tmp/rt/spawn-point > /tmp/daemon.log 2>&1 & '
              'P=$!; python3 -I /t/client.py; kill $P; wait $P; echo "== daemon"; cat /tmp/daemon.log; '
              'echo "== heard"; python3 -I /t/transcribe.py /out/*.wav 2>&1; '
              'echo "== left"; ls /tmp/rt/spawn-point')
    out = subprocess.run(['sudo', '-n', 'docker', 'run', '--rm', '--network', 'bridge',
                          '-v', f'{DAEMON}:/speak/spawn-speak.mjs:ro', '-v', f'{RUNTIME}:/speak/tiny-voca:ro',
                          '-v', f'{model}:/model.gguf:ro', '-v', f'{asr}:/asr:ro',
                          '-v', f'{t / "client.py"}:/t/client.py:ro', '-v', f'{t / "transcribe.py"}:/t/transcribe.py:ro',
                          '-v', f'{t / "out"}:/out', IMAGE, 'bash', '-c', script], capture_output=True, text=True, timeout=900)
    assert out.returncode == 0, (out.returncode, out.stdout[-3000:], out.stderr[-2000:])
    lines = out.stdout.splitlines()
    phases = dict(l.split(' ', 1) for l in lines if l.split(' ')[0] in ('phase1', 'held', 'phase2'))
    assert phases['phase1'] == '3 False', ('two notices and one menu line; the speaking marker is gone after', phases, out.stdout)
    assert phases['held'] == '3', ('nothing is said while voice prompts hold the talk button', phases)
    assert phases['phase2'] == '4', ('the waiting notice plays after; the menu line was dropped', phases)
    events = [json.loads(l) for l in lines[lines.index('== daemon') + 1:lines.index('== heard')] if l.startswith('{')]
    assert [e['event'] for e in events][:1] == ['ready'] and [e for e in events if e['event'] == 'off'], events
    assert not [e for e in events if e['event'] == 'error'], events
    heard_lines = lines[lines.index('== heard') + 1:lines.index('== left')]
    assert all(l.startswith('{') for l in heard_lines), heard_lines
    heard = [json.loads(l)['text'] for l in heard_lines]
    expect = [('updates', 'ready'), ('display',), ('battery', 'low'), ('game', 'saved')]
    assert len(heard) == 4 and all(all(w in h.split() for w in words) for h, words in zip(heard, expect)), ('what was said', heard)
    left = lines[lines.index('== left') + 1:]
    assert 'speak.sock' not in left and 'speaking' not in left, ('clean exit', left)

print('PASS: speech daemon (real nodejs, pinned tiny-voca model; transcribed by the wake-word model): notices in order; '
      'five quick menu moves say only the last; malformed lines ignored; nothing while voice prompts '
      'hold the talk button, then the waiting notice; speaking marker cleared; clean exit')
