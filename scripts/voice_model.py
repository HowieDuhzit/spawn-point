"""The voice-prompt wake-word model, fetched once into vendor/ and checked.

The URL, name and SHA-256 are pinned in the overlay's voice/model.json (the
same pin spawn-voice-setup uses on a console). prepare.py puts the unpacked
model in the ISO payload at /opt/spawn-voice/model; tests use it too.
"""
import hashlib
import json
import pathlib
import shutil
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
PIN = ROOT / 'overlay/usr/local/share/spawn-kiosk/voice/model.json'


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


if __name__ == '__main__':
    print(fetch())
