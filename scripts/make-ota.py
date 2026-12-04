#!/usr/bin/env python3
"""Build and sign a Spawn Point over-the-air release.

  scripts/make-ota.py keygen
      Make the release signing key: the secret at ~/.config/spawn-point/ota.key
      (0600, never in this project) and the public key at ota/minisign.pub,
      which the next ISO build bakes into every console.
  scripts/make-ota.py channel OWNER/REPO
      Point consoles at that GitHub repository's latest release (ota/channel.conf).
  scripts/make-ota.py build [--key PATH]
      (The key is kept in 1Password, not on disk:
       --key <(op document get "Spawn Point OTA signing key" --vault Private))
      Bundle the overlay at the version in VERSION and sign the channel
      manifest. Writes output/ota/: spawn-point-<v>.tar.xz,
      spawn-point-ota.json and spawn-point-ota.json.minisig. Publish all three
      as assets of a GitHub release tagged v<version>.
  scripts/make-ota.py build --channel dev [--key PATH] [--repo OWNER/REPO]
      A dev branch build, version <VERSION>-dev.<UTC YYYYMMDDHHMM>, for the
      rolling GitHub pre-release tagged dev. Consoles follow it only after
      choosing the dev branch in Settings → Updates.

Keys and signatures use minisign's formats (Ed25519, prehashed "ED"
signatures), so `minisign -V` on the console verifies them and the minisign
CLI can also sign with the same key. Signing needs python-cryptography.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import pathlib
import re
import sys
import tarfile
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from spawn_point_release import OTA, build_tree, dev_version, version  # noqa: E402

KEY = pathlib.Path.home() / '.config/spawn-point/ota.key'
OUT = ROOT / 'output/ota'
MANIFEST = 'spawn-point-ota.json'


def ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519 as module
        from cryptography.hazmat.primitives import serialization
    except ImportError:
        sys.exit('make-ota: signing needs python-cryptography')
    return module, serialization


# ── minisign formats ────────────────────────────────────────────────────────

def write_secret(path, key_id, seed, public):
    """Unencrypted minisign secret key (as `minisign -G -W` writes)."""
    secret = seed + public
    checksum = hashlib.blake2b(b'Ed' + key_id + secret, digest_size=32).digest()
    blob = b'Ed' + b'\0\0' + b'B2' + bytes(32) + bytes(8) + bytes(8) + key_id + secret + checksum
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write('untrusted comment: Spawn Point OTA secret key\n' + base64.b64encode(blob).decode() + '\n')


def read_secret(path):
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        sys.exit(f'make-ota: no key at {path}. The release key lives in 1Password; sign with\n'
                 '  scripts/make-ota.py build --key <(op document get "Spawn Point OTA signing key" --vault Private) ...')
    if len(lines) < 2:
        sys.exit(f'make-ota: {path} is empty or not a key (was the 1Password prompt approved?)')
    blob = base64.b64decode(lines[1])
    if len(blob) != 158 or blob[:2] != b'Ed' or blob[2:4] != b'\0\0':
        sys.exit(f'make-ota: {path} is not an unencrypted minisign secret key (make one with keygen, '
                 'or `minisign -G -W`)')
    key_id, secret, checksum = blob[54:62], blob[62:126], blob[126:158]
    if hashlib.blake2b(b'Ed' + key_id + secret, digest_size=32).digest() != checksum:
        sys.exit(f'make-ota: {path} failed its checksum')
    return key_id, secret[:32]


def public_line(key_id, public):
    return base64.b64encode(b'Ed' + key_id + public).decode()


def sign(data, key_id, seed, trusted):
    module, _ = ed25519()
    private = module.Ed25519PrivateKey.from_private_bytes(seed)
    signature = private.sign(hashlib.blake2b(data, digest_size=64).digest())
    global_signature = private.sign(signature + trusted.encode())
    return ('untrusted comment: Spawn Point OTA signature\n'
            + base64.b64encode(b'ED' + key_id + signature).decode() + '\n'
            + 'trusted comment: ' + trusted + '\n'
            + base64.b64encode(global_signature).decode() + '\n')


# ── commands ────────────────────────────────────────────────────────────────

def keygen(args):
    module, serialization = ed25519()
    if KEY.exists():
        sys.exit(f'make-ota: {KEY} already exists; consoles trust its public key. Move it aside '
                 'deliberately to rotate (old consoles then need a reflash or a release signed by the old key).')
    private = module.Ed25519PrivateKey.generate()
    seed = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption())
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key_id = os.urandom(8)
    write_secret(KEY, key_id, seed, public)
    OTA.mkdir(exist_ok=True)
    (OTA / 'minisign.pub').write_text('untrusted comment: Spawn Point OTA public key '
                                      + key_id[::-1].hex().upper() + '\n' + public_line(key_id, public) + '\n')
    print(f'secret key: {KEY} (0600; back it up offline, never commit it)')
    print(f'public key: {OTA / "minisign.pub"} (baked into the next ISO build)')


def channel(args):
    if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+', args.repo):
        sys.exit('make-ota: expected OWNER/REPO')
    OTA.mkdir(exist_ok=True)
    (OTA / 'channel.conf').write_text(
        '# Spawn Point OTA channel, baked into the ISO and every bundle.\n'
        '# /etc/spawn-point/update.conf on a console can override it.\n'
        f'POINT_FEED_URL="https://github.com/{args.repo}/releases/latest/download/{MANIFEST}"\n'
        f'POINT_DEV_FEED_URL="https://github.com/{args.repo}/releases/download/dev/{MANIFEST}"\n')
    print(f'channel: github.com/{args.repo} latest release')


def build(args):
    key_path = pathlib.Path(args.key).expanduser()
    key_id, seed = read_secret(key_path)
    module, serialization = ed25519()
    public = module.Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    baked = (OTA / 'minisign.pub').read_text().splitlines()[1] if (OTA / 'minisign.pub').is_file() else ''
    if baked != public_line(key_id, public):
        sys.exit('make-ota: this key is not the one in ota/minisign.pub; consoles would reject the release')
    dev = args.channel == 'dev'
    current = dev_version(time.strftime('%Y%m%d%H%M', time.gmtime())) if dev else version()
    name = f'spawn-point-{current}.tar.xz'
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='spawn-ota-') as temp:
        tree = pathlib.Path(temp) / 'tree'
        release = build_tree(tree, current, args.channel)
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w:xz', format=tarfile.PAX_FORMAT) as tar:
            def add(arcname, data, mode):
                info = tarfile.TarInfo(arcname)
                info.size, info.mode, info.mtime = len(data), mode, 0
                tar.addfile(info, io.BytesIO(data))
            add('release.json', json.dumps(release, indent=2, sort_keys=True).encode() + b'\n', 0o644)
            hook = OTA / 'post-install.sh'
            if hook.is_file():
                add('post-install.sh', hook.read_bytes(), 0o755)
            for rel, meta in release['files'].items():
                add('files/' + rel, (tree / rel).read_bytes(), meta['mode'])
    bundle = archive.getvalue()
    (OUT / name).write_bytes(bundle)
    url = f'{args.base_url.rstrip("/")}/{name}' if args.base_url else name
    if args.repo:
        url = f'https://github.com/{args.repo}/releases/download/{"dev" if dev else "v" + current}/{name}'
    manifest = json.dumps({'version': current, 'channel': args.channel, 'url': url,
                           'sha256': hashlib.sha256(bundle).hexdigest(), 'size': len(bundle)}, indent=2) + '\n'
    (OUT / MANIFEST).write_text(manifest)
    (OUT / (MANIFEST + '.minisig')).write_text(
        sign(manifest.encode(), key_id, seed, f'Spawn Point {current} {hashlib.sha256(bundle).hexdigest()}'))
    print(f'Spawn Point {current}: {len(release["files"])} files, {len(bundle)} bytes')
    for item in (name, MANIFEST, MANIFEST + '.minisig'):
        print(f'  {OUT / item}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('keygen')
    c = commands.add_parser('channel')
    c.add_argument('repo')
    b = commands.add_parser('build')
    b.add_argument('--key', default=str(KEY))
    b.add_argument('--repo', help='OWNER/REPO: absolute bundle URL for the v<version> release')
    b.add_argument('--base-url', help='https base URL the bundle is served from')
    b.add_argument('--channel', choices=('main', 'dev'), default='main')
    args = parser.parse_args()
    {'keygen': keygen, 'channel': channel, 'build': build}[args.command](args)


if __name__ == '__main__':
    main()
