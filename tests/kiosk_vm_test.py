#!/usr/bin/env python3
"""Offline checks for the VM test agent (tests/kiosk-vm). Host-safe: the agent is
imported, never executed as a program, and every process/mount seam is replaced
with a recorder that refuses to run anything (fail closed)."""
import importlib.machinery
import importlib.util
import pathlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True  # never leave a __pycache__ in the overlay payload

ROOT = pathlib.Path(__file__).resolve().parents[1]
AGENT = ROOT / 'overlay/usr/local/lib/spawn-kiosk/test-agent'
UNIT = ROOT / 'overlay/etc/systemd/system/spawn-test-agent.service'
HOOK = ROOT / 'overlay/usr/local/share/spawn-kiosk/target.d/90-test-agent.sh'
RUN = ROOT / 'tests/kiosk-vm/run.sh'


class Refused(Exception):
    pass


def refuse(*a, **k):
    raise Refused(f'blocked real process call: {a[:1]}')


# Fail closed before the module is even loaded: no subprocess can start.
subprocess.run = subprocess.Popen = subprocess.call = subprocess.check_output = refuse
loader = importlib.machinery.SourceFileLoader('spawn_test_agent', str(AGENT))
spec = importlib.util.spec_from_loader('spawn_test_agent', loader)
agent = importlib.util.module_from_spec(spec)
loader.exec_module(agent)
assert agent.subprocess.run is refuse, 'seam swap did not take; refusing to continue'


class Proc:
    def __init__(self, rc):
        self.returncode = rc


def recorder(answers):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd[0])
        if cmd[0] not in answers:
            raise Refused(f'unexpected call {cmd}')
        return Proc(answers[cmd[0]])
    return run, calls


# 1. Bare metal: one detect-virt query, then nothing (no mount, no udev, no files).
run, calls = recorder({'systemd-detect-virt': 1})
opts, why = agent.gate(run=run, exists=lambda p: (_ for _ in ()).throw(Refused('looked for marker')))
assert opts is None and why == 'not a virtual machine' and calls == ['systemd-detect-virt'], (opts, why, calls)

# 2. VM without the marker disk: settles udev once, mounts nothing.
run, calls = recorder({'systemd-detect-virt': 0, 'udevadm': 0})
opts, why = agent.gate(run=run, exists=lambda p: False)
assert opts is None and why == 'no SPAWNTEST marker disk' and 'mount' not in calls, (opts, why, calls)

# 3. Marker file must carry the exact magic line.
tmp = ROOT / 'tests/kiosk-vm/work/tmp/marker-check'
tmp.mkdir(parents=True, exist_ok=True)
(tmp / 'spawn-test').write_text('something else\n')
assert agent.marker_ok(str(tmp)) is None
(tmp / 'spawn-test').write_text(agent.MAGIC + '\npoweroff=1\n')
assert agent.marker_ok(str(tmp)) == {'poweroff': '1'}
(tmp / 'spawn-test').unlink()
assert agent.marker_ok(str(tmp)) is None

# 4. The unit cannot start on hardware, and is enabled by the target hook.
unit = UNIT.read_text()
assert re.search(r'^ConditionVirtualization=vm$', unit, re.M), 'unit must be VM-only'
assert 'ExecStart=/usr/local/lib/spawn-kiosk/test-agent' in unit
assert 'systemctl enable spawn-test-agent.service' in HOOK.read_text()
assert AGENT.stat().st_mode & 0o111, 'agent must be executable in the overlay'

# 5. The power-off at the end is behind the marker option and a second VM check.
src = AGENT.read_text()
assert "opts.get('poweroff') == '1' and is_vm()" in src
assert src.count("'systemctl', 'poweroff'") == 1 and 'reboot' not in src

# 6. The host harness keeps the VM headless, GL-free and on user networking.
harness = RUN.read_text()
code = '\n'.join(l for l in harness.splitlines() if not l.lstrip().startswith('#')).replace('ssh_sudo', '')
assert 'assert_vm_definition' in harness and not re.search(r'\bsudo\b', code), 'host-side sudo in run.sh'
for banned in ('virtio-vga-gl', 'egl-headless', 'gl=on', 'usb-host', 'vfio'):
    assert banned not in harness.replace("'" + banned + "'", ''), banned

print('PASS: kiosk VM test agent is inert without VM + SPAWNTEST marker; harness stays headless and GL-free')
