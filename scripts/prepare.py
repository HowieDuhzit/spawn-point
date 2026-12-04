"""Prepare a pinned upstream clone, without editing any host configuration."""
import json
import hashlib
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
ISO = ROOT / 'upstream'
lock = json.loads((ROOT / 'source-lock.json').read_text())

def patch(path, old, new):
    data = path.read_text()
    if new in data:
        return
    if data.count(old) != 1:
        raise SystemExit(f'Upstream integration anchor changed: {path}: {old[:90]!r}')
    path.write_text(data.replace(old, new))

# Absolutely no writes to the host pacman cache. Its purge is disabled by
# --keep-pkg-cache, and the entire bind-mount block is removed as a second guard.
make = ISO / 'bin/omarchy-iso-make'
patch(make, '  --privileged\n', '  --privileged\n  --cpus="${SPAWN_BUILD_CPUS:-6}"\n')
patch(make, '''if [[ $OMARCHY_ARCH == x86_64 && -d /var/cache/pacman/pkg ]]; then
  DOCKER_ARGS+=(-v "/var/cache/pacman/pkg:/var/cache/pacman/pkg")
fi''', '# Spawn isolation: never mount the host package cache.')
# Keep downloaded packages within the fresh project for both channel branches.
text = make.read_text()
text = text.replace('$HOME/.cache/omarchy/iso_', '$BUILD_ROOT/.cache/iso_')
# A rerun must never offer a host cache purge, even without wrapper arguments.
text = text.replace('KEEP_PKG_CACHE=""', 'KEEP_PKG_CACHE=1')
make.write_text(text)

# Add packages to both the installer-consumed base manifest and mirror closure.
build = ISO / 'builder/build-iso.sh'
extra = ['mesa', 'lib32-mesa', 'vulkan-intel', 'vulkan-radeon',
         'lib32-vulkan-intel', 'lib32-vulkan-radeon', 'vulkan-icd-loader',
         'lib32-vulkan-icd-loader', 'mesa-utils', 'vulkan-tools', 'python-evdev',
         'nss', 'alsa-lib', 'gtk3', 'libxss', 'libxtst', 'libdrm', 'libxkbcommon',
         'at-spi2-core', 'quickshell', 'xorg-xwayland', 'linux-firmware',
         # The native home screen's box art is WebP (Qt's image plugins).
         'qt6-imageformats',
         # The kiosk sign-in browser runs under bwrap with its own policy dir.
         'bubblewrap', 'opencode', 'pciutils', 'python-websocket-client',
         # Verifies signed Spawn Point OTA releases (spawn-update).
         'minisign',
         # Voice prompts (spawn-voice): the offline recognizer and speech detector.
         'vosk-api', 'python-webrtcvad',
         # Spoken notices and menu reading (spawn-speak runs on node).
         'nodejs']
anchor = 'cp "${base_pkg_lists[0]}" "$build_cache_dir/airootfs/usr/share/omarchy-iso/omarchy-base.packages"'
addition = '''# Spawn kiosk: retain Omarchy base and include the native runtime/GPU stack.
# omarchy-hyprland-titlebars pins an exact Hyprland the repos no longer ship;
# the kiosk never loads it and Omarchy's config tolerates its absence.
grep -vx 'omarchy-hyprland-titlebars' "${base_pkg_lists[0]}" > /tmp/spawn-base.packages
printf '%s\\n' ''' + ' '.join(extra) + ''' >> /tmp/spawn-base.packages
base_pkg_lists[0]=/tmp/spawn-base.packages
''' + anchor
# Regenerate, never stack: drop every earlier Spawn package block (any
# revision of the package list) before inserting the current one. A second
# block would read and write /tmp/spawn-base.packages at once and empty it.
build.write_text(re.sub(r'# Spawn kiosk: retain Omarchy base.*?\nbase_pkg_lists\[0\]=/tmp/spawn-base\.packages\n',
                        '', build.read_text(), flags=re.S))
patch(build, anchor, addition)
if build.read_text().count('base_pkg_lists[0]=/tmp/spawn-base.packages') != 1:
    raise SystemExit('Spawn package block must appear exactly once in build-iso.sh')
# The installer's gamepad bridge (iso-overlay pad-bridge.py) needs python-evdev
# on the live system itself, not only in the target's offline mirror.
patch(build, '  arch_packages=("$OMARCHY_KERNEL" linux-t2 git gum jq ',
      '  arch_packages=("$OMARCHY_KERNEL" linux-t2 git gum jq python-evdev ')
# Live-medium splash: omarchy-settings' post_install writes plymouthd.conf after
# mkarchiso copies airootfs, so select the theme once packages are in and
# rebuild the live initramfs that embeds it.
splash = '''# Spawn Point boot splash on the live medium.
if [[ $OMARCHY_ARCH == x86_64 ]]; then
  customize="$build_cache_dir/airootfs/root/customize_airootfs.sh"
  [[ -e $customize ]] || printf '#!/bin/bash\\nset -euo pipefail\\n' >"$customize"
  cat >>"$customize" <<'CUSTOMIZE'
sed -i 's/^Theme=.*/Theme=spawn-point/' /etc/plymouth/plymouthd.conf
grep -qx 'Theme=spawn-point' /etc/plymouth/plymouthd.conf
# Only presets whose kernel is installed; releng's stock linux.preset has none.
for preset in /etc/mkinitcpio.d/*.preset; do
  kernel=${preset##*/}
  kernel=${kernel%.preset}
  if [[ -r /boot/vmlinuz-$kernel ]]; then
    mkinitcpio -p "$kernel"
  fi
done
CUSTOMIZE
  chmod 0755 "$customize"
fi
'''
patch(build, "# Spawn kiosk: retain Omarchy base and include the native runtime/GPU stack.\n",
      splash + "# Spawn kiosk: retain Omarchy base and include the native runtime/GPU stack.\n")

# Extract only the checked AppImage, never start the application during build.
vendor = ROOT / 'vendor'
expected = (vendor / 'Spawn.AppImage.sha256').read_text().split()[0]
payload = vendor / 'squashfs-root'
stamp = vendor / 'extracted.sha256'
if not payload.exists() or not stamp.exists() or stamp.read_text().strip() != expected:
    if payload.exists():
        shutil.rmtree(payload)
    app = vendor / 'Spawn.AppImage'
    app.chmod(0o755)
    with (ROOT / 'logs/appimage-extract.log').open('w') as output:
        subprocess.run([str(app), '--appimage-extract'], cwd=vendor, stdout=output, check=True)
    stamp.write_text(expected + '\n')
if not (payload / 'spawn-desktop').is_file() or not (payload / 'chrome-sandbox').is_file():
    raise SystemExit('Unrecognized Spawn payload; inspect release before changing paths')
launcher_head = (payload / 'spawn-desktop').read_bytes()[:2048]
if launcher_head.startswith(b'#!'):
    native = payload / 'spawn-desktop-bin'
    if native.is_symlink() or not native.is_file() or native.read_bytes()[:4] != b'\x7fELF':
        raise SystemExit('Spawn launcher requires a regular native spawn-desktop-bin ELF')
desktop = (payload / 'spawn-desktop.desktop').read_text()
if not any('StartupWMClass=' + value in desktop.splitlines() for value in ('Spawn', 'spawn-desktop')):
    raise SystemExit('Spawn WM_CLASS changed; update and validate the matching rule')

live = ISO / 'configs/airootfs'
staging = live / 'usr/share/spawn-kiosk-payload'
# Rebuilt from scratch each run: a file removed from overlay/ must not linger
# in the payload (or its checksum manifest) from an earlier prepare.
if staging.exists():
    shutil.rmtree(staging)
# The overlay, its substitutions and the OTA channel/release record: the same
# tree make-ota.py ships over the air.
sys.path.insert(0, str(ROOT / 'scripts'))
from spawn_point_release import build_tree
build_tree(staging)
shutil.copytree(payload, staging / 'opt/spawn', symlinks=True)
# Native controller mode: app.asar becomes spawn.asar behind resources/app, which
# loads spawn-pad/main.js first (spawn-pad/shim; stock if the Electron is untested).
subprocess.run([sys.executable, '-I', str(staging / 'usr/local/lib/spawn-kiosk/spawn-pad/shim'),
                str(staging / 'opt/spawn')], check=True)
# Some AppImage extractors set the top directory 0700; the kiosk user must traverse it.
for item in [staging / 'opt/spawn', *(staging / 'opt/spawn').rglob('*')]:
    if not item.is_symlink():
        item.chmod(item.stat().st_mode | (0o755 if item.is_dir() else 0o444))

# Voice prompts: the pinned wake-word model, preinstalled so the toggle works
# offline (consoles updated over the air fetch it with spawn-voice-setup).
from voice_model import fetch as fetch_voice_model, fetch_speech
shutil.copytree(fetch_voice_model(), staging / 'opt/spawn-voice/model')
# Speech: the pinned tiny-voca model, likewise (spawn-voice-setup speech).
(staging / 'opt/spawn-speak').mkdir(parents=True)
shutil.copy2(fetch_speech(), staging / 'opt/spawn-speak/tiny-voca.gguf')

shutil.copy2(ROOT / 'scripts/configure-target.sh', staging / 'configure-target.sh')
# Spawn Point boot splash: Omarchy's pinned Plymouth script and assets with the
# Spawn Point logo, for the live medium and (via the payload) the target.
upstream_theme = ROOT / 'sources/omarchy/default/plymouth'
for theme in (live / 'usr/share/plymouth/themes/spawn-point',
              staging / 'usr/share/plymouth/themes/spawn-point'):
    if theme.exists():
        shutil.rmtree(theme)
    theme.mkdir(parents=True)
    for asset in upstream_theme.iterdir():
        if asset.is_file() and asset.suffix == '.png' and asset.name not in ('logo.png', 'preview-unlock.png'):
            shutil.copy2(asset, theme / asset.name)
    shutil.copy2(ROOT / 'iso-overlay/usr/share/spawn-point/plymouth/logo.png', theme / 'logo.png')
    script = (upstream_theme / 'omarchy.script').read_text()
    if not script.startswith('# Omarchy Plymouth Theme Script\n'):
        raise SystemExit('Upstream integration anchor changed: Plymouth script header')
    (theme / 'spawn-point.script').write_text(script.replace('# Omarchy Plymouth Theme Script', '# Spawn Point Plymouth theme (Omarchy\'s script)', 1))
    descriptor = (upstream_theme / 'omarchy.plymouth').read_text()
    for old, new in (('Name=Omarchy', 'Name=Spawn Point'),
                     ('Description=Omarchy splash screen.', 'Description=Spawn Point splash screen, powered by Omarchy.'),
                     ('themes/omarchy/omarchy.script', 'themes/spawn-point/spawn-point.script'),
                     ('ImageDir=/usr/share/plymouth/themes/omarchy', 'ImageDir=/usr/share/plymouth/themes/spawn-point')):
        if descriptor.count(old) != 1:
            raise SystemExit(f'Upstream integration anchor changed: Plymouth descriptor {old!r}')
        descriptor = descriptor.replace(old, new)
    (theme / 'spawn-point.plymouth').write_text(descriptor)
manifest = {}
for entry in ('etc', 'usr', 'opt'):
    for item in sorted((staging / entry).rglob('*')):
        if item.is_file() and not item.is_symlink():
            with item.open('rb') as stream:
                manifest[str(item.relative_to(staging))] = hashlib.file_digest(stream, 'sha256').hexdigest()
(staging / 'payload-sha256.json').write_text(json.dumps(manifest, indent=2) + '\n')
shutil.copy2(ROOT / 'scripts/spawn_payload.py', live / 'usr/share/omarchy-iso/orchestrator/spawn_payload.py')

# Hook after upstream configures login and before boot validation/snapshot.
main = live / 'usr/share/omarchy-iso/orchestrator/main.py'
patch(main, '        configure_login,\n', '        configure_login,\n        configure_spawn_kiosk,\n')
patch(main, '        configure_spawn_kiosk,\n', '        configure_spawn_kiosk,\n        validate_spawn_config,\n')
patch(main, '        validate_spawn_config,\n', '        validate_spawn_config,\n        brand_spawn_boot,\n')
patch(main, '        ("Finalizing Limine boot",     finalize_limine_boot),',
      '        ("Branding boot splash",       brand_spawn_boot),\n        ("Finalizing Limine boot",     finalize_limine_boot),')
patch(main, '        ("Preparing live environment", prepare_live),', '        ("Checking Spawn configuration", validate_spawn_config),\n        ("Preparing live environment", prepare_live),')
patch(main, '        ("Validating boot setup",      validate_boot),',
      '        ("Configuring Spawn kiosk",     configure_spawn_kiosk),\n        ("Validating boot setup",      validate_boot),')
impl = live / 'usr/share/omarchy-iso/orchestrator/phases_impl.py'
function = '''

def configure_spawn_kiosk(ctx: InstallContext) -> None:
    """Copy only into the mounted target; never configure the live installer."""
    import shutil
    import subprocess
    if ctx.defer_provisioning:
        raise RuntimeError("Spawn requires a provisioned administrator; deferred-owner mode is unsupported")
    if ctx.username == "spawn":
        raise RuntimeError("Choose an administrator name other than reserved kiosk account 'spawn'")
    source = Path("/usr/share/spawn-kiosk-payload")
    from .spawn_payload import install_payload, stream_copy
    install_payload(source, ctx.target)
    marker = ctx.target / "usr/local/share/spawn-kiosk/.install-target"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    target_script = ctx.target / "usr/local/share/spawn-kiosk/configure-target.sh"
    stream_copy(source / "configure-target.sh", target_script)
    with (ctx.target / "var/log/spawn-kiosk-setup.log").open("w") as setup_log:
        subprocess.run(["arch-chroot", str(ctx.target), "bash", "/usr/local/share/spawn-kiosk/configure-target.sh"],
                       check=True, stdout=setup_log, stderr=subprocess.STDOUT)
    target_script.unlink()
    # The Wi-Fi network the installer joined, as a NetworkManager profile.
    wifi = Path("/root/spawn-wifi.json")
    if wifi.is_file():
        from .spawn_payload import install_wifi
        install_wifi(wifi, ctx.target)


def brand_spawn_boot(ctx: InstallContext) -> None:
    """Spawn Point splash in place before finalize_limine_boot bakes the UKI."""
    import re
    import shutil
    theme = "usr/share/plymouth/themes/spawn-point"
    shutil.copytree(Path("/usr/share/spawn-kiosk-payload") / theme, ctx.target / theme, dirs_exist_ok=True)
    conf = ctx.target / "etc/plymouth/plymouthd.conf"
    text = conf.read_text() if conf.is_file() else "[Daemon]\\n"
    if re.search(r"^Theme=", text, flags=re.M):
        text = re.sub(r"^Theme=.*$", "Theme=spawn-point", text, flags=re.M)
    else:
        text = text.rstrip("\\n") + "\\nTheme=spawn-point\\n"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(text)
    # Spawn Point names: the Limine entry (TARGET_OS_NAME drop-in), the menu
    # branding and timeout, and /etc/os-release, before limine-update builds
    # the entries. target.d/20-branding.sh reasserts them after it.
    import subprocess
    payload = Path("/usr/share/spawn-kiosk-payload")
    for relative in ("etc/limine-entry-tool.d/zz-spawn-point.conf", "usr/local/lib/spawn-kiosk/spawn-branding"):
        (ctx.target / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(payload / relative, ctx.target / relative)
    subprocess.run(["bash", str(payload / "usr/local/lib/spawn-kiosk/spawn-branding")],
                   check=True, env={"PATH": "/usr/bin:/bin", "SPAWN_BRANDING_ROOT": str(ctx.target)})
'''
preflight = '''\n\ndef validate_spawn_config(ctx: InstallContext) -> None:\n    if ctx.defer_provisioning or ctx.username == \"spawn\":\n        raise RuntimeError(\"Spawn needs an administrator account other than 'spawn'; deferred provisioning is unsupported\")\n'''
# The boot entry is named Spawn Point (TARGET_OS_NAME, or PRETTY_NAME should
# limine-entry-tool fall back to os-release); validate that name instead.
patch(impl, '''    if "Omarchy" not in limine_conf.read_text():
        raise RuntimeError(f"{limine_conf} has no Omarchy entry")
''', '''    if not re.search(SPAWN_LIMINE_ENTRY, limine_conf.read_text(), flags=re.M):
        raise RuntimeError(f"{limine_conf} has no Spawn Point entry")
''')
patch(impl, '''    if "Omarchy" not in limine_conf_text:
        raise RuntimeError(f"{limine_conf} has no Omarchy entry")
''', '''    if not re.search(SPAWN_LIMINE_ENTRY, limine_conf_text, flags=re.M):
        raise RuntimeError(f"{limine_conf} has no Spawn Point entry")
''')
patch(impl, '                in_omarchy = header.group(2).startswith("Omarchy")\n',
      '                in_omarchy = header.group(2).startswith("Spawn Point")\n')
patch(impl, 'has no bootable Omarchy Linux entry with', 'has no bootable Spawn Point Linux entry with')
patch(impl, 'def finalize_limine_boot(ctx: InstallContext) -> None:\n',
      'SPAWN_LIMINE_ENTRY = r"^/\\+?Spawn Point( \\(powered by Omarchy\\))?[ \\t]*$"\n\n\n'
      'def finalize_limine_boot(ctx: InstallContext) -> None:\n')
# Both Spawn phases are appended at the end; a rerun regenerates them from here.
current = impl.read_text()
cut = min(i for i in (current.find('\n\ndef configure_spawn_kiosk('), current.find('\n\ndef validate_spawn_config('), len(current)) if i >= 0)
impl.write_text(current[:cut].rstrip('\n') + '\n' + preflight + function)

# Spawn Point branding and the Wi-Fi step, in the live installer only.
shutil.copytree(ROOT / 'iso-overlay', live, dirs_exist_ok=True)
configurator = live / 'root/configurator'
patch(configurator, 'LOGO_PATH="$OMARCHY_PATH/logo.txt"\n',
      'LOGO_PATH="${SPAWN_POINT_LOGO:-/usr/share/spawn-point/logo.txt}"\n'
      '[[ -r $LOGO_PATH ]] || LOGO_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../usr/share/spawn-point/logo.txt"\n')
patch(configurator, 'source "$INSTALLER_I18N"\ni18n_load en\n',
      'source "$INSTALLER_I18N"\ni18n_load en\n\n'
      'SPAWN_WIFI_STEP="${SPAWN_WIFI_STEP:-/usr/share/spawn-point/wifi.sh}"\n'
      '[[ -r $SPAWN_WIFI_STEP ]] || SPAWN_WIFI_STEP="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../usr/share/spawn-point/wifi.sh"\n'
      'source "$SPAWN_WIFI_STEP"\n')
# Return on the hostname prompt names the console SpawnPoint; the shared form's
# hint quotes its own default in every language, so rewrite just that word.
patch(configurator, 'source "$SETUP_FORM"\n',
      'source "$SETUP_FORM"\n'
      "OMARCHY_HOSTNAME_DEFAULT='SpawnPoint'\n"
      'eval "$(declare -f omarchy_form_text | sed \'1s/^omarchy_form_text/spawn_upstream_form_text/\')"\n'
      'omarchy_form_text() {\n'
      '  local text\n'
      '  text=$(spawn_upstream_form_text "$1")\n'
      '  [[ $1 == "setupForm.hostnamePlaceholder" ]] && text=${text//omarchy/$OMARCHY_HOSTNAME_DEFAULT}\n'
      '  printf \'%s\' "$text"\n'
      '}\n')
patch(configurator, '  hostname="omarchy"\n', '  hostname="$OMARCHY_HOSTNAME_DEFAULT"\n')
# Gamepad bridge for the installer (live TTY only, root only): controller
# buttons become keystrokes for gum. It outlives the configurator so the
# dashboard's reboot prompt takes A too; a lock keeps reruns to one copy.
# Trees prepared by an earlier revision carry an older bridge block: drop it.
configurator.write_text(re.sub(r'SPAWN_PAD_BRIDGE="\$\{SPAWN_PAD_BRIDGE:-.*?\nfi\n', '',
                               configurator.read_text(), flags=re.S))
patch(configurator, 'wait_for_stable_terminal\ni18n_console_font "$(tty 2>/dev/null)"\n',
      'SPAWN_PAD_BRIDGE="${SPAWN_PAD_BRIDGE:-/usr/share/spawn-point/pad-bridge.py}"\n'
      'if [[ $EUID == 0 && -r $SPAWN_PAD_BRIDGE && $(tty 2>/dev/null) == /dev/tty[0-9]* ]]; then\n'
      '  modprobe -q uinput 2>/dev/null || true\n'
      '  python3 "$SPAWN_PAD_BRIDGE" </dev/null >/dev/null 2>>/var/log/spawn-pad-bridge.log &\n'
      '  disown 2>/dev/null || true\n'
      'fi\n'
      'wait_for_stable_terminal\ni18n_console_font "$(tty 2>/dev/null)"\n')
patch(configurator, 'tagline="Beautiful, Fun & Agentic Linux by DHH"', 'tagline="Turn this PC into a Spawn console"')
# Wi-Fi comes before the account step so the timezone guess can use the network.
patch(configurator, '$defer_provisioning || keyboard_form\n',
      '$defer_provisioning || keyboard_form\n$defer_provisioning || spawn_wifi_step\n')
# A console must boot without a passphrase prompt, so unencrypted is the
# default and encryption is the Ctrl+C opt-in (it still autologins after unlock).
encrypt_hint = 'say --foreground 8 "Press Ctrl+C to encrypt instead (you will type a passphrase on every boot)."'
patch(configurator, '  local mode="encrypted" affirmative confirm_status\n',
      '  local mode="unencrypted" affirmative confirm_status\n')
patch(configurator, 'confirm_disk_overwrite() {\n  local mode="encrypted"\n',
      'confirm_disk_overwrite() {\n  local mode="unencrypted"\n')
patch(configurator, '      unencrypted)\n        affirmative="$(t install.yesUnencrypted)"\n',
      '      unencrypted)\n        ' + encrypt_hint + '\n        affirmative="$(t install.yesUnencrypted)"\n')
patch(configurator, '    else\n      affirmative="$(t install.yesUnencrypted)"\n',
      '    else\n      ' + encrypt_hint + '\n      affirmative="$(t install.yesUnencrypted)"\n')
# Easy install: loaded after the configurator's own functions and before its
# main flow, it redefines the keyboard, account and install-mode screens so the
# install is language -> Wi-Fi -> drive -> one confirm (easy-setup.sh).
patch(configurator, 'defer_provisioning=false\ninstall_target="full_disk"\n',
      'SPAWN_EASY_SETUP="${SPAWN_EASY_SETUP:-/usr/share/spawn-point/easy-setup.sh}"\n'
      '[[ -r $SPAWN_EASY_SETUP ]] || SPAWN_EASY_SETUP="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../usr/share/spawn-point/easy-setup.sh"\n'
      'source "$SPAWN_EASY_SETUP"\n\n'
      'defer_provisioning=false\ninstall_target="full_disk"\n')
dashboard = live / 'usr/local/bin/omarchy-install-dashboard'
patch(dashboard, 'LOGO_PATH="${OMARCHY_PATH:-/usr/share/omarchy}/logo.txt"',
      'LOGO_PATH="${SPAWN_POINT_LOGO:-/usr/share/spawn-point/logo.txt}"')
patch(dashboard, 'center "${GREEN}Omarchy${RESET}"', 'center "${GREEN}Spawn Point${RESET}"')
# The progress icon: the Spawn mark filling bottom-up, replacing Omarchy's
# traced outline (its 15 x 15 grid is generalised to ICON_COLS x ICON_ROWS).
icon = (ROOT / 'scripts/dashboard-icon.sh').read_text()
text = dashboard.read_text()
if icon not in text:
    start = text.find('# The icon uses half-block glyphs')
    end = text.find('render_icon() {')
    if start < 0 or end < start:
        raise SystemExit('Upstream integration anchor changed: install dashboard icon')
    dashboard.write_text(text[:start] + icon + text[end:])
patch(dashboard, 'while (( scale > 1 && (15 * scale', 'while (( scale > 1 && (ICON_COLS * scale')
# Give the Spawn phases their own progress bands instead of the index fallback.
patch(dashboard, '    "Finalizing Limine boot")     lo=855 hi=950  tau=90  ;;\n',
      '    "Branding boot splash")       lo=855 hi=857  tau=3   ;;\n'
      '    "Finalizing Limine boot")     lo=855 hi=950  tau=90  ;;\n')
patch(dashboard, '    "Validating boot setup")      lo=994 hi=998  tau=5   ;;\n',
      '    "Configuring Spawn kiosk")    lo=994 hi=996  tau=20  ;;\n'
      '    "Validating boot setup")      lo=994 hi=998  tau=5   ;;\n')
text = dashboard.read_text()
tips = re.search(r'\ntips=\(\n.*?\n\)\n', text, re.S)
spawn_tips = '\ntips=(\n' + ''.join(f'  progress.tip.{key}\n' for key in
    ('spawnMenu', 'spawnCombo', 'spawnNav', 'spawnPower', 'spawnWifi', 'spawnAdmin', 'spawnBoot')) + ')\n'
if not tips:
    raise SystemExit('Upstream integration anchor changed: install dashboard tips')
dashboard.write_text(text.replace(tips.group(0), spawn_tips))
# English carries the Spawn Point wording. Translations of those same keys
# still say Omarchy, so they are dropped and fall back to the English text.
overrides = json.loads((ROOT / 'iso-overlay/usr/share/spawn-point/i18n-en.json').read_text())
for catalog in (live / 'usr/share/omarchy-iso/i18n').glob('*.json'):
    strings = json.loads(catalog.read_text())
    if catalog.name == 'en.json':
        strings.update(overrides)
    else:
        for key in overrides:
            strings.pop(key, None)
    catalog.write_text(json.dumps(strings, indent=2, ensure_ascii=False) + '\n')
# Boot menus.
for menu in [*(ISO / 'configs/grub').glob('*.cfg'), *(ISO / 'configs/syslinux').glob('*.cfg')]:
    text = menu.read_text()
    text = text.replace('menuentry "Omarchy ', 'menuentry "Spawn Point powered by Omarchy ')
    text = text.replace('MENU TITLE Omarchy', 'MENU TITLE Spawn Point powered by Omarchy')
    text = text.replace('MENU LABEL Omarchy install medium', 'MENU LABEL Spawn Point installer')
    text = text.replace('Boot the Omarchy ', 'Boot the Spawn Point ').replace('install Omarchy', 'install Spawn Point')
    menu.write_text(text)

# Explicit modes for every embedded executable. archiso applies root ownership.
profile = ISO / 'configs/profiledef.sh'
data = profile.read_text().split('\n# BEGIN SPAWN PERMISSIONS')[0]
data = data.replace('iso_name="omarchy"', 'iso_name="spawn-point"')
data = data.replace('iso_publisher="Omarchy <https://omarchy.org>"', 'iso_publisher="Spawn Point, powered by Omarchy <https://omarchy.org>"')
data = data.replace('iso_application="Omarchy Installer"', 'iso_application="Spawn Point Installer (powered by Omarchy)"')
# The volume label is what file managers show for the USB stick.
if data.count('iso_label="OMARCHY_') + data.count('iso_label="SPAWNPOINT_') != 1:
    raise SystemExit('Upstream integration anchor changed: iso_label')
data = data.replace('iso_label="OMARCHY_', 'iso_label="SPAWNPOINT_')
permissions = []
for path in sorted(staging.rglob('*')):
    if path.is_symlink() or not path.is_file():
        continue
    if path.stat().st_mode & stat.S_IXUSR:
        permissions.append(f'file_permissions["/{path.relative_to(live)}"]="0:0:755"')
data += '\n# BEGIN SPAWN PERMISSIONS\n' + '\n'.join(permissions) + '\n'
# Bound compression threads even when the host exposes many logical CPUs.
data += 'airootfs_image_tool_options+=(\'-processors\' \'6\')\n'
profile.write_text(data)
print('Prepared pinned ISO clone, target overlay, offline package manifest, and isolated cache.')
