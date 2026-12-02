# Enable first-installed-boot profiling: the chroot cannot validate target GPU runtime.
# Upstream's vendor driver/microcode installation remains authoritative.
id spawn-tuner >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/spawn-point/hardware/ai --shell /usr/bin/nologin spawn-tuner
install -d -o root -g root -m 0755 /var/lib/spawn-point/hardware
install -d -o spawn-tuner -g spawn-tuner -m 0700 /var/lib/spawn-point/hardware/ai
chmod 0755 /usr/local/lib/spawn-kiosk/spawn-hardware /usr/local/bin/spawn-optimize
systemctl enable spawn-hardware-setup.service
