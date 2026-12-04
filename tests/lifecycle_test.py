"""Factory reset, Spawn/system updates and boot-health rollback against a fake root.

Host-safe by construction (docs/agent-contracts.md rule 1):
- The helpers only ever run as this (non-root) user. As non-root they refuse to
  do anything unless given a complete stub seam; as root they refuse a seam.
- Every external tool (btrfs, snapper, pacman, checkupdates, systemctl,
  loginctl, mount, umount, findmnt, chroot, curl, setpriv, sync) resolves to a
  logging stub in a temp dir. Before any scenario runs, this test asserts the
  helper's own seam-check reports every tool inside that stub dir, and that the
  helper refuses to run without the seam.
- The btrfs top level, the ESP and the running root are plain temp dirs.
- The polkit rule is evaluated by node against a simulated polkit object.
"""
import ast
import base64
import hashlib
import io
import json
import os
import pathlib
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse

REPO = pathlib.Path(__file__).resolve().parents[1]
LIB = REPO / 'overlay/usr/local/lib/spawn-kiosk'
UPDATE, RESET = LIB / 'spawn-update', LIB / 'factory-reset'
RULES = REPO / 'overlay/etc/polkit-1/rules.d'
UNITS = REPO / 'overlay/etc/systemd/system'

if os.geteuid() == 0:
    sys.exit('lifecycle_test: refusing to run as root (the helpers would use the real tools)')


def constant(name):
    tree = ast.parse(UPDATE.read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == name:
            return ast.literal_eval(node.value)
    raise AssertionError(f'{name} not found')


def tools():
    return constant('TOOLS')


STUB = r'''
import hashlib, json, os, shutil, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
fake = os.environ['SPAWN_LIFECYCLE_ROOT']
with open(os.environ['STUB_LOG'], 'a') as log:
    log.write(json.dumps({'tool': name, 'args': args}) + '\n')
sc = json.load(open(os.environ['STUB_SCENARIO']))
def inside(path):
    real = os.path.realpath(path)
    assert real.startswith(os.path.realpath(fake) + os.sep), f'stub {name} touched {path} outside the fake root'
    return real
def snapshot(src, dst):
    shutil.copytree(inside(src), dst, symlinks=True)
    for d, dirs, files in os.walk(dst):          # nested subvolumes are not part of a snapshot
        for sub in list(dirs):
            p = os.path.join(d, sub)
            if os.path.exists(os.path.join(p, '.subvol')):
                shutil.rmtree(p); os.mkdir(p); dirs.remove(sub)
    if os.path.exists(os.path.join(dst, '.ro')):
        os.unlink(os.path.join(dst, '.ro'))
if name == 'btrfs':
    if args[:2] == ['subvolume', 'show']:
        sys.exit(0 if os.path.isfile(os.path.join(inside(args[2]), '.subvol')) else 1)
    if args[:2] == ['subvolume', 'snapshot']:
        snapshot(args[2], args[3]); sys.exit(0)
    if args[:2] == ['subvolume', 'delete']:
        shutil.rmtree(inside(args[-1])); sys.exit(0)
    if args[:2] == ['subvolume', 'create']:
        os.mkdir(args[2]); open(os.path.join(inside(args[2]), '.subvol'), 'w').close(); sys.exit(0)
    if args[:3] == ['property', 'get', '-ts']:
        print('ro=true' if os.path.exists(os.path.join(inside(args[3]), '.ro')) else 'ro=false'); sys.exit(0)
    sys.exit(f'btrfs stub: unexpected {args}')
if name == 'snapper':
    if args == ['--csvout', 'list-configs']:
        print('config,subvolume'); print('root,/'); sys.exit(0)
    if args[:3] == ['-c', 'root', 'create'] and '--print-number' in args:
        print(sc.get('snapper_number', 41)); sys.exit(0)
    if args[:3] == ['-c', 'root', 'create']:
        sys.exit(0)
    sys.exit(f'snapper stub: unexpected {args}')
if name == 'checkupdates':
    c = sc.get('checkupdates', {'rc': 2, 'out': ''}); print(c['out'], end=''); sys.exit(c['rc'])
if name == 'pacman':
    # Omarchy's guard hook refuses an unmarked upgrade; keyrings come first.
    assert os.environ.get('OMARCHY_UPDATE_PACMAN') == '1', 'pacman without the Omarchy update marker'
    if args == ['-Sy', '--needed', '--noconfirm', 'archlinux-keyring', 'omarchy-keyring']:
        sys.exit(0)
    assert args == ['-Su', '--noconfirm'], args
    sys.exit(sc.get('pacman_rc', 0))
if name == 'systemctl':
    if 'is-active' in args:
        if args[-1] == 'spawn-app.service':
            print(sc.get('spawn_active', 'active')); sys.exit(0 if sc.get('spawn_active', 'active') == 'active' else 3)
        sys.exit(3)
    if args and args[0] in ('reboot', 'mask', 'unmask', 'start', 'restart', 'daemon-reload') or '--user' in args:
        sys.exit(0)
    sys.exit(f'systemctl stub: unexpected {args}')
if name == 'loginctl':
    if args[0] == 'show-user':
        print('c1'); sys.exit(0)
    print(sc.get('session_active', 'yes')); sys.exit(0)
if name in ('mount', 'umount', 'sync'):
    sys.exit(0)
if name == 'findmnt':
    if args[:2] == ['-no', 'FSTYPE']: print('btrfs')
    elif args[:2] == ['-no', 'OPTIONS']: print('rw,noatime,compress=zstd:3,subvolid=256,subvol=/@')
    elif args[:2] == ['-no', 'SOURCE']: print('/dev/vda2[/@]')
    else: sys.exit(1)                             # nothing is "mounted"
    sys.exit(0)
if name == 'chroot':
    root, command = inside(args[0]), args[1:]
    assert command == ['/usr/bin/limine-update'], command
    esp = os.path.join(fake, 'esp')
    kernel = open(os.path.join(root, 'etc/kernel-version')).read()
    uki = os.path.join(esp, 'EFI/Linux/omarchy_linux.efi')
    with open(uki, 'w') as f:
        f.write('UKI built for ' + kernel)
    if sc.get('chroot_rc', 0):
        with open(os.path.join(esp, 'limine.conf'), 'w') as f:
            f.write('half-written\n')
        sys.exit(sc['chroot_rc'])
    digest = hashlib.blake2b(open(uki, 'rb').read()).hexdigest()
    mid = open(os.path.join(root, 'etc/machine-id')).read().strip()
    with open(os.path.join(esp, 'limine.conf'), 'w') as f:
        f.write(f'timeout: 3\n/Omarchy\n  comment: machine-id={mid}\n  //linux\n    protocol: efi\n'
                f'    path: boot():/EFI/Linux/omarchy_linux.efi#{digest}\n')
    sys.exit(0)
if name == 'curl':
    out, url = args[args.index('--output') + 1], args[-1]
    src = sc.get('urls', {}).get(url)
    if not src:
        sys.exit(22)
    shutil.copyfile(src, inside(os.path.dirname(out)) + '/' + os.path.basename(out)); sys.exit(0)
if name == 'minisign':
    # A test signature is 'sig:' + sha256(message) under the test public key.
    assert args[:2] == ['-V', '-q'], args
    pub, msg, sig = (inside(args[args.index(f) + 1]) for f in ('-p', '-m', '-x'))
    good = open(pub).read() == 'test-pub\n' and open(sig).read() == 'sig:' + hashlib.sha256(open(msg, 'rb').read()).hexdigest()
    sys.exit(0 if good else 1)
if name == 'bash':
    hook = inside(args[0])
    with open(os.path.join(fake, 'hook-ran'), 'a') as f:
        f.write(open(hook).read())
    sys.exit(0)
if name == 'setpriv':
    rest = args[args.index('--') + 1:]
    if os.path.basename(rest[0]) == 'systemctl':
        # systemctl --user as the kiosk account, over its own session bus.
        assert os.path.dirname(rest[0]) == os.path.dirname(os.path.abspath(sys.argv[0])), rest
        assert rest[1] == '--user' and '--reuid=1001' in args, args
        assert os.environ.get('DBUS_SESSION_BUS_ADDRESS') == 'unix:path=/run/user/1001/bus', os.environ
        os.execv(rest[0], rest)
    inside(rest[0])
    os.execv(rest[0], rest)
sys.exit(f'stub {name}: unexpected {args}')
'''


def asar(version, extra=None):
    files = {'package.json': json.dumps({'name': '@spawn/desktop', 'version': version}).encode()}
    files.update(extra or {})
    header, blob, offset = {'files': {}}, b'', 0
    for name, data in files.items():
        header['files'][name] = {'size': len(data), 'offset': str(offset)}
        blob += data
        offset += len(data)
    text = json.dumps(header).encode()
    padded = text + b'\0' * (-len(text) % 4)
    return struct.pack('<4I', 4, len(padded) + 8, len(padded) + 4, len(text)) + padded + blob


def spawn_tree(path, version):
    (path / 'resources').mkdir(parents=True)
    (path / 'resources/app.asar').write_bytes(asar(version))
    (path / 'spawn-desktop').write_text(f'electron {version}\n')
    (path / 'chrome-sandbox').write_text('sandbox\n')
    (path / 'spawn-desktop.desktop').write_text('[Desktop Entry]\nStartupWMClass=Spawn\n')


def fake_appimage(path, version, package_type=False):
    """A stand-in AppImage: on --appimage-extract it writes squashfs-root/."""
    blob = asar(version).hex()
    path.write_text(f'''#!{sys.executable} -IB
import os, sys
assert sys.argv[1:] == ['--appimage-extract'], sys.argv
r = 'squashfs-root'
os.makedirs(r + '/resources')
open(r + '/resources/app.asar', 'wb').write(bytes.fromhex('{blob}'))
open(r + '/spawn-desktop', 'w').write('electron {version}\\n')
open(r + '/chrome-sandbox', 'w').write('sandbox\\n')
open(r + '/AppRun', 'w').write('#!/bin/sh\\n')
open(r + '/spawn-desktop.desktop', 'w').write('[Desktop Entry]\\nStartupWMClass=Spawn\\n')
{"open(r + '/resources/package-type', 'w').write('pacman')" if package_type else ''}
os.chmod(r + '/resources', 0o700)  # real AppImage extraction can leave directories 0700
os.chmod(r, 0o700)
''')
    path.chmod(0o755)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def subvol(path, ro=False):
    path.mkdir(parents=True, exist_ok=True)
    (path / '.subvol').touch()
    if ro:
        (path / '.ro').touch()


def profile(path, kind, name):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'[connection]\nid={name}\ntype={kind}\n')
    path.chmod(0o600)


def root_fs(path, marker, kernel):
    (path / 'etc').mkdir(parents=True, exist_ok=True)
    (path / 'etc/marker').write_text(marker)
    (path / 'etc/kernel-version').write_text(kernel)
    (path / 'etc/machine-id').write_text('0123456789abcdef0123456789abcdef\n')
    (path / 'etc/fstab').write_text('UUID=ABCD-1234  /boot  vfat  umask=0077  0 2\n')
    (path / 'usr/bin').mkdir(parents=True, exist_ok=True)
    (path / 'usr/bin/limine-update').write_text('#!/bin/sh\n')
    (path / 'usr/bin/limine-update').chmod(0o755)
    for d in ('proc', 'sys', 'dev', 'run', 'boot', 'swap', '.snapshots'):
        (path / d).mkdir(exist_ok=True)
    skel = path / 'var/lib/spawn-point/factory-home/spawn'
    (skel / '.config').mkdir(parents=True, exist_ok=True)
    (skel / '.config/mimeapps.list').write_text('[Default Applications]\n')


class World:
    def __init__(self, base, name, conf=''):
        self.fake = base / name
        self.sys, self.top, self.esp = self.fake / 'sys', self.fake / 'top', self.fake / 'esp'
        self.log, self.scenario_path = self.fake / 'stub.log', self.fake / 'scenario.json'
        self.bindir = base / 'bin'
        self.scenario = {}
        s = self.sys
        (s / 'proc/sys/kernel/random').mkdir(parents=True)
        (s / 'proc/sys/kernel/random/boot_id').write_text('boot-A\n')
        for d in ('var/tmp', 'run', 'var/lib/spawn-point/update'):
            (s / d).mkdir(parents=True, exist_ok=True)
        (s / 'etc/spawn-point').mkdir(parents=True)
        # Spawn's official feed is the default source; scenarios opt in to it.
        (s / 'etc/spawn-point/update.conf').write_text('SPAWN_FEED_URL=\n' + conf)
        nm = s / 'etc/NetworkManager/system-connections'
        profile(nm / 'spawn-wifi-Home.nmconnection', 'wifi', 'Home')
        profile(nm / 'Cafe.nmconnection', 'wifi', 'Cafe')
        profile(nm / 'Wired connection 1.nmconnection', 'ethernet', 'Wired')
        spawn_tree(s / 'opt/spawn', '0.7.49')
        # btrfs top level: running root, factory baseline, pre-update snapshot, homes.
        subvol(self.top / '@')
        root_fs(self.top / '@', 'current', 'kernel 7.2.9')
        subvol(self.top / '@/.snapshots')
        subvol(self.top / '@/.snapshots/41/snapshot', ro=True)
        root_fs(self.top / '@/.snapshots/41/snapshot', 'pre-update', 'kernel 7.2.8')
        subvol(self.top / '@/swap')
        (self.top / '@/swap/swapfile').write_text('swap')
        subvol(self.top / '@factory', ro=True)
        root_fs(self.top / '@factory', 'factory', 'kernel 7.1.0')
        fnm = self.top / '@factory/etc/NetworkManager/system-connections'
        profile(fnm / 'spawn-wifi-Installer.nmconnection', 'wifi', 'Installer')
        profile(fnm / 'Factory wired.nmconnection', 'ethernet', 'Factory wired')
        subvol(self.top / '@home')
        home = self.top / '@home/spawn'
        (home / '.config/@spawn/desktop').mkdir(parents=True)
        (home / '.config/@spawn/desktop/Cookies').write_text('signed in')
        (home / '.config/spawn-point').mkdir(parents=True)
        (home / '.config/spawn-point/controller.json').write_text('{"rumble": 0}')
        (home / 'junk.txt').write_text('changed after install')
        (self.esp / 'EFI/Linux').mkdir(parents=True)
        (self.esp / 'EFI/Linux/omarchy_linux.efi').write_text('UKI built for kernel 7.2.9')
        (self.esp / 'limine.conf').write_text('original limine.conf\n')
        self.save()

    def save(self):
        self.scenario_path.write_text(json.dumps(self.scenario))

    def run(self, helper, *args, seam=True):
        env = {'PATH': str(self.bindir), 'STUB_LOG': str(self.log), 'STUB_SCENARIO': str(self.scenario_path)}
        if seam:
            env.update({'SPAWN_LIFECYCLE_SEAM': str(self.bindir), 'SPAWN_LIFECYCLE_ROOT': str(self.fake)})
        return subprocess.run([sys.executable, '-I', '-B', str(helper), *args], env=env,
                              capture_output=True, text=True, timeout=120)

    def calls(self, tool=None):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [r for r in rows if tool is None or r['tool'] == tool]

    def reboots(self):
        return [c for c in self.calls('systemctl') if c['args'] == ['reboot']]

    def status(self, name):
        return json.loads((self.sys / f'run/spawn-point/{name}.json').read_text())

    def boot_into_new_root(self, boot):
        """The next boot: the running root becomes whatever top/@ now is."""
        self.sys.rename(self.fake / f'sys-before-{boot}')
        shutil.copytree(self.top / '@', self.sys, symlinks=True)
        (self.sys / 'proc/sys/kernel/random').mkdir(parents=True, exist_ok=True)
        (self.sys / 'proc/sys/kernel/random/boot_id').write_text(boot + '\n')
        conf = self.fake / f'sys-before-{boot}/etc/spawn-point/update.conf'
        (self.sys / 'etc/spawn-point').mkdir(parents=True, exist_ok=True)
        shutil.copy(conf, self.sys / 'etc/spawn-point/update.conf')
        (self.sys / 'var/tmp').mkdir(parents=True, exist_ok=True)


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def ok(result):
    if result.returncode != 0:
        states = {str(f): f.read_text() for f in base.glob('*/sys/run/spawn-point/*.json')}
        raise AssertionError((result.returncode, result.stdout, result.stderr, states))
    return result


base = pathlib.Path(tempfile.mkdtemp(prefix='spawn-lifecycle-test-'))
try:
    bindir = base / 'bin'
    bindir.mkdir()
    stub = bindir / 'stub.py'
    stub.write_text(f'#!{sys.executable} -IB\n' + STUB)
    stub.chmod(0o755)
    names = tools()
    for name in names:
        (bindir / name).symlink_to('stub.py')

    # ── fail closed: no seam, no action ─────────────────────────────────────
    w = World(base, 'closed')
    for helper, args in ((UPDATE, ['check']), (RESET, ['full']), (UPDATE, ['seam-check'])):
        r = w.run(helper, *args, seam=False)
        assert r.returncode != 0 and 'must run as root' in r.stderr, r
    assert not w.calls(), 'a helper reached a tool without the seam'
    r = w.run(UPDATE, 'check')
    assert r.returncode != 0 and 'must run as root' in r.stderr, 'ran with an incomplete seam (stub marker absent)'
    (bindir / '.spawn-lifecycle-stubs').touch()
    seam = json.loads(ok(w.run(UPDATE, 'seam-check')).stdout)
    assert seam['test'] is True and set(seam['tools']) == set(names)
    for name, path in seam['tools'].items():
        assert os.path.dirname(path) == str(bindir) and os.path.realpath(path) == str(stub), (name, path)
    assert not w.calls(), 'seam-check ran a tool'

    # ── factory reset: missing snapshot refuses ─────────────────────────────
    w = World(base, 'missing')
    shutil.rmtree(w.top / '@factory')
    r = w.run(RESET, 'full')
    assert r.returncode == 3, r
    st = w.status('factory-reset')
    assert st['state'] == 'refused' and 'no factory snapshot' in st['message'], st
    assert not w.reboots() and not [c for c in w.calls('btrfs') if c['args'][:2] == ['subvolume', 'snapshot']]
    assert (w.top / '@/etc/marker').read_text() == 'current'
    assert w.run(RESET, 'everything').returncode == 2
    # a writable "factory" snapshot is not trusted either
    w = World(base, 'writable')
    (w.top / '@factory/.ro').unlink()
    assert w.run(RESET, 'keep-wifi').returncode == 3 and 'read-only' in w.status('factory-reset')['message']

    # ── factory reset keep-wifi: profiles carried, boot rebuilt, one reboot ─
    w = World(base, 'keep')
    ok(w.run(RESET, 'keep-wifi'))
    assert w.status('factory-reset')['state'] == 'rebooting'
    assert len(w.reboots()) == 1
    assert (w.top / '@/etc/marker').read_text() == 'factory'
    olds = sorted(p.name for p in w.top.iterdir() if p.name.startswith('@spawn-old-'))
    assert len(olds) == 1 and (w.top / olds[0] / 'etc/marker').read_text() == 'current'
    assert not (w.top / '@spawn-next').exists()
    nm = w.top / '@/etc/NetworkManager/system-connections'
    assert sorted(p.name for p in nm.iterdir()) == ['Cafe.nmconnection', 'Factory wired.nmconnection',
                                                    'spawn-wifi-Home.nmconnection'], list(nm.iterdir())
    assert mode(nm / 'spawn-wifi-Home.nmconnection') == 0o600
    assert (nm / 'spawn-wifi-Home.nmconnection').read_text() == \
        (w.sys / 'etc/NetworkManager/system-connections/spawn-wifi-Home.nmconnection').read_text()
    assert (w.esp / 'EFI/Linux/omarchy_linux.efi').read_text() == 'UKI built for kernel 7.1.0'
    marker = json.loads((w.top / '@/var/lib/spawn-point/root-swap-pending.json').read_text())
    assert marker['reason'] == 'factory' and marker['mode'] == 'keep-wifi' and marker['old'] == olds[0]
    masked = [c['args'][-1] for c in w.calls('systemctl') if c['args'][:1] == ['mask']]
    assert 'limine-snapper-sync.service' in masked
    # first boot of the factory root
    w.boot_into_new_root('boot-F')
    ok(w.run(RESET, '--finish'))
    assert not (w.top / olds[0]).exists(), 'previous root not deleted'
    assert (w.top / '@/swap/.subvol').exists() and (w.top / '@/swap/swapfile').read_text() == 'swap'
    assert (w.top / '@/.snapshots/.subvol').exists() and os.listdir(w.top / '@/.snapshots') == ['.subvol']
    home = w.top / '@home/spawn'
    assert (home / '.config/mimeapps.list').exists(), 'factory skeleton not restored'
    assert (home / '.config/@spawn/desktop/Cookies').read_text() == 'signed in', 'Spawn sign-in lost'
    assert not (home / 'junk.txt').exists() and not (home / '.config/spawn-point').exists()
    assert not (w.sys / 'var/lib/spawn-point/root-swap-pending.json').exists()
    assert ok(w.run(RESET, '--finish')).stdout == ''  # idempotent: nothing left to do

    # ── factory reset full: no Wi-Fi, no sign-in ────────────────────────────
    w = World(base, 'full')
    ok(w.run(RESET, 'full'))
    nm = w.top / '@/etc/NetworkManager/system-connections'
    assert sorted(p.name for p in nm.iterdir()) == ['Factory wired.nmconnection']
    w.boot_into_new_root('boot-F')
    ok(w.run(RESET, '--finish'))
    assert not (w.top / '@home/spawn/.config/@spawn').exists()
    assert (w.top / '@home/spawn/.config/mimeapps.list').exists()

    # ── boot rebuild failure: ESP restored, nothing swapped, no reboot ──────
    w = World(base, 'espfail')
    w.scenario['chroot_rc'] = 1
    w.save()
    before = {p: (w.esp / p).read_bytes() for p in ('limine.conf', 'EFI/Linux/omarchy_linux.efi')}
    r = w.run(RESET, 'keep-wifi')
    assert r.returncode == 1 and w.status('factory-reset')['state'] == 'error', r
    assert {p: (w.esp / p).read_bytes() for p in before} == before, 'ESP not restored'
    assert (w.top / '@/etc/marker').read_text() == 'current' and not (w.top / '@spawn-next').exists()
    assert not any(p.name.startswith('@spawn-old-') for p in w.top.iterdir()) and not w.reboots()
    assert any(c['args'][:1] == ['unmask'] for c in w.calls('systemctl'))

    # ── Spawn updates ───────────────────────────────────────────────────────
    w = World(base, 'nosource')
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert st['spawn']['source'] == 'none' and st['spawn']['available'] is None
    assert st['spawn']['current'] == '0.7.49' and 'no update source configured' in st['message'], st
    assert st['system']['pending'] == 0 and st['state'] == 'idle' and not w.calls('curl')

    url = 'https://updates.example.invalid/spawn/manifest.json'
    conf = f'SPAWN_MANIFEST_URL="{url}"\nSPAWN_START_SECONDS=0.4\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n'
    fixtures = base / 'fixtures'
    fixtures.mkdir()

    def publish(world, version, sha=None, package_type=False, app_url=None):
        image = fixtures / f'Spawn-{version}{"-pt" if package_type else ""}.AppImage'
        digest = fake_appimage(image, version, package_type)
        manifest = fixtures / f'manifest-{version}.json'
        app = app_url or f'https://updates.example.invalid/spawn/Spawn-{version}.AppImage'
        manifest.write_text(json.dumps({'url': app, 'version': version, 'sha256': sha or digest}))
        world.scenario['urls'] = {url: str(manifest), app: str(image)}
        world.save()

    w = World(base, 'spawn', conf)
    publish(w, '0.7.50', sha='0' * 64)
    r = w.run(UPDATE, 'check')
    st = w.status('update')
    assert r.returncode == 1 and st['state'] == 'error' and 'checksum' in st['error'], (r, st)
    assert not (w.sys / 'opt/spawn.new').exists() and st['spawn']['staged'] is False
    assert (w.sys / 'var/lib/spawn-point/update/staging/Spawn.AppImage.rejected').exists()
    assert not w.calls('setpriv'), 'an unverified AppImage was executed'
    publish(w, '0.7.50', app_url='http://updates.example.invalid/Spawn.AppImage')
    assert w.run(UPDATE, 'check').returncode == 1 and 'https' in w.status('update')['error']
    publish(w, '0.7.50', package_type=True)
    assert w.run(UPDATE, 'check').returncode == 1 and 'package-type' in w.status('update')['error']
    assert not (w.sys / 'opt/spawn.new').exists()

    publish(w, '0.7.50')
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert st['spawn']['available'] == '0.7.50' and st['spawn']['staged'] is True, st
    new = w.sys / 'opt/spawn.new'
    assert mode(new / 'chrome-sandbox') == 0o4755 and mode(new / 'spawn-desktop') == 0o755
    assert mode(new) == 0o755 and mode(new / 'resources') == 0o755 and mode(new / 'resources/app.asar') & 0o444 == 0o444, \
        'the kiosk user must be able to read the new release'
    priv = [c['args'] for c in w.calls('setpriv') if '--reuid=65534' in c['args']][-1]
    assert priv[:4] == ['--reuid=65534', '--regid=65534', '--clear-groups', '--no-new-privs'], priv
    # OS updates/rollbacks must never erase the kiosk profile or browser caches.
    cache_canary = w.sys / 'home/spawn/.config/@spawn/desktop/Cache/preserved-test'
    cache_canary.parent.mkdir(parents=True, exist_ok=True)
    cache_canary.write_bytes(b'cached-game-state-test')
    staged_inode = os.stat(new).st_ino
    ok(w.run(UPDATE, 'apply'))
    live, prev = w.sys / 'opt/spawn', w.sys / 'opt/spawn.prev'
    assert os.stat(live).st_ino == staged_inode, 'not swapped by rename'
    assert b'"0.7.50"' in (live / 'resources/app.asar').read_bytes()
    assert b'"0.7.49"' in (prev / 'resources/app.asar').read_bytes() and not new.exists()
    assert w.status('update')['spawn']['current'] == '0.7.50'
    assert any('restart' in c['args'] for c in w.calls('systemctl'))
    # owner rollback swaps back and forth
    ok(w.run(UPDATE, 'rollback-spawn'))
    assert b'"0.7.49"' in (live / 'resources/app.asar').read_bytes()
    ok(w.run(UPDATE, 'rollback-spawn'))
    assert b'"0.7.50"' in (live / 'resources/app.asar').read_bytes()
    ok(w.run(UPDATE, 'check'))
    assert 'up to date' in w.status('update')['message']
    assert cache_canary.read_bytes() == b'cached-game-state-test', 'update/rollback erased app cache'
    # a release that never starts is swapped back out, and not offered again
    publish(w, '0.7.51')
    ok(w.run(UPDATE, 'check'))
    w.scenario['spawn_active'] = 'failed'
    w.save()
    r = w.run(UPDATE, 'apply')
    assert r.returncode == 1 and 'did not start' in w.status('update')['error'], r
    assert b'"0.7.50"' in (live / 'resources/app.asar').read_bytes(), 'failed release left live'
    assert b'"0.7.51"' in (w.sys / 'opt/spawn.failed/resources/app.asar').read_bytes()
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert 'failed to start earlier' in st['message'] and not st['spawn']['staged'], st

    # ── Spawn's official feed (latest-linux.yml, SHA-512) ───────────────────
    feed = 'https://spawnfile.io/desktop/releases/latest-linux.yml'
    assert constant('SPAWN_FEED') == feed and "'SPAWN_FEED_URL': SPAWN_FEED" in UPDATE.read_text(), 'consoles must follow Spawn\'s feed by default'
    w = World(base, 'feed', f'SPAWN_FEED_URL={feed}\nSPAWN_START_SECONDS=0.4\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n')

    def feed_publish(world, version, sha512=None, name=None):
        image = fixtures / f'Spawn-{version}-feed.AppImage'
        fake_appimage(image, version)
        digest = base64.b64encode(sha512 or hashlib.sha512(image.read_bytes()).digest()).decode()
        name = name or f'Spawn-{version}.AppImage'
        yml = fixtures / f'latest-linux-{version}.yml'
        yml.write_text(f"version: {version}\nfiles:\n  - url: {name}\n    sha512: {digest}\n    size: 1\n"
                       f"    blockMapSize: 2\n  - url: Spawn-{version}.deb\n    sha512: {base64.b64encode(bytes(64)).decode()}\n"
                       f"    size: 3\npath: {name}\nsha512: {digest}\nreleaseDate: '2026-11-30T22:11:22.770Z'\n")
        world.scenario['urls'] = {feed: str(yml), urllib.parse.urljoin(feed, name): str(image)}
        world.save()

    feed_publish(w, '0.7.122', sha512=bytes(64))
    r = w.run(UPDATE, 'check')
    assert r.returncode == 1 and 'checksum' in w.status('update')['error'], r
    assert not w.calls('setpriv'), 'an unverified AppImage was executed'
    feed_publish(w, '0.7.122', name='https://elsewhere.example.invalid/Spawn-0.7.122.AppImage')
    assert w.run(UPDATE, 'check').returncode == 1 and 'outside' in w.status('update')['error']
    feed_publish(w, '0.7.122')
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert st['spawn']['source'] == 'official' and st['spawn']['staged'] and st['spawn']['available'] == '0.7.122', st
    ok(w.run(UPDATE, 'apply'))
    assert b'"0.7.122"' in (w.sys / 'opt/spawn/resources/app.asar').read_bytes()

    # ── Spawn Point releases: signed channel, bundle, one snapshot ──────────
    point_url = 'https://github.com/example/spawn-point/releases/latest/download/spawn-point-ota.json'
    dev_url = 'https://github.com/example/spawn-point/releases/download/dev/spawn-point-ota.json'
    OTA = 'usr/local/share/spawn-kiosk/ota'
    old_files = {'usr/local/bin/spawn-thing': b'old thing\n', 'usr/local/share/spawn-kiosk/stale.txt': b'stale\n'}

    def bake_point(root):
        ota = root / OTA
        ota.mkdir(parents=True, exist_ok=True)
        (ota / 'minisign.pub').write_text('test-pub\n')
        (ota / 'channel.conf').write_text(f'# baked\nPOINT_FEED_URL="{point_url}"\nPOINT_DEV_FEED_URL="{dev_url}"\n')
        for rel, data in old_files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
        (ota / 'release.json').write_text(json.dumps({'version': '1.0.0', 'files': {
            rel: {'sha256': hashlib.sha256(d).hexdigest(), 'mode': 0o644} for rel, d in old_files.items()}}))

    def point_publish(world, version, files, sign=True, extra=(), release_version=None, hook=None, tamper=False,
                      channel=None, bundle_channel=None):
        """channel: 'dev' serves on the dev feed (and names it); None is an old-style main release."""
        feed = dev_url if channel == 'dev' else point_url
        bundle = fixtures / f'point-{world.fake.name}-{version}.tar.xz'
        release = {'version': release_version or version, **({'channel': bundle_channel or channel} if channel else {}),
                   'files': {rel: {'sha256': hashlib.sha256(d).hexdigest(), 'mode': m} for rel, (d, m) in files.items()}}
        with tarfile.open(bundle, 'w:xz') as tar:
            def add(name, data, mode=0o644, kind=tarfile.REGTYPE, link=''):
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.type, info.linkname = len(data), mode, kind, link
                tar.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
            add('release.json', json.dumps(release).encode())
            if hook:
                add('post-install.sh', hook.encode(), 0o755)
            for rel, (d, m) in files.items():
                add('files/' + rel, d + b'x' if tamper else d, m)
            for entry in extra:
                add(*entry)
        name = f'spawn-point-{version}.tar.xz'
        manifest = fixtures / f'point-{world.fake.name}-{version}.json'
        manifest.write_text(json.dumps({'version': version, 'url': name, **({'channel': channel} if channel else {}),
                                        'sha256': hashlib.sha256(bundle.read_bytes()).hexdigest()}))
        sig = fixtures / (manifest.name + '.minisig')
        sig.write_text('sig:' + hashlib.sha256(manifest.read_bytes()).hexdigest() if sign else 'sig:forged')
        world.scenario.setdefault('urls', {}).update({feed: str(manifest), feed + '.minisig': str(sig),
                                                      urllib.parse.urljoin(feed, name): str(bundle)})
        world.save()

    w = World(base, 'point', 'HEALTH_TIMEOUT_MINUTES=0.01\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n')
    bake_point(w.sys)
    new_files = {'usr/local/bin/spawn-thing': (b'new thing\n', 0o755),
                 'etc/systemd/system/spawn-new.service': (b'[Unit]\n', 0o644)}
    point_publish(w, '1.1.0', new_files, sign=False)
    r = w.run(UPDATE, 'check')
    st = w.status('update')
    assert r.returncode == 1 and 'not signed' in st['error'] and not st['point']['staged'], st
    assert not [c for c in w.calls('curl') if c['args'][-1].endswith('.tar.xz')], 'fetched a bundle from an unsigned manifest'
    for files, extra, kw, why in (
            (new_files, (), {'tamper': True}, 'altered'),
            ({**new_files, 'etc/shadow': (b'x', 0o644)}, (), {}, 'outside its area'),
            (new_files, [('files/usr/local/bin/link', b'', 0o777, tarfile.SYMTYPE, '/etc/shadow')], {}, 'unsafe entry'),
            (new_files, [('../escape', b'x')], {}, 'unsafe entry'),
            ({'usr/local/bin/spawn-thing': (b'x', 0o4755)}, (), {}, 'unsafe mode'),
            (new_files, (), {'release_version': '1.2.0'}, 'not release 1.1.0')):
        point_publish(w, '1.1.0', files, extra=extra, **kw)
        r = w.run(UPDATE, 'check')
        assert r.returncode == 1 and why in w.status('update')['error'], (why, w.status('update'))
        assert not (w.sys / 'var/lib/spawn-point/update/point-staged.json').exists(), why
    assert not (w.sys / 'etc/shadow').exists() and not (w.fake / 'escape').exists()
    ok(w.run(UPDATE, 'apply'))  # nothing staged: nothing changes
    assert (w.sys / 'usr/local/bin/spawn-thing').read_bytes() == b'old thing\n' and not w.calls('snapper')
    point_publish(w, '1.1.0', new_files, hook='echo migrated\n')
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert st['point'] == {'current': '1.0.0', 'available': '1.1.0', 'staged': True, 'source': 'signed',
                           'channel': 'main', 'installed_channel': 'main'}, st
    ok(w.run(UPDATE, 'apply'))
    thing = w.sys / 'usr/local/bin/spawn-thing'
    assert thing.read_bytes() == b'new thing\n' and mode(thing) == 0o755
    assert (w.sys / 'etc/systemd/system/spawn-new.service').read_bytes() == b'[Unit]\n'
    assert not (w.sys / 'usr/local/share/spawn-kiosk/stale.txt').exists(), 'a file the new release dropped lingers'
    assert json.loads((w.sys / OTA / 'release.json').read_text())['version'] == '1.1.0'
    assert (w.fake / 'hook-ran').read_text() == 'echo migrated\n'
    order = [c['tool'] for c in w.calls() if c['tool'] in ('snapper', 'bash', 'pacman')]
    assert order == ['snapper', 'snapper', 'bash', 'snapper'], order  # list-configs, pre, hook, post
    health = json.loads((w.sys / 'var/lib/spawn-point/update/health-pending.json').read_text())
    assert health['point_version'] == '1.1.0' and health['upgrade_set'] is None, health
    st = w.status('update')
    assert st['system']['rebootRequired'] and st['point']['current'] == '1.1.0' and 'restart to finish' in st['message'], st
    ok(w.run(UPDATE, 'check'))
    assert 'Spawn Point 1.1.0 is up to date' in w.status('update')['message']
    point_publish(w, '1.0.5', new_files)  # an older signed manifest replayed is not a downgrade
    ok(w.run(UPDATE, 'check'))
    assert 'up to date' in w.status('update')['message'] and not w.status('update')['point']['staged']
    # the console doesn't come back after the update: roll back, and hold that release
    (w.sys / 'proc/sys/kernel/random/boot_id').write_text('boot-B\n')
    w.scenario['spawn_active'] = 'failed'
    w.save()
    ok(w.run(UPDATE, 'health'))
    assert len(w.reboots()) == 1 and (w.top / '@/etc/marker').read_text() == 'pre-update'
    hold = json.loads((w.top / '@/var/lib/spawn-point/update/system-hold.json').read_text())
    assert hold['point_version'] == '1.1.0', hold
    w.boot_into_new_root('boot-R')
    bake_point(w.sys)
    w.scenario['spawn_active'] = 'active'
    point_publish(w, '1.1.0', new_files)
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert 'rolled back' in st['message'] and not st['point']['staged'] and st['point'].get('held'), st
    point_publish(w, '1.1.1', new_files)
    ok(w.run(UPDATE, 'check'))
    assert w.status('update')['point']['staged'] is True

    # ── developer setting: the dev branch and back ──────────────────────────
    w = World(base, 'branch', 'HEALTH_TIMEOUT_MINUTES=0.01\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n')
    bake_point(w.sys)
    release = lambda: json.loads((w.sys / OTA / 'release.json').read_text())
    point_publish(w, '1.1.0', new_files, channel='main')
    dev_files = {**new_files, 'usr/local/share/spawn-kiosk/dev-only.qml': (b'native ui\n', 0o644)}
    point_publish(w, '1.2.0-dev.202612041200', dev_files, channel='dev')
    ok(w.run(UPDATE, 'check'))
    assert w.status('update')['point']['available'] == '1.1.0', 'main follows main'
    assert w.run(UPDATE, 'set', 'channel-beta').returncode == 2
    ok(w.run(UPDATE, 'set', 'channel-dev'))  # chooses dev, then checks it
    assert json.loads((w.sys / 'var/lib/spawn-point/update-prefs.json').read_text()) == {'channel': 'dev'}
    st = w.status('update')
    assert st['point']['channel'] == 'dev' and st['point']['available'] == '1.2.0-dev.202612041200' and st['point']['staged'], st
    ok(w.run(UPDATE, 'apply'))
    assert release()['version'] == '1.2.0-dev.202612041200' and release()['channel'] == 'dev'
    assert (w.sys / 'usr/local/share/spawn-kiosk/dev-only.qml').exists()
    # within dev: newer dev builds install, older ones are never replayed
    point_publish(w, '1.2.0-dev.202612031200', dev_files, channel='dev')
    ok(w.run(UPDATE, 'check'))
    assert 'up to date' in w.status('update')['message'] and not w.status('update')['point']['staged']
    point_publish(w, '1.2.0-dev.202612041300', dev_files, channel='dev')
    ok(w.run(UPDATE, 'check'))
    assert w.status('update')['point']['available'] == '1.2.0-dev.202612041300'
    # a feed serving the other branch's release, or a bundle naming another branch, is refused
    point_publish(w, '1.2.0-dev.202612041400', dev_files, channel='dev')
    w.scenario['urls'][dev_url] = w.scenario['urls'][point_url]
    w.scenario['urls'][dev_url + '.minisig'] = w.scenario['urls'][point_url + '.minisig']
    w.save()
    assert w.run(UPDATE, 'check').returncode == 1 and 'served a main release' in w.status('update')['error']
    point_publish(w, '1.2.0-dev.202612041500', dev_files, channel='dev', bundle_channel='main')
    assert w.run(UPDATE, 'check').returncode == 1 and 'not a dev release' in w.status('update')['error']
    # back to main: its release installs although its version is lower, and dev-only files go
    ok(w.run(UPDATE, 'set', 'channel-main'))
    st = w.status('update')
    assert st['point']['available'] == '1.1.0' and st['point']['staged'] and st['point']['installed_channel'] == 'dev', st
    ok(w.run(UPDATE, 'apply'))
    assert release()['version'] == '1.1.0' and release()['channel'] == 'main'
    assert not (w.sys / 'usr/local/share/spawn-kiosk/dev-only.qml').exists()
    ok(w.run(UPDATE, 'check'))
    assert 'Spawn Point 1.1.0 is up to date' in w.status('update')['message']
    # a dev bundle staged before switching back is never installed on main
    point_publish(w, '1.2.0-dev.202612041600', dev_files, channel='dev')
    ok(w.run(UPDATE, 'set', 'channel-dev'))
    assert w.status('update')['point']['staged']
    ok(w.run(UPDATE, 'set', 'download-off'))
    (w.sys / 'var/lib/spawn-point/update-prefs.json').write_text(json.dumps({'channel': 'main', 'download': False}))
    point_publish(w, '1.1.0', new_files, channel='main')
    ok(w.run(UPDATE, 'apply'))
    assert release()['version'] == '1.1.0' and release()['channel'] == 'main'

    # Spawn Point lands, then pacman fails: the status still says what was installed.
    w = World(base, 'pointpac', 'HEALTH_TIMEOUT_MINUTES=0.01\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n')
    bake_point(w.sys)
    w.scenario.update({'checkupdates': {'rc': 0, 'out': 'mesa 26.0.1-1 -> 26.0.2-1\n'}, 'pacman_rc': 1})
    point_publish(w, '1.1.0', new_files)
    ok(w.run(UPDATE, 'check'))
    r = w.run(UPDATE, 'apply')
    st = w.status('update')
    assert r.returncode == 1 and 'pacman upgrade failed' in st['error'], (r, st)
    assert st['point']['current'] == '1.1.0' and not st['point']['staged'], st
    assert 'Spawn Point 1.1.0 installed' in st['message'] and st['system']['rebootRequired'], st

    # ── system update, then boot health ─────────────────────────────────────
    sysconf = 'HEALTH_TIMEOUT_MINUTES=0.01\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n'
    pending = {'rc': 0, 'out': 'linux-omarchy 7.2.8-1 -> 7.2.9-1\nmesa 26.0.1-1 -> 26.0.2-1\n'}
    w = World(base, 'system', sysconf)
    w.scenario['checkupdates'] = pending
    w.save()
    ok(w.run(UPDATE, 'check'))
    assert w.status('update')['system']['pending'] == 2
    ok(w.run(UPDATE, 'apply'))
    order = [c['tool'] for c in w.calls() if c['tool'] in ('snapper', 'pacman')]
    assert order == ['snapper', 'snapper', 'pacman', 'pacman', 'snapper'], order  # list-configs, pre, keyrings, -Su, post
    pre = [c['args'] for c in w.calls('snapper') if '--print-number' in c['args']][0]
    assert '--type' in pre and pre[pre.index('--type') + 1] == 'pre'
    health = json.loads((w.sys / 'var/lib/spawn-point/update/health-pending.json').read_text())
    assert health['pre'] == 41 and health['update_boot_id'] == 'boot-A'
    assert w.status('update')['system']['rebootRequired'] is True
    # same boot as the update: not judged yet
    ok(w.run(UPDATE, 'health'))
    assert not w.reboots()
    # the update boot never reaches the Spawn session: roll back
    (w.sys / 'proc/sys/kernel/random/boot_id').write_text('boot-B\n')
    w.scenario['spawn_active'] = 'failed'
    w.save()
    ok(w.run(UPDATE, 'health'))
    assert len(w.reboots()) == 1
    assert (w.top / '@/etc/marker').read_text() == 'pre-update'
    assert (w.esp / 'EFI/Linux/omarchy_linux.efi').read_text() == 'UKI built for kernel 7.2.8'
    hold = json.loads((w.top / '@/var/lib/spawn-point/update/system-hold.json').read_text())
    assert hold['from_snapshot'] == 41 and hold['upgrade_set'] == health['upgrade_set']
    assert not (w.top / '@/var/lib/spawn-point/update/health-pending.json').exists()
    assert (w.top / '@/etc/NetworkManager/system-connections/Cafe.nmconnection').exists()
    assert json.loads((w.sys / 'var/lib/spawn-point/update/health-pending.json').read_text())['rollback_attempted']
    # once only: the same marker on any later boot never rolls back again
    snaps = len([c for c in w.calls('btrfs') if c['args'][:2] == ['subvolume', 'snapshot']])
    (w.sys / 'proc/sys/kernel/random/boot_id').write_text('boot-C\n')
    r = w.run(UPDATE, 'health')
    assert r.returncode == 1 and len(w.reboots()) == 1
    assert len([c for c in w.calls('btrfs') if c['args'][:2] == ['subvolume', 'snapshot']]) == snaps
    assert 'did not complete' in w.status('update')['error']
    # next boot lands in the restored root: finish moves snapshots and swap
    old = [p.name for p in w.top.iterdir() if p.name.startswith('@spawn-old-')][0]
    w.boot_into_new_root('boot-R')
    ok(w.run(RESET, '--finish'))
    assert (w.top / '@/.snapshots/41/snapshot/etc/marker').read_text() == 'pre-update', 'snapper history lost'
    assert (w.top / '@/swap/swapfile').exists() and not (w.top / old).exists()
    assert (w.top / '@home/spawn/junk.txt').exists(), 'a rollback must not reset the kiosk home'
    # the restored root carries no health marker, so nothing can loop
    w.scenario['spawn_active'] = 'failed'
    w.save()
    ok(w.run(UPDATE, 'health'))
    assert len(w.reboots()) == 1
    # and the same package set is held, not reinstalled next week
    calls_before = len(w.calls('pacman'))
    r = w.run(UPDATE, 'auto')
    st = w.status('update')
    assert r.returncode == 1 and st['system']['held'] is True and len(w.calls('pacman')) == calls_before, st
    w.scenario['checkupdates'] = {'rc': 0, 'out': 'linux-omarchy 7.2.8-1 -> 7.2.10-1\n'}
    w.scenario['spawn_active'] = 'active'
    w.save()
    ok(w.run(UPDATE, 'auto'))
    assert len(w.calls('pacman')) == calls_before + 2, 'newer packages should be tried'

    # healthy update boot: marker cleared, no reboot
    w = World(base, 'healthy', 'HEALTH_TIMEOUT_MINUTES=0.05\nHEALTH_STABLE_SECONDS=0.1\nHEALTH_POLL_SECONDS=0.05\n')
    w.scenario['checkupdates'] = pending
    w.save()
    ok(w.run(UPDATE, 'apply'))
    (w.sys / 'proc/sys/kernel/random/boot_id').write_text('boot-B\n')
    ok(w.run(UPDATE, 'health'))
    assert not (w.sys / 'var/lib/spawn-point/update/health-pending.json').exists() and not w.reboots()
    assert w.status('update')['message'] == 'update verified'

    # ── automatic download / install / restart (Settings → Updates) ────────
    w = World(base, 'prefs', conf)
    prefs_file = w.sys / 'var/lib/spawn-point/update-prefs.json'
    for bad in (['set'], ['set', 'everything-on'], ['set', 'download-yes'], ['set', 'download-on', 'extra']):
        assert w.run(UPDATE, *bad).returncode == 2, bad
    assert not prefs_file.exists()
    ok(w.run(UPDATE, 'set', 'download-off'))
    assert json.loads(prefs_file.read_text()) == {'download': False} and mode(prefs_file) == 0o644
    assert w.status('update')['auto'] == {'download': False, 'install': True, 'restart': False}
    appimages = lambda: [c for c in w.calls('curl') if c['args'][-1].endswith('.AppImage')]
    publish(w, '0.7.50')
    ok(w.run(UPDATE, 'check'))
    st = w.status('update')
    assert st['spawn']['available'] == '0.7.50' and st['spawn']['staged'] is False, st
    assert 'Spawn 0.7.50 is available' in st['message'] and not appimages(), 'downloaded with automatic download off'
    assert not (w.sys / 'opt/spawn.new').exists()
    # automatic install off: the weekly run only looks
    ok(w.run(UPDATE, 'set', 'install-off'))
    assert json.loads(prefs_file.read_text()) == {'download': False, 'install': False}
    ok(w.run(UPDATE, 'auto'))
    assert not appimages() and b'"0.7.49"' in (w.sys / 'opt/spawn/resources/app.asar').read_bytes()
    # installing from the menu downloads first
    ok(w.run(UPDATE, 'apply'))
    assert len(appimages()) == 1 and b'"0.7.50"' in (w.sys / 'opt/spawn/resources/app.asar').read_bytes()
    assert w.status('update')['state'] == 'done' and not w.reboots(), 'a Spawn-only update never reboots'
    # automatic restart: a system update reboots once it is installed
    ok(w.run(UPDATE, 'set', 'restart-on'))
    w.scenario['checkupdates'] = pending
    w.save()
    ok(w.run(UPDATE, 'apply'))
    st = w.status('update')
    assert len(w.reboots()) == 1 and st['state'] == 'rebooting' and st['system']['rebootRequired'] is True, st
    # ...but not after a failed install
    (w.sys / 'proc/sys/kernel/random/boot_id').write_text('boot-B\n')
    (w.sys / 'var/lib/spawn-point/update/health-pending.json').unlink()
    w.scenario.update({'checkupdates': {'rc': 0, 'out': 'mesa 26.0.1-1 -> 26.0.3-1\n'}, 'pacman_rc': 1})
    w.save()
    assert w.run(UPDATE, 'apply').returncode == 1 and len(w.reboots()) == 1
    # update.conf sets the defaults; the menu's choice wins over it
    w = World(base, 'prefs-conf', conf + 'AUTO_INSTALL=no\nAUTO_RESTART=yes\n')
    publish(w, '0.7.50')
    ok(w.run(UPDATE, 'auto'))
    st = w.status('update')
    assert st['auto'] == {'download': True, 'install': False, 'restart': True}, st
    assert st['spawn']['staged'] is True and b'"0.7.49"' in (w.sys / 'opt/spawn/resources/app.asar').read_bytes()
    ok(w.run(UPDATE, 'set', 'install-on'))
    ok(w.run(UPDATE, 'auto'))
    assert b'"0.7.50"' in (w.sys / 'opt/spawn/resources/app.asar').read_bytes()
    assert w.status('update')['auto'] == {'download': True, 'install': True, 'restart': True}

    # ── every scenario stayed inside the seam ───────────────────────────────
    for log in base.glob('*/stub.log'):
        for line in log.read_text().splitlines():
            row = json.loads(line)
            assert row['tool'] in names
            # --machine=spawn@.host needs systemd-machined, which the image doesn't run.
            assert not any(a.startswith('--machine') for a in row['args']), row
            if row['tool'] == 'systemctl' and '--user' in row['args']:
                assert row['args'][0] == '--user', ('user manager reached without setpriv', row)
    print_units = []
    for unit in sorted(UNITS.glob('spawn-*')):
        text = unit.read_text()
        for line in text.splitlines():
            if line.startswith('ExecStart='):
                exe = line.split('=', 1)[1].split()[0]
                if exe.startswith('/usr/local/'):
                    # Shipped by the kiosk payload: must exist there, executable.
                    assert (REPO / 'overlay' / exe.lstrip('/')).is_file() and os.access(REPO / 'overlay' / exe.lstrip('/'), os.X_OK), exe
                else:
                    # A system binary (e.g. D2's diagnostics runs /usr/bin/python3 -I).
                    assert exe.startswith(('/usr/bin/', '/usr/lib/')), exe
        print_units.append(unit.name)
    snippet = (REPO / 'overlay/usr/local/share/spawn-kiosk/target.d/30-lifecycle.sh').read_text()
    subprocess.run(['bash', '-n', '-c', snippet], check=True)
    for unit in ('spawn-update-auto.timer', 'spawn-update-health.service', 'spawn-factory-reset-finish.service'):
        assert unit in snippet and unit in print_units
finally:
    shutil.rmtree(base, ignore_errors=True)

# ── polkit: 10-spawn-lifecycle.rules in the integrator's chain ──────────────
# 00 hands manage-units on, 10 and 11 grant their own units, 99 denies spawn.
# 11 and 99 are other owners' files: simulated here from the agreed contract.
POLKIT = r"""
const fs = require('fs');
const files = JSON.parse(process.argv[process.argv.length - 1]);
function load(src, session) {
  const rules = [];
  const polkit = {
    Result: {YES: 'yes', NO: 'no'},
    addRule: (f) => rules.push(f),
    spawn: (argv) => {
      if (argv[0] !== '/usr/bin/loginctl') throw new Error('unexpected spawn ' + argv);
      if (argv[1] === 'show-user') return session.display + '\n';
      return ({'--property=Active': session.active, '--property=Remote': session.remote,
               '--property=Name': session.name})[argv[3]] + '\n';
    },
  };
  new Function('polkit', src)(polkit);
  return rules;
}
function decide(chain, actionId, details, user, session) {
  const action = {id: actionId, lookup: (k) => details[k]};
  for (const name of Object.keys(chain).sort())   // polkitd: file-name order, first answer wins
    for (const rule of load(chain[name], session)) {
      const r = rule(action, {user: user});
      if (r !== undefined) return r;
    }
  return 'default';
}
const read = (f) => fs.readFileSync(f, 'utf8');
const own = {'10-spawn-lifecycle.rules': read(files.lifecycle)};
const chain = {
  '00-spawn-kiosk.rules': read(files.kiosk00),
  '10-spawn-lifecycle.rules': read(files.lifecycle),
  '11-spawn-diagnostics.rules': `polkit.addRule(function(action, subject) {
      if (subject.user === "spawn" && action.id === "org.freedesktop.systemd1.manage-units"
          && action.lookup("verb") === "start" && action.lookup("unit") === "spawn-diagnostics.service")
        return polkit.Result.YES; });`,
  '99-spawn-kiosk-deny.rules': `polkit.addRule(function(action, subject) {
      if (subject.user === "spawn") return polkit.Result.NO; });`,
};
const good = {display: 'c1', active: 'yes', remote: 'no', name: 'spawn'};
const MU = 'org.freedesktop.systemd1.manage-units';
const start = (unit) => ({unit, verb: 'start'});
const out = {alone: {}, chain: {}};
for (const [key, rules] of [['alone', own], ['chain', chain]]) {
  const o = out[key];
  for (const unit of ['spawn-factory-reset@keep-wifi.service', 'spawn-factory-reset@full.service',
                      'spawn-update-check.service', 'spawn-update-apply.service',
                      ...['download', 'install', 'restart'].flatMap((n) => [`spawn-update-set@${n}-on.service`, `spawn-update-set@${n}-off.service`]),
                      'spawn-update-set@channel-main.service', 'spawn-update-set@channel-dev.service'])
    o['start ' + unit] = decide(rules, MU, start(unit), 'spawn', good);
  o.stop = decide(rules, MU, {unit: 'spawn-update-apply.service', verb: 'stop'}, 'spawn', good);
  o.restart = decide(rules, MU, {unit: 'spawn-update-check.service', verb: 'restart'}, 'spawn', good);
  o.other = decide(rules, MU, start('sshd.service'), 'spawn', good);
  o.template = decide(rules, MU, start('spawn-factory-reset@evil.service'), 'spawn', good);
  o.auto = decide(rules, MU, start('spawn-update-auto.service'), 'spawn', good);
  o.setother = decide(rules, MU, start('spawn-update-set@health-on.service'), 'spawn', good);
  o.setbare = decide(rules, MU, start('spawn-update-set@.service'), 'spawn', good);
  o.setchannel = decide(rules, MU, start('spawn-update-set@channel-beta.service'), 'spawn', good);
  o.diagnostics = decide(rules, MU, start('spawn-diagnostics.service'), 'spawn', good);
  o.nodetails = decide(rules, MU, {}, 'spawn', good);
  o.inactive = decide(rules, MU, start('spawn-update-check.service'), 'spawn', {...good, active: 'no'});
  o.remote = decide(rules, MU, start('spawn-update-check.service'), 'spawn', {...good, remote: 'yes'});
  o.nosession = decide(rules, MU, start('spawn-update-check.service'), 'spawn', {...good, display: ''});
  o.admin = decide(rules, MU, start('spawn-update-check.service'), 'howie', good);
  o.otheraction = decide(rules, 'org.freedesktop.udisks2.filesystem-mount', {}, 'spawn', good);
}
console.log(JSON.stringify(out));
"""
MINE = ('spawn-factory-reset@keep-wifi.service', 'spawn-factory-reset@full.service',
        'spawn-update-check.service', 'spawn-update-apply.service',
        *(f'spawn-update-set@{n}-{v}.service' for n in ('download', 'install', 'restart') for v in ('on', 'off')),
        'spawn-update-set@channel-main.service', 'spawn-update-set@channel-dev.service')
DENIED = ('stop', 'restart', 'other', 'template', 'auto', 'setother', 'setbare', 'setchannel', 'nodetails', 'inactive', 'remote', 'nosession')
node = shutil.which('node')
polkit_note = 'polkit check skipped (node absent)'
if node:
    rule_text = (RULES / '10-spawn-lifecycle.rules').read_text()
    assert 'Result.NO' not in rule_text, '10-spawn-lifecycle.rules must never answer NO'
    # 00 as the integrator is changing it: manage-units handed on. Simulated on a
    # temp copy of the current file when this copy still has the old 00.
    kiosk = (RULES / '00-spawn-kiosk.rules').read_text()
    anchor = '    if (subject.user !== "spawn") return;\n'
    handoff = '    if (action.id === "org.freedesktop.systemd1.manage-units") return;\n'
    if 'manage-units' not in kiosk:
        assert kiosk.count(anchor) == 1
        kiosk = kiosk.replace(anchor, anchor + handoff)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix='spawn-polkit-'))
    try:
        (tmp / '00.rules').write_text(kiosk)
        files = {'lifecycle': str(RULES / '10-spawn-lifecycle.rules'), 'kiosk00': str(tmp / '00.rules')}
        out = json.loads(subprocess.run([node, '-e', POLKIT, json.dumps(files)], capture_output=True,
                                        text=True, check=True, timeout=60).stdout)
    finally:
        shutil.rmtree(tmp)
    alone, chain = out['alone'], out['chain']
    for unit in MINE:
        assert alone['start ' + unit] == 'yes' and chain['start ' + unit] == 'yes', (unit, out)
    for case in DENIED + ('diagnostics', 'admin', 'otheraction'):
        assert alone[case] == 'default', ('10 must stay silent', case, alone)
    for case in DENIED:
        assert chain[case] == 'no', ('chain must deny', case, chain)
    assert chain['diagnostics'] == 'yes', '10 blocks a later rule unit'
    assert chain['admin'] == 'default', chain
    polkit_note = ('polkit grants only start on the four units, six update switches and two branches, silent otherwise; '
                   'in the 00/10/11/99 chain D2 diagnostics still passes and the rest is denied')

print('PASS: lifecycle fail-closed seam; factory reset refuses without @factory, keep-wifi/full Wi-Fi and '
      'sign-in, boot rebuild restore; Spawn checksum/https/package-type rejected, atomic swap, prev rollback, '
      'failed-start revert; official feed SHA-512 and same-host; Spawn Point signed channel (unsigned, altered, '
      'out-of-area, symlink, traversal, setuid, version-mismatch rejected), install/remove/hook under one snapshot, '
      'no downgrade, rollback holds the release; automatic download/install/restart switches and update.conf defaults; dev branch and back (branch-checked feed and bundle, no replay within a branch); pacman with snapper pre-snapshot, boot-health rollback once only, hold; ' + polkit_note)
