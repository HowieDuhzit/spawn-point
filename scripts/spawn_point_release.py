"""Spawn Point's own files as one versioned release.

The overlay with its build-time substitutions, plus the OTA channel (URL and
minisign public key) and release.json, the record of what is installed. Shared
by prepare.py (the ISO payload) and make-ota.py (over-the-air bundles), so a
console installed from the ISO and one updated over the air hold the same files.
"""
import ast
import hashlib
import json
import pathlib
import re
import shutil

ROOT = pathlib.Path(__file__).resolve().parents[1]
UPDATER = ROOT / 'overlay/usr/local/lib/spawn-kiosk/spawn-update'
OTA = ROOT / 'ota'
OTA_DIR = 'usr/local/share/spawn-kiosk/ota'


def updater_constant(name):
    """A literal from spawn-update, so the build and the console agree."""
    for node in ast.parse(UPDATER.read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == name:
            return ast.literal_eval(node.value)
    raise SystemExit(f'{name} not found in spawn-update')


def version():
    text = (ROOT / 'VERSION').read_text().strip()
    if not re.fullmatch(r'\d{1,6}\.\d{1,6}\.\d{1,6}', text):
        raise SystemExit(f'VERSION must be MAJOR.MINOR.PATCH, not {text!r}')
    return text


def dev_version(stamp):
    """A dev branch build: VERSION-dev.<UTC YYYYMMDDHHMM>, ordered before VERSION itself."""
    if not re.fullmatch(r'\d{12}', stamp):
        raise SystemExit(f'dev build stamp must be YYYYMMDDHHMM, not {stamp!r}')
    return f'{version()}-dev.{stamp}'


def build_tree(dest, release_version=None, channel='main'):
    """Write the release into dest (an empty or new directory); return release.json."""
    dest = pathlib.Path(dest)
    prefixes = updater_constant('POINT_PREFIXES')
    shutil.copytree(ROOT / 'overlay', dest, ignore=shutil.ignore_patterns('__pycache__'), dirs_exist_ok=True)
    outside = [p.relative_to(dest).as_posix() for p in dest.rglob('*')
               if p.is_file() and not p.relative_to(dest).as_posix().startswith(prefixes)]
    if outside:
        raise SystemExit('overlay files outside spawn-update POINT_PREFIXES (they could never update '
                         f'over the air; extend the list deliberately): {outside}')
    config = dest / 'usr/local/share/spawn-kiosk/hyprland.lua'
    config.write_text(config.read_text().replace('@SPAWN_CLASS@', '^(Spawn|spawn-desktop)$'))
    ota = dest / OTA_DIR
    ota.mkdir(parents=True, exist_ok=True)
    for name in ('channel.conf', 'minisign.pub'):
        if (OTA / name).is_file():
            shutil.copyfile(OTA / name, ota / name)
            (ota / name).chmod(0o644)
    files = {}
    for item in sorted(dest.rglob('*')):
        if item.is_file() and not item.is_symlink():
            with item.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            mode = 0o755 if item.stat().st_mode & 0o111 else 0o644
            item.chmod(mode)
            files[item.relative_to(dest).as_posix()] = {'sha256': digest, 'mode': mode}
    release = {'version': release_version or version(), 'channel': channel, 'files': files}
    (ota / 'release.json').write_text(json.dumps(release, indent=2, sort_keys=True) + '\n')
    return release
