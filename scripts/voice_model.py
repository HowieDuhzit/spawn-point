"""The voice-prompt wake-word model and the speech model, fetched once into
vendor/ and checked.

The URLs, names and SHA-256s are pinned in the overlay's voice/model.json and
speech/model.json (the same pins spawn-voice-setup uses on a console).
prepare.py puts the unpacked wake-word model in the ISO payload at
/opt/spawn-voice/model and the speech model at /opt/spawn-speak/tiny-voca.gguf;
tests use them too.
"""
import hashlib
import json
import pathlib
import shutil
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
PIN = ROOT / 'overlay/usr/local/share/spawn-kiosk/voice/model.json'
SPEECH_PIN = ROOT / 'overlay/usr/local/share/spawn-kiosk/speech/model.json'


def pin():
    return json.loads(PIN.read_text())


def fetch():
    """The unpacked model directory under vendor/, downloading it if needed."""
    p = pin()
    vendor = ROOT / 'vendor'
    archive = vendor / (p['name'] + '.zip')
    model = vendor / 'voice-model' / p['name']
    stamp = model.parent / 'extracted.sha256'
    if model.is_dir() and stamp.is_file() and stamp.read_text().strip() == p['sha256']:
        return model
    vendor.mkdir(exist_ok=True)
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != p['sha256']:
        tmp = archive.with_suffix('.part')
        with urllib.request.urlopen(p['url'], timeout=120) as response, tmp.open('wb') as out:
            shutil.copyfileobj(response, out)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != p['sha256']:
            tmp.unlink()
            raise SystemExit(f'voice model download does not match its pinned SHA-256 ({p["url"]})')
        tmp.rename(archive)
    if model.parent.exists():
        shutil.rmtree(model.parent)
    model.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        if any(not n.startswith(p['name'] + '/') or '..' in pathlib.PurePosixPath(n).parts for n in names):
            raise SystemExit('unexpected file in the voice model archive')
        z.extractall(model.parent)
    for item in [model, *model.rglob('*')]:
        item.chmod(0o755 if item.is_dir() else 0o644)
    stamp.write_text(p['sha256'] + '\n')
    return model


def fetch_speech():
    """The speech model file under vendor/, downloading it if needed."""
    p = json.loads(SPEECH_PIN.read_text())
    vendor = ROOT / 'vendor'
    model = vendor / p['name']
    if model.is_file() and hashlib.sha256(model.read_bytes()).hexdigest() == p['sha256']:
        return model
    vendor.mkdir(exist_ok=True)
    tmp = model.with_suffix('.part')
    with urllib.request.urlopen(p['url'], timeout=120) as response, tmp.open('wb') as out:
        shutil.copyfileobj(response, out)
    if hashlib.sha256(tmp.read_bytes()).hexdigest() != p['sha256']:
        tmp.unlink()
        raise SystemExit(f'speech model download does not match its pinned SHA-256 ({p["url"]})')
    tmp.chmod(0o644)
    tmp.rename(model)
    return model


if __name__ == '__main__':
    print(fetch())
    print(fetch_speech())
