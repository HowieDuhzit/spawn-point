"""Download only the explicitly pinned vendor release; never adopt latest silently."""
import hashlib
import json
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
release = json.loads((root / 'spawn-release.json').read_text())
vendor = root / 'vendor'
vendor.mkdir(exist_ok=True)
app = vendor / 'Spawn.AppImage'
if not app.exists():
    partial = vendor / 'Spawn.AppImage.part'
    subprocess.run(['curl', '--fail', '--location', '--retry', '3', '--proto', '=https',
                    '--tlsv1.2', release['url'], '-o', str(partial)], check=True)
    with partial.open('rb') as stream:
        checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    if checksum != release['sha256']:
        raise SystemExit('Vendor latest changed: downloaded .part retained for review; update spawn-release.json explicitly')
    partial.replace(app)
with app.open('rb') as stream:
    if hashlib.file_digest(stream, 'sha256').hexdigest() != release['sha256']:
        raise SystemExit('Spawn.AppImage does not match spawn-release.json')
(vendor / 'Spawn.AppImage.sha256').write_text(release['sha256'] + '  Spawn.AppImage\n')
print('Pinned Spawn AppImage verified')
