"""Voice prompts (spawn-voice, spawn-voice-setup, spawn-voice-switch).

Host-safe parts always run: the setup helper against a temp root with pacman
and the download stubbed, and the switch against a temp HOME with systemctl
stubbed. The audio scenarios need espeak-ng and ffmpeg (fixtures are made on
the host) and docker: the daemon runs with --dry-run --input in a throwaway
Arch container holding the real vosk-api and python-webrtcvad packages and
the pinned model, read-only. Nothing touches the host's audio, windows,
packages or services.
"""
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import types
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
LIB = ROOT / 'overlay/usr/local/lib/spawn-kiosk'
DAEMON, SETUP, SWITCH = LIB / 'spawn-voice', LIB / 'spawn-voice-setup', LIB / 'spawn-voice-switch'
WAKE_WORDS = ROOT / 'overlay/usr/local/share/spawn-kiosk/voice/wake-words.json'
UNIT = ROOT / 'overlay/etc/systemd/user/spawn-voice.service'
IMAGE = 'archlinux:base'

for path in (DAEMON, SETUP):
    compile(path.read_text(), str(path), 'exec')
subprocess.run(['bash', '-n', str(SWITCH)], check=True)
pin = json.loads((ROOT / 'overlay/usr/local/share/spawn-kiosk/voice/model.json').read_text())
assert pin['packages'] == ['vosk-api', 'python-webrtcvad'] and len(pin['sha256']) == 64
unit = UNIT.read_text()
assert 'ConditionPathExists=%h/.config/spawn-point/voice-on' in unit and 'RestartPreventExitStatus=2' in unit
assert 'spawn-voice.service' in (ROOT / 'overlay/usr/local/bin/spawn-kiosk-start').read_text()
assert '"spawn-voice-setup.service"' in (ROOT / 'overlay/etc/polkit-1/rules.d/10-spawn-lifecycle.rules').read_text()
# Only these two dispatches, aimed at Spawn; nothing else reaches Hyprland.
daemon_text = DAEMON.read_text()
assert daemon_text.count("dispatch(f'hl.dsp.") == 2 and "SELECTOR = 'class:^(Spawn|spawn-desktop)$'" in daemon_text


def load(path):
    loader = importlib.machinery.SourceFileLoader(path.name.replace('-', '_'), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


# ---- wake words ------------------------------------------------------------------
daemon = load(DAEMON)
data = json.loads(WAKE_WORDS.read_text())
ids = [w['id'] for w in data['wake_words']]
# Ids are what spawn-voice-switch accepts (^[a-z0-9-]{1,32}$).
assert data['default'] == 'hey-savi' and len(set(ids)) == len(ids) and all(re.fullmatch(r'[a-z0-9-]{1,32}', i) for i in ids)
for w in data['wake_words']:
    phrases, grammar = daemon.wake_word(w['id'], WAKE_WORDS)
    assert phrases == w['hear'] and w['say'] in phrases and grammar[-1] == '[unk]' and len(set(grammar)) == len(grammar)
    # No decoy contains a wake phrase as whole words, or it would wake.
    assert not [d for d in grammar[:-1] if d not in phrases and daemon.is_wake(d, phrases)], w['id']
assert daemon.wake_word('no-such-id', WAKE_WORDS)[0] == ['hey savi', 'hey savvy', 'hey savy']
assert daemon.is_wake('hey spawn', ['hey spawn']) and daemon.is_wake('uh hey spawn make', ['hey spawn'])
assert not daemon.is_wake('hey spawned', ['hey spawn']) and not daemon.is_wake('they spawn', ['hey spawn'])

# ---- setup helper, in a temp root ---------------------------------------------
def model_zip(name, extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr(f'{name}/conf/model.conf', '--sample-frequency=16000\n')
        z.writestr(f'{name}/am/final.mdl', 'fixture')
        if extra:
            z.writestr(extra, 'x')
    return buf.getvalue()


def run_setup(installed, archive, sha=None, pacman_rc=0, feature='voice', pin=pin):
    with tempfile.TemporaryDirectory() as tmp:
        t = pathlib.Path(tmp)
        setup = load(SETUP)
        (t / 'model.json').write_text(json.dumps({**pin, 'sha256': sha or hashlib.sha256(archive).hexdigest()}))
        model_path = t / ('opt/spawn-voice/model' if feature == 'voice' else 'opt/spawn-speak/tiny-voca.gguf')
        setup.FEATURES[feature].update(pin=t / 'model.json', model=model_path, status=t / f'run/{feature}-setup.json')
        calls = []

        class Done:
            def __init__(self, rc, stdout=''): self.returncode, self.stdout = rc, stdout

        def fake_run(argv, **kwargs):
            calls.append(argv)
            assert argv[0] == '/usr/bin/pacman' and argv[1] in ('-T', '-S'), argv
            assert '-Sy' not in argv and '-Syu' not in argv, 'never a partial upgrade'
            if argv[1] == '-T':  # prints the unsatisfied ones, rc 127 when any
                missing = [p for p in argv[2:] if p not in installed]
                return Done(127 if missing else 0, '\n'.join(missing) + '\n' if missing else '')
            assert kwargs['env']['OMARCHY_UPDATE_PACMAN'] == '1'
            return Done(pacman_rc)
        # Stand-ins on this module only; the shared modules stay untouched.
        setup.subprocess = types.SimpleNamespace(run=fake_run, SubprocessError=subprocess.SubprocessError)
        get = lambda url, timeout: (calls.append(['get', url]), io.BytesIO(archive))[1]
        setup.urllib = types.SimpleNamespace(request=types.SimpleNamespace(urlopen=get))
        setup.tempfile = types.SimpleNamespace(TemporaryDirectory=lambda dir: tempfile.TemporaryDirectory(dir=t))
        rc = setup.main([feature])
        state = json.loads(setup.STATUS.read_text())
        has_model = (model_path / 'conf/model.conf').is_file() if feature == 'voice' else model_path.is_file() and model_path.read_bytes() == archive
        return rc, state, calls, has_model


good = model_zip(pin['name'])
rc, state, calls, has_model = run_setup({'vosk-api', 'python-webrtcvad'}, good)
assert rc == 0 and state['state'] == 'ready' and has_model and ['get', pin['url']] in calls
assert not any(c[1] == '-S' for c in calls if c[0] == '/usr/bin/pacman')
rc, state, calls, _ = run_setup({'vosk-api'}, good)
assert rc == 0 and ['/usr/bin/pacman', '-S', '--needed', '--noconfirm', 'python-webrtcvad'] in calls, calls
rc, state, _, _ = run_setup(set(), good, pacman_rc=1)
assert rc == 1 and state['state'] == 'failed' and 'install system updates' in state['message'], state
rc, state, _, has_model = run_setup({'vosk-api', 'python-webrtcvad'}, good, sha='0' * 64)
assert rc == 1 and not has_model and 'checksum' in state['message'], state
rc, state, _, has_model = run_setup({'vosk-api', 'python-webrtcvad'}, model_zip(pin['name'], extra='../escape'))
assert rc == 1 and not has_model and 'unexpected file' in state['message'], state
# Speech: one file, put in place whole, and node from the nodejs package.
speech_pin = json.loads((ROOT / 'overlay/usr/local/share/spawn-kiosk/speech/model.json').read_text())
gguf = b'GGUF' + b'x' * 64
rc, state, calls, has_model = run_setup({'nodejs'}, gguf, feature='speech', pin=speech_pin)
assert rc == 0 and has_model and state == {**state, 'state': 'ready', 'message': 'speech is ready'} and ['get', speech_pin['url']] in calls
rc, state, calls, _ = run_setup(set(), gguf, feature='speech', pin=speech_pin)
assert rc == 0 and ['/usr/bin/pacman', '-S', '--needed', '--noconfirm', 'nodejs'] in calls, calls
rc, state, _, has_model = run_setup({'nodejs'}, gguf, feature='speech', pin=speech_pin, sha='0' * 64)
assert rc == 1 and not has_model and 'speech model download did not match' in state['message'], state
assert load(SETUP).main(['nonsense']) == 2

# ---- switch, with a temp HOME and systemctl stubbed -----------------------------
with tempfile.TemporaryDirectory() as tmp:
    t = pathlib.Path(tmp)
    (t / 'bin').mkdir()
    (t / 'bin/systemctl').write_text('#!/bin/sh\necho "$*" >> "$LOG"\n')
    (t / 'bin/systemctl').chmod(0o755)
    env = {'PATH': f'{t}/bin:/usr/bin:/bin', 'HOME': str(t / 'home'), 'LOG': str(t / 'log')}
    sw = lambda *a: subprocess.run([str(SWITCH), *a], env=env, capture_output=True, text=True)
    words_copy = t / 'wake-words.json'
    shutil.copyfile(WAKE_WORDS, words_copy)
    switch = t / 'spawn-voice-switch'
    switch.write_text(SWITCH.read_text().replace('/usr/local/share/spawn-kiosk/voice/wake-words.json', str(words_copy)))
    switch.chmod(0o755)
    sw = lambda *a: subprocess.run([str(switch), *a], env=env, capture_output=True, text=True)
    state = lambda: json.loads(sw('state').stdout)
    assert state() == {'on': False, 'wake': ''}
    assert sw('wake', 'hey-spawn').returncode == 0 and state() == {'on': False, 'wake': 'hey-spawn'}
    assert sw('on').returncode == 0 and (t / 'home/.config/spawn-point/voice-on').exists() and state()['on'] is True
    assert sw('wake', 'hey-buddy').returncode == 0 and state() == {'on': True, 'wake': 'hey-buddy'}
    for bad in ('nope', 'hey-spawn"; rm -rf ~', '', '../x'):
        assert sw('wake', bad).returncode == 2 and state()['wake'] == 'hey-buddy', bad
    assert sw('off').returncode == 0 and state()['on'] is False
    # restart for on, for a wake change while on (not while off), stop for off
    assert (t / 'log').read_text().splitlines() == ['--user restart spawn-voice.service', '--user restart spawn-voice.service',
                                                     '--user stop spawn-voice.service']
    assert sw('nonsense').returncode == 2

print('PASS: voice host-safe: wake-word presets (whole-word match, no decoy can wake, unknown id -> default), units/polkit/session wiring, setup for voice and speech (packages only when missing, no partial '
      'upgrade, pinned checksum, safe unzip, failure messages), switch on/off/wake/state (ids validated)')

# ---- audio scenarios, in a container -------------------------------------------
if not (shutil.which('espeak-ng') and shutil.which('ffmpeg')) or subprocess.run(
        ['sudo', '-n', 'docker', 'info'], capture_output=True).returncode:
    print('SKIP: voice audio scenarios (need espeak-ng, ffmpeg and docker)')
    sys.exit(0)
sys.path.insert(0, str(ROOT / 'scripts'))
from voice_model import fetch
model = fetch()

with tempfile.TemporaryDirectory() as tmp:
    t = pathlib.Path(tmp)
    t.chmod(0o755)

    def say(name, text):
        subprocess.run(['espeak-ng', '-s', '150', '-w', str(t / f'{name}.wav'), text], check=True)

    def mix(name, *parts):  # each part is a wav name or a number of seconds of silence
        args, n = [], 0
        for part in parts:
            if isinstance(part, (int, float)):
                args += ['-f', 'lavfi', '-t', str(part), '-i', 'anullsrc=r=16000:cl=mono']
            else:
                args += ['-i', str(t / f'{part}.wav')]
            n += 1
        graph = ''.join(f'[{i}]' for i in range(n)) + f'concat=n={n}:v=0:a=1,aresample=16000'
        subprocess.run(['ffmpeg', '-loglevel', 'quiet', '-y', *args, '-filter_complex', graph,
                        '-ac', '1', '-f', 's16le', str(t / f'{name}.raw')], check=True)
        (t / f'{name}.raw').chmod(0o644)

    say('wake', 'hey savi'); say('talk', 'make a racing game with a big jump and neon lights please')
    say('other', 'have a nice day'); say('siri', 'hey siri'); say('spawnwake', 'hey spawn')
    mix('speech', 0.5, 'wake', 0.6, 'talk', 3)
    mix('pause', 0.5, 'wake', 2, 'talk', 3)
    mix('quiet', 0.5, 'wake', 6)
    mix('negative', 0.5, 'other', 0.5, 'siri', 1)
    mix('spawn', 0.5, 'spawnwake', 0.6, 'talk', 3)
    # (scenario, wake-word id)
    scenarios = [('speech', 'hey-savi'), ('pause', 'hey-savi'), ('quiet', 'hey-savi'), ('negative', 'hey-savi'),
                 ('spawn', 'hey-spawn'), ('speech', 'hey-spawn')]
    # While spawn-speak talks (its marker is fresh) a wake word is the console's own voice.
    speaking = "mkdir -p /tmp/rt/spawn-point && touch /tmp/rt/spawn-point/speaking && "
    speaking_run = ('echo "== speaking"; XDG_RUNTIME_DIR=/tmp/rt python3 -I /voice/spawn-voice --dry-run --model /model '
                    '--wake hey-savi --wake-words /voice/wake-words.json --input /audio/speech.raw')
    # Every preset's grammar, against the real model: libvosk warns about (and
    # silently drops) any word missing from its vocabulary.
    vocab = ('import ctypes, json, sys; sys.path.insert(0, "/voice"); '
             'from importlib.machinery import SourceFileLoader; d = SourceFileLoader("d", "/voice/spawn-voice").load_module(); '
             'lib = ctypes.CDLL("libvosk.so"); lib.vosk_set_log_level(0); '
             'lib.vosk_model_new.restype = ctypes.c_void_p; lib.vosk_model_new.argtypes = [ctypes.c_char_p]; '
             'lib.vosk_recognizer_new_grm.restype = ctypes.c_void_p; '
             'lib.vosk_recognizer_new_grm.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_char_p]; '
             'm = lib.vosk_model_new(b"/model"); '
             '[lib.vosk_recognizer_new_grm(m, 16000.0, json.dumps(d.wake_word(i, "/voice/wake-words.json")[1]).encode()) '
             'for i in sys.argv[1:]]')
    script = ('pacman -Sy --noconfirm --needed vosk-api python-webrtcvad >/dev/null 2>&1 || exit 90; '
              f"echo '== vocab'; python3 -I -c '{vocab}' {' '.join(ids)} 2>&1 | grep -iE 'missing in vocabulary|Traceback|Error' || true; "
              + '; '.join(f'echo "== {s}@{w}"; python3 -I /voice/spawn-voice --dry-run --model /model --wake {w} '
                          f'--wake-words /voice/wake-words.json --input /audio/{s}.raw' for s, w in scenarios)
              + '; ' + speaking + speaking_run)
    out = subprocess.run(['sudo', '-n', 'docker', 'run', '--rm', '--network', 'bridge',
                          '-v', f'{DAEMON}:/voice/spawn-voice:ro', '-v', f'{WAKE_WORDS}:/voice/wake-words.json:ro',
                          '-v', f'{model}:/model:ro', '-v', f'{t}:/audio:ro',
                          IMAGE, 'bash', '-c', script], capture_output=True, text=True, timeout=900)
    assert out.returncode == 0, (out.returncode, out.stdout[-2000:], out.stderr[-2000:])
    events, current = {}, None
    for line in out.stdout.splitlines():
        if line.startswith('== '):
            current = line[3:]; events[current] = []
        elif line.startswith('{'):
            events[current].append(json.loads(line))
        elif current == 'vocab':
            raise AssertionError(f'wake-word grammar word missing from the model: {line}')
    events = {k.replace('@hey-savi', ''): v for k, v in events.items()}

    def released(name):
        r = [e for e in events[name] if e['event'] == 'released']
        assert r, (name, events[name])
        return r[0]
    assert all(e['event'] != 'error' for v in events.values() for e in v), events
    r = released('speech'); assert r['spoke'] and r['ms'] > 3000, ('holds through a sentence', r)
    r = released('pause'); assert r['spoke'] and r['ms'] > 5000, ('a pause after the wake word does not release early', r)
    r = released('quiet'); assert not r['spoke'] and r['ms'] >= 3900, ('no follow-up speech releases at the start timeout', r)
    assert not [e for e in events['negative'] if e['event'] == 'wake'], ('other phrases do not wake', events['negative'])
    assert events['spawn@hey-spawn'][0] == {'event': 'listening', 'wake': 'hey spawn'}
    r = released('spawn@hey-spawn'); assert r['spoke'] and r['ms'] > 3000, ('"hey spawn" wakes when chosen', r)
    assert not [e for e in events['speech@hey-spawn'] if e['event'] == 'wake'], ('"hey savi" does not wake when "hey spawn" is chosen', events['speech@hey-spawn'])
    assert events['speaking'] and not [e for e in events['speaking'] if e['event'] in ('wake', 'holding')], ('no wake while the console speaks', events['speaking'])

print('PASS: voice audio (real libvosk via ctypes + webrtcvad, pinned model): every wake-word preset in the '
      'model vocabulary; "hey savi" holds through a sentence and a pause, times out without speech; '
      '"have a nice day" / "hey siri" do not wake; choosing "hey spawn" wakes on it and not on "hey savi"; '
      'no wake while the console itself speaks')
