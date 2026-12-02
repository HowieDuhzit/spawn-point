"""Easy install (iso-overlay/usr/share/spawn-point/easy-setup.sh), host-safe.

Sources the real easy-setup.sh in bash next to stand-ins for the configurator's
own helpers and for gum, curl, timedatectl, findmnt and lsblk (all functions or
PATH stubs in a temp dir). Nothing touches a disk, the network or the console.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
EASY = ROOT / 'iso-overlay/usr/share/spawn-point/easy-setup.sh'
FORM = ROOT / 'sources/omarchy/install/provisioning/setup-form.sh'

# The real keyboard list, read without running the rest of setup-form.sh.
layouts = subprocess.run(['bash', '-c', f'eval "$(grep -A400 "^OMARCHY_KEYBOARD_LAYOUTS=" {FORM} | '
                          "awk 'NR==1||!done{print} /^\\x27$/{done=1}')\"; printf %s \"$OMARCHY_KEYBOARD_LAYOUTS\""],
                         capture_output=True, text=True).stdout
assert 'English (US)|us' in layouts and layouts.count('\n') > 20, layouts[:200]

HARNESS = r'''
set -euo pipefail
OMARCHY_KEYBOARD_LAYOUTS=$(cat "$T/layouts")
OMARCHY_HOSTNAME_DEFAULT=SpawnPoint
calls() { printf '%s\n' "$*" >> "$T/calls"; }
# The configurator's helpers this file builds on.
disk_form() { calls upstream-disk-form; disk=/dev/picked; }
get_root_disk() { echo /dev/sdusb; }
install_disk_candidates() { cat "$T/disks"; }
get_disk_info() { echo "$1 (500G) - Fixture SSD"; }
clear_logo() { :; }
say() { calls "say $*"; }
t() { case $1 in overwrite.prompt) echo "Confirm overwriting $2" ;; *) echo "$1" ;; esac; }
source "$EASY"
'''

STUBS = {
    'gum': 'echo "gum $*" >> "$T/calls"; n=$(cat "$T/answers"); set -- $n; rc=${1:-0}; shift || true; echo "$*" > "$T/answers"; exit $rc',
    'curl': '[ -f "$T/geo" ] && cat "$T/geo" || exit 7',
    'timedatectl': 'printf "UTC\\nEurope/Berlin\\nAmerica/Chicago\\n"',
    'findmnt': 'echo /dev/sdusb1',
    'loadkeys': 'echo "loadkeys $*" >> "$T/calls"',
}


def run(script, disks='/dev/nvme0n1\n', answers='0', geo=None, env=None):
    with tempfile.TemporaryDirectory() as tmp:
        t = pathlib.Path(tmp)
        (t / 'layouts').write_text(layouts)
        (t / 'disks').write_text(disks)
        (t / 'answers').write_text(answers)
        if geo is not None:
            (t / 'geo').write_text(json.dumps(geo))
        bindir = t / 'bin'
        bindir.mkdir()
        for name, body in STUBS.items():
            (bindir / name).write_text('#!/bin/bash\n' + body + '\n')
            (bindir / name).chmod(0o755)
        environment = {'PATH': f'{bindir}:/usr/bin:/bin', 'T': tmp, 'EASY': str(EASY), **(env or {})}
        p = subprocess.run(['bash', '-c', HARNESS + script], env=environment, capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, (script, p.stdout, p.stderr)
        calls = (t / 'calls').read_text().splitlines() if (t / 'calls').exists() else []
        return p.stdout, calls


subprocess.run(['bash', '-n', str(EASY)], check=True)

# The language screen's Ctrl+C "another owner" hint is gone; other text is untouched.
out, _ = run('printf "[%s][%s]" "$(t keyboard.anotherOwner)" "$(t overwrite.prompt /dev/sda)"')
assert out == '[][Confirm overwriting /dev/sda]', out

# Keyboard follows the language; no screen, no gum.
out, calls = run('keyboard_form; echo "$keyboard|$keyboard_input_method"',
                 env={'OMARCHY_FORM_KEYBOARD_DEFAULT': 'German'})
assert out.strip() == 'de|none' and not any(c.startswith('gum') for c in calls), (out, calls)
out, _ = run('keyboard_form; echo "$keyboard"', env={'OMARCHY_FORM_KEYBOARD_DEFAULT': 'No Such Layout'})
assert out.strip() == 'us', out

# Account: admin, random password hashed, SpawnPoint, time zone from the network,
# then the language default, then UTC; never a prompt.
script = ('user_step; echo "$username|$hostname|$timezone|${#password}"; '
          'openssl passwd -6 -salt "$(cut -d\\$ -f3 <<<"$password_hash")" -stdin <<<"$password" | tr -d "\\n" | '
          'cmp -s - <(printf %s "$password_hash") && echo hash-ok')
out, calls = run(script, geo={'timezone': 'America/Chicago'})
assert out.splitlines() == ['admin|SpawnPoint|America/Chicago|40', 'hash-ok'], out
assert not any(c.startswith('gum') for c in calls), calls
out, _ = run('user_step; echo "$timezone"', env={'OMARCHY_FORM_TIMEZONE_FALLBACK': 'Europe/Berlin'})
assert out.strip() == 'Europe/Berlin', out
out, _ = run('user_step; echo "$timezone"', geo={'timezone': 'Mars/Olympus'})
assert out.strip() == 'UTC', 'an unknown zone falls back to UTC'
out, _ = run('user_step; a=$password; user_step; [[ $a != "$password" ]] && echo differs')
assert out.strip() == 'differs', 'the password is random per install'

# One drive: picked without the picker. Two drives: the upstream picker.
out, calls = run('disk_form; echo "$disk"')
assert out.strip() == '/dev/nvme0n1' and 'upstream-disk-form' not in calls, (out, calls)
out, calls = run('disk_form; echo "$disk"', disks='/dev/nvme0n1\n/dev/sda\n')
assert out.strip() == '/dev/picked' and 'upstream-disk-form' in calls
out, calls = run('disk_form; disk_form; echo "$disk"')
assert calls.count('upstream-disk-form') == 1, 'coming back to the drive step always shows the picker'

# One confirm: yes is a whole-drive, unencrypted install of that drive.
out, calls = run('disk=/dev/nvme0n1; select_installation; echo "$install_target|$encrypt_installation"', answers='0')
assert out.strip() == 'full_disk|false', out
confirm = [c for c in calls if c.startswith('gum confirm')]
assert len(confirm) == 1 and 'Confirm overwriting /dev/nvme0n1' in confirm[0] and '--affirmative install.yes' in confirm[0], confirm
assert any('Fixture SSD' in c for c in calls if c.startswith('say')), 'the confirm names the drive'
# "No, change it" opens the picker, then confirms the new drive.
out, calls = run('disk=/dev/nvme0n1; select_installation; echo "$disk|$install_target"', answers='1 0')
assert out.strip() == '/dev/picked|full_disk' and 'upstream-disk-form' in calls, (out, calls)
assert 'Confirm overwriting /dev/picked' in [c for c in calls if c.startswith('gum confirm')][-1]

# Wired into the configurator: loaded after every function it replaces and
# before the main flow; the installed system locks the admin account.
live = ROOT / 'upstream/configs/airootfs/root/configurator'
if live.exists():
    text = live.read_text()
    load = text.index('source "$SPAWN_EASY_SETUP"')
    for fn in ('keyboard_form() {', 'user_step() {', 'disk_form() {', 'select_installation() {'):
        assert text.index('\n' + fn) < load, fn
    assert load < text.index('\ngreeter\n') and text.count('source "$SPAWN_EASY_SETUP"') == 1
lock = (ROOT / 'overlay/usr/local/share/spawn-kiosk/target.d/05-admin-locked.sh').read_text()
assert 'usermod --lock admin' in lock

print('PASS: easy install: keyboard from language, admin account with random hashed password, '
      'time zone network/language/UTC, single drive auto-picked, one erase confirm (whole drive, '
      'unencrypted), change-it re-picks; loaded before the main flow; admin locked on target')
