# Spawn Point names in /etc/os-release and the Limine menu. brand_spawn_boot ran
# the same script before the boot entries were built; this reasserts it after
# finalize_limine_boot's limine-update, which owns the rest of limine.conf.
bash /usr/local/lib/spawn-kiosk/spawn-branding
grep -qx 'PRETTY_NAME="Spawn Point (powered by Omarchy)"' /etc/os-release
