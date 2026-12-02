"""Extract test utilities from the builder's existing verified offline mirror.
No host package installation or system paths are modified.
"""
from pathlib import Path
import subprocess
root = Path(__file__).resolve().parents[1]
mirror = root / 'upstream/.cache/iso_edge/airootfs/var/cache/omarchy/mirror/offline'
tools = root / 'tests/tools'
tools.mkdir(parents=True, exist_ok=True)
for name, paths in [('mtools', ['usr/bin']), ('squashfs-tools', ['usr/bin/unsquashfs'])]:
    candidates = [p for p in mirror.glob(name + '-*.pkg.tar.*') if not p.name.endswith('.sig')]
    if len(candidates) != 1:
        raise SystemExit(f'Expected one cached {name} archive; run a successful build first')
    subprocess.run(['bsdtar', '-xf', str(candidates[0]), '-C', str(tools), *paths], check=True)
print('Project-local mtools and unsquashfs prepared; host packages unchanged')
