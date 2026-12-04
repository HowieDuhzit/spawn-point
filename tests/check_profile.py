"""Static integration checks that fail on lost patches or host cache exposure."""
import ast
import hashlib
import pathlib
import subprocess
root = pathlib.Path(__file__).resolve().parents[1]
iso = root / 'upstream'
make = (iso / 'bin/omarchy-iso-make').read_text()
assert '-v "/var/cache/pacman/pkg:' not in make, 'host package cache exposed'
assert '$HOME/.cache/omarchy/' not in make, 'cache escaped project'
assert 'KEEP_PKG_CACHE=1' in make
main = (iso / 'configs/airootfs/usr/share/omarchy-iso/orchestrator/main.py').read_text()
assert main.index('("Configuring login"') < main.index('("Configuring Spawn kiosk"') < main.index('("Validating boot setup"')
for f in (iso / 'configs/airootfs/usr/share/omarchy-iso/orchestrator').glob('*.py'):
    ast.parse(f.read_text())
staged = iso / 'configs/airootfs/usr/share/spawn-kiosk-payload'
conf = (staged / 'usr/local/share/spawn-kiosk/hyprland.lua').read_text()
assert '@SPAWN_CLASS@' not in conf
assert 'require(' not in conf and 'dofile(' not in conf, 'desktop defaults leaked'
assert conf.count('hl.bind(') == 3
assert 'SUPER + BackSpace' in conf
launch = (staged / 'usr/local/bin/spawn-launch').read_text()
assert 'exec ./spawn-desktop --ozone-platform=wayland --class=Spawn' in launch
for line in launch.splitlines():
    if not line.startswith('#'):
        assert '--no-sandbox' not in line and '--disable-gpu' not in line
for f in [root / 'build-spawn-iso.sh', root / 'scripts/configure-target.sh', *list((root / 'overlay/usr/local/bin').glob('*')), iso / 'bin/omarchy-iso-make', iso / 'builder/build-iso.sh']:
    subprocess.run(['bash', '-n', str(f)], check=True)
ast.parse((root / 'overlay/usr/local/lib/spawn-kiosk/gamepad.py').read_text())
assert (staged / 'opt/spawn/spawn-desktop-bin').stat().st_size > 1_000_000
assert (staged / 'opt/spawn/spawn-desktop-bin').read_bytes()[:4] == b'\x7fELF'
assert (staged / 'opt/spawn').stat().st_mode & 0o005 == 0o005
print('PASS: isolation, install phase order, manifest hooks, native launch, config structure, shell/Python syntax')
# Spawn Point: branding, Wi-Fi step, unencrypted default, inhibitor-proof menu key.
live = iso / 'configs/airootfs'
configurator = (live / 'root/configurator').read_text()
assert '/usr/share/spawn-point/logo.txt' in configurator and (live / 'usr/share/spawn-point/logo.txt').is_file()
assert 'source "$SPAWN_WIFI_STEP"' in configurator
assert configurator.index('$defer_provisioning || keyboard_form\n$defer_provisioning || spawn_wifi_step\n') < configurator.index('  user_step\n')
assert 'local mode="encrypted"' not in configurator, 'installer still defaults to an encrypted (passphrase) boot'
assert configurator.count('Press Ctrl+C to encrypt instead') == 2
dashboard = (live / 'usr/local/bin/omarchy-install-dashboard').read_text()
assert '/usr/share/spawn-point/logo.txt' in dashboard and 'progress.tip.menu' not in dashboard
import json as _json
en = _json.loads((live / 'usr/share/omarchy-iso/i18n/en.json').read_text())
assert 'Spawn Point' in en['finish.title'] and all(k in en for k in ('progress.tip.spawnMenu', 'progress.tip.spawnNav'))
assert 'Omarchy' not in _json.loads((live / 'usr/share/omarchy-iso/i18n/de.json').read_text()).get('finish.title', '')
assert 'menuentry "Omarchy ' not in (iso / 'configs/grub/grub.cfg').read_text()
assert 'iso_name="spawn-point"' in (iso / 'configs/profiledef.sh').read_text()
impl = (live / 'usr/share/omarchy-iso/orchestrator/phases_impl.py').read_text()
assert impl.count('def configure_spawn_kiosk(') == 1 and impl.count('def validate_spawn_config(') == 1
assert 'install_wifi(wifi, ctx.target)' in impl
assert 'def install_wifi(' in (live / 'usr/share/omarchy-iso/orchestrator/spawn_payload.py').read_text()
for script in ('usr/share/spawn-point/wifi.sh', 'root/configurator', 'usr/local/bin/omarchy-install-dashboard'):
    subprocess.run(['bash', '-n', str(live / script)], check=True)
assert '{ dont_inhibit = true, description = "Spawn Point menu" }' in conf
assert 'nm-online -q -t 30' in launch
builder = (iso / 'builder/build-iso.sh').read_text()
assert "grep -vx 'omarchy-hyprland-titlebars'" in builder
# Boot splash, progress icon, hostname, volume label.
assert builder.count('Theme=spawn-point') == 2 and 'mkinitcpio -p "$kernel"' in builder
main_py = (live / 'usr/share/omarchy-iso/orchestrator/main.py').read_text()
assert main_py.index('("Branding boot splash",') < main_py.index('("Finalizing Limine boot",')
assert impl.count('def brand_spawn_boot(') == 1
for theme in (live / 'usr/share/plymouth/themes/spawn-point', live / 'usr/share/spawn-kiosk-payload/usr/share/plymouth/themes/spawn-point'):
    assert 'ScriptFile=/usr/share/plymouth/themes/spawn-point/spawn-point.script' in (theme / 'spawn-point.plymouth').read_text()
    assert (theme / 'logo.png').read_bytes() == (root / 'iso-overlay/usr/share/spawn-point/plymouth/logo.png').read_bytes()
payload_root = live / 'usr/share/spawn-kiosk-payload'
assert 'etc/pacman.d/hooks/10-spawn-point-plymouth.hook' in _json.loads((payload_root / 'payload-sha256.json').read_text())
assert 'ICON_COLS=19' in dashboard and 'icon_segment' not in dashboard and '(15 * scale' not in dashboard
assert "OMARCHY_HOSTNAME_DEFAULT='SpawnPoint'" in configurator and 'hostname="omarchy"' not in configurator
assert 'iso_label="SPAWNPOINT_' in (iso / 'configs/profiledef.sh').read_text()
# Settings menu: native Wi-Fi/Bluetooth/audio, kiosk browser and link hand-back.
shell = (payload_root / 'usr/local/share/spawn-kiosk/shell.qml').read_text()
assert all(f'import Quickshell.{m}' in shell for m in ('Bluetooth', 'Networking', 'Services.Pipewire'))
assert shell.count('/usr/bin/systemctl') == 1, 'power must stay behind the single powerCommand property'
rules = (payload_root / 'etc/polkit-1/rules.d/00-spawn-kiosk.rules').read_text()
assert 'org.freedesktop.NetworkManager.settings.modify.system' in rules
# 00 hands manage-units/suspend to the 10-/11- files (which grant exact units
# only) and 99 denies the rest; lifecycle_test/system_test evaluate the chain.
assert 'if (delegated.indexOf(action.id) >= 0) return;' in rules
assert 'return polkit.Result.NO' in (payload_root / 'etc/polkit-1/rules.d/99-spawn-kiosk-deny.rules').read_text()
target_cfg = (payload_root / 'configure-target.sh').read_text()
assert 'x-scheme-handler/spawn=spawn-desktop.desktop' in target_cfg and 'x-scheme-handler/https=spawn-browser.desktop' in target_cfg
assert 'CHROME_DESKTOP=spawn-desktop.desktop' in launch
# Kiosk-only browser policy, bound in by bwrap; no system-wide Chromium policy.
assert (payload_root / 'usr/local/share/spawn-kiosk/browser/policies/managed/spawn-point-kiosk.json').is_file()
assert not (payload_root / 'etc/chromium').exists()
assert all(f in (payload_root / 'usr/local/bin/spawn-browser').read_text() for f in ('--ignore-gpu-blocklist', '--disable-domain-blocking-for-3d-apis'))
assert "'left', 'right'" in (payload_root / 'usr/local/lib/spawn-kiosk/gamepad.py').read_text()
assert not list(payload_root.rglob('__pycache__'))
assert 'KERNEL=="uinput"' in (payload_root / 'etc/udev/rules.d/71-spawn-gamepad.rules').read_text()
assert 'uinput' in (payload_root / 'etc/modules-load.d/spawn-gamepad.conf').read_text()
assert 'import Quickshell.Io' in shell and 'Socket {' in shell and 'spawn-point/controller.sock' in shell
kiosk_conf = (payload_root / 'usr/local/share/spawn-kiosk/hyprland.lua').read_text()
assert 'local SIGNIN = "special:signin"' in kiosk_conf and 'workspace = SIGNIN' in kiosk_conf and 'fullscreen_state = "2 2", border_size = 0, rounding = 0, no_shadow = true })' not in kiosk_conf
for tool, arg in (('spawn-browser', 'file:///etc/passwd'), ('spawn-open-link', 'https://example.com/')):
    assert subprocess.run(['bash', str(payload_root / 'usr/local/bin' / tool), arg], capture_output=True).returncode == 2, tool
# OTA: the installed release record matches VERSION and covers every overlay file;
# minisign verifies signed releases; the check timer is enabled at install.
ota_release = _json.loads((payload_root / 'usr/local/share/spawn-kiosk/ota/release.json').read_text())
assert ota_release['version'] == (root / 'VERSION').read_text().strip()
assert 'usr/local/lib/spawn-kiosk/spawn-update' in ota_release['files'] and 'usr/local/share/spawn-kiosk/ota/release.json' not in ota_release['files']
assert '@SPAWN_CLASS@' not in (payload_root / 'usr/local/share/spawn-kiosk/hyprland.lua').read_text()
assert "'minisign'," in (root / 'scripts/prepare.py').read_text()
# Voice prompts: packages in the install set (checked in the built package
# list), the pinned model preinstalled where spawn-voice looks for it.
assert ' minisign vosk-api python-webrtcvad nodejs >> /tmp/spawn-base.packages' in (root / 'upstream/builder/build-iso.sh').read_text()
assert (staged / 'opt/spawn-voice/model/conf/model.conf').is_file() and (staged / 'opt/spawn-voice/model/am/final.mdl').stat().st_size > 1_000_000
assert 'usr/local/lib/spawn-kiosk/spawn-voice' in ota_release['files'] and 'etc/systemd/user/spawn-voice.service' in ota_release['files']
# Speech: node from the package list above, the pinned model where spawn-speak
# looks for it, and the daemon with its vendored runtime in the OTA release.
speech_pin = _json.loads((root / 'overlay/usr/local/share/spawn-kiosk/speech/model.json').read_text())
assert hashlib.sha256((staged / 'opt/spawn-speak/tiny-voca.gguf').read_bytes()).hexdigest() == speech_pin['sha256']
assert {'usr/local/lib/spawn-kiosk/spawn-speak.mjs', 'usr/local/lib/spawn-kiosk/tiny-voca/tiny-voca.js',
        'usr/local/lib/spawn-kiosk/tiny-voca/dizione/engine.js', 'etc/systemd/user/spawn-speak.service'} <= set(ota_release['files'])
assert 'spawn-update-check.timer' in (payload_root / 'usr/local/share/spawn-kiosk/target.d/30-lifecycle.sh').read_text()
# Native controller mode: Spawn's archive renamed behind the hook, which the
# OTA release carries too (its post-install hook puts it on updated consoles).
resources = staged / 'opt/spawn/resources'
assert (resources / 'spawn.asar').is_file() and not (resources / 'app.asar').exists(), 'the hook is in the ISO payload'
assert '/usr/local/lib/spawn-kiosk/spawn-pad/main.js' in (resources / 'app/boot.js').read_text()
assert _json.loads((resources / 'app/package.json').read_text())['main'] == 'boot.js'
assert {'usr/local/lib/spawn-kiosk/spawn-pad/shim', 'usr/local/lib/spawn-kiosk/spawn-pad/main.js',
        'usr/local/lib/spawn-kiosk/spawn-pad/preload.js', 'usr/local/lib/spawn-kiosk/padnative.py'} <= set(ota_release['files'])
assert 'DRIVERS=="playstation|sony|nintendo|steam"' in (payload_root / 'etc/udev/rules.d/71-spawn-gamepad.rules').read_text()
assert ota_release['files']['usr/local/lib/spawn-kiosk/spawn-pad/shim']['mode'] == 0o755
print('PASS: Spawn Point branding, Wi-Fi step order, unencrypted default, NM handoff, menu key bypasses inhibitors, splash, icon, hostname, settings menu, OTA release record, voice prompts and speech payload, native controller hook')
