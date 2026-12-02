"""Install the embedded payload with buffered copies and independent hashes.

Avoid kernel fast-copy/offload paths when reading archiso's compressed root.
An incomplete copy of a large ELF can keep its nominal length but contain zeros.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil


def digest(path):
    value = hashlib.sha256()
    with open(path, 'rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def stream_copy(src, dst):
    # Explicit read/write: no copy_file_range, reflink, sendfile or clone ioctl.
    with open(src, 'rb') as source, open(dst, 'wb') as target:
        shutil.copyfileobj(source, target, 1024 * 1024)
        target.flush()
        os.fsync(target.fileno())
    shutil.copystat(src, dst)
    return dst


def install_payload(source: Path, target: Path):
    expected = json.loads((source / 'payload-sha256.json').read_text())
    for relative, checksum in expected.items():
        if digest(source / relative) != checksum:
            raise RuntimeError(f'Embedded Spawn payload failed checksum: {relative}')
    for entry in ('etc', 'usr', 'opt'):
        shutil.copytree(source / entry, target / entry, dirs_exist_ok=True,
                        symlinks=True, copy_function=stream_copy)
    for relative, checksum in expected.items():
        if digest(target / relative) != checksum:
            raise RuntimeError(f'Installed Spawn payload failed checksum: {relative}')
    # Keep an owner-verifiable manifest with the installed application.
    shutil.copyfile(source / 'payload-sha256.json', target / 'usr/local/share/spawn-kiosk/payload-sha256.json')


def _keyfile_string(value):
    # GKeyFile string escaping: backslash, control characters, a leading space.
    out = value.replace('\\', '\\\\').replace('\n', '\\n').replace('\t', '\\t').replace('\r', '\\r')
    return '\\s' + out[1:] if out.startswith(' ') else out


def _keyfile_ssid(ssid):
    raw = ssid.encode()
    # NetworkManager reads digits-and-semicolons as a byte list, so anything
    # that could be mistaken for one, or needs escaping, is written as bytes.
    plain = all(0x20 <= b < 0x7f for b in raw) and b';' not in raw and b'\\' not in raw \
        and raw == raw.strip() and not raw.isdigit()
    return ssid if plain else ''.join(f'{b};' for b in raw)


def install_wifi(record: Path, target: Path):
    """Turn the installer's Wi-Fi choice into a root-only NetworkManager profile."""
    import re
    import uuid
    choice = json.loads(record.read_text())
    ssid, security = choice['ssid'], choice.get('security', 'psk')
    if not ssid or security not in ('psk', 'open'):
        raise RuntimeError(f'Unsupported Wi-Fi record (security={security!r})')
    lines = ['[connection]', f'id={_keyfile_string(ssid)}', f'uuid={uuid.uuid4()}', 'type=wifi',
             'autoconnect=true', 'autoconnect-priority=10', '',
             '[wifi]', 'mode=infrastructure', f'ssid={_keyfile_ssid(ssid)}']
    if choice.get('hidden'):
        lines.append('hidden=true')
    if security == 'psk':
        lines += ['', '[wifi-security]', 'key-mgmt=wpa-psk', f'psk={_keyfile_string(choice["passphrase"])}']
    lines += ['', '[ipv4]', 'method=auto', '', '[ipv6]', 'method=auto', '']
    directory = target / 'etc/NetworkManager/system-connections'
    directory.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[^A-Za-z0-9._-]', '_', ssid)[:48] or 'wifi'
    path = directory / f'spawn-wifi-{name}.nmconnection'
    # NetworkManager ignores profiles readable by anyone but root.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as file:
        file.write('\n'.join(lines))
        file.flush()
        os.fsync(file.fileno())
    os.chmod(path, 0o600)
    return path
