"""Compare deployed integration files inside the built SquashFS to the profile."""
import hashlib
from pathlib import Path
import subprocess
root = Path(__file__).resolve().parents[1]
sfs = root / 'tests/iso-root/arch/x86_64/airootfs.sfs'
unsquash = root / 'tests/tools/usr/bin/unsquashfs'
profile = root / 'upstream/configs/airootfs'
paths = [
 'usr/share/omarchy-iso/orchestrator/main.py',
 'usr/share/omarchy-iso/orchestrator/phases_impl.py',
 'usr/share/omarchy-iso/orchestrator/spawn_payload.py',
 'usr/share/spawn-kiosk-payload/configure-target.sh',
 'usr/share/spawn-kiosk-payload/payload-sha256.json',
 'usr/share/spawn-kiosk-payload/opt/spawn/spawn-desktop',
 'usr/share/spawn-kiosk-payload/opt/spawn/spawn-desktop-bin',
 'usr/share/spawn-kiosk-payload/usr/local/lib/spawn-kiosk/spawn-health',
 'usr/share/spawn-kiosk-payload/usr/local/lib/spawn-kiosk/spawn-microphone',
 'usr/share/spawn-kiosk-payload/usr/local/bin/spawn-account',
 'usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/browser/spawn_links.py',
 'usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/browser/policies/managed/spawn-point-kiosk.json',
 'usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/shell.qml',
 'usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/hyprland.lua',
 'usr/share/spawn-kiosk-payload/usr/local/bin/spawn-session',
 'usr/share/spawn-kiosk-payload/etc/polkit-1/rules.d/00-spawn-kiosk.rules',
 'usr/share/spawn-kiosk-payload/usr/local/lib/spawn-kiosk/spawn-hardware',
 'usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/hardware/opencode.json',
 'usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/target.d/50-hardware.sh',
 'usr/share/spawn-kiosk-payload/etc/systemd/system/spawn-hardware-review.service',
]
for relative in paths:
    content = subprocess.check_output([str(unsquash), '-cat', str(sfs), relative])
    assert hashlib.sha256(content).digest() == hashlib.sha256((profile / relative).read_bytes()).digest(), relative
print(f'PASS: {len(paths)} critical embedded files, including native ELF, match the prepared profile')
